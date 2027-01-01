"""Offline tests. Never launch QQ, read installed configuration, or open a socket."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

HERE = Path(__file__).resolve().parent
package = types.ModuleType("_panel_entry_test")
package.__path__ = [str(HERE)]
sys.modules[package.__name__] = package
entry = importlib.import_module(package.__name__ + ".archive_entry")


def launch_method(ns):
    # Test the actual launch method with stubs, without importing the AstrBot app.
    tree = ast.parse((HERE / "main.py").read_text("utf-8"))
    launch = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_launch_shell")
    ns.update(Path=Path, os=os, time=time, Any=object,
              asyncio=types.SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout, to_thread=asyncio.to_thread),
              configure_archive_entry=entry.configure_archive_entry)
    exec(compile(ast.Module(body=[launch], type_ignores=[]), "panel/main.py", "exec"), ns)
    return ns["_launch_shell"]


class ArchiveEntryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE, prefix="entry-test-")
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.archive = self.data / "astrbot_plugin_napcat_panel" / "archive"
        self.archive.mkdir(parents=True, exist_ok=True)
        self.ext = self.data / "astrbot_plugin_napcat_panel" / entry._CACHE
        self.ext.mkdir(parents=True)
        for name in entry._FILES:
            (self.ext / name).write_bytes(b"synthetic extension")
        for name in entry._DIRECTORIES:
            folder = self.ext / name
            folder.mkdir()
            (folder / "asset.js").write_bytes(b"synthetic support asset")
        (self.ext / "bridge").mkdir()
        for name in entry._BRIDGE_FILES:
            (self.ext / "bridge" / name).write_bytes((entry._HISTORY / name).read_bytes())
        self.flag = self.ext / "enabled"
        self.flag.write_bytes(b"1\n")
        self.shell = self.data / "qq"
        self.nd = self.shell / "napcat"
        self.nd.mkdir(parents=True)
        self.stock = self.nd / "napcat.mjs"
        self.stock.write_bytes(b"synthetic upstream")
        self.original = self.stock.read_bytes()
        pins = patch.multiple(entry,
            _ENTRY_SHA256=hashlib.sha256(b"synthetic extension").hexdigest(),
            _STOCK_SHA256=hashlib.sha256(self.original).hexdigest(),
            _SUPPORT_SHA256=entry._trusted_tree(self.ext))
        pins.start()
        self.addCleanup(pins.stop)

    def select(self, active=False):
        env = {"NAPCAT_MAIN_PATH": "unused", "ASTRBOT_ARCHIVE_INBOX": "unused", "KEEP": "x"}
        self.assertEqual(entry.configure_archive_entry(env, self.nd, self.data), active)
        expected = {"KEEP": "x", "NAPCAT_MAIN_PATH": str(self.stock)}
        if active:
            expected.update(NAPCAT_MAIN_PATH=str(self.ext / "napcat.mjs"), NAPCAT_WORKDIR=str(self.nd),
                            NAPCAT_DISABLE_BYPASS="1", ASTRBOT_ARCHIVE_INBOX=str(self.archive / "native_inbox"))
        self.assertEqual(env, expected)

    def test_explicit_opt_in_and_restore(self):
        self.select(True)
        self.flag.write_bytes(b"0")
        self.select()
        self.flag.write_bytes(b"../unknown.mjs")
        self.select()
        self.flag.unlink()
        self.select()
        self.assertEqual(self.stock.read_bytes(), self.original)

    def test_missing_archive_or_bad_inbox(self):
        self.archive.rmdir()
        self.select(True)  # Allow the embedded archive to initialize after QQ starts.
        self.archive.mkdir(parents=True, exist_ok=True)
        (self.archive / "native_inbox").write_bytes(b"x")
        self.select()

    def test_old_local_opt_out(self):
        old = self.ext.parent / "archive-extension"
        old.mkdir()
        (old / "enabled").write_text("0")
        self.select()
        (old / "enabled").write_text("1")
        self.select(True)

    def test_modified_entry_or_stock(self):
        for location in (self.stock, self.ext / "napcat.mjs"):
            original = location.read_bytes()
            location.write_bytes(b"modified")
            self.select()
            location.write_bytes(original)
        self.select(True)

    def test_support_missing_added_modified_or_renamed(self):
        asset = self.ext / "native" / "asset.js"
        contents = asset.read_bytes()
        asset.write_bytes(b"changed")
        self.select()
        asset.write_bytes(contents)
        changed = asset.with_name("other.js")
        asset.rename(changed)
        self.select()
        changed.unlink()
        self.select()
        asset.write_bytes(contents)
        extra = self.ext / "node_modules" / "extra.js"
        extra.write_bytes(b"x")
        self.select()
        extra.unlink()
        (self.ext / "config").mkdir()
        self.select()

    def test_untrusted_bridge_is_not_selected(self):
        js = self.ext / "bridge" / "local.mjs"
        data = js.read_bytes()
        js.write_bytes(data + b" ")
        self.select()
        js.write_bytes(data)
        self.select(True)
        (js.parent / "extra.mjs").write_bytes(b"")
        self.select()

    def test_keep_old_history_opt_out(self):
        old = self.ext.parent / "archive-extension-0.1.2"
        old.mkdir()
        (old / "enabled").write_bytes(b"0")
        self.select()

    def test_restart_hint_only_for_running_older_install(self):
        def status(online=True, version="v4.18.42", fallback=False):
            return entry.archive_state(self.data, version, fallback, online=online)
        self.assertNotEqual(status(), "restart")
        self.ext.rename(self.ext.parent / "archive-extension-0.1.2")
        self.assertEqual(status(), "restart")
        self.assertNotEqual(status(online=False), "restart")
        self.assertEqual(status(version="4.19.0"), "incompatible")
        self.assertEqual(status(fallback=True), "fallback")
        (self.ext.parent / "archive-extension-0.1.2" / "enabled").write_bytes(b"0")
        self.assertNotEqual(status(), "restart")

    def test_no_linked_support_file(self):
        source = self.ext / "worker" / "asset.js"
        (self.data / "extra").hardlink_to(source)
        self.select()

    def test_io_error_does_not_poison_original_start(self):
        with patch.object(entry, "_hash", side_effect=OSError("locked")):
            self.select()

    def test_valid_registration_is_not_verified_even_with_a_live_pid(self):
        marker = self.archive / ".napcat_history.active"
        descriptor = self.archive / ".napcat_history.json"
        body = dict(v=1, pid=1234, port=34567, key="a" * 64)

        def status():
            return entry.archive_state(self.data, "v4.18.42", False)

        descriptor.write_text(json.dumps(body))
        with patch.object(entry.psutil, "pid_exists", return_value=True) as alive:
            self.assertEqual(status(), "standby")
            for bad in (b"", b"0:" + b"1" * 32, b"%d:incomplete" % os.getpid(),
                        b"%d:" % (os.getpid() + 1) + b"a" * 32):
                marker.write_bytes(bad)
                self.assertEqual(status(), "standby")
            marker.write_bytes(b"%d:" % os.getpid() + b"a" * 32)
            self.assertEqual(status(), "unverified")
            alive.assert_called_once_with(1234)
            alive.return_value = False
            self.assertEqual(status(), "waiting")
            alive.return_value = True
            descriptor.unlink()
            self.assertEqual(status(), "waiting")
            for bad in (dict(v=1, pid=1234, port=34567), dict(body, key=None),
                        dict(body, key="a" * 63), dict(body, key="x" * 64),
                        dict(body, port=42), dict(body, port=65536), dict(body, pid=True),
                        dict(body, pid=0), dict(body, pid=2**31), dict(body, pid=2**31 + 1)):
                descriptor.write_text(json.dumps(bad))
                self.assertEqual(status(), "waiting")
            self.assertEqual(alive.call_count, 2)

    def launch(self, spawn, owners):
        runner = launch_method(dict(_hidden_popen=spawn, get_astrbot_plugin_data_path=lambda: str(self.data),
                                     shell_core=lambda _: self.nd))
        obj = types.SimpleNamespace(_archive_failed=False, _closing=False,
                _owner=AsyncMock(side_effect=owners), _is_napcat_online=AsyncMock(return_value=True))
        with patch.dict(os.environ, {"ASTRBOT_ARCHIVE_INBOX": "stale"}, clear=True):
            return obj, asyncio.run(runner(obj, self.shell))

    def test_integration_preserves_bootstrap(self):
        spawn = Mock()
        _, result = self.launch(spawn, ["free", "owned"])
        self.assertTrue(result["ok"])
        spawn.assert_called_once()
        cmd, cwd = spawn.call_args.args
        self.assertEqual(cmd, [str(self.nd / "NapCatWinBootMain.exe"), str(self.shell / "QQ.exe"),
                               str(self.nd / "NapCatWinBootHook.dll")])
        self.assertEqual(cwd, str(self.nd))
        env = spawn.call_args.kwargs["env"]
        self.assertEqual(env["NAPCAT_MAIN_PATH"], str(self.ext / "napcat.mjs"))
        self.assertEqual(env["NAPCAT_LOAD_PATH"], str(self.nd / "loadNapCat.js"))
        self.assertEqual(env["NAPCAT_PATCH_PACKAGE"], str(self.nd / "qqnt.json"))

    def test_unconfigured_launcher_keeps_original_panel_contract(self):
        self.flag.unlink()
        spawn = Mock()
        _, result = self.launch(spawn, ["free", "owned"])
        self.assertTrue(result["ok"])
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.kwargs["env"]["NAPCAT_MAIN_PATH"], str(self.stock))

    def test_fallback_only_when_no_process_started(self):
        spawn = Mock(side_effect=[OSError("unavailable"), Mock()])
        panel, result = self.launch(spawn, ["free", "free", "owned"])
        self.assertTrue(result["ok"])
        self.assertTrue(panel._archive_failed)
        self.assertEqual(spawn.call_count, 2)
        env = spawn.call_args.kwargs["env"]
        self.assertEqual(env["NAPCAT_MAIN_PATH"], str(self.stock))
        self.assertNotIn("ASTRBOT_ARCHIVE_INBOX", env)
        self.assertNotIn("NAPCAT_WORKDIR", env)

    def test_fallback_rechecks_listener_after_failed_preparation(self):
        with patch.object(entry, "_hash", side_effect=OSError("locked")):
            for owner in ("owned", "external", "unknown"):
                spawn = Mock()
                _, result = self.launch(spawn, [owner])
                self.assertFalse(result["ok"])
                spawn.assert_not_called()

    def test_fallback_rechecks_listener_after_spawn_error(self):
        for owner in ("owned", "external", "unknown"):
            spawn = Mock(side_effect=OSError("unavailable"))
            panel, result = self.launch(spawn, ["free", owner])
            self.assertFalse(result["ok"])
            self.assertTrue(panel._archive_failed)
            spawn.assert_called_once()

    def test_launch_failure_only_retries_once(self):
        spawn = Mock(side_effect=OSError("unavailable"))
        with self.assertRaises(OSError):
            self.launch(spawn, ["free", "free"])
        self.assertEqual(spawn.call_count, 2)

    def test_existing_listener_prevents_duplicate_launch(self):
        spawn = Mock()
        _, result = self.launch(spawn, ["owned"])
        self.assertFalse(result["ok"])
        spawn.assert_not_called()

    def test_early_exit_does_not_open_second_client(self):
        proc = Mock()
        proc.poll.return_value = 1
        spawn = Mock(return_value=proc)
        panel, result = self.launch(spawn, ["free", "free"])
        self.assertFalse(result["ok"])
        self.assertTrue(panel._archive_failed)
        spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()
