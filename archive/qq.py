"""QQ / NapCat archive adapter. Persist metadata only, resolve media on demand."""

import asyncio
import base64
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import aiohttp
from yarl import URL
import filetype


class _Room(NamedTuple):
    platform: str
    bot: str
    kind: str
    peer: str


def _id(value, *, message=False):
    value = str(value)
    if not re.fullmatch(r"-?[1-9][0-9]{0,18}" if message else r"[1-9][0-9]{0,18}", value):
        raise ValueError("无效的 QQ 编号")
    return value


def _verify(room, raw, mid=None):
    if (not isinstance(raw, dict) or raw.get("message_type") != room.kind
            or raw.get("post_type", "message") not in ("message", "message_sent")):
        raise ValueError("消息类型无法确认")
    if _id(raw.get("self_id")) != room.bot:
        raise ValueError("机器人不匹配")
    actual = _id(raw.get("message_id"), message=True)
    if mid is not None and actual != _id(mid, message=True):
        raise ValueError("消息编号不匹配")
    sender = _id(raw.get("user_id"))
    if raw.get("post_type") == "message_sent" and sender != room.bot:
        raise ValueError("自发消息的发送者不匹配")
    profile = raw.get("sender") or {}
    if not isinstance(profile, dict) or _id(profile.get("user_id", sender)) != sender:
        raise ValueError("发送者不匹配")
    if room.kind == "group":
        if _id(raw.get("group_id")) != room.peer:
            raise ValueError("群号不匹配")
    else:
        if raw.get("group_id") or raw.get("sub_type") in ("group", "group_temp"):
            raise ValueError("临时群私聊无法确认归属")
        target = str(raw.get("target_id", ""))
        # A self-sent private message without a recipient has no verifiable peer.
        if sender == room.bot:
            if target != room.peer:
                raise ValueError("收件人不匹配")
        elif sender != room.peer or (target and target != room.bot):
            raise ValueError("私聊不匹配")
    return raw


def _room(event):
    if event.get_platform_name() != "aiocqhttp":
        raise ValueError("仅限 QQ 消息")
    platform = event.get_platform_id()
    if not isinstance(platform, str) or not platform.strip():
        raise ValueError("无法确定平台实例")
    bot = _id(event.get_self_id())
    sender = _id(event.get_sender_id())
    group = event.get_group_id()
    msg_type = event.get_message_type()
    expected = "GroupMessage" if group else "FriendMessage"
    if getattr(msg_type, "value", msg_type) != expected:
        raise ValueError("会话类型不匹配")
    room = _Room(platform, bot, "group" if group else "private", _id(group) if group else sender)
    session = getattr(event, "session", None)
    if session is not None:
        session_type = getattr(session.message_type, "value", session.message_type)
        sessions = {room.peer, f"{sender}_{room.peer}"} if group else {room.peer}
        if session.platform_id != platform or session_type != expected or str(session.session_id) not in sessions:
            raise ValueError("会话不匹配")
    raw = event.message_obj.raw_message
    _verify(room, raw, _id(event.message_obj.message_id, message=True))
    if str(raw["user_id"]) != sender:
        raise ValueError("当前发送者不匹配")
    return room


def scope_of(event) -> str | None:
    try:
        return hashlib.sha256(json.dumps(_room(event)).encode()).hexdigest()
    except (AttributeError, TypeError, ValueError):
        return None


def group_of(event, scope):
    """The adapter owns identity. No supplied or cached group is accepted."""
    if not scope or scope_of(event) != scope:
        raise PermissionError()
    room = _room(event)
    if room.kind != "group":
        raise PermissionError()
    return {"self_id": room.bot, "group_id": room.peer}


def _filename(kind, data):
    name = data.get("file_name") or data.get("name") or data.get("file")
    if not isinstance(name, str) or "://" in name or name.lower().startswith(("base64:", "data:")):
        return kind
    name = re.split(r"[/\\]", name)[-1].split("?")[0].split("#")[0]
    return re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" .")[:160] or kind


def _parts(chain, depth=0):
    if depth > 5 or not isinstance(chain, list):
        return
    for segment in chain:
        if not isinstance(segment, dict) or not isinstance(segment.get("data"), dict):
            continue
        kind, data = segment.get("type"), segment["data"]
        if kind in ("forward", "node"):
            # Only embedded content is part of this message. Never follow a
            # forwarded message ID, sender, reply, file handle or local path.
            yield "text", {"text": "\n[合并转发]\n"}, True
            nested = data.get("content") or data.get("message") or []
            if isinstance(nested, list):
                for node in nested:
                    if isinstance(node, dict):
                        yield from _parts(node.get("message", [node]), depth + 1)
            yield "text", {"text": "\n"}, True
        else:
            yield kind, data, bool(depth)


