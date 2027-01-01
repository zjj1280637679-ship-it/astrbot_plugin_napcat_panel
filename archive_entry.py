"""Optional, pinned local entry. Always keep the original QQ launcher and shell intact."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile

import psutil
import stat
from pathlib import Path

from .portable_install import _hash, _plain

_STOCK_SHA256 = "7967149b1c4f3d30e0506c842f84b7b925c2d361e3c9c75ebf0d4ff24dbdedaa"
_ENTRY_SHA256 = "e42327cf9d892de2546246319b22e497092f9188970d907563f1921c4505c0e2"
_SUPPORT_SHA256 = "dd4d0d7fcb4884cf0cd7f4fc4f86bd1d9be99c002befe99185fdd22ffcd39693"
_DIRECTORIES = {"native", "static", "worker", "node_modules"}
_FILES = {"napcat.mjs", "loadNapCat.js", "qqnt.json", "package.json", "conout-wiJ7YKRd.js"}


def _trusted_tree(root: Path) -> str:
    """Bind every support file to its name. Never read a path supplied in a manifest."""
    pending = [root]
    files = {}
    total = 0
    while pending:
        folder = pending.pop()
        for item in folder.iterdir():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError
            if stat.S_ISDIR(info.st_mode):
                if folder == root and item.name == "bridge":
                    continue  # Our own modules are verified separately.
                if folder == root and item.name not in _DIRECTORIES:
                    raise ValueError
                pending.append(item)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            if folder == root:
                if item.name in ("enabled", "napcat.mjs"):
                    continue
                if item.name not in _FILES:
                    raise ValueError
            total += info.st_size
            if total > 128 * 1024 * 1024 or len(files) >= 1024:
                raise ValueError
            files[item.relative_to(root).as_posix()] = item
    digest = hashlib.sha256()
    for name, item in sorted(files.items()):
        digest.update(name.encode("utf-8") + b"\0" + bytes.fromhex(_hash(item)))
    return digest.hexdigest()



_CACHE = "archive-extension-0.1.3"
# Only the exact pinned 4.18.42 stock distribution defines this runtime binding.
# This is our integration code. No third-party shell is shipped with the plugin.
_BINDING = b'\nimport {startBridge as startCatHistory} from "./bridge/local.mjs";\nstartCatHistory(de);\n'
_HISTORY = Path(__file__).parent / "history"
_BRIDGE_FILES = {
    "cache-recovery.mjs": "c37f04b519ce64880f0cf1c235225f74d833c3f39852e970681d4f78abb2a9df",
    "index.mjs": "1a47418868791708cf8a996eb9e0ab5cc93a71eb9626e8a96d45638525f4f3ae",
    "local.mjs": "4e9571abc2b1ba7e40c5d2a1ae2401e4a856004aca2ae7995cea21745993157a",
    "origin.mjs": "16fcaecb3cbe32b10c1ecc00371b10e85e31b05dde8c9b3845dec363dd6545e5",
}


def _bridge_ok(folder: Path) -> bool:
    if (not _plain(folder) or not folder.is_dir()
            or {f.name for f in folder.iterdir()} != set(_BRIDGE_FILES)):
        return False
    for name, digest in _BRIDGE_FILES.items():
        module = folder / name
        if (not _plain(module) or not module.is_file() or module.stat().st_nlink != 1
                or module.stat().st_size > 128 * 1024 or _hash(module) != digest):
            return False
    return True


def _prepare(root: Path, nd: Path) -> None:
    """Publish a complete private extension tree once. Never copy user state."""
    stock = nd / "napcat.mjs"
    if (not _plain(stock) or not stock.is_file() or stock.stat().st_nlink != 1
            or stock.stat().st_size > 6 * 1024 * 1024 or _hash(stock) != _STOCK_SHA256):
        raise ValueError
    if not _plain(root) or not _plain(nd):
        raise ValueError
    root.parent.mkdir(parents=True, exist_ok=True)
    # Only names from this signed-off distribution are eligible. In particular,
    # never inherit config, plugins, logs, databases or session tokens from nd.
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".history-") as scratch:
        stage = Path(scratch) / "payload"
        stage.mkdir()
        for name in _DIRECTORIES | (_FILES - {"napcat.mjs"}):
            src = nd / name
            if not _plain(src):
                raise ValueError
            if name in _DIRECTORIES:
                if not src.is_dir():
                    raise ValueError
                (stage / name).mkdir()
            else:
                if not src.is_file() or src.stat().st_nlink != 1 or src.stat().st_size > 4 * 1024 * 1024:
                    raise ValueError
                shutil.copyfile(src, stage / name)
        remaining = 128 * 1024 * 1024
        count = 0
        todo = [nd / name for name in _DIRECTORIES]
        while todo:
            for f in todo.pop().iterdir():
                count += 1
                st = f.lstat()
                if (count > 2048 or stat.S_ISLNK(st.st_mode)
                        or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError
                dst = stage / f.relative_to(nd)
                if stat.S_ISDIR(st.st_mode):
                    dst.mkdir()
                    todo.append(f)
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > remaining:
                    raise ValueError
                remaining -= st.st_size
                shutil.copyfile(f, dst)
        # Build a local entry in private app data. The installation stays byte-identical.
        content = stock.read_bytes() + _BINDING
        if (hashlib.sha256(content).hexdigest() != _ENTRY_SHA256
                or _trusted_tree(stage) != _SUPPORT_SHA256):
            raise ValueError
        bridge = stage / "bridge"
        bridge.mkdir()
        for name in _BRIDGE_FILES:
            module = _HISTORY / name
            if (not _plain(module) or not module.is_file() or module.stat().st_nlink != 1
                    or module.stat().st_size > 128 * 1024):
                raise ValueError
            shutil.copyfile(module, bridge / name)
        if not _bridge_ok(bridge):
            raise ValueError
        (stage / "napcat.mjs").write_bytes(content)
        (stage / "enabled").write_bytes(b"1\n")
        if not _plain(root) or os.path.lexists(root):
            raise ValueError
        stage.rename(root)


def _previous_allows_history(base: Path) -> bool:
    for previous in ("archive-extension", "archive-extension-0.1.2"):
        old = base / previous / "enabled"
        if not _plain(old) or (old.exists() and (
                not old.is_file() or old.stat().st_nlink != 1 or old.stat().st_size > 8
                or old.read_bytes().strip() != b"1")):
            return False
    return True


def archive_state(data_root: Path, version: str, failed: bool, bridge_root: Path | None = None,
                  online: bool = False) -> str:
    """Panel hint only. No credential, path, account or group is returned."""
    if version and version.lstrip("v") != "4.18.42":
        return "incompatible"
    if failed:
        return "fallback"
    target = data_root / "astrbot_plugin_napcat_panel" / "archive"
    if bridge_root is not None and not (target / ".napcat_history.json").exists():
        target = bridge_root
    marker, descriptor = target / ".napcat_history.active", target / ".napcat_history.json"
    try:
        # Only a running older instance can need a restart for first-time setup.
        base = data_root / "astrbot_plugin_napcat_panel"
        if (online and version and version.lstrip("v") == "4.18.42" and _plain(base)
                and not os.path.lexists(base / _CACHE) and _previous_allows_history(base)):
            return "restart"
        # Only trust this AstrBot process. Ignore stale registrations
        # left by an earlier instance, even if its QQ worker is still alive.
        if (not _plain(marker) or not marker.is_file() or marker.stat().st_size > 64
                or marker.stat().st_nlink != 1
                or not re.fullmatch(rb"%d:[0-9a-f]{32}" % os.getpid(), marker.read_bytes())):
            return "standby"
        if (not _plain(descriptor) or not descriptor.is_file() or descriptor.stat().st_size > 512
                or descriptor.stat().st_nlink != 1):
            return "waiting"
        body = json.loads(descriptor.read_bytes())
        if (isinstance(body, dict) and type(body.get("v")) is int and body["v"] == 1
                and type(body.get("port")) is int and 1024 <= body["port"] <= 65535
                and isinstance(body.get("key"), str) and re.fullmatch(r"[0-9a-f]{64}", body["key"])
                and type(body.get("pid")) is int and 0 < body["pid"] < 2**31
                and psutil.pid_exists(body["pid"])):
            # A live PID can accompany a stale or unreachable descriptor.
            # Only the archive service can verify a signed bridge response.
            return "unverified"
    except (OSError, ValueError, OverflowError, RuntimeError):
        pass
    return "waiting"

def configure_archive_entry(env: dict[str, str], nd: Path, data_root: Path) -> bool:
    """Select the fixed entry only after verification. Run off the event loop."""
    stock = nd / "napcat.mjs"
    env["NAPCAT_MAIN_PATH"] = str(stock)
    env.pop("ASTRBOT_ARCHIVE_INBOX", None)
    try:
        base = data_root / "astrbot_plugin_napcat_panel"
        root = base / _CACHE
        archive = base / "archive"
        inbox = archive / "native_inbox"
        enabled = root / "enabled"
        entry = root / "napcat.mjs"
        if not _previous_allows_history(base):
            return False
        if (not _plain(inbox) or (archive.exists() and not archive.is_dir())
                or (inbox.exists() and not inbox.is_dir())
                or not _plain(stock) or not stock.is_file() or stock.stat().st_nlink != 1
                or _hash(stock) != _STOCK_SHA256 or not _plain(root)):
            return False
        if not root.exists():
            _prepare(root, nd)
        if (
            not _plain(enabled) or not enabled.is_file() or enabled.stat().st_size > 8
            or enabled.read_bytes().strip() != b"1"
            or not _plain(entry) or not entry.is_file() or _hash(entry) != _ENTRY_SHA256
            or {item.name for item in root.iterdir()} != _DIRECTORIES | _FILES | {"enabled", "bridge"}
            or not _bridge_ok(root / "bridge")
            or _trusted_tree(root) != _SUPPORT_SHA256
        ):
            return False
    except (OSError, ValueError, RuntimeError, TypeError):
        return False
    env.update(
        NAPCAT_MAIN_PATH=str(entry),
        NAPCAT_WORKDIR=str(nd),
        NAPCAT_DISABLE_BYPASS="1",
        ASTRBOT_ARCHIVE_INBOX=str(inbox),
    )
    return True
