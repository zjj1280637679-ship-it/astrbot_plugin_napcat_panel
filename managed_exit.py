"""Stop only the verified Windows processes in registered Cat Nest installations."""

from __future__ import annotations

import json
import re
from pathlib import Path

import psutil

from .portable_install import _plain, _QQ_APP, _WINDOWS
from .release_source import TAG

_UNVERIFIED = "无法确认运行中的程序属于猫窝，未关闭该程序。请退出后重试。"


def _receipt(path: Path) -> tuple[str, bytes]:
    if not _plain(path) or not path.is_file():
        raise RuntimeError(_UNVERIFIED)
    info = path.stat()
    if info.st_size > 1024 or info.st_nlink != 1:
        raise RuntimeError(_UNVERIFIED)
    raw = path.read_bytes()
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or not re.fullmatch("[a-f0-9]{16}", data.get("build", ""))
        or not TAG.fullmatch(data.get("version", ""))
    ):
        raise RuntimeError(_UNVERIFIED)
    return data["build"], raw


def _verify(root: Path, image: Path) -> None:
    build = image.relative_to(root / "runs").parts[0]
    shell = root / "runs" / build
    launcher = shell / _QQ_APP / "napcat" / "NapCatWinBootMain.exe"
    if (
        image not in (shell / "QQ.exe", launcher)
        or not _plain(image)
        or image.resolve(strict=True) != image
        or not image.is_file()
        or image.stat().st_nlink != 1
    ):
        raise RuntimeError(_UNVERIFIED)
    # Older runs keep their own receipt when a new version becomes active.
    active, current = _receipt(root / "active.json")
    recorded, proof = _receipt(shell / ".cat-install.json")
    if recorded != build or (build == active and proof != current):
        raise RuntimeError(_UNVERIFIED)


def _running(root: Path):
    for proc in psutil.process_iter(["exe", "create_time"]):
        exe = proc.info["exe"]
        if not exe or not Path(exe).is_relative_to(root / "runs"):
            continue
        image = Path(exe)
        if image.name.lower() not in ("qq.exe", "napcatwinbootmain.exe"):
            continue
        _verify(root, image)
        started = proc.info["create_time"]
        if not started:
            raise RuntimeError(_UNVERIFIED)
        yield proc.pid, started, image


def stop_managed(root: Path) -> None:
    """Stop registered QQ and NapCat copies before data removal, or raise RuntimeError."""
    if not _WINDOWS:
        return
    try:
        if not _plain(root / "runs"):
            raise RuntimeError(_UNVERIFIED)
        if not (root / "runs").is_dir():
            return
        waiting = []
        # Validate the whole snapshot before touching any process, then recheck
        # each PID using a fresh handle instead of process_iter's cached entry.
        for pid, started, image in list(_running(root)):
            try:
                proc = psutil.Process(pid)
                if proc.create_time() != started or Path(proc.exe()) != image:
                    continue
                _verify(root, image)
                proc.terminate()
                waiting.append(proc)
            except psutil.NoSuchProcess:
                continue
        _, alive = psutil.wait_procs(waiting, timeout=5)
        if alive or any(_running(root)):
            raise RuntimeError("猫窝的 NapCat 或内置 QQ 仍在运行，请退出后重试。")
    except (psutil.Error, OSError, ValueError, TypeError) as exc:
        raise RuntimeError("未能核验或退出猫窝的 NapCat 和内置 QQ，请手动退出后重试。") from exc
