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

from astrbot_plugin_napcat_panel.main import _build_sandbox_shim  # noqa: E402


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
        tree = ast.parse((PLUGIN_DIR / "main.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "print")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, ("logging", "loguru"))
            if isinstance(node, ast.ImportFrom):
                if node.module == "astrbot":
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "logger")
        self.assertTrue((PLUGIN_DIR / "metadata.yaml").exists())
        self.assertTrue((PLUGIN_DIR / "logo.png").exists())
        self.assertTrue((PLUGIN_DIR / "views" / "dashboard" / "index.html").exists())
        self.assertTrue((PLUGIN_DIR / ".astrbot-plugin" / "i18n" / "zh-CN.json").exists())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestNapCatPanel)
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
