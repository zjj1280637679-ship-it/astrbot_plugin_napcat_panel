"""Prepare a fresh Windows Shell beside the active one. Never start or sign in to QQ."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path, PureWindowsPath

_SHELL = "NapCat.Shell.zip"
_ONEKEY = "NapCat.Shell.Windows.OneKey.zip"
_ARCHIVE = {
    _SHELL: "02e5ff0f79916c1e04c81c1b4590056406fb4293f1f1300c955e71fd08b2829d",
    _ONEKEY: "46c3ec155aa61f12e89bbf97013a21243d00b0019b5565992a88852d7627f39c",
}
# Signed Tencent QQ 9.9.33.52230 installer, used only as an archive.
QQ_SHA256 = "b25c0d3ce9df764074a9118d0ded927e1b2d7ebf60e306112e8df18a040ec492"
_QQ_APP = Path("versions/9.9.33-52230/resources/app")
_TOOLS = {
    "7z.exe": "344f076bb1211cb02eca9e5ed2c0ce59bcf74ccbc749ec611538fa14ecb9aad2",
    "7z.dll": "34ad9bb80fe8bf28171e671228eb5b64a55caa388c31cb8c0df77c0136735891",
}
_BOOT = ("NapCatWinBootMain.exe", "NapCatWinBootHook.dll")
_ONEKEY_FILES = set(_TOOLS)
_CORE = ("napcat.mjs", "loadNapCat.js", "qqnt.json", "static/index.html", *_BOOT)
_MAX_BYTES = 512 * 1024 * 1024
_WINDOWS = os.name == "nt"


class InstallError(RuntimeError):
    """A user-facing installation error. No secrets or process command lines."""


def _plain(path: Path) -> bool:
    """Reject network paths, devices, links and junctions even in ancestors."""
    if not path.is_absolute() or path.drive.startswith("\\\\") or ".." in path.parts:
        return False
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return False
    return True


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def shell_core(path: Path) -> Path | None:
    """Use the Shell distribution's own launcher and its matching working directory."""
    try:
        core = path / _QQ_APP / "napcat"
        files = [path / "QQ.exe", *(core / name for name in _CORE)]
        if all(_plain(f) and f.is_file() and f.stat().st_size for f in files):
            return core
    except OSError:
        pass
    return None


def valid_shell(path: Path) -> bool:
    return shell_core(path) is not None


def _unpack(archive: Path, dest: Path, digest: str, *, tools: bool = False) -> None:
    if not _plain(archive) or not archive.is_file() or archive.stat().st_size > _MAX_BYTES:
        raise InstallError("安装包缺失、过大或不是普通文件。请检查安装包目录。")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise InstallError(f"{archive.name} 校验失败，请重新下载。")
        stream.seek(0)
        with zipfile.ZipFile(stream) as z:
            if len(z.infolist()) > 10_000:
                raise InstallError("安装包文件过多，已停止解压。")
            seen = set()
            size = 0
            for entry in z.infolist():
                name = entry.filename.removesuffix("/")
                parts = name.split("/")
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if (
                    entry.orig_filename != entry.filename
                    or re.search(r'[\\:*?"<>|\x00-\x1f]', name)
                    or any(
                        not part
                        or part.endswith((".", " "))
                        or PureWindowsPath(part).is_reserved()
                        for part in parts
                    )
                    or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or (entry.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    or name.casefold() in seen
                    or entry.flag_bits & 1
                ):
                    raise InstallError("安装包中存在不安全的文件名、链接或重复项。")
                seen.add(name.casefold())
                size += entry.file_size
                if size > _MAX_BYTES:
                    raise InstallError("安装包解压后过大，已停止。")
                if entry.is_dir():
                    continue
                if tools and name not in _ONEKEY_FILES:
                    continue
                output = dest.joinpath(*parts)
                output.parent.mkdir(parents=True, exist_ok=True)
                with z.open(entry) as src, output.open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)


def _extract_qq(tools: Path, package: Path, output: Path) -> None:
    """Only the validated archive reader runs. QQ.exe is its input file."""
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update(TEMP=str(tools.parent), TMP=str(tools.parent))
    try:
        subprocess.run(
            [str(tools / "7z.exe"), "x", "-y", f"-o{output}", "--", str(package)],
            cwd=tools,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=240,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("解压 QQ 安装包失败，请检查磁盘空间和解包工具。") from exc


def _prepare(
    work: Path, bundle: Path, qq: Path, checks: dict[str, str]
) -> Path:
    tools, package, unpacked = work / "tools", work / "QQ.exe", work / "payload"
    _unpack(bundle / _ONEKEY, tools, checks[_ONEKEY], tools=True)
    core = work / "napcat"
    _unpack(bundle / _SHELL, core, checks[_SHELL])
    if not all((core / name).is_file() for name in _CORE):
        raise InstallError("安装包缺少启动文件或控制台资源，未启用此版本。")
    if not all(
        (tools / name).is_file() and _hash(tools / name) == expected
        for name, expected in _TOOLS.items()
    ):
        raise InstallError("解包工具版本未经确认，已保留安装包并停止安装。")
    if not _plain(qq) or not qq.is_file() or qq.stat().st_size > _MAX_BYTES:
        raise InstallError("请提供受支持的腾讯 QQ 安装包。")
    shutil.copyfile(qq, package)
    if _hash(package) != QQ_SHA256:
        raise InstallError("QQ 安装包校验失败。需要腾讯 QQ 9.9.33.52230 安装包。")
    _extract_qq(tools, package, unpacked)
    shell = unpacked / "Files"
    app = shell / _QQ_APP
    if not _plain(app) or not app.is_dir():
        raise InstallError("QQ 目录结构与已支持的版本不符。")
    core = core.rename(app / "napcat")
    if not valid_shell(shell):
        raise InstallError("运行环境不完整，未启用此版本。")
    config = core / "config"
    config.mkdir(exist_ok=True)
    (config / "webui.json").write_text(
        json.dumps({"host": "127.0.0.1", "port": 6099, "token": secrets.token_hex(24)}),
        encoding="utf-8",
    )
    return shell


def install(
    bundle: Path,
    qq: Path,
    target: Path,
    version: str,
    *,
    digests: dict[str, str] | None = None,
) -> Path:
    """Atomically publish a new directory. Receives only server-selected releases."""
    if not _WINDOWS:
        raise InstallError("自动安装目前支持 Windows，请在本机使用 Windows 版猫窝。")
    if not re.fullmatch(r"v?[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}", version):
        raise InstallError("发布版本号无效。")
    checks = _ARCHIVE if version.lstrip("v") == "4.18.42" else (digests or {})
    if any(not re.fullmatch("[a-f0-9]{64}", checks.get(k, "")) for k in (_ONEKEY, _SHELL)):
        raise InstallError("发布源未提供两个安装包的校验值，已停止安装。")
    try:
        if not _plain(target) or not target.name or os.path.lexists(target):
            raise InstallError("安装目录已存在或包含链接，不会覆盖原有文件。")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".nc-") as temp:
            work = Path(temp)
            shell = _prepare(work, bundle, qq, checks)
            if (
                not _plain(target)
                or os.path.lexists(target)
                or not shell.resolve(strict=True).is_relative_to(work.resolve(strict=True))
                or work.parent != target.parent
            ):
                raise InstallError("安装目录已变化，原有文件已保留。")
            shell.rename(target)
        return target
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError) as exc:
        raise InstallError("安装包损坏或压缩格式不受支持，请重新下载。") from exc
    except OSError as exc:
        raise InstallError("写入运行目录失败，请检查权限、磁盘空间和安装包完整性。") from exc
