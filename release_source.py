"""Discover and verify the three Windows setup files. Never run them."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

import aiohttp

OFFICIAL = "NapNeko/NapCatQQ"
ARCHIVE = "XingYunStar/NapCatQQ"
RECOVERY = "zjj1280637679-ship-it/napcatqq-archive"
API = f"https://api.github.com/repos/{OFFICIAL}/releases"
SHELL = "NapCat.Shell.zip"
LAUNCHER = "NapCat.Shell.Windows.OneKey.zip"
QQ = "QQ.exe"
NAMES = (SHELL, LAUNCHER, QQ)
# Microsoft winget-pkgs manifests/t/Tencent/QQ/NT/9.9.33.52230, x64 installer.
QQ_VERSION = "9.9.33.52230"
QQ_SIZE = 314_581_680
QQ_SHA256 = "b25c0d3ce9df764074a9118d0ded927e1b2d7ebf60e306112e8df18a040ec492"
QQ_FILE = "QQ_9.9.33_260813_x64_01.exe"
QQ_TENCENT = "https://qqdl.gtimg.cn/qqfile/QQNT/9.9.33/release/497e2f1f/" + QQ_FILE
QQ_ARCHIVE = (
    "https://github.com/Rodert/qq-versions/releases/download/qq-packages-20260813-1d08f1d4/"
    + QQ_FILE
)
DOWNLOAD_LIMIT = 15 * 60
TAG = re.compile(r"v?[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}")
CHUNK = 256 * 1024
HEADERS = {"User-Agent": "AstrBot-NapCat-Panel/3.0.1", "Accept-Encoding": "identity"}
Progress = Callable[[int, int], None]


def _archive(qq_source: str) -> dict:
    # Fixed to the hashes from the original release, independent of the mirror.
    return {
        "source": "archive",
        "qq_source": qq_source,
        "version": "v4.18.42",
        "size": 35_967_555 + 994_134 + QQ_SIZE,
        "sizes": {SHELL: 35_967_555, LAUNCHER: 994_134, QQ: QQ_SIZE},
        "digests": {
            QQ: QQ_SHA256,
            SHELL: "02e5ff0f79916c1e04c81c1b4590056406fb4293f1f1300c955e71fd08b2829d",
            LAUNCHER: "46c3ec155aa61f12e89bbf97013a21243d00b0019b5565992a88852d7627f39c",
        },
    }


def offline_choice() -> dict:
    """Pinned metadata only, for user-initiated imports in the panel."""
    return {**_archive("offline"), "source": "offline"}


def recovery_choice() -> dict:
    """Opt-in archive for the two NapCat files only. QQ must be supplied by the user."""
    return {**offline_choice(), "source": "recovery"}


def _url(repo: str, version: str, name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{version}/{name}"


def _validate(choice: dict) -> None:
    try:
        if choice["source"] not in ("official", "archive") or choice["qq_source"] not in (
            "tencent",
            "archive",
        ):
            raise ValueError
        if not TAG.fullmatch(choice["version"]):
            raise ValueError
        if choice["sizes"][QQ] != QQ_SIZE or choice["digests"][QQ] != QQ_SHA256:
            raise ValueError
        for name in (SHELL, LAUNCHER):
            size = choice["sizes"][name]
            if type(size) is not int or not 0 < size <= 128 * 1024**2:
                raise ValueError
            if not re.fullmatch("[0-9a-f]{64}", choice["digests"][name]):
                raise ValueError
        if sum(choice["sizes"][n] for n in NAMES) != choice["size"]:
            raise ValueError
        fixed = _archive(choice["qq_source"])
        if choice["source"] == "archive" or choice["version"] == fixed["version"]:
            if any(choice[key] != fixed[key] for key in ("version", "sizes", "digests")):
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("安装包版本、大小或校验值无效，请重新检查版本。") from None


def _official_choice(releases: list) -> dict | None:
    if not isinstance(releases, list):
        raise ValueError
    for release in releases:
        if not isinstance(release, dict):
            raise ValueError
        if release.get("draft") or release.get("prerelease"):
            continue
        version = release["tag_name"]
        sizes, digests = {QQ: QQ_SIZE}, {QQ: QQ_SHA256}
        for asset in release["assets"]:
            name = asset["name"]
            if name not in (SHELL, LAUNCHER):
                continue
            if (
                name in sizes
                or asset.get("state") != "uploaded"
                or asset["browser_download_url"] != _url(OFFICIAL, version, name)
            ):
                raise ValueError
            sizes[name] = asset["size"]
            digest = asset["digest"]
            if not isinstance(digest, str) or not digest.startswith("sha256:"):
                raise ValueError
            digests[name] = digest[7:]
        choice = dict(
            source="official",
            qq_source="tencent",
            version=version,
            sizes=sizes,
            digests=digests,
            size=sum(sizes.values()),
        )
        _validate(choice)
        return choice
    return None


async def _official() -> tuple[str, str, dict | None]:
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=9), headers=HEADERS, auto_decompress=False
            ) as client,
            client.get(API, allow_redirects=False) as response,
        ):
            if response.status != 200:
                return "unreachable", f"官方版本查询暂不可用（HTTP {response.status}）。", None
            data = bytearray()
            async for chunk in response.content.iter_chunked(CHUNK):
                data.extend(chunk)
                if len(data) > 2 * 1024**2:
                    raise ValueError
            choice = _official_choice(json.loads(data))
    except (aiohttp.ClientError, OSError, TimeoutError):
        return "unreachable", "暂时无法连接官方发布页，请检查网络后重试。", None
    except (KeyError, TypeError, ValueError, RecursionError):
        return "invalid", "官方发布信息或安装包校验值不完整，已停用此下载。", None
    if choice:
        return "available", "已找到官方正式版。", choice
    return "empty", "官方目前没有可用的正式发布。", None


async def _tencent_available() -> bool:
    """Read at most two bytes. Never follow a redirect to a different QQ provider."""
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=7), headers=HEADERS, auto_decompress=False
            ) as client,
            client.get(
                QQ_TENCENT, headers={"Range": "bytes=0-1"}, allow_redirects=False
            ) as response,
        ):
            valid = (
                response.status == 206
                and response.headers.get("Content-Range") == f"bytes 0-1/{QQ_SIZE}"
            ) or (response.status == 200 and response.content_length == QQ_SIZE)
            return valid and await response.content.readexactly(2) == b"MZ"
    except (aiohttp.ClientError, OSError, TimeoutError, asyncio.IncompleteReadError):
        return False


async def discover() -> dict:
    """Query remote metadata only. The selected sources stay fixed throughout a download."""
    (status, note, official), tencent = await asyncio.gather(_official(), _tencent_available())
    qq_source = "tencent" if tencent else "archive"
    choices = []
    if official:
        choices.append({**official, "qq_source": qq_source})
    choices.append(_archive(qq_source))
    if not tencent:
        note += " 腾讯 QQ 官方链接暂不可用，可选择 Rodert 社区归档。"
    return {"official_status": status, "note": note, "choices": choices}


def _redirect(url: str, name: str) -> str:
    domains = ("release-assets.githubusercontent.com", "objects.githubusercontent.com")
    if (
        not any(url.startswith("https://" + domain + "/") for domain in domains)
        or "\\" in url
        or any(ord(c) <= 32 for c in url)
    ):
        raise ValueError(f"{name} 下载地址不属于受信任的 GitHub 发行服务。")
    return url


async def _download(
    client: aiohttp.ClientSession,
    choice: dict,
    target: Path,
    offset: int,
    progress: Progress,
    created: list[Path],
) -> None:
    name = target.name
    if name == QQ:
        url = {"tencent": QQ_TENCENT, "archive": QQ_ARCHIVE}[choice["qq_source"]]
    else:
        repo = {"official": OFFICIAL, "archive": ARCHIVE, "recovery": RECOVERY}[choice["source"]]
        url = _url(repo, choice["version"], name)
    expected = choice["sizes"][name]
    for _ in range(4):
        async with client.get(url, allow_redirects=False) as response:
            if response.status in (301, 302, 303, 307, 308) and url != QQ_TENCENT:
                url = _redirect(response.headers.get("Location", ""), name)
                continue
            if response.status != 200:
                raise RuntimeError(f"{name} 下载失败（HTTP {response.status}），请重新检查版本。")
            if response.content_length not in (None, expected):
                raise ValueError(f"{name} 的大小与发布记录不符。")
            digest = hashlib.sha256()
            received = 0
            with target.open("xb") as stream:
                created.append(target)
                async for chunk in response.content.iter_chunked(CHUNK):
                    received += len(chunk)
                    if received > expected:
                        raise ValueError(f"{name} 超过发布记录中的大小。")
                    digest.update(chunk)
                    stream.write(chunk)
                    if received < expected:
                        progress(offset + received, choice["size"])
            if received != expected or digest.hexdigest() != choice["digests"][name]:
                raise ValueError(f"{name} 未通过 SHA-256 校验，请重新下载。")
            progress(offset + received, choice["size"])
            return
    raise ValueError(f"{name} 重定向过多，请稍后再试。")


async def obtain(choice: dict, dest: Path, progress: Progress) -> Path:
    """Always download all three files into an empty caller-owned staging directory."""
    _validate(choice)
    if dest.is_symlink() or dest.is_junction() or not dest.is_dir() or any(dest.iterdir()):
        raise ValueError("下载需要新建的空临时目录。")
    return await _fetch_into(choice, dest, progress)


def _verify_uploaded_qq(dest: Path) -> None:
    if dest.is_symlink() or dest.is_junction() or not dest.is_dir():
        raise ValueError("请选择有效的 QQ.exe 上传目录。")
    if [entry.name for entry in dest.iterdir()] != [QQ]:
        raise ValueError("备用下载目录中只能有你提供的 QQ.exe。")
    qq = dest / QQ
    if qq.is_symlink() or not qq.is_file() or qq.stat().st_size != QQ_SIZE:
        raise ValueError(f"请提供 QQ {QQ_VERSION} x64 完整安装包 QQ.exe。")
    with qq.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != QQ_SHA256:
            raise ValueError("QQ.exe 未通过 SHA-256 校验，已取消备用下载。")


async def obtain_recovery(choice: dict, dest: Path, progress: Progress) -> Path:
    """Accept only the pinned manifest; never fetch QQ or use a URL from the caller."""
    fixed = recovery_choice()
    if choice != fixed:
        raise ValueError("备用归档版本或校验信息不匹配，请刷新后重新选择。")
    try:
        await asyncio.to_thread(_verify_uploaded_qq, dest)
    except OSError:
        raise ValueError("无法读取上传的 QQ.exe，请重新上传。") from None
    return await _fetch_into(fixed, dest, progress)


async def _fetch_into(choice: dict, dest: Path, progress: Progress) -> Path:
    recovery = choice["source"] == "recovery"
    names = (SHELL, LAUNCHER) if recovery else NAMES
    offset = QQ_SIZE if recovery else 0
    created: list[Path] = []
    complete = False
    name = SHELL
    try:
        progress(offset, choice["size"])
        async with (
            asyncio.timeout(DOWNLOAD_LIMIT),
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=720, sock_connect=15, sock_read=45),
                headers=HEADERS,
                auto_decompress=False,
            ) as client,
        ):
            for name in names:
                await _download(client, choice, dest / name, offset, progress, created)
                offset += choice["sizes"][name]
        complete = True
        return dest
    except TimeoutError:
        raise RuntimeError(f"{name} 下载超时，请检查网络后重试。") from None
    except aiohttp.ClientError:
        raise RuntimeError(f"{name} 下载中断，请检查网络后重试。") from None
    except OSError:
        raise RuntimeError(f"{name} 写入失败，请检查磁盘空间及目录权限。") from None
    finally:
        if not complete:
            for path in created:
                path.unlink(missing_ok=True)