def _parse(raw):
    text, files, reply = [], [], ""
    if not isinstance(raw.get("message"), list):
        raise ValueError("需要 OneBot 消息段数组")
    for kind, data, forwarded in _parts(raw["message"]):
        if kind in ("text", "markdown"):
            content = data.get("text") or data.get("content")
            if isinstance(content, str):
                text.append(content)
        elif kind == "at" and re.fullmatch(r"all|[0-9]+", str(data.get("qq"))):
            text.append(f"@{data['qq']} ")
        elif kind == "reply" and not forwarded and not reply:
            if re.fullmatch(r"-?[1-9][0-9]{0,18}", str(data.get("id"))):
                reply = str(data["id"])
        elif kind in ("image", "video", "record", "file"):
            files.append(({"kind": kind, "name": _filename(kind, data)}, data, forwarded))
    profile = raw.get("sender") or {}
    try:
        ts = int(raw.get("time") or 0)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("QQ 消息时间无效") from None
    msg = {
        "mid": str(raw["message_id"]),
        "ts": ts // 1000 if ts >= 10**12 else ts,
        "sender": str(raw["user_id"]),
        "nick": str(profile.get("card") or profile.get("nickname") or "")[:128],
        "text": "".join(text).strip(),
        "reply": reply,
        "attachments": [entry[0] for entry in files],
    }
    # NapCat's message_seq may be a OneBot short ID. Only real_seq identifies
    # the QQNT group sequence shared with the optional history extension.
    real_seq = str(raw.get("real_seq", ""))
    if raw["message_type"] == "group" and re.fullmatch(r"[1-9][0-9]{0,18}", real_seq):
        msg["real_seq"] = real_seq
    return msg, files


def messages(event) -> list[dict]:
    if not scope_of(event):
        return []
    raw = event.message_obj.raw_message
    current = _parse(raw)[0]
    result = []
    # AstrBot's Reply.chain does not preserve the original room or robot.
    # An optional complete reply envelope must pass the same checks as get_msg.
    if current["reply"] and isinstance(raw.get("reply"), dict):
        try:
            result.append(_parse(_verify(_room(event), raw["reply"], current["reply"]))[0])
        except (ValueError, TypeError):
            pass
    return [*result, current]


async def _call(event, room, action, **kwargs):
    try:
        result = await asyncio.wait_for(
            event.bot.call_action(action=action, self_id=int(room.bot), **kwargs), 30,
        )
    except Exception:
        raise LookupError("QQ 接口暂不可用或消息已失效") from None
    if not isinstance(result, dict):
        raise LookupError("QQ 未返回有效数据")
    return result


async def _lookup(event, room, mid):
    mid = _id(mid, message=True)
    raw = await _call(event, room, "get_msg", message_id=int(mid))
    try:
        return _verify(room, raw, mid)
    except ValueError:
        raise LookupError("本会话无此消息") from None


async def lookup(event, mid: str) -> dict:
    return _parse(await _lookup(event, _room(event), mid))[0]


async def history(event, before: str = "", limit: int = 30) -> list[dict]:
    room = _room(event)
    params = dict(message_seq=_id(before, message=True) if before else "0",
                  count=max(1, min(100, int(limit))), reverse_order=False,
                  parse_mult_msg=True, disable_get_url=True)
    if room.kind == "group":
        result = await _call(event, room, "get_group_msg_history", group_id=room.peer, **params)
    else:
        result = await _call(event, room, "get_friend_msg_history", user_id=room.peer, **params)
    found = []
    for raw in result.get("messages") or []:
        try:
            msg = _parse(_verify(room, raw))[0]
        except (ValueError, TypeError, OverflowError):
            continue
        if msg["mid"] != str(before):
            found.append(msg)
    return found[-params["count"]:]


SIZE_LIMIT_ERROR = "附件超出本次读取上限"


def _check_size(size, limit):
    try:
        size = int(size or 0)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("QQ 附件大小无效") from None
    if size > limit or limit <= 0:
        raise ValueError(SIZE_LIMIT_ERROR)


def media_kind(info):
    if info["kind"] == "file" and Path(info["name"]).suffix.lower() in {
        ".mp4", ".m4v", ".webm", ".mov", ".avi", ".mpeg", ".mpg", ".mkv"
    }:
        return "video"
    return info["kind"]


