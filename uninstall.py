"""Bridge the explicit data-removal flag on this AstrBot manager only.

AstrBot 4.30.5 removes plugin code before cleaning optional data. Keep all
imports here eager. Neither terminate() nor plugin-unloaded identifies a purge.
"""
from __future__ import annotations

import asyncio
import os
import re
import stat
from pathlib import Path

try:
    from astrbot.dashboard.services.plugin_service import PluginServiceError as _PublicError
except ImportError:  # A dashboard-free runtime can still load plugins.
    _PublicError = RuntimeError

from .archive.store import _object_folder
from .managed_exit import stop_managed
from .portable_install import _plain

_NAME = "astrbot_plugin_napcat_panel"
_METHOD = "_cleanup_plugin_optional_artifacts"
_RELEASE = "_napcat_panel_release_cleanup"
_RETRY = "请退出猫窝的 NapCat 和内置 QQ，重装猫窝后再次勾选删除持久化数据。"


def _unlink_long_blobs(root: Path) -> None:
    """Handle only long archive files native Windows removal cannot address."""
    if os.name != "nt":
        return
    rooms = root / "archive" / "rooms"
    if not _plain(rooms):
        raise ValueError("Unsafe archive path")
    if not rooms.is_dir():
        return
    for room in rooms.iterdir():
        if not re.fullmatch(r"[0-9a-f]{64}", room.name):
            continue
        if not _plain(room) or not room.is_dir():
            raise ValueError("Unsafe archive room")
        folder = _object_folder(room)
        if folder == room:
            continue
        # Leave the database, all directories and ordinary paths to AstrBot.
        for blob in folder.iterdir():
            if not re.fullmatch(r"[0-9a-f]{64}", blob.name):
                continue
            info = blob.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not _plain(room)):
                raise ValueError("Unsafe archive file")
            blob.unlink()


def attach_cleanup(context, source: Path) -> bool:
    """Attach once to the manager that imported this exact installation."""
    manager = getattr(context, "_star_manager", None)
    if manager is None or getattr(manager, "context", None) is not context:
        return False
    store = getattr(manager, "plugin_store_path", None)
    if not store or source != Path(store) / _NAME / "main.py" or not _plain(source):
        return False
    if not callable(getattr(manager, _METHOD, None)):
        return False

    # A reload replaces our previous adapter, including when imported disabled.
    state = vars(manager)
    previous = state.get(_RELEASE)
    if previous is not None:
        previous()
    original = getattr(manager, _METHOD)
    overridden = _METHOD in state
    root = Path(store).parent / "plugin_data" / _NAME
    legacy = Path(store).parent / "plugins_data" / _NAME
    active = True

    def release():
        nonlocal active
        active = False
        # Never overwrite a hook installed later by another component.
        if state.get(_METHOD) is cleanup:
            if overridden:
                state[_METHOD] = original
            else:
                del state[_METHOD]
        if state.get(_RELEASE) is release:
            del state[_RELEASE]

    async def cleanup(*args, **options):
        if (
            not active
            or options.get("root_dir_name") != _NAME
            or options.get("plugin_label") not in (_NAME, "NapCat 猫窝")
        ):
            return await original(*args, **options)

        try:
            flag = options.get("delete_data")
            if flag is None or flag is False:
                return await original(*args, **options)
            if flag is not True:
                raise _PublicError("猫窝面板文件已卸载，删除数据参数无效，已保留运行数据。")
            try:
                if not _plain(root) or not _plain(legacy):
                    raise ValueError("Unsafe plugin data path")
                await asyncio.to_thread(stop_managed, root)
                # Stopping processes yields the event loop. Recheck before the
                # native remover touches either of the supported data paths.
                if not _plain(root) or not _plain(legacy):
                    raise ValueError("Plugin data path changed")
            except Exception as exc:
                raise _PublicError(
                    "猫窝面板文件已卸载，无法确认自带程序已安全退出，已暂停删除数据。" + _RETRY
                ) from exc

            try:
                await asyncio.to_thread(_unlink_long_blobs, root)
                if not _plain(root) or not _plain(legacy):
                    raise ValueError("Plugin data path changed")
                result = await original(*args, **options)
                # AstrBot logs removal errors but otherwise reports success.
                for path in (root, legacy):
                    try:
                        path.lstat()
                    except FileNotFoundError:
                        continue
                    raise OSError("Plugin data directory still exists")
                return result
            except Exception as exc:
                raise _PublicError(
                    "猫窝面板文件已卸载，未能完整清除运行数据。" + _RETRY
                ) from exc
        finally:
            release()

    state[_METHOD] = cleanup
    state[_RELEASE] = release
    return True
