from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import sys
import unittest
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

PLUGIN_DIR = Path(__file__).resolve().parent
PLUGINS_PARENT = PLUGIN_DIR.parent
_cands = [str(PLUGINS_PARENT)]
if len(PLUGIN_DIR.parents) > 2:
    _cands.insert(0, str(PLUGIN_DIR.parents[2]))
for p in _cands:
    if p not in sys.path:
        sys.path.insert(0, p)

from astrbot.core.platform.register import platform_cls_map, platform_registry  # noqa: E402
from astrbot_plugin_napcat_panel.main import _build_sandbox_shim  # noqa: E402
from astrbot_plugin_napcat_panel.napcat_qr_adapter import (  # noqa: E402
    ADAPTER_TYPE,
    NapCatQRAdapter,
    build_ob11_ws_url,
    merge_ob11_reverse_ws_client,
    register_napcat_qr_adapter,
    unregister_napcat_qr_adapter,
)


class TestNapCatPanel(unittest.TestCase):
    def test_1_sandbox_shim_contains_storage_cookie_and_history_guards(self):
        shim = _build_sandbox_shim("test_cred_123")
        self.assertIn("makeMemStorage", shim)
        self.assertIn("document.cookie", shim)
        self.assertIn("history.pushState", shim)
        self.assertIn("test_cred_123", shim)

    def test_2_sandbox_shim_empty_credential(self):
        shim = _build_sandbox_shim("")
        self.assertIn("var preloadTok = null;", shim)

    def test_3_static_astrbot_log_and_metadata_audit(self):
        for py_file in (PLUGIN_DIR / "main.py", PLUGIN_DIR / "napcat_qr_adapter.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotEqual(node.func.id, "print", f"print() found in {py_file.name}")
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, ("logging", "loguru"))
                if isinstance(node, ast.ImportFrom) and node.module == "astrbot":
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "logger")
        self.assertTrue((PLUGIN_DIR / "metadata.yaml").exists())
        self.assertTrue((PLUGIN_DIR / "logo.png").exists())
        self.assertTrue((PLUGIN_DIR / "views" / "dashboard" / "index.html").exists())
        self.assertTrue((PLUGIN_DIR / ".astrbot-plugin" / "i18n" / "zh-CN.json").exists())

    def test_4_ob11_reverse_ws_merge_idempotent(self):
        ws_url = build_ob11_ws_url("0.0.0.0", 6199)
        self.assertEqual(ws_url, "ws://127.0.0.1:6199/ws")
        cfg, changed = merge_ob11_reverse_ws_client({}, ws_url=ws_url, ws_token="tok_abc")
        self.assertTrue(changed)
        self.assertEqual(len(cfg["network"]["websocketClients"]), 1)
        self.assertEqual(cfg["network"]["websocketClients"][0]["token"], "tok_abc")

        cfg2, changed2 = merge_ob11_reverse_ws_client(cfg, ws_url=ws_url, ws_token="tok_abc")
        self.assertFalse(changed2)
        self.assertEqual(len(cfg2["network"]["websocketClients"]), 1)

        cfg3, changed3 = merge_ob11_reverse_ws_client(cfg2, ws_url=ws_url, ws_token="tok_new")
        self.assertTrue(changed3)
        self.assertEqual(cfg3["network"]["websocketClients"][0]["token"], "tok_new")

    def test_5_idempotent_platform_adapter_registration(self):
        register_napcat_qr_adapter()
        register_napcat_qr_adapter()
        self.assertIn(ADAPTER_TYPE, platform_cls_map)
        matches = [pm for pm in platform_registry if pm.name == ADAPTER_TYPE]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].logo_path, "logo.png")
        unregister_napcat_qr_adapter()
        self.assertNotIn(ADAPTER_TYPE, platform_cls_map)
        register_napcat_qr_adapter()

    def test_6_napcat_qr_supervisor_e2e_qr_to_login_and_ob11_sync(self):
        async def _run():
            state: dict[str, Any] = {
                "logged_in": False,
                "ob11": {"network": {"websocketClients": []}},
                "saved_ob11": None,
            }
            expected_hash = hashlib.sha256(b"demo_tok.napcat").hexdigest()

            app = web.Application()

            async def h_webui(_req):
                return web.Response(text="<html><title>NapCat</title></html>", content_type="text/html")

            async def h_login(req):
                body = await req.json()
                if body.get("hash") == expected_hash:
                    return web.json_response({"code": 0, "data": {"Credential": "jwt_ok"}})
                return web.json_response({"code": -1}, status=401)

            async def h_status(_req):
                if state["logged_in"]:
                    return web.json_response({"code": 0, "data": {"isLogin": True, "coreReady": True, "loginPhase": "ready", "qrcodeurl": ""}})
                return web.json_response({"code": 0, "data": {"isLogin": False, "coreReady": False, "loginPhase": "waiting_qrcode", "qrcodeurl": "https://ssl.ptlogin2.qq.com/demo_qr_123"}})

            async def h_info(_req):
                return web.json_response({"code": 0, "data": {"uin": "100000001", "nick": "DemoBot"}})

            async def h_get_ob11(_req):
                return web.json_response({"code": 0, "data": state["ob11"]})

            async def h_set_ob11(req):
                body = await req.json()
                state["saved_ob11"] = json.loads(body["config"])
                return web.json_response({"code": 0, "data": None})

            app.router.add_get("/webui/", h_webui)
            app.router.add_post("/api/auth/login", h_login)
            app.router.add_post("/api/QQLogin/CheckLoginStatus", h_status)
            app.router.add_post("/api/QQLogin/GetQQLoginInfo", h_info)
            app.router.add_post("/api/OB11Config/GetConfig", h_get_ob11)
            app.router.add_post("/api/OB11Config/SetConfig", h_set_ob11)

            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]

            try:
                adapter = NapCatQRAdapter(
                    {
                        "id": "demo_qq",
                        "type": ADAPTER_TYPE,
                        "napcat_webui_url": f"http://127.0.0.1:{port}",
                        "napcat_webui_token": "demo_tok",
                        "ws_reverse_host": "127.0.0.1",
                        "ws_reverse_port": 16199,
                        "ws_reverse_token": "ws_secret_99",
                        "auto_sync_ob11": True,
                    },
                    {},
                    asyncio.Queue(),
                )
                self.assertEqual(adapter.meta().name, "aiocqhttp")

                async with aiohttp.ClientSession() as sess:
                    # Phase 1: Waiting for QR scan -> stats exposes qrcode_img_content for AstrBot PlatformPage!
                    await adapter._poll_once(sess)
                    st1 = adapter.get_stats()["napcat_qr"]
                    self.assertTrue(st1["napcat_online"])
                    self.assertFalse(st1["qq_logged_in"])
                    self.assertEqual(st1["qrcode_img_content"], "https://ssl.ptlogin2.qq.com/demo_qr_123")

                    # Phase 2: User scans QR -> logged in -> QR cleared + OB11 reverse WS synced automatically!
                    state["logged_in"] = True
                    await adapter._poll_once(sess)
                    st2 = adapter.get_stats()["napcat_qr"]
                    self.assertTrue(st2["qq_logged_in"])
                    self.assertIsNone(st2["qrcode_img_content"])
                    self.assertEqual(st2["uin"], "100000001")
                    self.assertTrue(st2["ob11_synced"])
                    self.assertIsNotNone(state["saved_ob11"])
                    c0 = state["saved_ob11"]["network"]["websocketClients"][0]
                    self.assertEqual(c0["url"], "ws://127.0.0.1:16199/ws")
                    self.assertEqual(c0["token"], "ws_secret_99")
            finally:
                await runner.cleanup()

        asyncio.run(_run())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestNapCatPanel)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
