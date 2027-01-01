"""Optional QQNT group history. The current event binds the account and group."""
import asyncio
import os
import re
import stat
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import qq
from .faults import Fault, LookupFault

_ZONE = timezone(timedelta(hours=8))
KINDS = ("all", "video", "image", "file", "text")
_ERRORS = {
    "timeout": "QQ 漫游查询超时，结果未知。",
    "busy": "QQ 正在处理另一项查询，请稍后再试。",
    "unsupported": "当前 QQ 客户端没有这个接口。",
    "invalid_request": "请检查日期、类型和分页参数。",
    "too_large": qq.SIZE_LIMIT_ERROR,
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
    "stopped": "QQ 群历史扩展已停止。",
    "native_error": "QQ 原生接口返回错误。",
    "invalid_reply": "QQ 原生回执格式或范围异常。",
    "unknown_error": "QQ 群历史请求未完成，原因未确认。",
}
_WARNINGS = frozenset(
    f"{method}_{code}"
    for method in ("queryMsgsWithFilterEx", "queryFirstRoamMsg", "getSingleMsg",
                   "getMsgsBySeqAndCount", "getMsgsIncludeSelf", "queryPicOrVideoMsgs")
    for code in ("unsupported", "native_error", "timeout", "invalid_reply")
)


def _number(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise Fault("invalid_number", "QQ 记录编号无效。")
    return value


def _day(value):
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise Fault("invalid_date", "请用北京时间 YYYY-MM 或 YYYY-MM-DD。")


async def _request(owner, event, scope, route, **params):
    owner.check(event, scope)
    identity = qq.group_of(event, scope)
    result = await owner.native.request(route, {**params, **identity})
    owner.check(event, scope)
    if qq.group_of(event, scope) != identity:
        raise PermissionError()
    if not isinstance(result, dict) or result.get("ok") is not True:
        code = result.get("error") if isinstance(result, dict) else "invalid_reply"
        if code in ("invalid_scope", "session_changed", "wrong_account", "unconfirmed_group"):
            raise PermissionError()
        if not isinstance(code, str) or code not in _ERRORS:
            code = "unknown_error"
        raise Fault(code, _ERRORS[code])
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
                 keyword="", sender_id="", before_seq="", limit=10, with_sequence=False):
    if action == "calendar":
        month = month or datetime.now(_ZONE).strftime("%Y-%m")
        _day(month + "-01")
        reply = await _request(owner, event, scope, "/calendar", month=month)
        owner.check(event, scope)
        days = reply.get("days")
        try:
            if not isinstance(days, list) or any(not _day(d).startswith(month + "-") for d in days):
                raise ValueError()
        except ValueError:
            raise Fault("invalid_reply", "QQ 日历返回的月份无效。") from None
        source = reply["source"] if reply.get("source") in ("local", "roam") else "unknown"
        result = dict(month=month, days=sorted(set(days)), source=source,
                      partial=source != "roam" or reply.get("partial") is not False)
        if result["partial"]:
            result["issues"] = ["calendar_" + ("partial" if source == "roam" else source)]
        return result
    if action != "search" or kind not in KINDS or type(limit) is not int:
        raise Fault("invalid_query", "QQ 漫游查询参数无效。")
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
        raise Fault("invalid_reply", "QQ 群历史返回的记录数量异常。")
    # Validate the whole page before indexing any record.
    try:
        messages = [_message(m, date, identity) for m in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Fault("invalid_reply", _ERRORS["invalid_reply"]) from None
    if with_sequence and before_seq and any(int(m["real_seq"]) >= int(before_seq) for m in messages):
        raise Fault("invalid_reply", "QQ 续页返回了上个游标之后的消息。")
    out = {"date": date, "messages": [], "partial": reply.get("partial") is not False,
           "more": bool(reply.get("more"))}
    if reply.get("source") in ("local", "roam", "sequence"):
        out["source"] = reply["source"]
    issues = set()
    if "source" not in out:
        issues.add("source_unknown")
    elif out["source"] == "local":
        issues.add("local_only")
    if out["partial"]:
        issues.add("native_partial")
    warnings = reply.get("warnings", [])
    if not isinstance(warnings, list):
        issues.add("invalid_warnings")
    else:
        for item in warnings:
            issues.add(item if isinstance(item, str) and item in _WARNINGS else "unknown_warning")
    if out["more"]:
        try:
            out["next_before_seq"] = _number(reply.get("next_before_seq"))
        except ValueError:
            raise Fault("invalid_reply", "QQ 未提供有效续页游标。") from None
        if before_seq and int(out["next_before_seq"]) >= int(before_seq):
            raise Fault("invalid_reply", "QQ 返回的翻页游标未前移，无法继续此页。")
    for message, raw in zip(messages, rows, strict=True):
        owner.check(event, scope)
        try:
            item = await asyncio.to_thread(owner.store.ingest, scope, message)
        except LookupError:
            issues.add("deleted_excluded")
            continue  # Preserve explicit deletions.
        except ValueError:
            issues.add("invalid_excluded")
            continue  # A mismatched native reference must not hide other rows.
        if with_sequence:
            item["real_seq"] = message["real_seq"]
        if type(raw.get("local_before")) is bool and type(reply.get("local_before")) is int:
            item["local_before"] = raw["local_before"]
        out["messages"].append(item)
    if issues:
        out.update(partial=True, issues=sorted(issues))
    return out


def _consume(inbox, reply, ref, info, max_bytes):
    """Read and consume only a new, private, single-link file from the bridge."""
    if not isinstance(reply.get("path"), (str, Path)):
        raise Fault("invalid_reply", "QQ 原件回执缺少有效交付路径。")
    path = Path(reply["path"])
    if (not path.is_absolute() or path.parent != inbox or str(path).startswith(("//", "\\"))
            or not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]{1,12}", path.name)
            or inbox.is_symlink() or inbox.is_junction() or path.resolve(strict=True) != path):
        raise Fault("invalid_path", _ERRORS["invalid_path"])
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Fault("invalid_path", _ERRORS["invalid_path"])
    try:
        if (any(reply.get(k) != v for k, v in ref.items()) or type(reply.get("index")) is not int
                or reply.get("kind") != info["kind"]
                or (info["mid"].startswith("nt:") and qq._filename(info["kind"], reply) != info["name"])):
            raise Fault("attachment_mismatch", "原件回执与所选 QQ 消息或附件不符，已停止交付。")
        if type(reply.get("size")) is not int or reply["size"] != st.st_size or not st.st_size:
            raise Fault("size_mismatch", "原件长度与 QQ 交付信息不一致。")
        qq._check_size(st.st_size, max_bytes)
        with path.open("rb") as stream:
            if not os.path.samestat(st, os.fstat(stream.fileno())):
                raise Fault("handoff_changed", "交付文件已更换，未读取原件。")
            data = stream.read(st.st_size + 1)
            if len(data) != st.st_size:
                raise Fault("handoff_changed", "读取时原件已更改。")
        return data
    finally:
        if os.path.samestat(st, path.lstat()):
            path.unlink()


async def original(owner, event, scope, info, ref):
    reply = await _request(owner, event, scope, "/original", **ref)
    inbox = reply.pop("_inbox", owner.store.root.parent / "native_inbox")
    try:
        data = await asyncio.to_thread(_consume, inbox, reply, ref, info, owner.max_bytes)
    except FileNotFoundError:
        raise LookupFault("handoff_missing", "QQ 交付文件已不可用，未完成取件。") from None
    except PermissionError:
        raise Fault("handoff_denied", "本机拒绝访问 QQ 交付文件。") from None
    except OSError:
        raise LookupFault("handoff_io_error", "本机未完成 QQ 交付文件读写。") from None
    owner.check(event, scope)
    return data
