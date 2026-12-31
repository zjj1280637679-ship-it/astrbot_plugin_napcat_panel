"""Offline tests. Every executable is synthetic and subprocess.run is mocked."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location(
    "portable_install", Path(__file__).with_name("portable_install.py")
)
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PortableInstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.cache = self.base / "cache"
        self.cache.mkdir()
        self.qq = self.cache / "QQ.exe"
        self.qq.write_bytes(b"not-an-executable")
        self.dest = self.base / "private" / "v4.18.42"
        self.root = "Files"
        self.build = "9.9.33-52230"
        self.tools = {"7z.exe": b"reader", "7z.dll": b"reader-dll"}
        self.boot = {"bootmain/" + n: b"stub" for n in setup._BOOT}
        self.shell = {name: b"fixture" for name in setup._CORE}
        self.hashes = {}
        self.pack(setup._ONEKEY, self.tools | self.boot | {"NapCatInstaller.exe": b"unused"})
        self.pack(setup._SHELL, self.shell)
        self.enterContext(
            patch.multiple(
                setup,
                _WINDOWS=True,
                QQ_SHA256=sha(self.qq.read_bytes()),
                _ARCHIVE=self.hashes,
                _TOOLS={k: sha(v) for k, v in self.tools.items()},
            )
        )
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.fake_7z))

    def pack(self, name, members):
        path = self.cache / name
        with zipfile.ZipFile(path, "w") as archive:
            for filename, data in members.items():
                archive.writestr(filename, data)
        self.hashes[name] = sha(path.read_bytes())

    def fake_7z(self, args, **kw):
        self.assertEqual(Path(args[0]), kw["cwd"] / "7z.exe")
        self.assertFalse((kw["cwd"] / "NapCatInstaller.exe").exists())
        self.assertFalse(kw.get("shell"))
        self.assertEqual(args[1:3], ["x", "-y"])
        self.assertEqual(args[4], "--")
        self.assertEqual(Path(args[5]).read_bytes(), self.qq.read_bytes())
        payload = Path(args[3][2:]) / self.root
        app = payload / "versions" / self.build / "resources" / "app"
        app.mkdir(parents=True)
        (payload / "versions" / "config.json").write_bytes(b'{"version":"9.9.33-52230"}')
        (app / "package.json").write_bytes(b'{"name":"original"}')
        (payload / "QQ.exe").write_bytes(b"original-runtime")

    def install(self):
        return setup.install(self.cache, self.qq, self.dest, "v4.18.42")

    def assert_clean(self):
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.dest.parent.glob(".nc-*")))

    def test_installs_only_into_private_folder(self):
        result = self.install()
        self.assertEqual(result, self.dest)
        self.assertTrue(setup.valid_shell(result))
        self.assertEqual((result / "QQ.exe").read_bytes(), b"original-runtime")
        app = result / "versions" / "9.9.33-52230" / "resources" / "app"
        self.assertEqual(
            (result / "versions/config.json").read_bytes(), b'{"version":"9.9.33-52230"}'
        )
        self.assertEqual(setup.shell_core(result), app / "napcat")
        for filename in setup._BOOT:
            self.assertEqual((app / "napcat" / filename).read_bytes(), b"fixture")
            self.assertFalse((result / filename).exists())
        self.assertEqual((app / "package.json").read_bytes(), b'{"name":"original"}')
        webui = json.loads((app / "napcat/config/webui.json").read_text("utf8"))
        self.assertEqual((webui["host"], webui["port"]), ("127.0.0.1", 6099))
        self.assertGreaterEqual(len(webui["token"]), 32)
        self.assertFalse((result / "7z.exe").exists())
        self.assertEqual(self.run.call_count, 1)
        with self.assertRaises(setup.InstallError):
            self.install()
        self.assertEqual(self.run.call_count, 1)
        self.assertTrue(setup.valid_shell(result))
        self.assertFalse(list(self.dest.parent.glob(".nc-*")))

    def test_fixed_build_ignores_unrelated_directories_without_scanning(self):
        def other_builds(args, **kw):
            self.fake_7z(args, **kw)
            versions = Path(args[3][2:]) / "Files/versions"
            for name in ("9.9.34-99999", "9.9.33-52230-old", "trash"):
                (versions / name / "resources/app").mkdir(parents=True)

        self.run.side_effect = other_builds
        with (
            patch.object(Path, "iterdir", side_effect=AssertionError("unexpected scan")),
            patch.object(Path, "glob", side_effect=AssertionError("unexpected glob")),
        ):
            result = self.install()
            self.assertTrue(setup.valid_shell(result))
            self.assertEqual(
                setup.shell_core(result), result / "versions/9.9.33-52230/resources/app/napcat"
            )

    def test_install_rejects_similar_build_and_missing_files_root(self):
        for root, build in (("Files", "9.9.33-52230-old"), ("", "9.9.33-52230")):
            with self.subTest(root=root, build=build):
                self.root, self.build = root, build
                with self.assertRaisesRegex(setup.InstallError, "目录结构"):
                    self.install()
                self.assert_clean()

    def test_launch_rejects_complete_shell_in_similar_build(self):
        core = self.dest / "versions/9.9.33-52230-old/resources/app/napcat"
        for filename, data in self.shell.items():
            path = core / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (self.dest / "QQ.exe").write_bytes(b"runtime")
        self.assertIsNone(setup.shell_core(self.dest))
        self.assertFalse(setup.valid_shell(self.dest))

    def test_rejects_link_or_junction_on_fixed_build(self):
        original = Path.lstat

        def inspect(path):
            return link if path.name == self.build else original(path)

        links = (
            SimpleNamespace(st_mode=stat.S_IFLNK),
            SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT),
        )
        for link in links:
            with self.subTest(link=link), patch.object(Path, "lstat", inspect):
                with self.assertRaisesRegex(setup.InstallError, "目录结构"):
                    self.install()
                self.assert_clean()
        result = self.install()
        for link in links:
            with self.subTest(link=link), patch.object(Path, "lstat", inspect):
                self.assertFalse(setup.valid_shell(result))

    def test_onekey_boot_files_cannot_replace_missing_shell_launcher(self):
        self.pack(setup._SHELL, {k: v for k, v in self.shell.items() if k not in setup._BOOT})
        with self.assertRaisesRegex(setup.InstallError, "缺少启动文件"):
            self.install()
        self.run.assert_not_called()
        self.assert_clean()

    def test_new_release_needs_its_own_manifest(self):
        with self.assertRaises(setup.InstallError):
            setup.install(self.cache, self.qq, self.dest, "v4.18.43")
        self.run.assert_not_called()
        dest = setup.install(self.cache, self.qq, self.dest, "v4.18.43", digests=self.hashes)
        self.assertTrue(setup.valid_shell(dest))

    def test_rejects_unverified_qq(self):
        self.qq.write_bytes(b"wrong")
        with self.assertRaisesRegex(setup.InstallError, "QQ 安装包校验失败"):
            self.install()
        self.run.assert_not_called()
        self.assert_clean()

    def test_rejects_malformed_version_and_relative_destination(self):
        with self.assertRaises(setup.InstallError):
            setup.install(self.cache, self.qq, self.dest, "../other")
        with self.assertRaises(setup.InstallError):
            setup.install(self.cache, self.qq, Path("relative"), "v4.18.42")
        self.run.assert_not_called()
        self.assert_clean()

    def test_rejects_invalid_zip_before_extraction(self):
        f = self.cache / setup._SHELL
        f.write_bytes(b"wrong_format")
        self.hashes[setup._SHELL] = sha(f.read_bytes())
        with self.assertRaisesRegex(setup.InstallError, "损坏"):
            self.install()
        self.run.assert_not_called()
        self.assert_clean()

    def test_rejects_invalid_tool_chain(self):
        for tool in self.tools:
            with self.subTest(tool=tool):
                self.pack(setup._ONEKEY, self.tools | self.boot | {tool: b"untrusted"})
                with self.assertRaisesRegex(setup.InstallError, "解包工具"):
                    self.install()
                self.run.assert_not_called()
                self.assert_clean()

    def test_rejects_modified_archives(self):
        for name in self.hashes:
            path = self.cache / name
            data = path.read_bytes()
            path.write_bytes(b"bad")
            with self.assertRaisesRegex(setup.InstallError, "校验失败"):
                self.install()
            self.run.assert_not_called()
            self.assert_clean()
            path.write_bytes(data)

    def test_rejects_unsafe_members(self):
        link = zipfile.ZipInfo("fake-link")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        for bad in ("../bad", "/bad", "..\\bad", "foo:bar", "CON.txt", "X./f", link, "NAPCAT.MJS"):
            with self.subTest(member=str(bad)):
                self.pack(setup._SHELL, self.shell | {bad: b"not allowed"})
                with self.assertRaises(setup.InstallError):
                    self.install()
                self.assert_clean()

    def test_missing_core_releases_no_files(self):
        self.pack(setup._SHELL, {"napcat.mjs": b"partial"})
        with self.assertRaisesRegex(setup.InstallError, "缺少"):
            self.install()
        self.run.assert_not_called()
        self.assert_clean()

    def test_extraction_timeout_releases_no_files(self):
        self.run.side_effect = subprocess.TimeoutExpired("simulated", 240)
        with self.assertRaisesRegex(setup.InstallError, "解压"):
            self.install()
        self.assert_clean()
        self.assertTrue(self.qq.is_file())

    def test_target_created_in_parallel_survives(self):
        def race(args, **kw):
            self.fake_7z(args, **kw)
            self.dest.mkdir()
            (self.dest / "owner").write_bytes(b"other")

        self.run.side_effect = race
        with self.assertRaises(setup.InstallError):
            self.install()
        self.assertEqual((self.dest / "owner").read_bytes(), b"other")
        self.assertFalse(list(self.dest.parent.glob(".nc-*")))


if __name__ == "__main__":
    unittest.main()