def validate_original(info, content, *, size=0, md5=""):
    if (size and size != len(content)) or (
        md5 and hashlib.md5(content, usedforsecurity=False).hexdigest() != md5
    ):
        raise ValueError("原件与 QQ 提供的字节数或摘要不符。")
    kind = media_kind(info)
    if kind in ("video", "image"):
        try:
            mime = filetype.guess_mime(content[:8192])
        except (ValueError, IndexError):
            mime = None
        if mime and not mime.startswith(kind + "/"):
            raise ValueError("附件内容与声明的媒体类型不符，不能用预览代替原件。")
    return content


def _base64(value, limit):
    if len(value) > 4 * ((limit + 2) // 3):
        raise ValueError(SIZE_LIMIT_ERROR)
    try:
        content = base64.b64decode(value, validate=True)
    except ValueError:
        raise LookupError("附件编码无效") from None
    _check_size(len(content), limit)
    if not content:
        raise LookupError("附件为空")
    return content


def _media_url(value):
    # Restrict the actual host parsed by aiohttp, including redirects.
    try:
        url = URL(value, encoded=True)
        host = (url.raw_host or "").lower()
        if (url.scheme not in {"http", "https"} or url.user is not None
                or not url.is_default_port() or "\\" in value
                or not re.fullmatch(r"[a-z0-9.-]+", host)
                or not (host in {"multimedia.nt.qq.com.cn", "multimedia.nt.qq.com",
                                 "grouptalk.c2c.qq.com"}
                        or host.endswith((".qpic.cn", ".qlogo.cn", ".tc.qq.com", ".ftn.qq.com",
                                          ".ftn.qq.com.cn", ".qqmail.com", ".gtimg.cn")))):
            raise ValueError()
        return url.with_scheme("https").with_port(None)
    except (ValueError, TypeError, UnicodeError):
        raise LookupError("不支持的 QQ 媒体来源") from None


async def _download(value, limit):
    _check_size(0, limit)
    url = _media_url(value)
    try:
        timeout = aiohttp.ClientTimeout(total=90, sock_connect=10)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False, auto_decompress=False,
                                         headers={"Accept-Encoding": "identity"}, cookie_jar=aiohttp.DummyCookieJar()) as client:
            for _ in range(3):
                async with client.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        url = _media_url(str(url.join(URL(response.headers["Location"], encoded=True))))
                        continue
                    if (response.status != 200 or response.content_type == "text/html"
                            or response.headers.get("Content-Encoding", "identity") != "identity"):
                        break
                    _check_size(response.content_length, limit)
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        _check_size(len(data) + len(chunk), limit)
                        data.extend(chunk)
                    if data:
                        return bytes(data)
                    break
    except (aiohttp.ClientError, OSError, KeyError, asyncio.TimeoutError):
        pass
    raise LookupError("QQ 媒体链接失效或无法下载")


def _local_bytes(path: Path, limit: int):
    try:
        if path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1:
            _check_size(path.stat().st_size, limit)
            with path.open("rb") as src:
                data = src.read(limit + 1)
            _check_size(len(data), limit)
            if data:
                return data
    except (OSError, RuntimeError):
        pass
    raise LookupError("QQ 本地缓存不可用")


def _documents():
    """Use this Windows user's actual Documents drive, excluding UNC paths."""
    if os.name != "nt":
        return None
    import winreg
    try:
        key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, _ = winreg.QueryValueEx(handle, "Personal")
        if isinstance(value, str):
            path = Path(os.path.expandvars(value))
            if path.is_absolute() and re.fullmatch(r"[A-Za-z]:", path.drive) and ".." not in path.parts:
                return path
    except (OSError, ValueError):
        pass
    return None


def _voice_original(bot, handle, limit, timestamp=0):
    # Only a verified, direct OneBot record may reach this lookup. No directory
    # walk, arbitrary filename, or group-independent NapCat file-name search.
    if not re.fullmatch("[1-9][0-9]{0,18}", bot) or not re.fullmatch(r"[0-9a-f]{32}\.amr", handle, re.I):
        return None
    docs = _documents()
    if docs is None:
        return None
    base = docs / "Tencent Files" / bot / "nt_qq" / "nt_data" / "Ptt"
    locations = [base]
    if timestamp:
        try:
            month = base / datetime.fromtimestamp(timestamp).strftime("%Y-%m")
            locations = [month / "Ori", month, base]
        except (OSError, OverflowError, ValueError):
            pass
    for folder in locations:
        try:
            data = _local_bytes(folder / handle, limit)
            if hashlib.md5(data, usedforsecurity=False).hexdigest() == handle[:32].lower():
                return data
        except LookupError:
            pass
    return None


