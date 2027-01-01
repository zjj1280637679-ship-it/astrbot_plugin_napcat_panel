"""One-way local adoption of the former standalone data. No other plugin is modified."""
from __future__ import annotations

import json
import os
from pathlib import Path

import psutil

from .archive.settings import ArchiveSettings, LEGACY, _options, _plain, _save
from .runtime_owner import _listeners, listener_state


def _owned_qq(shell):
    if shell is None or listener_state(shell) != "owned":
        return None
    try:
        [(address, pid)] = _listeners(6099)
        proc = psutil.Process(pid)
        if (address == "127.0.0.1" and Path(proc.exe()) == shell / "QQ.exe"
                and proc.is_running()):
            return [pid, proc.create_time()]
    except (ValueError, OSError, psutil.Error):
        pass
    return None


def _validate_rooms(path):
    if not path.is_dir():
        raise ValueError("旧档案格式异常")
    # Only a local directory tree can become part of the panel's data lifecycle.
    if os.name == "nt" and len(path.drive) == 2:
        path = Path("\\\\?\\" + str(path))
    for folder, dirs, files in os.walk(path, onerror=_raise):
        for name in dirs + files:
            item = Path(folder) / name
            if (item.is_symlink() or item.is_junction()
                    or (item.is_file() and item.stat().st_nlink != 1)):
                raise ValueError("旧档案包含链接，未接管。")


def _raise(error):
    raise error


def prepare_archive(panel_root: Path, shell: Path | None):
    """The old code must be retired first. Rename on the same volume, never copy over data."""
    data = panel_root.parent.parent
    old = panel_root.parent / LEGACY
    root = _plain(panel_root / "archive")
    if os.path.lexists(data / "plugins" / LEGACY):
        raise RuntimeError("旧版独立档案库仍安装，先保留资料移除旧版，再重载猫窝。")
    root.mkdir(parents=True, exist_ok=True)
    flag = _plain(root / ".adopting.json")
    live = _plain(root / ".previous-qq.json")
    # Settings are last. On interruption the manifest tells us exactly which
    # directories were meant to move. No path in it is accepted from outside.
    sources = {"rooms": old / "rooms", "rooms.json": old / "rooms.json",
               "settings.json": data / "config" / (LEGACY + "_config.json")}
    present = [key for key, path in sources.items() if os.path.lexists(path)]
    if present or flag.exists():
        if flag.exists():
            plan = json.loads(flag.read_text("utf8"))
            if not isinstance(plan, list) or not set(present) <= set(plan) <= sources.keys():
                raise ValueError("旧档案迁移状态异常")
        else:
            if any(os.path.lexists(root / name) for name in sources):
                raise ValueError("存在新旧两份档案，已暂停收件，原件均保留。")
            plan = present
        moves = []
        for name in plan:
            src, dest = _plain(sources[name]), _plain(root / name)
            if src.exists() == dest.exists():
                raise ValueError("档案迁移目标冲突或来源缺失")
            if not src.exists():
                continue
            if name == "rooms":
                _validate_rooms(src)
            else:
                record = json.loads(src.read_text("utf-8-sig"))
                if name == "settings.json":
                    _options(record)
                elif not isinstance(record, dict) or any(type(x) is not int or x not in
                        (0, 1, 2) for x in record.values()):
                    raise ValueError("分群权限异常")
            moves.append((src, dest))
        if not flag.exists():
            if _plain(old / "native_inbox").is_dir():
                identity = _owned_qq(shell)
                if identity:
                    _save(live, identity)
            _save(flag, plan)
        for src, dest in moves:
            if os.path.lexists(dest):
                raise FileExistsError("档案迁移目标已有资料")
            src.rename(dest)
        flag.unlink()
    bridge = None
    if live.exists():
        session = _owned_qq(shell)
        if session and session == json.loads(live.read_text("utf8")) and _plain(old / "native_inbox").is_dir():
            bridge = old
        elif session:
            live.unlink()
    return ArchiveSettings(root), bridge
