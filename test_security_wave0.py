from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestServer

PLUGIN_DIR = Path(__file__).resolve().parent
PLUGINS_PARENT = PLUGIN_DIR.parent
ASTRBOT_CORE = PLUGIN_DIR.parents[2]
for p in (str(ASTRBOT_CORE), str(PLUGINS_PARENT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from astrbot_plugin_napcat_panel.main import NapCatPanelPlugin  # noqa: E402


class TestNapCatPanelWave0Security(AioHTTPTestCase):
    async def get_application(self):
        # Start a local mock NapCat upstream server
        upstream_app = web.Application()
        upstream_app.router.add_get(
            "/webui/",
            lambda _r: web.Response(
                text='<html><head><script src="/webui/app.js"></script></head><body>NapCatMock</body></html>',
                content_type="text/html",
            ),
        )
        upstream_app.router.add_get(
            "/webui/app.js",
            lambda _r: web.Response(
                text='const cfg={basename:"/webui/",font:"/webui/fonts/AaCute.woff"};console.log(cfg);',
                content_type="application/javascript",
            ),
        )
        upstream_app.router.add_get(
            "/api/events",
            lambda _r: web.Response(text="data: ok\n\n", content_type="text/event-stream"),
        )
        self._upstream = TestServer(upstream_app)
        await self._upstream.start_server()
        upstream_url = f"http://127.0.0.1:{self._upstream.port}"

        ctx = MagicMock()
        self.plugin = NapCatPanelPlugin(ctx)
        self.plugin.webui_url = upstream_url
        self.plugin._owner = AsyncMock(return_value="owned")
        self.plugin.connection = MagicMock()
        self.plugin.connection.status = AsyncMock(return_value={"qq": "unknown", "bot": "none", "can_link": False, "port": None})
        self.plugin._read_napcat_token = lambda: "mock_webui_token_12345"  # type: ignore[method-assign]
        self.plugin._fetch_napcat_credential = AsyncMock(return_value="mock_jwt_cred_xyz")  # type: ignore[method-assign]
        app = self.plugin._build_control_app()
        return app

    async def tearDownAsync(self) -> None:
        if self.plugin._http_client and not self.plugin._http_client.closed:
            await self.plugin._http_client.close()
        await self._upstream.close()
        await super().tearDownAsync()

    def _valid_host(self) -> str:
        return f"127.0.0.1:{self.plugin.control_port}"

    async def test_windows_launcher_uses_matching_shell_cwd_and_portable_qq(self):
        shell = Path("private")
        nd = shell / "versions/9.9.33-52230/resources/app/napcat"
        self.plugin._owner = AsyncMock(side_effect=["free", "owned"])
        self.plugin._is_napcat_online = AsyncMock(return_value=True)
        with patch("astrbot_plugin_napcat_panel.main.shell_core", return_value=nd), \
             patch("astrbot_plugin_napcat_panel.main._hidden_popen") as launch:
            self.assertTrue((await self.plugin._launch_shell(shell))["ok"])
        self.assertEqual(launch.call_args.args, ([
            str(nd / "NapCatWinBootMain.exe"), str(shell / "QQ.exe"),
            str(nd / "NapCatWinBootHook.dll")
        ], str(nd)))
        self.assertEqual(launch.call_args.kwargs["env"]["NAPCAT_MAIN_PATH"], str(nd / "napcat.mjs"))

    async def test_shutdown_during_owner_probe_does_not_launch_or_install(self):
        entered, resume = asyncio.Event(), asyncio.Event()

        async def pending_owner():
            entered.set()
            await resume.wait()
            return "free"

        self.plugin._owner = pending_owner
        self.plugin.setup.shell = Path("fixture")
        self.plugin._launch_shell = AsyncMock()
        start = asyncio.create_task(self.plugin._start_napcat())
        await asyncio.wait_for(entered.wait(), timeout=3)
        shutdown = asyncio.create_task(self.plugin.terminate())
        await asyncio.sleep(0)
        self.assertFalse(shutdown.done())
        resume.set()
        result, _ = await asyncio.wait_for(asyncio.gather(start, shutdown), timeout=3)
        self.assertFalse(result["ok"])
        self.plugin._launch_shell.assert_not_awaited()
        with self.assertRaisesRegex(ValueError, "关闭"):
            await self.plugin._require_idle()

    async def test_reject_uninstalled_start_and_external_instance(self):
        headers = {"Host": self._valid_host(), "Origin": "null", "X-NapCat-Ctrl-Token": self.plugin._ctrl_token}
        self.plugin.setup.shell = None
        self.plugin._owner.return_value = "external"
        external = await self.client.get("/_ncpanel/status", headers=headers)
        info = await external.json()
        self.assertTrue(info["external"])
        self.assertFalse(info["online"])
        self.assertFalse(info["can_link"])
        refused = await self.client.post("/_ncpanel/start", headers=headers)
        self.assertEqual(refused.status, 409)
        self.assertIn("其他", (await refused.json())["error"])
        self.plugin._owner.return_value = "free"
        self.plugin._is_napcat_online = AsyncMock(return_value=False)
        missing = await self.client.post("/_ncpanel/start", headers=headers)
        self.assertEqual(missing.status, 409)
        self.assertIn("还没有安装", (await missing.json())["error"])

    async def test_control_auth_and_reject_arbitrary_install_source(self):
        headers = {"Host": self._valid_host(), "Origin": "null"}
        for route in ("setup", "import", "recover", "connect", "start"):
            result = await self.client.post("/_ncpanel/" + route, headers=headers)
            self.assertEqual(result.status, 401)
        self.plugin._owner.return_value = "free"
        headers["X-NapCat-Ctrl-Token"] = self.plugin._ctrl_token
        result = await self.client.post("/_ncpanel/setup", json={
            "source": "archive", "version": "v4.18.42", "action": "download", "url": "file:///unknown",
        }, headers=headers)
        self.assertEqual(result.status, 400)
        self.assertFalse((await result.json())["ok"])
        self.assertIsNone(self.plugin.setup.task)

    async def test_01_dns_rebinding_host_and_evil_origin_blocked(self) -> None:
        # 1) DNS Rebinding Host -> 403
        r_host = await self.client.get("/webui/", headers={"Host": "evil.attacker.com:8131"})
        self.assertEqual(r_host.status, 403)
        self.plugin._fetch_napcat_credential.assert_not_awaited()

        # 2) Evil Origin on OPTIONS & GET -> 403, no PNA header
        r_opt = await self.client.options(
            "/_ncpanel/status",
            headers={"Host": self._valid_host(), "Origin": "https://evil.example.com"},
        )
        self.assertEqual(r_opt.status, 403)
        self.assertNotIn("Access-Control-Allow-Private-Network", r_opt.headers)
        self.assertNotIn("Access-Control-Allow-Origin", r_opt.headers)

        # 3) Evil Origin on WebSocket upgrade -> 403
        r_ws = await self.client.get(
            "/ws",
            headers={
                "Host": self._valid_host(),
                "Origin": "https://evil.example.com",
                "Upgrade": "websocket",
                "Connection": "Upgrade",
            },
        )
        self.assertEqual(r_ws.status, 403)

    async def test_02_unauthenticated_proxy_blocked_and_zero_jwt_leak(self) -> None:
        r_web = await self.client.get("/webui/", headers={"Host": self._valid_host()})
        self.assertEqual(r_web.status, 401)
        self.plugin._fetch_napcat_credential.assert_not_awaited()

        r_sse = await self.client.get("/api/events", headers={"Host": self._valid_host()})
        self.assertEqual(r_sse.status, 401)

    async def test_03_ticket_bootstrap_replay_protection_and_normal_session(self) -> None:
        # 1) Mint single-use ticket with valid ctrl token
        r_tkt = await self.client.post(
            "/_ncpanel/session_ticket",
            headers={
                "Host": self._valid_host(),
                "Origin": "http://127.0.0.1:6185",
                "X-NapCat-Ctrl-Token": self.plugin._ctrl_token,
            },
        )
        self.assertEqual(r_tkt.status, 200)
        self.assertEqual(r_tkt.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:6185")
        self.assertNotIn("Access-Control-Allow-Private-Network", r_tkt.headers)
        ticket = (await r_tkt.json())["ticket"]

        # 2) Redeem ticket -> 302 + HttpOnly SameSite=Lax cookie
        r_enter = await self.client.get(
            f"/_ncpanel/enter?ticket={ticket}",
            headers={"Host": self._valid_host()},
            allow_redirects=False,
        )
        self.assertEqual(r_enter.status, 302)
        self.assertEqual(r_enter.headers.get("Location"), "/webui/")
        set_cookie = r_enter.headers.get("Set-Cookie", "")
        self.assertIn("_ncpanel_sid=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)

        # 3) Replay same ticket -> 401
        r_replay = await self.client.get(
            f"/_ncpanel/enter?ticket={ticket}",
            headers={"Host": self._valid_host()},
            allow_redirects=False,
        )
        self.assertEqual(r_replay.status, 401)

        # 4) Authenticated session accesses /webui/ -> 200 with injected JWT shim
        r_ok = await self.client.get("/webui/", headers={"Host": self._valid_host()})
        self.assertEqual(r_ok.status, 200)
        body = await r_ok.text()
        self.assertIn("mock_jwt_cred_xyz", body)

        # 5) SSE with authenticated session + allowed Origin -> 200, no PNA header
        r_sse = await self.client.get(
            "/api/events",
            headers={"Host": self._valid_host(), "Origin": "http://127.0.0.1:6185"},
        )
        self.assertEqual(r_sse.status, 200)
        self.assertNotIn("Access-Control-Allow-Private-Network", r_sse.headers)

    async def test_04_status_omits_raw_token_and_skip_local_auth_sync(self) -> None:
        la_path = PLUGIN_DIR / "views" / "dashboard" / "local_auth.js"
        h_before = hashlib.sha256(la_path.read_bytes()).hexdigest() if la_path.exists() else None

        r_st = await self.client.get(
            "/_ncpanel/status",
            headers={
                "Host": self._valid_host(),
                "X-NapCat-Ctrl-Token": self.plugin._ctrl_token,
            },
        )
        self.assertEqual(r_st.status, 200)
        st_data = await r_st.json()
        self.assertTrue(st_data["has_token"])
        self.assertNotIn("webui_token", st_data)

        r_rev = await self.client.post(
            "/_ncpanel/reveal_token",
            headers={
                "Host": self._valid_host(),
                "X-NapCat-Ctrl-Token": self.plugin._ctrl_token,
            },
        )
        self.assertIn(r_rev.status, (401, 404))
        self.assertNotIn("mock_webui_token_12345", await r_rev.text())

        h_after = hashlib.sha256(la_path.read_bytes()).hexdigest() if la_path.exists() else None
        self.assertEqual(h_before, h_after)

    async def test_06_sandboxed_origin_null_and_cookieless_embed_flow(self) -> None:
        # 1) Origin: null OPTIONS without auth header -> 403
        r_opt_bad = await self.client.options(
            "/_ncpanel/status",
            headers={"Host": self._valid_host(), "Origin": "null"},
        )
        self.assertEqual(r_opt_bad.status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", r_opt_bad.headers)

        # 2) Origin: null OPTIONS with X-NapCat-Ctrl-Token preflight -> 204, ACAO: null, NO ACAC, NO PNA
        r_opt_ok = await self.client.options(
            "/_ncpanel/status",
            headers={
                "Host": self._valid_host(),
                "Origin": "null",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "x-napcat-ctrl-token",
            },
        )
        self.assertEqual(r_opt_ok.status, 204)
        self.assertEqual(r_opt_ok.headers.get("Access-Control-Allow-Origin"), "null")
        self.assertEqual(r_opt_ok.headers.get("Vary"), "Origin")
        self.assertNotIn("Access-Control-Allow-Credentials", r_opt_ok.headers)
        self.assertNotIn("Access-Control-Allow-Private-Network", r_opt_ok.headers)

        # 3) Origin: null GET without token -> 401
        r_no_tok = await self.client.get(
            "/_ncpanel/status",
            headers={"Host": self._valid_host(), "Origin": "null"},
        )
        self.assertEqual(r_no_tok.status, 401)

        # 4) Origin: null GET with valid ctrl token -> 200
        r_st = await self.client.get(
            "/_ncpanel/status",
            headers={
                "Host": self._valid_host(),
                "Origin": "null",
                "X-NapCat-Ctrl-Token": self.plugin._ctrl_token,
            },
        )
        self.assertEqual(r_st.status, 200)
        self.assertEqual(r_st.headers.get("Access-Control-Allow-Origin"), "null")
        self.assertNotIn("Access-Control-Allow-Credentials", r_st.headers)

        # 5) Mint ticket under Origin: null -> enter?embed=1 -> 302 to /_s/<sid>/webui/
        r_tkt = await self.client.post(
            "/_ncpanel/session_ticket",
            headers={
                "Host": self._valid_host(),
                "Origin": "null",
                "X-NapCat-Ctrl-Token": self.plugin._ctrl_token,
            },
        )
        self.assertEqual(r_tkt.status, 200)
        ticket = (await r_tkt.json())["ticket"]

        r_enter = await self.client.get(
            f"/_ncpanel/enter?ticket={ticket}&embed=1",
            headers={"Host": self._valid_host()},
            allow_redirects=False,
        )
        self.assertEqual(r_enter.status, 302)
        loc = r_enter.headers.get("Location", "")
        self.assertTrue(loc.startswith("/_s/") and loc.endswith("/webui/"), loc)
        self.assertEqual(r_enter.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r_enter.headers.get("Referrer-Policy"), "no-referrer")

        # 6) Clear cookie jar to simulate opaque sandbox iframe (NO cookies!)
        self.client.session.cookie_jar.clear()
        sid = loc.split("/")[2]

        # Bad sid -> 401 and zero JWT leak
        self.plugin._fetch_napcat_credential.reset_mock()
        r_bad_sid = await self.client.get(
            "/_s/invalid_sid_000/webui/",
            headers={"Host": self._valid_host()},
        )
        self.assertEqual(r_bad_sid.status, 401)
        self.plugin._fetch_napcat_credential.assert_not_awaited()

        # Valid /_s/<sid>/webui/ without cookies -> 200 with JWT shim, X-NapCat-Session, serviceWorker guard & rewritten asset URL
        r_html = await self.client.get(loc, headers={"Host": self._valid_host()})
        self.assertEqual(r_html.status, 200)
        body = await r_html.text()
        self.assertIn("mock_jwt_cred_xyz", body)
        self.assertIn("X-NapCat-Session", body)
        self.assertIn("serviceWorker", body)
        self.assertIn(f'src="/_s/{sid}/webui/app.js"', body)

        # Sub-resource via /_s/<sid>/webui/app.js without cookies -> 200 with basename & static asset rewrite
        r_js = await self.client.get(
            f"/_s/{sid}/webui/app.js",
            headers={"Host": self._valid_host(), "Origin": "null"},
        )
        self.assertEqual(r_js.status, 200)
        js_body = await r_js.text()
        self.assertIn(f'basename:"/_s/{sid}/webui/"', js_body)
        self.assertIn(f'"/_s/{sid}/webui/fonts/AaCute.woff"', js_body)
        self.assertEqual(r_js.headers.get("Cache-Control"), "no-store")

        # SSE via /_s/<sid>/api/events with Origin: null and NO cookies -> 200
        r_sse1 = await self.client.get(
            f"/_s/{sid}/api/events",
            headers={"Host": self._valid_host(), "Origin": "null"},
        )
        self.assertEqual(r_sse1.status, 200)
        self.assertNotIn("Access-Control-Allow-Private-Network", r_sse1.headers)

        # SSE via /api/events with X-NapCat-Session header + Origin: null and NO cookies -> 200
        r_sse2 = await self.client.get(
            "/api/events",
            headers={
                "Host": self._valid_host(),
                "Origin": "null",
                "X-NapCat-Session": sid,
            },
        )
        self.assertEqual(r_sse2.status, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