def _cached(value, bot, limit):
    # Do not accept file://, UNC, portable arbitrary paths or the launcher CWD.
    if not value or value.startswith(("\\", "//")) or ":" in value[2:] or "\0" in value:
        raise LookupError("无法使用 QQ 本地缓存")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise LookupError("无法使用 QQ 本地缓存")
    for parent in (Path.home(), Path.home() / "OneDrive"):
        root = parent / "Documents" / "Tencent Files" / bot / "nt_qq" / "nt_data"
        if not path.is_relative_to(root):
            continue
        parts = path.relative_to(root).parts
        if len(parts) < 2 or parts[0].lower() not in {"pic", "video", "ptt", "file", "voice"}:
            continue
        return _local_bytes(path, limit)
    raise LookupError("QQ 本地缓存不可用")


async def _read(room, meta, data, forwarded, limit):
    _check_size(data.get("file_size"), limit)
    for field in ("url", "file", "path"):
        value = data.get(field)
        if not isinstance(value, str) or not value:
            continue
        try:
            if value.startswith("base64://"):
                return _base64(value[9:], limit)
            if value.startswith(("https://", "http://")):
                return await _download(value, limit)
            if not forwarded and field != "file" and Path(value).name == meta["name"]:
                return await asyncio.to_thread(_cached, value, room.bot, limit)
        except LookupError:
            pass
    raise LookupError("附件未提供有效原件")


async def _resolve(event, room, meta, data, forwarded, limit):
    content = await _retrieve(event, room, meta, data, forwarded, limit)
    return _validate_download(meta, data, content)


def _validate_download(meta, data, content):
    digest = data.get("file_md5") or data.get("md5") or ""
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", digest):
        digest = ""
    return validate_original(meta, content, size=int(data.get("file_size") or 0), md5=digest.lower())


async def _retrieve(event, room, meta, data, forwarded, limit):
    voice = data.get("file")
    direct_voice = (not forwarded and meta["kind"] == "record"
                    and isinstance(voice, str) and voice == meta["name"])
    if direct_voice:
        _check_size(data.get("file_size"), limit)
        local = await asyncio.to_thread(_voice_original, room.bot, voice, limit, meta.get("ts"))
        if local is not None:
            return local
    try:
        return await _read(room, meta, data, forwarded, limit)
    except LookupError:
        if forwarded:
            raise
    fid = data.get("file_id")
    if (meta["kind"] == "file" and isinstance(fid, str)
            and re.fullmatch(r"/?[a-zA-Z0-9_.+=-]{1,512}", fid) and ".." not in fid):
        if room.kind == "group":
            result = await _call(event, room, "get_group_file_url", group_id=room.peer, file_id=fid)
        else:
            result = await _call(event, room, "get_private_file_url", file_id=fid)
        return await _download(result.get("url"), limit)
    # get_file can fall back to searching *all chats* by filename. Only accept
    # content-addressed QQ media whose returned bytes prove they match.
    handle = data.get("file")
    if (meta["kind"] != "file" and isinstance(handle, str)
            and re.fullmatch(r"[a-fA-F0-9]{32}\.[a-zA-Z0-9]{1,10}", handle)):
        result = await _call(event, room, "get_file", file=handle)
        _check_size(result.get("file_size"), limit)
        if result.get("base64"):
            content = _base64(result["base64"], limit)
        else:
            if direct_voice:
                # get_file may just have materialized the original in Ptt.
                local = await asyncio.to_thread(_voice_original, room.bot, voice, limit, meta.get("ts"))
                if local is not None:
                    return local
            content = await _read(room, meta, {**result, "path": result.get("file")}, False, limit)
        if hashlib.md5(content, usedforsecurity=False).hexdigest() == handle[:32].lower():
            return content
    raise LookupError("QQ 原件已失效或无法安全确认来源")


def _select(raw, info):
    msg, files = _parse(raw)
    index = info["index"]
    if type(index) is not int or not 0 <= index < len(files):
        raise ValueError("附件序号不匹配")
    meta, data, forwarded = files[index]
    if (meta["kind"] != info["kind"] or meta["name"] != info["name"]
            or (info.get("ts") and msg["ts"] and info["ts"] != msg["ts"])
            or (info.get("real_seq") and msg.get("real_seq") and
                str(info["real_seq"]) != str(msg["real_seq"]))
            or (info.get("sender") and msg["sender"] != str(info["sender"]))):
        raise ValueError("附件与原消息不匹配")
    return {**meta, "ts": msg["ts"]}, data, forwarded


