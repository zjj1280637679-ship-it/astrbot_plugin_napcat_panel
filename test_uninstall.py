from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from astrbot_plugin_napcat_panel import uninstall


NAME = "astrbot_plugin_napcat_panel"


class Manager:
    def __init__(self, base):
        self.context = SimpleNamespace(_star_manager=self)
        self.plugin_store_path = str(base / "plugins")
        self.events = []

    async def _cleanup_plugin_optional_artifacts(self, **options):
        self.events.append(("native", options))
        return "native result"


class TestUninstall(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "plugin_data" / NAME
        self.source = self.base / "plugins" / NAME / "main.py"
        self.source.parent.mkdir(parents=True)
        self.source.touch()
        self.manager = Manager(self.base)
        self.options = dict(
            root_dir_name=NAME, plugin_label=NAME, delete_config=False, delete_data=True,
        )
        self.attach = lambda: uninstall.attach_cleanup(self.manager.context, self.source)
        self.cleanup = lambda **kw: self.manager._cleanup_plugin_optional_artifacts(
            **{**self.options, **kw}
        )

    async def test_reload_and_disabled_removal(self):
        for label in (NAME, "NapCat 猫窝"):
            self.manager.events.clear()
            self.assertTrue(self.attach())
            self.assertTrue(self.attach())
            tid = threading.get_ident()
            with patch.object(uninstall, "stop_managed", side_effect=lambda root:
                              self.manager.events.append((root, threading.get_ident()))):
                self.assertEqual(await self.cleanup(plugin_label=label), "native result")
            stop, native = self.manager.events
            self.assertEqual(stop[0], self.root)
            self.assertNotEqual(stop[1], tid)
            self.assertEqual(native, ("native", {**self.options, "plugin_label": label}))
            self.assertNotIn(uninstall._METHOD, vars(self.manager))
            self.assertNotIn(uninstall._RELEASE, vars(self.manager))

    async def test_non_matching_or_keep_data(self):
        self.assertFalse(uninstall.attach_cleanup(self.manager.context, self.base / "main.py"))
        self.assertTrue(self.attach())
        self.root.mkdir(parents=True)
        with patch.object(uninstall, "stop_managed") as stop:
            await self.cleanup(root_dir_name="other")
            await self.cleanup(plugin_label="other")
            self.assertIn(uninstall._METHOD, vars(self.manager))
            await self.cleanup(delete_data=False, delete_config=True)
            stop.assert_not_called()
        self.assertEqual(len(self.manager.events), 3)
        self.assertTrue(self.root.is_dir())
        self.assertNotIn(uninstall._METHOD, vars(self.manager))

    async def test_malformed_flag_and_failed_stop_prevent_removal(self):
        with patch.object(uninstall, "stop_managed", side_effect=RuntimeError) as stop:
            self.attach()
            with self.assertRaises(uninstall._PublicError):
                await self.cleanup(delete_data="false")
            stop.assert_not_called()
            self.attach()
            with self.assertRaisesRegex(uninstall._PublicError, "已暂停删除数据"):
                await self.cleanup()
            stop.assert_called_once_with(self.root)
        self.assertEqual(self.manager.events, [])

    async def test_silent_failure_is_reported_and_later_hook_survives(self):
        self.root.mkdir(parents=True)
        self.attach()
        wrapped = self.manager._cleanup_plugin_optional_artifacts

        async def later(**kwargs):
            return await wrapped(**kwargs)

        self.manager._cleanup_plugin_optional_artifacts = later
        with patch.object(uninstall, "stop_managed") as stop:
            with self.assertRaisesRegex(uninstall._PublicError, "未能完整清除"):
                await self.cleanup()
            self.assertIs(self.manager._cleanup_plugin_optional_artifacts, later)
            self.assertEqual(await self.cleanup(), "native result")
            stop.assert_called_once_with(self.root)
