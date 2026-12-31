"""Offline contract tests with no real QQ, AstrBot or NapCat process."""
import asyncio
import json
import sys
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from astrbot_plugin_napcat_panel.panel_connection import PanelConnection  # noqa: E402

BASE = "http://127.0.0.1:6099"
WS = "ws://127.0.0.1:6199/ws"


def adapter(kind="aiocqhttp", host="0.0.0.0"):
    return SimpleNamespace(
        config=dict(id="existing", type=kind, enable=True, ws_reverse_token="synthetic-ws"),
        host=host, port=6199, status=SimpleNamespace(value="running"),
        bot=SimpleNamespace(_wsr_api_clients={}, _wsr_event_clients=set()),
    )


class TestPanelConnection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.instance = adapter()
        self.bots = [self.instance]
        self.context = SimpleNamespace(platform_manager=SimpleNamespace(platform_insts=self.bots))
        self.get_credential = AsyncMock(return_value="synthetic-jwt")
        self.link = PanelConnection(self.context, BASE, self.get_credential)
        self.calls = []
        self.writes = []
        self.login = {"isLogin": True, "coreReady": True}
        self.accounts = ["123"]
        self.config = {"network": {"websocketClients": []}, "misc": 9}
        self.responses = []
        self.client = self.enterContext(
            patch("astrbot_plugin_napcat_panel.panel_connection.aiohttp.ClientSession")
        )
        self.client.return_value.__aenter__.return_value.post = self.post

    @asynccontextmanager
    async def post(self, url, **kwargs):
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(url.startswith(BASE + "/api/"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer synthetic-jwt")
        action = url.rsplit("/", 1)[-1]
        self.calls.append(action)
        result = None
        status = 200
        if self.responses:
            status, result = self.responses.pop(0)
        elif action == "CheckLoginStatus":
            result = self.login
        elif action == "GetQQLoginInfo":
            result = {"uin": self.accounts[0]}
            if len(self.accounts) > 1:
                self.accounts.pop(0)
        elif action == "GetConfig":
            result = self.config
        elif action == "SetConfig":
            self.config = json.loads(kwargs["json"]["config"])
            self.writes.append(self.config)
        else:
            self.fail("Unexpected call")
        payload = result if isinstance(result, dict) and "code" in result else {"code": 0, "data": result}
        yield SimpleNamespace(status=status, json=AsyncMock(return_value=payload))

    async def test_status_distinguishes_login_from_connection_and_never_configures(self):
        for online, token, qq in ((False, True, "offline"), (True, False, "unknown")):
            status = await self.link.status(online, token)
            self.assertEqual(status["qq"], qq)
            self.assertFalse(status["can_link"])
        self.get_credential.assert_not_called()
        self.login["isLogin"] = False
        self.assertEqual((await self.link.status(True, True))["qq"], "signed_out")
        self.login["isLogin"] = True
        self.assertEqual(await self.link.status(True, True), {
            "qq": "signed_in", "bot": "ready", "port": 6199, "can_link": True
        })
        self.instance.bot._wsr_api_clients["123"] = object()
        self.instance.bot._wsr_event_clients.add(object())
        status = await self.link.status(True, True)
        self.assertEqual(status["bot"], "connected")
        self.assertFalse(status["can_link"])
        self.assertEqual(await self.link.connect(), {"ok": True, "changed": False})
        self.accounts = ["456"]
        self.assertEqual((await self.link.status(True, True))["bot"], "unavailable")
        self.assertFalse((await self.link.connect())["ok"])
        self.instance.bot._wsr_api_clients.clear()
        self.instance.bot._wsr_event_clients.clear()
        self.assertEqual((await self.link.status(True, True))["bot"], "ready")
        self.assertNotIn("GetConfig", self.calls)
        self.get_credential.assert_awaited_once()

    async def test_scan_and_login_phases_do_not_enable_connection_until_ready(self):
        waiting = {"isLogin": False, "coreReady": False, "isOffline": False}
        for extra, expected in (
            ({"loginPhase": "waiting_qrcode"}, "signed_out"),
            ({"loginPhase": "qrcode_scanned", "qrLoginAccepted": False}, "scanned"),
            ({"loginPhase": "initializing", "qrLoginAccepted": True}, "initializing"),
            ({"qrLoginAccepted": True}, "initializing"),
            ({"isLogin": True}, "initializing"),
            ({"loginPhase": "offline"}, "disconnected"),
            ({"loginPhase": "reconnecting"}, "disconnected"),
            ({"isOffline": True, "loginPhase": "ready"}, "disconnected"),
        ):
            with self.subTest(extra=extra):
                self.login = {**waiting, **extra}
                status = await self.link.status(True, True)
                self.assertEqual(status["qq"], expected)
                self.assertFalse(status["can_link"])
                self.assertFalse((await self.link.connect())["ok"])
        self.assertEqual(set(self.calls), {"CheckLoginStatus"})
        self.login = {"loginPhase": "ready", "isLogin": True, "coreReady": True}
        self.assertTrue((await self.link.status(True, True))["can_link"])

    async def test_qq_disconnect_invalidates_stale_socket_before_writing(self):
        self.instance.bot._wsr_api_clients["123"] = object()
        self.instance.bot._wsr_event_clients.add(object())
        self.assertEqual((await self.link.status(True, True))["bot"], "connected")
        self.login = {"isLogin": False, "isOffline": True, "loginPhase": "reconnecting"}
        status = await self.link.status(True, True)
        self.assertEqual(status["qq"], "disconnected")
        self.assertNotEqual(status["bot"], "connected")
        self.assertFalse(status["can_link"])
        self.assertIn("掉线", (await self.link.connect())["error"])
        self.assertNotIn("GetConfig", self.calls)

    async def test_qq_disconnect_during_link_aborts_write(self):
        self.responses = [
            (200, self.login), (200, {"uin": "123"}), (200, self.config),
            (200, {"isLogin": False, "isOffline": False, "loginPhase": "offline"}),
        ]
        self.assertIn("掉线", (await self.link.connect())["error"])
        self.assertIn("GetConfig", self.calls)
        self.assertNotIn("SetConfig", self.calls)
        self.assertFalse(self.writes)

    async def test_ambiguous_or_unavailable_adapter_never_links(self):
        stopped = adapter()
        stopped.status.value = "stopped"
        disabled = adapter()
        disabled.config["enable"] = False
        for bots, expected in (
            ([], "none"), ([disabled], "none"), ([adapter(), adapter()], "multiple"),
            ([adapter("napcat_qr")], "adapter"), ([stopped], "unavailable"),
            ([adapter(host="remote.invalid")], "unavailable"),
        ):
            self.bots[:] = bots
            status = await self.link.status(True, True)
            self.assertEqual(status["bot"], expected)
            self.assertFalse(status["can_link"])
            self.assertFalse((await self.link.connect())["ok"])
        self.assertNotIn("GetConfig", self.calls)

    async def test_signed_out_or_offline_no_config_and_account_switch_aborts_write(self):
        for self.login in ({"isLogin": False}, {"isOffline": True}, {"coreReady": False, "isLogin": True}):
            self.assertFalse((await self.link.connect())["ok"])
        self.assertNotIn("GetConfig", self.calls)
        self.login = {"isLogin": True}
        self.accounts = ["123", "456"]
        self.assertFalse((await self.link.connect())["ok"])
        self.assertIn("GetConfig", self.calls)
        self.assertFalse(self.writes)

    async def test_double_click_one_write_preserves_existing_fields_and_no_secret_in_results(self):
        saved = dict(self.instance.config)
        other = {"name": "other", "url": "ws://127.0.0.1:8765/ws", "extra": 8}
        self.config["network"]["websocketClients"].append(other)
        results = await asyncio.gather(self.link.connect(), self.link.connect())
        self.assertEqual(results, [{"ok": True, "changed": True}, {"ok": True, "changed": False}])
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.instance.config, saved)
        self.assertEqual(self.config["misc"], 9)
        first, new = self.config["network"]["websocketClients"]
        self.assertEqual(first, other)
        self.assertEqual(new["url"], WS)
        self.assertEqual(new["token"], saved["ws_reverse_token"])
        self.assertTrue(new["enable"])
        self.assertEqual(new["messagePostFormat"], "array")
        self.assertEqual((await self.link.status(True, True))["bot"], "ready")

    async def test_loopback_alias_and_conflicts(self):
        existing = {"name": "prior", "url": "ws://localhost:6199/ws/", "custom": True}
        self.config["network"]["websocketClients"] = [existing]
        self.assertEqual(await self.link.connect(), {"ok": True, "changed": True})
        client, = self.config["network"]["websocketClients"]
        self.assertEqual(client["name"], "prior")
        self.assertTrue(client["custom"])
        for payload in ([existing, client], [{"name": "AstrBot_existing", "url": "ws://other.invalid"}], {}):
            self.config["network"]["websocketClients"] = payload
            self.assertFalse((await self.link.connect())["ok"])
        self.assertEqual(len(self.writes), 1)

    async def test_never_authenticate_nonlocal_or_follow_redirect(self):
        for url in ("http://elsewhere.invalid", BASE + "@example.test", BASE + "/other", BASE + "?x"):
            link = PanelConnection(self.context, url, self.get_credential)
            self.assertFalse((await link.status(True, True))["can_link"])
            self.assertFalse((await link.connect())["ok"])
        self.get_credential.assert_not_called()
        self.responses = [(302, None)]
        self.assertFalse((await self.link.connect())["ok"])
        self.assertEqual(self.calls, ["CheckLoginStatus"])

    async def test_cached_credential_expiry_and_private_error(self):
        self.responses = [(200, {"code": -1, "message": "Unauthorized"})]
        self.assertTrue((await self.link.status(True, True))["can_link"])
        self.assertEqual(self.get_credential.await_count, 2)
        self.responses = [(200, {"code": -1, "message": "synthetic-jwt"})]
        failure = await self.link.connect()
        self.assertFalse(failure["ok"])
        self.assertNotIn("synthetic", str(failure))
        self.assertFalse(self.writes)

    async def test_adapter_replacement_during_account_check_aborts_write(self):
        read_account = self.link._account

        async def switch_during_read(session):
            if "GetConfig" in self.calls:
                self.bots[:] = [adapter()]
            return await read_account(session)

        with patch.object(self.link, "_account", switch_during_read):
            self.assertFalse((await self.link.connect())["ok"])
        self.assertIsNot(self.bots[0], self.instance)
        self.assertFalse(self.writes)

    async def test_set_failure_never_reports_success_or_echoes_response(self):
        self.responses = [
            (200, self.login), (200, {"uin": "123"}), (200, self.config),
            (200, self.login), (200, {"uin": "123"}),
            (200, {"code": -1, "message": "synthetic-ws"}),
        ]
        failed = await self.link.connect()
        self.assertFalse(failed["ok"])
        self.assertNotIn("synthetic", str(failed))
        self.assertEqual(self.calls.count("SetConfig"), 1)
        self.assertFalse(self.writes)


if __name__ == "__main__":
    unittest.main()
