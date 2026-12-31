"""Synthetic listener snapshots. No test starts or stops a process."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from astrbot_plugin_napcat_panel import runtime_owner as owner  # noqa: E402


def listener(ip="127.0.0.1", pid=111, port=6099, status="LISTEN"):
    return SimpleNamespace(laddr=SimpleNamespace(ip=ip, port=port), pid=pid, status=status)


class RuntimeOwnerTests(unittest.TestCase):
    def setUp(self):
        self.shell = Path(__file__).resolve().parent / "synthetic"
        self.exe = self.shell / "QQ.exe"
        self.net = self.enterContext(patch.object(owner.psutil, "net_connections"))
        self.net.return_value = [listener()]
        self.process = self.enterContext(patch.object(owner.psutil, "Process"))
        self.proc = self.process.return_value
        self.proc.exe.return_value = str(self.exe)
        self.proc.is_running.return_value = True
        self.resolve = self.enterContext(patch.object(Path, "resolve", return_value=self.exe))
        self.enterContext(patch.object(Path, "is_file", return_value=True))

    def test_only_registered_loopback_process_is_owned(self):
        self.assertEqual(owner.listener_state(self.shell), "owned")
        self.process.assert_called_once_with(111)
        self.resolve.assert_called_once_with(strict=True)
        self.assertEqual(owner.listener_state(None), "external")
        self.assertEqual(owner.listener_state(self.shell / "another"), "external")
        self.proc.exe.return_value = str(self.shell / "other.exe")
        self.assertEqual(owner.listener_state(self.shell), "external")

    def test_free_and_other_ports(self):
        self.net.return_value = [listener(status="ESTABLISHED"), listener(port=6111)]
        self.assertEqual(owner.listener_state(None), "free")
        self.assertEqual(owner.listener_state(self.shell, 6111), "owned")
        self.assertEqual(owner.listener_state(self.shell, 0), "unknown")

    def test_wildcard_ipv6_or_multiple_owners_rejected(self):
        for snapshot in ([listener("0.0.0.0")], [listener("::")],
                         [listener(), listener("::1", 222)]):
            self.net.return_value = snapshot
            self.assertEqual(owner.listener_state(self.shell), "external")
        self.process.assert_not_called()

    def test_relative_and_redirected_paths_rejected(self):
        self.resolve.return_value = self.shell.parent / "redirected" / "QQ.exe"
        self.assertEqual(owner.listener_state(self.shell), "external")
        self.proc.exe.return_value = "QQ.exe"
        self.assertEqual(owner.listener_state(Path(".")), "external")

    def test_missing_or_inaccessible_pid_unknown(self):
        self.net.return_value = [listener(pid=None)]
        self.assertEqual(owner.listener_state(self.shell), "unknown")
        self.net.return_value = [listener()]
        self.proc.exe.side_effect = owner.psutil.AccessDenied(111)
        self.assertEqual(owner.listener_state(self.shell), "unknown")
        self.net.side_effect = PermissionError()
        self.assertEqual(owner.listener_state(self.shell), "unknown")

    def test_port_reassigned_or_process_gone_unknown(self):
        self.net.side_effect = [[listener()], [listener(pid=222)]]
        self.assertEqual(owner.listener_state(self.shell), "unknown")
        self.net.side_effect = None
        self.proc.is_running.return_value = False
        self.assertEqual(owner.listener_state(self.shell), "unknown")


if __name__ == "__main__":
    unittest.main()
