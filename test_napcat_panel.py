from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path


PLUGIN_DIR = Path(__file__).resolve().parent
PLUGINS_PARENT = PLUGIN_DIR.parent
_cands = [str(PLUGINS_PARENT)]
if len(PLUGIN_DIR.parents) > 2:
    _cands.insert(0, str(PLUGIN_DIR.parents[2]))
for p in _cands:
    if p not in sys.path:
        sys.path.insert(0, p)

from astrbot_plugin_napcat_panel.main import _build_sandbox_shim
from astrbot_plugin_napcat_panel.onebot_helpers import build_ob11_ws_url, merge_ob11_reverse_ws_client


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
        self.assertFalse((PLUGIN_DIR / "_conf_schema.json").exists())
        self.assertFalse((PLUGIN_DIR / "napcat_qr_adapter.py").exists())
        for py_file in PLUGIN_DIR.glob("*.py"):
            if py_file.name.startswith("test_"):
                continue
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


if __name__ == "__main__":
    unittest.main()