async def late_voice(event, info, limit):
    """Recheck a single direct, content-addressed record, without network access."""
    room = _room(event)
    if info["kind"] != "record" or str(event.message_obj.message_id) != info["mid"]:
        raise LookupError("仅支持当前直接语音")
    meta, data, forwarded = _select(event.message_obj.raw_message, info)
    handle = meta["name"]
    if forwarded or data.get("file") != handle or not re.fullmatch(r"[0-9a-f]{32}\.amr", handle, re.I):
        raise LookupError("缺少可核验的语音句柄")
    _check_size(data.get("file_size"), limit)
    content = await asyncio.to_thread(_voice_original, room.bot, handle, limit, meta["ts"])
    return _validate_download(meta, data, content) if content is not None else None


async def fetch(event, info: dict, max_bytes: int) -> bytes:
    """Resolve only a scoped QQ message and ordinal. No caller-supplied locator."""
    room = _room(event)
    mid = _id(info["mid"], message=True)
    _check_size(0, max_bytes)
    if mid == str(event.message_obj.message_id):
        selected = _select(event.message_obj.raw_message, info)
        try:
            return await _resolve(event, room, *selected, max_bytes)
        except LookupError:
            pass  # Ask NapCat to refresh once.
    raw = await _lookup(event, room, mid)
    return await _resolve(event, room, *_select(raw, info), max_bytes)


async def avatar(event, user_id: str = "", max_bytes: int = 4 * 1024 * 1024) -> bytes:
    room = _room(event)
    if room.kind == "group" and not user_id:
        url = f"https://p.qlogo.cn/gh/{room.peer}/{room.peer}/640/"
    else:
        user = _id(user_id or room.peer)
        if room.kind == "group":
            member = await _call(event, room, "get_group_member_info", group_id=room.peer,
                                 user_id=user, no_cache=True)
            if str(member.get("group_id")) != room.peer or str(member.get("user_id")) != user:
                raise ValueError("无法核实当前群成员")
        elif user != room.peer:
            raise ValueError("仅可查询当前私聊对方")
        url = f"https://q1.qlogo.cn/g?b=qq&nk={user}&s=640"
    return await _download(url, max_bytes)



async def send(event, ctx, parts, names) -> str:
    """Use the current OneBot event so the adapter preserves the receiving bot."""
    from aiocqhttp import Event
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import File, Image, Record, Video
    from astrbot.core.astr_agent_runtime.tools.output import prepare_tool_output
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
        AiocqhttpMessageEvent,
    )
    from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

    if (not isinstance(event, AiocqhttpMessageEvent) or ctx.context.event is not event
            or not isinstance(event.message_obj.raw_message, Event) or not scope_of(event)):
        raise PermissionError("无法核实当前 QQ 会话。")
    room = _room(event)
    bot = event.bot
    media = {"image": Image, "record": Record, "video": Video}
    try:
        root = Path(get_astrbot_temp_path())
        components = []
        for part, name in zip(parts, names, strict=True):
            path = Path(part["path"])
            if (path.parent != root or not path.name.startswith("qq-") or ":" in path.name
                    or path.resolve(strict=True) != path or not path.is_file()
                    or path.stat().st_nlink != 1):
                raise ValueError()
            if part["type"] == "file":
                label = _filename("file", {"name": name})
                components.append(File(name=label, file=str(path)))
            else:
                components.append(media[part["type"]].fromFileSystem(path=str(path)))
        if not components:
            raise ValueError()
        chain = MessageChain(chain=components)
        if not prepare_tool_output(ctx.context, chain, target_umo=event.unified_msg_origin):
            return "附件已交给调用方处理，未直接发送到 QQ。"
    except Exception:
        raise ValueError("当前会话无法提交附件，未发送到 QQ。") from None
    try:
        clients = getattr(bot, "_wsr_api_clients", None)
        if (event.bot is not bot or not isinstance(event.message_obj.raw_message, Event)
                or _room(event) != room
                or (isinstance(clients, dict) and room.bot not in clients)):
            raise ValueError()
        await event.send(chain)
    except Exception:
        # The adapter can send files separately. Retrying could duplicate them.
        raise ValueError("QQ 未确认全部附件已发送，请核对后再试。") from None
    return f"已向当前 QQ 会话提交 {len(components)} 个附件。"
