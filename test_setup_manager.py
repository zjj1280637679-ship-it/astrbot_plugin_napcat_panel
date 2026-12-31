"""Fresh downloads, stale installations and one-shot offline uploads."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from astrbot_plugin_napcat_panel import setup_manager as sm  # noqa: E402


class CleanSetup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / "plugin"
        self.raw = {k: k.encode() for k in sm.releases.NAMES}
        self.release = {
            "source": "archive", "version": "v4.18.42", "qq_source": "archive",
            "digests": {k: hashlib.sha256(v).hexdigest() for k, v in self.raw.items()},
            "sizes": {k: len(v) for k, v in self.raw.items()}, "size": sum(map(len, self.raw.values())),
        }
        self.data = {k: self.release[k] for k in ("source", "version", "qq_source")}
        self.data["action"] = "install"
        self.enterContext(patch.object(sm, "os", SimpleNamespace(name="nt")))
        self.enterContext(patch.object(sm.releases,"discover", new=AsyncMock(return_value={
            "choices":[self.release],"official_status":"empty","note":"sample"
        })))
        self.enterContext(patch.object(sm.releases,"offline_choice",return_value={
            **self.release,"source":"offline","qq_source":"offline"
        }))
        self.obtain = self.enterContext(patch.object(sm.releases,"obtain", new=AsyncMock(side_effect=self.pull)))
        self.install = self.enterContext(patch.object(sm.installer,"install", side_effect=self.deploy))
        self.enterContext(patch.object(sm.installer,"valid_shell",side_effect=lambda p:(p/"QQ.exe").is_file()))
        self.spawn = self.enterContext(patch("subprocess.Popen",side_effect=AssertionError))
        self.manager = sm.SetupManager(self.root)
        self.manager.choices = [self.release]

    def tearDown(self):
        self.spawn.assert_not_called()

    async def pull(self, choice, stage, progress):
        self.assertFalse(list(stage.iterdir()))
        for name, content in self.raw.items():
            (stage / name).write_bytes(content)
        progress(choice["size"],choice["size"])
        return stage

    def deploy(self, stage, qq, dest, version, digests):
        self.assertEqual(qq, stage / "QQ.exe")
        self.assertEqual({p.name:p.read_bytes() for p in stage.iterdir()}, self.raw)
        self.assertFalse(dest.exists())
        dest.mkdir()
        (dest / "QQ.exe").write_bytes(b"new")
        return dest

    async def run_install(self):
        self.manager.submit(self.data)
        await self.manager.task
        self.assertFalse(self.manager.busy)
        self.assertFalse(list(self.root.glob(".job-*")))

    async def test_catalog_never_reads_or_writes_user_folders(self):
        info = await self.manager.catalog()
        self.assertEqual(set(info["choices"][0]), {"source","version","size","qq_source"})
        self.assertFalse(self.root.exists())
        self.obtain.assert_not_awaited()

    async def test_clean_install_and_reload_use_only_matched_receipt(self):
        await self.run_install()
        self.assertEqual(self.manager.job["phase"],"installed")
        shell = self.manager.shell
        self.assertEqual(shell,sm.SetupManager(self.root).shell)
        (shell / ".cat-install.json").write_text("{}")
        self.assertIsNone(sm.SetupManager(self.root).shell)

    async def test_old_program_and_installers_never_used(self):
        for f in ("imports/QQ.exe","packages/v4.18.42/NapCat.Shell.zip",
                  "active-version","versions/v4.18.42/QQ.exe"):
            p = self.root / f
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text("v4.18.42")
        self.assertIsNone(sm.SetupManager(self.root).shell)
        await self.run_install()
        self.obtain.assert_awaited_once()
        self.assertEqual((self.root / "versions/v4.18.42/QQ.exe").read_text(),"v4.18.42")
        self.assertEqual((self.manager.shell / "QQ.exe").read_bytes(),b"new")

    async def test_same_version_is_always_fresh(self):
        await self.run_install()
        first = self.manager.shell
        await self.run_install()
        self.assertNotEqual(first,self.manager.shell)
        self.assertTrue((first/"QQ.exe").exists())
        self.assertEqual(self.obtain.await_count,2)
        self.assertEqual(self.install.call_count,2)

    async def test_error_keeps_previous_and_cleans_downloads(self):
        await self.run_install()
        first = self.manager.shell
        self.obtain.side_effect=RuntimeError("download failed")
        await self.run_install()
        self.assertEqual(self.manager.job["phase"],"error")
        self.assertEqual(sm.SetupManager(self.root).shell,first)
        self.assertEqual(self.install.call_count,1)

    async def test_cancelled_or_concurrent_job(self):
        self.manager.submit(self.data)
        with self.assertRaises(ValueError):
            self.manager.submit(self.data)
        self.manager.task.cancel()
        await asyncio.gather(self.manager.task,return_exceptions=True)
        self.assertFalse(self.manager.busy)
        self.assertEqual(self.manager.job["phase"],"error")
        await self.run_install()

    async def test_invalid_marker_does_not_choose_directory(self):
        self.root.mkdir()
        for value in ["bad", {}, {"build":"../old","version":"v4.18.42","schema":1}]:
            (self.root/"active.json").write_text(json.dumps(value))
            self.assertIsNone(sm.SetupManager(self.root).shell)

    async def test_no_arbitrary_or_implicit_sources(self):
        for extra in ({"path":"C:/tmp"},{"url":"https://invalid.example"},{"source":"local"},
                      {"qq_source":"tencent"},{"version":".."},{"action":"download"}):
            with self.assertRaises(ValueError):
                self.manager.submit({**self.data,**extra})
        self.assertFalse(self.manager.busy)

    def upload_request(self, files):
        async def parts():
            for name, data in files.items():
                yield SimpleNamespace(name=name,read_chunk=AsyncMock(side_effect=[data,b""]))
        return SimpleNamespace(content_type="multipart/form-data",content_length=400,
                               multipart=AsyncMock(return_value=parts()))

    async def test_explicit_offline_upload_is_one_shot(self):
        self.manager.submit_offline(self.upload_request(self.raw))
        await self.manager.task
        self.assertEqual(self.manager.job["phase"],"installed")
        self.obtain.assert_not_awaited()
        await self.run_install()
        self.obtain.assert_awaited_once()

    async def test_bad_offline_upload_leaves_no_files(self):
        for files in ({"QQ.exe":b"bad"},{"../QQ.exe":b"bad"},{"QQ.exe":self.raw["QQ.exe"]}):
            self.manager.submit_offline(self.upload_request(files))
            await self.manager.task
            self.assertEqual(self.manager.job["phase"],"error")
            self.assertFalse(list(self.root.glob(".job-*")))
        self.install.assert_not_called()

    async def test_recovery_needs_explicit_qq_and_no_url(self):
        info = await self.manager.catalog()
        choice = info["choices"][-1]
        self.assertEqual((choice["source"], choice["qq_source"]), ("recovery", "offline"))
        with self.assertRaises(ValueError):
            self.manager.submit({**self.data, "source": "recovery", "qq_source": "offline"})
        request = self.upload_request(self.raw)
        request.content_length = len(self.raw["QQ.exe"]) + 65537
        with self.assertRaises(ValueError):
            self.manager.submit_offline(request, recovery=True)
        self.assertFalse(self.manager.busy)

    async def test_recovery_receives_only_qq_then_fetches_napcat(self):
        async def recover(choice, stage, progress):
            self.assertEqual([f.name for f in stage.iterdir()], ["QQ.exe"])
            self.assertEqual((stage / "QQ.exe").read_bytes(), self.raw["QQ.exe"])
            for key, data in self.raw.items():
                if key != "QQ.exe":
                    (stage / key).write_bytes(data)
            progress(choice["size"], choice["size"])

        with patch.object(sm.releases, "obtain_recovery", side_effect=recover) as fetch:
            self.manager.submit_offline(self.upload_request({"QQ.exe": self.raw["QQ.exe"]}), recovery=True)
            await self.manager.task
            fetch.assert_awaited_once()
        self.assertEqual(self.manager.job["phase"], "installed")
        state = json.loads((self.root / "active.json").read_bytes())
        self.assertEqual((state["source"], state["qq_source"]), ("recovery", "offline"))
        self.assertEqual(self.manager.shell, sm.SetupManager(self.root).shell)
        self.assertFalse(list(self.root.glob(".job-*")))
        self.obtain.assert_not_awaited()

    async def test_recovery_stops_before_network_for_invalid_upload(self):
        with patch.object(sm.releases, "obtain_recovery", new=AsyncMock()) as fetch:
            for files in (self.raw, {}, {"QQ.exe": b"broken"}, {"../QQ.exe": b"broken"}):
                self.manager.submit_offline(self.upload_request(files), recovery=True)
                await self.manager.task
                self.assertEqual(self.manager.job["phase"], "error")
                self.assertFalse(list(self.root.glob(".job-*")))
            fetch.assert_not_awaited()
        self.install.assert_not_called()

    async def test_upload_ack_does_not_wait_for_slow_backup(self):
        finish = asyncio.Event()

        async def wait_for_site(choice, stage, progress):
            await finish.wait()
            raise RuntimeError("offline")

        with patch.object(sm.releases, "obtain_recovery", side_effect=wait_for_site):
            received = self.manager.submit_offline(self.upload_request({"QQ.exe": self.raw["QQ.exe"]}), recovery=True)
            await asyncio.wait_for(received.wait(), 2)
            self.assertTrue(self.manager.busy)
            finish.set()
            await self.manager.task
        self.assertEqual(self.manager.job["phase"], "error")
        self.assertFalse(list(self.root.glob(".job-*")))

    async def test_stalled_upload_releases_lock(self):
        with patch.object(sm, "UPLOAD_TIMEOUT", .03), patch.object(
            self.manager, "_receive", new_callable=AsyncMock
        ) as stream:
            async def stall(*_):
                await asyncio.Event().wait()
            stream.side_effect = stall
            received = self.manager.submit_offline(self.upload_request(self.raw))
            await asyncio.wait_for(received.wait(), 2)
        self.assertFalse(self.manager.busy)
        self.assertIn("超时", self.manager.job["error"])
        self.assertFalse(list(self.root.glob(".job-*")))
        self.install.assert_not_called()
