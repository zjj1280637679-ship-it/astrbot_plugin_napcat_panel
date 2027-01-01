"""Test the real loopback routes, no real archive / QQ / model or host settings."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase

from astrbot_plugin_napcat_panel.main import NapCatPanelPlugin

ROUTE = "/_ncpanel/archive"


def sample(state="ready"):
    kinds = ("file", "record", "image", "video")
    return dict(
        v=1, version="3.0.1", rooms=3, messages=40, cache_bytes=400,
        pinned_bytes=10, skipped=1, last_event=12456, running=1, pending=2,
        config=dict(cache_mib=512, max_file_mib=64, paused=False, group_archive=True,
                    allow_delegation=False, **{"cache_"+k: True for k in kinds}),
        counts={k: dict(indexed=5, cached=3, pinned=0, pending=1, failed=1) for k in kinds},
        reasons={"error": 1},
        bridge=dict(state=state, last_ok=0, methods=["calendar","search","original"]),
    )


class ArchiveRoutes(AioHTTPTestCase):
    async def get_application(self):
        self.data = sample()
        self.handle = NS(status=AsyncMock(return_value=self.data),
                         configure=AsyncMock(return_value=self.data))
        with patch("astrbot_plugin_napcat_panel.main.SetupManager"):
            self.panel = NapCatPanelPlugin(NS())
            self.panel._archive_control = self.handle
        self.auth = {"Host":"127.0.0.1:8131", "X-NapCat-Ctrl-Token":self.panel._ctrl_token,
                     "Origin":"null"}
        return self.panel._build_control_app()

    async def test_controller_required(self):
        h = {"Host":self.auth["Host"], "Origin":"null"}
        for auth, code in [(h,401), ({**h, "X-NapCat-Session":self.panel._proxy_session_id},401),
                           ({**self.auth,"Origin":"https://outside.invalid"},403),
                           ({**self.auth,"Host":"outside.invalid"},403)]:
            got = await self.client.get(ROUTE, headers=auth)
            self.assertEqual(got.status,code)
            write = await self.client.post(ROUTE, json={"paused":True}, headers=auth)
            self.assertEqual(write.status,code)
        self.handle.status.assert_not_awaited()
        self.handle.configure.assert_not_awaited()

    async def test_filter_sensitive_fields(self):
        self.data.update(groups=["private"], credentials="private")
        self.data["config"]["key"]="private"
        self.data["bridge"]["methods"].append("private")
        self.data["bridge"]["path"]="private"
        self.data["counts"]["file"]["names"]=["private"]
        self.data["reasons"]["private"]=1
        got = await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual(got.headers["Cache-Control"],"no-store")
        self.assertEqual(got.headers["Access-Control-Allow-Origin"],"null")
        self.assertNotIn("private",await got.text())
        self.assertEqual((await got.json())["archive"],sample())
        self.handle.status.assert_awaited_once_with()

    async def test_changes(self):
        for delta in [{"cache_video":False,"cache_file":False},
                      {"cache_record":True,"cache_image":True},
                      {"cache_mib":0,"max_file_mib":1},{"cache_mib":16384,"max_file_mib":512},
                      {"paused":True},{"paused":False}]:
            self.data["config"].update(delta)
            got=await self.client.post(ROUTE,json=delta,headers=self.auth)
            self.assertEqual(got.status,200)
            self.handle.configure.assert_awaited_with(delta)
            self.assertEqual((await got.json())["archive"]["config"],self.data["config"])

    async def test_explicit_policy_save_only(self):
        old = dict(group_archive=True, allow_delegation=False)
        new = dict(group_archive=True, allow_delegation=True)
        self.handle.defaults = AsyncMock(return_value=self.data)
        response = await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual((await response.json())["archive"]["config"]["group_archive"],True)
        self.handle.defaults.assert_not_called()
        body = dict(expected=old, defaults=new)
        unauthorized = await self.client.post(ROUTE,headers={"Host":self.auth["Host"]},json=body)
        self.assertEqual(unauthorized.status,401)
        self.handle.defaults.assert_not_called()
        self.data["config"].update(new)
        saved = await self.client.post(ROUTE,json=body,headers=self.auth)
        self.assertEqual(saved.status,200)
        self.handle.defaults.assert_awaited_once_with(old,new)
        self.handle.configure.assert_not_awaited()
        cache = await self.client.post(ROUTE,json={"cache_file":True},headers=self.auth)
        self.assertEqual(cache.status,200)
        self.handle.defaults.assert_awaited_once()

    async def test_invalid_defaults_cannot_fall_through_to_cache(self):
        allow = dict(group_archive=True, allow_delegation=True)
        body = dict(expected=allow,defaults=allow)
        for value in [allow,{"defaults":allow},{"expected":allow},
                      {**body,"cache_image":False},{**body,"scope":"secret"},
                      {**body,"expected":{}},{**body,"defaults":[True,True]},
                      {**body,"defaults":dict(allow,group_archive=1)},
                      {**body,"expected":dict(allow,allow_delegation="true")},
                      {**body,"defaults":dict(allow,group_id=123)}]:
            r=await self.client.post(ROUTE,json=value,headers=self.auth)
            self.assertEqual(r.status,400)
        bad=await self.client.post(ROUTE,data='{"paused":false,"paused":true}',
             headers={**self.auth,"Content-Type":"application/json"})
        self.assertEqual(bad.status,400)
        self.handle.status.assert_not_awaited()
        self.handle.configure.assert_not_awaited()

    async def test_unconfirmed_cache_write_fails_without_retry(self):
        write = await self.client.post(ROUTE, json={"cache_image": False}, headers=self.auth)
        self.assertEqual(write.status,503)
        self.handle.configure.assert_awaited_once_with({"cache_image": False})

    async def test_policy_conflict_and_mismatched_reply(self):
        delta=dict(expected=dict(group_archive=True,allow_delegation=False),
                   defaults=dict(group_archive=True,allow_delegation=True))
        self.handle.defaults=AsyncMock(side_effect=[ValueError("private"),self.data])
        conflict=await self.client.post(ROUTE,json=delta,headers=self.auth)
        self.assertEqual(conflict.status,409)
        self.assertNotIn("private",await conflict.text())
        unchanged=await self.client.post(ROUTE,json=delta,headers=self.auth)
        self.assertEqual(unchanged.status,503)
        self.handle.configure.assert_not_awaited()

    async def test_reject_invalid_changes(self):
        for value in [{"cache_mib":-1},{"cache_mib":True},{"cache_mib":16385},
                      {"max_file_mib":513},{"max_file_mib":0},{"max_file_mib":"23"},
                      {"paused":1},{"cache_record":"true"},{"group_archive":False},
                      {"allow_delegation":True},{"group":100,"paused":True},
                      {"notes":"a"*1000},[],{}]:
            got=await self.client.post(ROUTE,json=value,headers=self.auth)
            self.assertEqual(got.status,400)
        plain=await self.client.post(ROUTE,data='{"paused":true}',headers=self.auth)
        self.assertEqual(plain.status,400)
        self.handle.status.assert_not_awaited()
        self.handle.configure.assert_not_awaited()

    async def test_temporarily_unavailable_engine(self):
        self.panel._archive_control=None
        r=await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual(await r.json(),{"ok":True,"archive":None,"state":"offline"})
        self.assertEqual((await self.client.post(ROUTE,headers=self.auth,json={"paused":True})).status,503)
        self.handle.status.assert_not_awaited()
        self.handle.configure.assert_not_awaited()
        self.panel._archive_control=self.handle
        r=await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual((await r.json())["archive"],sample())
        self.handle.status.assert_awaited_once_with()

    async def test_unverified_and_bad_payload(self):
        for state in ("busy","unavailable","waiting","unverified"):
            self.data["bridge"]["state"]=state
            r=await self.client.get(ROUTE,headers=self.auth)
            self.assertEqual((await r.json())["archive"]["bridge"]["state"],state)
        self.data["v"]=2
        r=await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual((await r.json())["state"],"invalid")

    async def test_unconfirmed_writes_are_not_retried(self):
        self.handle.status.side_effect=asyncio.TimeoutError()
        r=await self.client.get(ROUTE,headers=self.auth)
        self.assertEqual((await r.json())["state"],"timeout")
        self.handle.configure.side_effect=RuntimeError("private")
        r=await self.client.post(ROUTE,json={"paused":True},headers=self.auth)
        self.assertEqual(r.status,503)
        self.assertNotIn("private",await r.text())
        self.handle.configure.assert_awaited_once()
