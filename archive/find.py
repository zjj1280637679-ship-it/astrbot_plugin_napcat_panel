"""Small, room-bound views of the archive and optional QQ history pages."""
import asyncio
from calendar import monthrange
from datetime import datetime

from . import qq, qq_range, roaming
from .faults import Fault

SOURCES = ("local", "qq", "auto", "calendar")
KINDS = (*roaming.KINDS, "record")
FIELDS = ("id", "time", "ts", "sender", "nick", "text", "attachments", "note", "local_before",
          "delta_seconds", "delta_seq", "truncated", "attachments_omitted", "keyword_visible")


def state(info):
    """Index status only. Search never opens or downloads a blob."""
    if not info.get("saved"):
        return "indexed"
    return "cached" if info.get("cached") else "pinned"


def _excerpt(text, keyword, size=200):
    if len(text) <= size:
        return text
    hit = text.lower().find(keyword.lower())
    start = max(0, min(hit - size // 4, len(text) - size))
    return ("…" if start else "") + text[start:start + size] + ("…" if start + size < len(text) else "")


def _note(item, keyword):
    for key, note in item.get("notes", {}).items():
        text = key + " · " + note["value"]
        if keyword.lower() in text.lower():
            return {"note": _excerpt(text, keyword, 100), "note_truncated": len(text) > 100}
    return {}


def _matches(item, kind):
    return item["kind"] == kind or qq.media_kind(item) == kind


def _has(message, kind):
    if kind == "text":
        return bool(message["text"].strip())
    return kind == "all" or any(_matches(a, kind) for a in message["attachments"])


def summary(msg, keyword="", kind="all"):
    result = {k: msg[k] for k in ("id", "ts", "sender", "nick", "local_before") if k in msg}
    if stamp := _timestamp(msg["ts"]):
        result["time"] = stamp
    result["text"] = _excerpt(msg["text"], keyword)
    if len(msg["text"]) > 200:
        result["truncated"] = True
    result.update(_note(msg, keyword))
    files = msg["attachments"]
    if kind not in ("all", "text"):
        files = [a for a in files if _matches(a, kind)]
    if keyword and len(files) > 8:
        files = sorted(files, key=lambda a: not (keyword.lower() in a["name"].lower() or _note(a, keyword)))
    for a in files[:8]:
        item = dict(id=a["id"], kind=a["kind"], name=a["name"], state=state(a), **_note(a, keyword))
        media = qq.media_kind(a)
        if media != a["kind"]:
            item["media_kind"] = media
        result.setdefault("attachments", []).append(item)
    shown = len(result.get("attachments", []))
    if shown < len(msg["attachments"]):
        result["attachments_omitted"] = len(msg["attachments"]) - shown
    # QQ may search the full message but only supply its first 800 UTF-16 units.
    if (keyword and result.get("truncated") and keyword.lower() not in result["text"].lower()
            and "note" not in result and not any(keyword.lower() in a["name"].lower() or "note" in a
                                                 for a in result.get("attachments", []))):
        result["keyword_visible"] = False
    return result


def _bounds(day, start=0, end=0):
    if not day:
        return start, end
    first = int(datetime.fromisoformat(day).replace(tzinfo=roaming._ZONE).timestamp())
    lower, upper = max(start, first), min(end or first + 86399, first + 86399)
    if lower > upper:
        raise Fault("invalid_query", "起止时间与北京时间日期没有交集。")
    return lower, upper


def _window(store, scope, around, kind, radius):
    rows = store.around(scope, around, radius, with_sequence=True)
    anchor = next(m for m in rows if m["id"] == around or any(a["id"] == around for a in m["attachments"]))
    if not 0 < anchor["ts"] < 10**10:
        raise Fault("invalid_query", "锚点没有可用的消息时间。")
    day = datetime.fromtimestamp(anchor["ts"], roaming._ZONE).date().isoformat()
    first, last = _bounds(day)
    rows = [m for m in rows if first <= m["ts"] <= last]
    if around.startswith("a_") and len(anchor["attachments"]) > 8:
        anchor["attachments"].sort(key=lambda a: a["id"] != around)
    left = rows.index(anchor)
    right = len(rows) - left - 1
    seq = int(anchor["real_seq"] or 0)
    messages = []
    continuous = left == right == radius and bool(seq)
    for i, row in enumerate(rows):
        delta = int(row["real_seq"]) - seq if seq and row["real_seq"] else None
        continuous &= delta == i - left
        if row is not anchor and not _has(row, kind):
            continue
        item = summary(row, kind="all" if row is anchor else kind)
        item["delta_seconds"] = row["ts"] - anchor["ts"]
        if delta is not None:
            item["delta_seq"] = delta
        messages.append(item)
    coverage = f"同日已收录消息，筛选前有前 {left} 后 {right} 条。保留锚点，类型只筛附近消息。"
    if not continuous:
        coverage += "范围不足或群序号不连续、未知，不保证相邻。"
    return dict(source="local", date=day, anchor=anchor["id"], messages=messages, coverage=coverage,
                partial=not continuous), seq


def _interval(date, date_from, date_to, start, end):
    if date:
        if date_from or date_to:
            raise Fault("conflicting_dates", "单日用 date，区间用 date_from 和 date_to，二者选一。")
        date_from = date_to = date
    if date_from:
        start = max(start, _bounds(roaming._day(date_from))[0])
    if date_to:
        close = _bounds(roaming._day(date_to))[1]
        end = min(end or close, close)
    if not (0 <= start < 10**10 and 0 <= end < 10**10 and (not end or start <= end)):
        raise Fault("invalid_time_range", "请核对起止顺序和北京时间范围，Unix 秒与日期取交集。")
    return start, end


def _project(row, fields):
    if not fields:
        return row
    selected = {k: v for k, v in row.items() if k == "id" or k in fields}
    if "attachments" in selected and "note" not in fields:
        selected["attachments"] = [
            {k: v for k, v in a.items() if k not in ("note", "note_truncated")}
            for a in selected["attachments"]
        ]
    return selected


def _remote_error(event, owner, sender, kind, keyword):
    if kind not in roaming.KINDS or (sender and not sender.isdigit()):
        return "QQ 群历史按发言人 QQ 号筛选，昵称和语音可在本地查。"
    if "\0" in keyword or len(keyword.encode("utf-16-le")) > 256:
        return "QQ 关键词限 128 个 UTF-16 单位且不能含空字符。"
    if not event.get_group_id() or not owner.native.available():
        return "当前会话的 QQ 群历史扩展不可用。"
    return ""


async def _nearby(owner, event, scope, source, around, kind, radius, date):
    window = owner.store, scope, around, kind, min(15, max(1, radius or 4))
    result, seq = await asyncio.to_thread(_window, *window)
    if date and date != result["date"]:
        raise Fault("invalid_query", "日期与锚点的北京时间不符。")
    if source == "local" or (source == "auto" and not result["partial"] and len(result["messages"]) > 1):
        return result
    before = str(seq + window[-1] + 1) if 0 < seq < 2**32 - window[-1] - 1 else ""
    try:
        reason = _remote_error(event, owner, "", kind, "")
        if reason:
            raise Fault("unavailable" if not owner.native.available() else "unsupported_filter", reason)
        page = await roaming.search(owner, event, scope, action="search", date=result["date"],
                                    kind=kind, before_seq=before, limit=2 * window[-1] + 1 if before else 60)
    except ValueError as e:
        if source == "qq":
            raise
        result["issues"] = ["supplement_failed", e.code if isinstance(e, Fault) else "unknown_error"]
        result["partial"] = True
        result["coverage"] += "QQ 补查未完成。" + (str(e) if isinstance(e, Fault) else "")
        return result
    result, _ = await asyncio.to_thread(_window, *window)
    if not before:
        result["coverage"] += "无可用群序号，仅以 QQ 当日一页补查。"
    result.update(source="local+qq", qq_source=page.get("source", "unknown"), qq_returned=len(page["messages"]))
    if page.get("issues"):
        result["issues"] = page["issues"]
    result["partial"] |= page["partial"] or page["more"] or result["qq_source"] in ("unknown", "local")
    return result


async def _membership(owner, event, scope):
    """Current adapter's own member record. Membership does not prove message access."""
    qq.group_of(event, scope)
    room = qq._room(event)
    member = await qq._call(event, room, "get_group_member_info",
                            group_id=int(room.peer), user_id=int(room.bot), no_cache=True)
    owner.check(event, scope)
    qq.group_of(event, scope)
    if str(member.get("group_id")) != room.peer or str(member.get("user_id")) != room.bot:
        raise Fault("member_unverified", "不能核实为当前机器人在本群的成员资料，入群时间未知。")
    now = datetime.now(roaming._ZONE)
    raw = member.get("join_time")
    stamp = int(raw) if type(raw) in (int, str) and str(raw).isascii() and str(raw).isdigit() and len(str(raw)) <= 10 else 0
    valid = datetime(2000, 1, 1, tzinfo=roaming._ZONE).timestamp() <= stamp <= int(now.timestamp())
    joined = _timestamp(stamp) if valid else None
    reply = dict(source="qq", view="account", joined_at=joined, joined_on=joined[:10] if joined else None,
                 today=now.date().isoformat(), partial=True,
                 coverage="本机器人在当前群的入群时间（北京时间）。各账号可见范围可能不同，入群时间不证明历史起点。")
    if valid:
        reply["coverage"] += (
            f"查入群以来最早可见的一条消息，可用 source=qq, view=messages, date_from={joined[:10]}, "
            f"date_to={reply['today']}, order=asc, limit=1。date 只查单日。"
        )
    else:
        reply["issues"] = ["join_time_unknown"]
        reply["coverage"] += "查可见活跃日可用 source=qq, view=overview, month=YYYY-MM。"
    return reply


def _check_view(source, view, page, limit, before, around, month):
    if view not in ("messages", "overview", "account"):
        raise Fault("invalid_query", "view 可选 messages、overview 或 QQ 本账号信息 account。")
    if page is None and view == "messages":
        return
    if page is not None and (type(page) is not int or page < 1):
        raise Fault("invalid_query", "page 从 1 开始，须为正整数。")
    if not 1 <= limit <= 60:
        raise Fault("invalid_query", "页大小 limit 需在 1 到 60 之间。")
    if page is not None and view in ("overview", "account"):
        raise Fault("invalid_query", "概览不取消息。跳页用 view=messages。")
    if before or around or month or source == "calendar":
        raise Fault("invalid_query", "概览或跳页不能同时使用游标、附近消息或月历。")
    if source == "auto":
        raise Fault("invalid_query", "请明确来源。local 可统计及跳页，qq 只可概览全群日期。")
    if source == "qq" and page is not None:
        raise Fault("qq_page_unsupported", "QQ 不支持按页码直达。可按日期、asc 最早端或 desc 最新端定位，或用 before 续页。")


def _timestamp(value):
    if value is not None and 0 < value < 10**10:
        return datetime.fromtimestamp(value, roaming._ZONE).strftime("%Y-%m-%d %H:%M:%S")
    return None


def _local_page(batch, limit, page, order, keyword, kind, fields):
    total = batch["total"]
    pages = (total + limit - 1) // limit
    result = dict(source="local", view="overview" if page is None else "messages",
                  total=total, page_size=limit, total_pages=pages, page_jump=True,
                  earliest=_timestamp(batch["earliest"]), latest=_timestamp(batch["latest"]),
                  order=order, partial=True,
                  coverage="仅统计本会话已收录的匹配消息，首末时间只适用于本地结果。跳页按当前索引重算。")
    if page is not None:
        rows = batch["messages"]
        result.update(page=page, messages=[_project(summary(m, keyword, kind), fields) for m in rows])
        if rows and page < pages:
            result["next_before"] = rows[-1]["id"]
        if page > max(1, pages):
            result["coverage"] += f"该页超出范围，可用页数为 {pages}。"
    return result


async def search(owner, event, scope, *, source="local", keyword="", sender="", kind="all",
                 date="", date_from="", date_to="", start=0, end=0, order="", fields=None,
                 before="", limit=8, around="", radius=4, month="", view="messages", page=None):
    owner.check(event, scope)
    if source not in SOURCES or kind not in KINDS or order not in ("", "asc", "desc"):
        raise Fault("invalid_query", "请检查搜索来源、类型和顺序（asc 或 desc）。")
    if not all(isinstance(s, str) for s in (keyword, sender, date, date_from, date_to, before, around, month)):
        raise Fault("invalid_query", "关键词、发言人、日期和档案号需为字符串。")
    if (any(type(n) is not int for n in (start, end, limit, radius))
            or min(start, end, limit, radius) < 0 or max(start, end) >= 10**10):
        raise Fault("invalid_query", "请检查起止 Unix 秒、条数和展开半径。")
    if fields is not None and (not isinstance(fields, list) or len(fields) > len(FIELDS)
                               or any(type(f) is not str or f not in FIELDS for f in fields)):
        raise Fault("invalid_query", "fields 是字段名数组，可选 " + ", ".join(FIELDS))
    # Some function callers fill every argument. Page 1 does not request a
    # jump in a cursor, calendar, overview, nearby or non-local query.
    if type(page) is int and page == 1 and (view in ("overview", "account") or before or around or source != "local"):
        page = None
    if source == "qq" and view == "overview" and month:
        if any((date, date_from, date_to, start, end)):
            raise Fault("invalid_query", "QQ 日期概览可填 month 或起止时段，二者选一。")
        date_from = roaming._day(month + "-01")
        date_to = f"{month}-{monthrange(int(month[:4]), int(month[5:]))[1]}"
        month = ""
    _check_view(source, view, page, limit, before, around, month)
    if view == "account":
        if source != "qq" or any((date, date_from, date_to, start, end, sender, keyword)) or kind != "all":
            raise Fault("account_query_conflict", "本群机器人的入群时间只用 source=qq 和 view=account，不筛选消息。")
        return await _membership(owner, event, scope)
    if source == "calendar":
        if any((date, date_from, date_to, start, end, before, around, sender, keyword)) or kind != "all":
            raise Fault("invalid_query", "日历仅查本群可见日期。只填 month（YYYY-MM），不能同时筛人或内容。")
        calendar = await roaming.search(owner, event, scope, action="calendar", month=month)
        calendar["qq_source"] = calendar["source"]
        calendar["source"] = "calendar"
        calendar["partial"] |= calendar["qq_source"] != "roam"
        calendar["coverage"] = "本账号可见的活跃日。查当天消息用 source=qq 并将所选日期填入 date。"
        if order == "desc":
            calendar["days"].reverse()
        owner.check(event, scope)
        return calendar
    if month:
        raise Fault("invalid_query", "month 仅用于月历或 QQ 日期概览。")
    if around:
        if any((keyword, sender, before, date_from, date_to, start, end)):
            raise Fault("invalid_query", "around 只与来源、单日、字段、顺序、半径或类型搭配。")
        result = await _nearby(owner, event, scope, source, around, kind, radius, date)
        if order == "desc":
            result["messages"].reverse()
        result["messages"] = [_project(m, fields) for m in result["messages"]]
        owner.check(event, scope)
        return result

    start, end = _interval(date, date_from, date_to, start, end)
    order = order or "desc"
    if view == "overview" and source == "qq":
        if not start or not end:
            raise Fault("missing_time_range", "无日期可用 source=qq view=account 看本账号入群时间。QQ 日期概览需要 month、date 或起止日期，最多跨 4 个自然月。")
        reason = _remote_error(event, owner, sender, kind, keyword)
        if reason:
            raise Fault("unavailable" if not owner.native.available() else "unsupported_filter", reason)
        result = await qq_range.overview(owner, event, scope, start=start, end=end, limit=limit)
        owner.check(event, scope)
        return dict(result, view="overview")
    if before and source == "auto":
        source = "local" if before.startswith("m_") else "qq"
    if before and (before.startswith("m_") != (source == "local")):
        raise Fault("cursor_mismatch", "游标与来源不匹配。续页沿用原来源和 next_before，切换来源清空 before。")
    limit = min(60, max(1, limit or 8))
    result = dict(source="local", order=order, partial=True, coverage="只查了本会话已收录的消息，未收录范围未知。")
    rows = []
    if source != "qq":
        filters = dict(keyword=keyword, sender=sender, kind="" if kind == "all" else kind,
                       start=start, end=end, order=order, media_kind=qq.media_kind,
                       exclude_mid=str(event.message_obj.message_id))
        if page is not None or view == "overview":
            batch = await asyncio.to_thread(owner.store.search_page, scope, **filters, limit=limit, page=page)
            owner.check(event, scope)
            return _local_page(batch, limit, page, order, keyword, kind, fields)
        rows = await asyncio.to_thread(
            owner.store.search, scope, **filters, before=before, limit=limit + 1, with_sequence=source == "auto")
        if len(rows) > limit:
            result["next_before"] = rows[limit - 1]["id"]
        if date:
            result["date"] = date
    owner.check(event, scope)
    if source == "qq" or (source == "auto" and start and end and len(rows) < limit):
        if not start or not end:
            raise Fault("missing_time_range", "未查询 QQ，缺时间范围。查单日填 date，查区间填 date_from 与 date_to 或起止 Unix 秒。"
                        "找起点可单查 source=qq, view=account 取入群日，或用 view=overview 加 month 看活跃日。")
        try:
            reason = _remote_error(event, owner, sender, kind, keyword)
            if reason:
                raise Fault("unavailable" if not owner.native.available() else "unsupported_filter", reason)
            remote = await qq_range.search(owner, event, scope, start=start, end=end, keyword=keyword,
                                         sender=sender, kind=kind, order=order, limit=limit,
                                         before=before, seed=rows)
        except ValueError as e:
            if source == "qq":
                raise
            result["issues"] = ["supplement_failed", e.code if isinstance(e, Fault) else "unknown_error"]
            result["coverage"] += "QQ 补查未完成。" + (str(e) if isinstance(e, Fault) else "")
        else:
            result, rows = remote, remote["messages"]
            if source == "auto":
                result["source"] = "local+qq"
    result["messages"] = [_project(summary(m, keyword, kind), fields) for m in rows[:limit]]
    if not result["messages"] and keyword and kind not in ("all", "text"):
        result["hint"] = "关键词和类型须同条匹配。评论与附件分开时，可只搜评论，再把消息号传给 around 查附近附件。"
    owner.check(event, scope)
    return result
