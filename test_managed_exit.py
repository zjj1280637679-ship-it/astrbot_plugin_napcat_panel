"""Real temporary receipts and files, synthetic process lists only."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from astrbot_plugin_napcat_panel import managed_exit as exit_manager  # noqa: E402


class ManagedExitTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / "astrbot_plugin_napcat_panel"
        self.enterContext(patch.object(exit_manager, "_WINDOWS", True))
        self.snapshot = self.enterContext(patch.object(exit_manager.psutil, "process_iter"))
        self.lookup = self.enterContext(patch.object(exit_manager.psutil, "Process"))
        self.wait = self.enterContext(patch.object(exit_manager.psutil, "wait_procs"))
        self.wait.return_value = ([], [])
        self.live = {}
        self.lookup.side_effect = self.live.__getitem__
        self.procs = []
        self.snapshot.side_effect = [self.procs, []]

    def install(self, build="1" * 16):
        folder = self.root / "runs" / build
        core = folder / "versions/9.9.33-52230/resources/app/napcat"
        core.mkdir(parents=True)
        receipt = json.dumps({"schema": 1, "version": "v4.18.42", "build": build})
        (folder / ".cat-install.json").write_text(receipt)
        (self.root / "active.json").write_text(receipt)
        qq, boot = folder / "QQ.exe", core / "NapCatWinBootMain.exe"
        for image in (qq, boot):
            image.write_bytes(b"fixture")
        return qq, boot

    def register(self, image):
        pid = len(self.procs) + 100
        self.procs.append(SimpleNamespace(pid=pid, info={"exe": str(image), "create_time": 1.25}))
        proc = self.live[pid] = Mock()
        proc.exe.return_value = str(image)
        proc.create_time.return_value = 1.25
        return proc

    def test_active_and_older_run_only(self):
        old, _ = self.install("2" * 16)
        qq, boot = self.install()
        owned = [self.register(exe) for exe in (boot, qq, qq, old)]
        foreign = self.register(self.root.parent / "QQ.exe")
        unrelated = self.register(qq.with_name("helper.exe"))
        exit_manager.stop_managed(self.root)
        for proc in owned:
            proc.terminate.assert_called_once_with()
        self.wait.assert_called_once_with(owned, timeout=5)
        foreign.terminate.assert_not_called()
        unrelated.terminate.assert_not_called()
        self.assertTrue(qq.is_file())

    def test_no_runs_or_no_owned_process(self):
        exit_manager.stop_managed(self.root)
        self.snapshot.assert_not_called()
        self.install()
        self.register(self.root.parent / "QQ.exe")
        exit_manager.stop_managed(self.root)
        self.lookup.assert_not_called()

    def test_ambiguous_receipt_stops_nothing(self):
        old, _ = self.install("2" * 16)
        qq, _ = self.install()
        self.register(old)
        self.register(qq)
        proof = qq.parent / ".cat-install.json"
        proof.write_bytes(proof.read_bytes() + b" ")
        with self.assertRaises(RuntimeError):
            exit_manager.stop_managed(self.root)
        self.lookup.assert_not_called()

    def test_linked_image_rejected(self):
        qq, _ = self.install()
        self.register(qq)
        os.link(qq, self.root.parent / "QQ.exe")
        with self.assertRaises(RuntimeError):
            exit_manager.stop_managed(self.root)
        self.lookup.assert_not_called()

    def test_redirected_directory_rejected(self):
        self.install()
        with patch.object(exit_manager, "_plain", return_value=False):
            with self.assertRaises(RuntimeError):
                exit_manager.stop_managed(self.root)
        self.snapshot.assert_not_called()

    def test_reused_pid_replaced_image_or_process_exited(self):
        qq, _ = self.install()
        reused, changed, gone = [self.register(qq) for _ in range(3)]
        reused.create_time.return_value = 2.25
        changed.exe.return_value = str(self.root.parent / "QQ.exe")
        gone.exe.side_effect = exit_manager.psutil.NoSuchProcess(102)
        exit_manager.stop_managed(self.root)
        for proc in self.live.values():
            proc.terminate.assert_not_called()

    def test_denied_or_timeout_or_respawn_is_failure(self):
        qq, _ = self.install()
        proc = self.register(qq)
        proc.terminate.side_effect = exit_manager.psutil.AccessDenied(100)
        self.snapshot.side_effect = [self.procs] * 4
        with self.assertRaises(RuntimeError):
            exit_manager.stop_managed(self.root)
        proc.terminate.side_effect = None
        self.wait.return_value = ([], [proc])
        with self.assertRaises(RuntimeError):
            exit_manager.stop_managed(self.root)
        self.wait.return_value = ([proc], [])
        with self.assertRaises(RuntimeError):
            exit_manager.stop_managed(self.root)
