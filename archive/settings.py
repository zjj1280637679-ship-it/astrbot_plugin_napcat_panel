"""Local settings. The sidebar is the only configuration surface for this module."""
import asyncio
import json
import os
from pathlib import Path
import tempfile

DEFAULTS = dict(group_archive=True, allow_delegation=False, cache_image=True,
                cache_video=True, cache_record=True, cache_file=True,
                cache_mib=512, max_file_mib=64, paused=False)
_LIMITS = {"cache_mib": (0, 16384), "max_file_mib": (1, 512)}
LEGACY = "astrbot_plugin_qq_archive"


def _plain(path):
    if (not path.is_absolute() or path.drive.startswith("\\\\") or path.resolve() != path
            or path.is_symlink() or path.is_junction() or
            (path.is_file() and path.stat().st_nlink != 1)):
        raise ValueError("档案路径异常，保留现有文件。")
    return path


def _options(raw):
    if type(raw) is not dict:
        raise ValueError("收件设置无效")
    result = DEFAULTS.copy()
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        if type(value) is not type(default) or (key in _LIMITS and not
                _LIMITS[key][0] <= value <= _LIMITS[key][1]):
            raise ValueError("收件设置无效 " + key)
        result[key] = value
    return result


def _save(path, data):
    _plain(path)
    fp = tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix=".archive-",
                                     dir=path.parent, delete=False)
    try:
        with fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(fp.name, path)
    finally:
        Path(fp.name).unlink(missing_ok=True)


class ArchiveSettings(dict):
    def __init__(self, root):
        _plain(root).mkdir(parents=True, exist_ok=True)
        self.path = _plain(root / "settings.json")
        if self.path.exists():
            super().__init__(_options(json.loads(self.path.read_text("utf-8-sig"))))
        else:
            super().__init__(DEFAULTS)
            _save(self.path, self)

    def save_config(self, changes):
        if not changes.keys() <= DEFAULTS.keys():
            raise ValueError("不支持的收件设置")
        result = _options({**self, **changes})
        _save(self.path, result)
        self.update(result)
        return True

    async def save_config_async(self, changes):
        # Wait for the atomic replacement even if the browser disconnects.
        task = asyncio.create_task(asyncio.to_thread(self.save_config, changes))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            return True
