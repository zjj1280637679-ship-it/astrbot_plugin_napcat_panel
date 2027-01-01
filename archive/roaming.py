"""Optional QQNT group history. The current event binds the account and group."""
import asyncio
import os
import re
import stat
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import qq

_ZONE = timezone(timedelta(hours=8))
KINDS = ("all", "video", "image", "file", "text")
_ERRORS = {
    "timeout": "QQ 漫游查询超时，结果未知。",
    "busy": "QQ 正在处理另一项查询，请稍后再试。",
    "unsupported": "当前 QQ 客户端没有这个接口。",
    "invalid_request": "请检查日期、类型和分页参数。",
    "too_large": "原件超出读取上限。",
    "expired": "QQ 原件已过期。",
    "stale": "QQ 原生编号已变化，请重新按日查找这条消息。",
    "not_found": "QQ 找不到对应原件。",
    "download_failed": "QQ 没有提供可用原件，原因未确认。缩略图不能替代原件。",
    "checksum_mismatch": "QQ 原件校验失败。",
    "size_mismatch": "QQ 原件长度校验失败。",
    "invalid_media": "未能核实 QQ 原件。",
    "invalid_path": "未能核实 QQ 原件来源。",
    "not_ready": "NapCat 群历史扩展尚未就绪。",
    "unavailable": "NapCat 群历史扩展暂不可用，本地档案仍可查询。",
}


def _number(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ValueError("QQ 记录编号无效。")
    return value


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise ValueError("请用北京时间 YYYY-MM 或 YYYY-MM-DD。")


async def _request(owner, event, scope, route, **params):
    owner.check(event, scope)
    identity = qq.group_of(event, scope)
    result = await owner.native.request(route, {**params, **identity})
    if not isinstance(result, dict) or result.get("ok") is not True:
        code = result.get("error") if isinstance(result, dict) else ""
        if code in ("invalid_scope", "session_changed", "wrong_account", "unconfirmed_group"):
            raise PermissionError()
        raise ValueError(_ERRORS.get(code, "QQ 群历史请求未完成，无法确认结果。"))
    if any(result.get(k) != v for k, v in identity.items()):
        raise PermissionError()
    return result


def _message(raw, day, identity):
    if not isinstance(raw, dict) or any(raw.get(k, v) != v for k, v in identity.items()):
        raise PermissionError()
    ts = raw.get("time")
    if (type(ts) is not int or not 0 < ts < 10**10
            or datetime.fromtimestamp(ts, _ZONE).date().isoformat() != day):
        raise ValueError("原始消息超出所选日期。")
    seq = _number(raw.get("seq"))
    sender = raw.get("sender_id") or ""
    if sender:
        _number(sender)
    files = []
    for f in raw["attachments"]:
        index = f["index"]
        if (f["kind"] not in ("image", "video", "file", "record") or type(index) is not int
                or index < 0 or (files and index <= files[-1]["element"])):
            raise ValueError("QQ 附件下标无效。")
        size, md5 = f.get("size", 0), f.get("md5", "")
        if type(size) is not int or size < 0 or (md5 and not re.fullmatch(r"[a-f0-9]{32}", md5)):
            raise ValueError("QQ 原件校验信息无效。")
        files.append(dict(element=index, kind=f["kind"], name=qq._filename(f["kind"], f),
                          size=size, md5=md5))
    return dict(mid="nt:" + seq, real_seq=seq, nt_id=_number(raw.get("msg_id")), ts=ts,
                sender=sender, nick=str(raw.get("nick") or "")[:128],
                text=str(raw.get("text") or ""), attachments=files)


async def search(owner, event, scope, *, action, month="", date="", kind="all",
                 keyword="", sender_id="", before_seq="", limit=10):
    if action == "calendar":
        month = month or datetime.now(_ZONE).strftime("%Y-%m")
        _day(month + "-01")
        reply = await _request(owner, event, scope, "/calendar", month=month)
        owner.check(event, scope)
        days = reply.get("days")
        if not isinstance(days, list) or any(not _day(d).startswith(month + "-") for d in days):
            raise ValueError("QQ 日历返回的月份无效。")
        return {"month": month, "days": sorted(set(days)), "partial": bool(reply.get("partial")),
                "source": reply["source"] if reply.get("source") in ("local", "roam") else "unknown"}
    if action != "search" or kind not in KINDS or type(limit) is not int:
        raise ValueError("QQ 漫游查询参数无效。")
    query = dict(date=_day(date), kind=kind, limit=min(60, max(1, limit or 10)))
    if keyword:
        query["keyword"] = keyword
    if sender_id:
        query["sender_id"] = _number(sender_id)
    if before_seq:
        query["before_seq"] = _number(before_seq)
    reply = await _request(owner, event, scope, "/search", **query)
    owner.check(event, scope)
    identity = qq.group_of(event, scope)
    rows = reply.get("items")
    if not isinstance(rows, list) or len(rows) > query["limit"]:
        raise ValueError("QQ 群历史返回的记录数量异常。")
    # Validate the whole page before indexing any record.
    messages = [_message(m, date, identity) for m in rows]
    out = {"date": date, "messages": [], "partial": bool(reply.get("partial")),
           "more": bool(reply.get("more"))}
    if reply.get("source") in ("local", "roam", "sequence"):
        out["source"] = reply["source"]
    if out["more"]:
        out["next_before_seq"] = _number(reply.get("next_before_seq"))
    for message, raw in zip(messages, rows, strict=True):
        owner.check(event, scope)
        try:
            item = await asyncio.to_thread(owner.store.ingest, scope, message)
        except LookupError:
            continue  # Preserve explicit deletions.
        except ValueError:
            out["partial"] = True
            continue  # A mismatched native reference must not hide other rows.
        if type(raw.get("local_before")) is bool and type(reply.get("local_before")) is int:
            item["local_before"] = raw["local_before"]
        out["messages"].append(item)
    return out


def _consume(inbox, reply, ref, info, max_bytes):
    """Read and consume only a new, private, single-link file from the bridge."""
    path = Path(reply["path"])
    if (not path.is_absolute() or path.parent != inbox or str(path).startswith(("//", "\\"))
            or not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{1,12}", path.name)
            or inbox.is_symlink() or inbox.is_junction() or path.resolve(strict=True) != path):
        raise PermissionError()
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise PermissionError()
    try:
        if (any(reply.get(k) != v for k, v in ref.items()) or type(reply.get("index")) is not int
                or reply.get("kind") != info["kind"]
                or (info["mid"].startswith("nt:") and qq._filename(info["kind"], reply) != info["name"])):
            raise PermissionError()
        if type(reply.get("size")) is not int or reply["size"] != st.st_size or not st.st_size:
            raise ValueError("原件长度与 QQ 交付信息不一致。")
        qq._check_size(st.st_size, max_bytes)
        with path.open("rb") as stream:
            if not os.path.samestat(st, os.fstat(stream.fileno())):
                raise PermissionError()
            data = stream.read(st.st_size + 1)
            if len(data) != st.st_size:
                raise ValueError("读取时原件已更改。")
        return data
    finally:
        if os.path.samestat(st, path.lstat()):
            path.unlink()


async def original(owner, event, scope, info, ref):
    reply = await _request(owner, event, scope, "/original", **ref)
    inbox = reply.pop("_inbox", owner.store.root.parent / "native_inbox")
    data = await asyncio.to_thread(_consume, inbox, reply, ref, info, owner.max_bytes)
    owner.check(event, scope)
    return data
