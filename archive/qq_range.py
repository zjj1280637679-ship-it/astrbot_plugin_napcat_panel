"""Bounded, chronological access over QQ's day/descending-sequence API."""
import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from . import qq, roaming
from .faults import Fault

_CALLS = 4
_TTL = 600
_MAX_CURSORS = 32


@dataclass
class _Scan:
    day: date
    seq: str = ""
    month: str = ""
    calendar: frozenset | None = None
    seed: tuple = ()
    waiting: tuple = ()
    partial: bool = False
    # Immutable across cursor copies; never retain a message or a raw warning.
    sources: frozenset = frozenset()
    issues: frozenset = frozenset()


def _date(ts):
    return datetime.fromtimestamp(ts, roaming._ZONE).date()


def _bound(ts, edge):
    value = datetime.fromtimestamp(ts, roaming._ZONE)
    return value.date().isoformat() if value.strftime("%H:%M:%S") == edge else value.isoformat(" ")


async def _calendar(owner, event, scope, month, issues):
    try:
        cal = await roaming.search(owner, event, scope, action="calendar", month=month)
    except ValueError as exc:
        code = exc.code if isinstance(exc, Fault) and exc.code in roaming._ERRORS else "unavailable"
        issues.add("calendar_" + code)
        return None
    issues.update(cal.get("issues", ()))
    return cal


async def overview(owner, event, scope, *, start, end, limit):
    """Calendar observations only. QQ does not count or page filtered matches."""
    owner.check(event, scope)
    qq.group_of(event, scope)
    if (type(start) is not int or type(end) is not int or not 0 < start <= end < 10**10
            or type(limit) is not int or not 1 <= limit <= 60):
        raise Fault("invalid_query", "QQ 概览需要有效时段和 1 至 60 的页大小。")
    first, last, today = _date(start), _date(end), _date(time.time())
    if first.year < 2000 or first > today:
        raise Fault("invalid_date", "QQ 查询日期应从 2000 年起，且不能晚于今天。")
    months = (last.year - first.year) * 12 + last.month - first.month + 1
    if months > _CALLS:
        raise Fault("too_many_months", f"QQ 日历概览每次最多查 {_CALLS} 个自然月，请分段查询。")
    if not owner.native.available():
        raise Fault("unavailable", "当前会话的 QQ 群历史扩展不可用。")

    lower, upper = first.isoformat(), last.isoformat()
    through = min(today, last).isoformat()
    known, gaps, issues = [], [], set()
    if last > today:
        issues.add("future_excluded")
    for offset in range(months):
        year, index = divmod(first.month - 1 + offset, 12)
        month = f"{first.year + year:04d}-{index + 1:02d}"
        if month > through[:7]:
            gaps.append(month)
            continue
        cal = await _calendar(owner, event, scope, month, issues)
        if cal is None:
            gaps.append(month)
            continue
        known.extend(day for day in cal["days"] if lower <= day <= through)
        if cal["partial"] or cal["source"] != "roam" or (month == through[:7] and last > today):
            gaps.append(month)

    owner.check(event, scope)
    qq.group_of(event, scope)
    calendar = dict(date_from=lower, date_to=upper, partial=bool(gaps), partial_months=gaps,
                    first_known=min(known, default=None), last_known=max(known, default=None),
                    active_days=None if gaps else len(known))
    note = "日历只标本账号可见的活跃日，不按秒或内容筛选，匹配条数未知。"
    if known:
        note += f"取首个已知活跃日的首条可查 source=qq, date={min(known)}, order=asc, limit=1。"
    else:
        note += "另查本账号入群日只传 source=qq, view=account。"
    if gaps:
        note += "部分月份覆盖不全，空白日期也可能有消息。"
    out = dict(source="qq", partial=True, total=None, total_pages=None, page_size=limit,
               earliest=None, latest=None, page_jump=False, calendar=calendar, coverage=note)
    if issues:
        out["issues"] = sorted(issues)
    return out


def _valid(row, start, end, current, sender, kind, keyword):
    if not start <= row["ts"] <= end or (sender and row["sender"] != sender):
        return False
    files = row["attachments"]
    if row["mid"] == current and not files:
        return False
    if keyword:
        needle = keyword.strip().lower()
        texts = [row["text"], *(a["name"] for a in files)]
        for target in (row, *files):
            for key, note in target["notes"].items():
                texts.extend((key, note["value"]))
        # QQNT screens full text but returns at most 800 UTF-16 units.
        if (not any(needle in s.lower() for s in texts)
                and len(row["text"].encode("utf-16-le")) < 1600):
            return False
    if kind == "text":
        return bool(row["text"].strip())
    return kind == "all" or any(kind in (a["kind"], qq.media_kind(a)) for a in files)


def _index(row, fallback=0):
    local = row.get("_local_seq") or fallback
    return row["ts"], int(row.get("real_seq") or local), local, row["id"], row.get("local_before")


def _resume(owner, query, before, first, last, seed):
    # Bounded to this archive instance. Neither the cursor nor its retained
    # state contains a message body or attachment. A reload expires cursors.
    now = time.monotonic()
    pages = getattr(owner, "_qq_pages", {})
    for key in list(pages):
        if pages[key][0] <= now:
            del pages[key]
    owner._qq_pages = pages
    if before.startswith("q_"):
        saved = pages.get(before)
        if not saved or saved[1] != query:
            raise Fault("cursor_unavailable", "游标失效或条件不一致。沿用原会话、时段、筛选和顺序可续页。重查或改时段留空 before。")
        return replace(saved[2])
    if before and (first != last or query[-1] != "desc" or not re.fullmatch(r"[1-9][0-9]{0,9}", before)
                   or int(before) >= 2**32):
        raise Fault("invalid_cursor", "续页把原查询的 next_before 值填入 before。改时段或排序时留空 before。")
    return _Scan(first, seq=before, seed=tuple(_index(m) for m in seed))


def _earlier(start):
    """A new, non-overlapping interval. The previous cursor cannot move its lower bound."""
    lower = datetime.fromtimestamp(start, roaming._ZONE)
    if not (lower.hour or lower.minute or lower.second):
        if lower.date() <= date(2000, 1, 1):
            return ""
        options = f"date_from 和 date_to={lower.date() - timedelta(days=1)}"
    else:
        options = f"start 和 end={start - 1}"
    return f"查更早时段另填 {options}，不带 before。"


async def search(owner, event, scope, *, start, end, keyword, sender, kind, order, limit,
                 before="", seed=()):
    """Return raw archive rows. A partial scan may have a cursor and zero rows."""
    owner.check(event, scope)
    qq.group_of(event, scope)
    if (type(start) is not int or type(end) is not int or not 0 < start <= end < 10**10
            or type(limit) is not int or not 1 <= limit <= 60 or order not in ("asc", "desc")
            or not all(isinstance(v, str) for v in (sender, keyword, before))
            or kind not in roaming.KINDS or (sender and not re.fullmatch(r"[1-9][0-9]{0,19}", sender))):
        raise Fault("invalid_query", "QQ 群历史需要有效时段，支持发言人 QQ 号、文字、图片、视频或文件。")
    if "\0" in keyword or len(keyword.encode("utf-16-le")) > 256:
        raise Fault("invalid_query", "QQ 关键词限 128 个 UTF-16 单位且不能含空字符。")
    if not owner.native.available():
        raise Fault("unavailable", "当前会话的 QQ 群历史扩展不可用。")
    first, last, today = _date(start), _date(end), _date(time.time())
    if first.year < 2000 or first > today:
        raise Fault("invalid_date", "QQ 查询日期应从 2000 年起，且不能晚于今天。")
    last = min(last, today)
    descending = order == "desc"
    if descending:
        first, last = last, first
    step = timedelta(days=-1 if descending else 1)
    query = (scope, start, end, hashlib.sha256(keyword.encode()).digest(), sender, kind, order)
    scan = _resume(owner, query, before, first, last, seed)
    issues = set(scan.issues)
    if _date(end) > today:
        issues.add("future_excluded")
        scan.partial = True
    progress = {"from_day": scan.day.isoformat()}
    current = str(event.message_obj.message_id)
    result, fresh = [], {}
    calls = 0
    while scan.day != last + step and len(result) < limit:
        owner.check(event, scope)
        day = scan.day.isoformat()
        month = day[:7]
        # Ascending results are unsafe until every available descending page
        # of this day has been seen. Auto seeds must also wait for their day.
        if scan.waiting and (not scan.seq or (descending and not scan.seed)):
            progress["through_day"] = day
            n = limit - len(result)
            for _, _, _, ident, local in scan.waiting[:n]:
                row = fresh.get(ident)
                if row is None:
                    try:
                        row = await asyncio.to_thread(owner.store.get_message, scope, ident)
                    except LookupError:
                        issues.add("record_missing")
                        scan.partial = True
                        continue
                    owner.check(event, scope)
                    if local is not None:
                        row["local_before"] = local
                if _valid(row, start, end, current, sender, kind, keyword):
                    result.append(row)
            scan.waiting = scan.waiting[n:]
            if not scan.waiting and not scan.seq:
                scan.day += step
            continue

        seeds = [entry for entry in scan.seed if _date(entry[0]) == scan.day]
        if month != scan.month and abs((last - scan.day).days) >= _CALLS:
            if calls == _CALLS:
                break
            calls += 1
            scan.month, scan.calendar = month, None
            cal = await _calendar(owner, event, scope, month, issues)
            if cal and cal["source"] == "roam" and not cal["partial"]:
                scan.calendar = frozenset(cal["days"])
        if scan.month == month and scan.calendar is not None and day not in scan.calendar:
            progress["through_day"] = day
            scan.waiting = tuple(sorted(seeds, reverse=descending))
            if not scan.waiting:
                scan.day += step
            continue
        if calls == _CALLS:
            break
        calls += 1
        page = await roaming.search(
            owner, event, scope, action="search", date=day, before_seq=scan.seq,
            keyword=keyword, sender_id=sender, kind=kind, with_sequence=True,
            limit=limit - len(result) if descending and not scan.seed else 60)
        owner.check(event, scope)
        progress["through_day"] = day
        source = page.get("source", "unknown")
        scan.sources |= {source}
        issues.update(page.get("issues", ()))
        scan.partial |= page["partial"] or source in ("local", "unknown")
        pending = {e[3]: e for e in (*seeds, *scan.waiting)}
        for row in page["messages"]:
            if _valid(row, start, end, current, sender, kind, keyword):
                previous = pending.get(row["id"])
                pending[row["id"]] = _index(row, previous[2] if previous else 0)
                fresh[row["id"]] = row
        if len(pending) > 4096:
            raise Fault("day_overflow", "单日命中过多，请缩小时段或添加筛选条件。")
        scan.seq = page.get("next_before_seq", "")
        scan.waiting = tuple(sorted(pending.values(), reverse=descending))
        if not scan.waiting and not scan.seq:
            scan.day += step

    owner.check(event, scope)
    qq.group_of(event, scope)
    more = scan.day != last + step
    scan.issues = frozenset(issues)
    sources = sorted(scan.sources) or ["calendar"]
    note = "仅限本账号所选时段，全群起点未知。"
    out = dict(messages=result, partial=more or scan.partial, source="local+qq" if scan.seed else "qq",
               qq_source=sources[0] if len(sources) == 1 else "mixed",
               range={"from": _bound(start, "00:00:00"), "to": _bound(end, "23:59:59")},
               order=order, progress=progress)
    if len(sources) > 1:
        out["qq_sources"] = sources
    if first == last:
        out["date"] = first.isoformat()
    if more:
        progress["next_day"] = scan.day.isoformat()
        issues.add("page_limit" if len(result) == limit else "call_limit")
        pages = owner._qq_pages
        while len(pages) >= _MAX_CURSORS:
            del pages[next(iter(pages))]
        key = "q_" + secrets.token_hex(10)
        pages[key] = (time.monotonic() + _TTL, query, scan)
        out["next_before"] = key
        if not result:
            note += f"尚未查完，{scan.day.isoformat()} 起仍待查，空页不表示无匹配。"
        if scan.seq and not descending:
            issues.add("pending_day")
            note += "当日仍有较早页，续查可补齐该日顺序。"
        else:
            direction = "desc 向更早" if descending else "asc 向更晚"
            note += f"同段续页按 {direction}移动。"
        note += "续查保留条件，把 next_before 的值填入 before。"
        if result and first != last:
            other = "首条用 order=asc" if descending else "末条用 order=desc"
            note += f"取同段{other}，不填 before。"
    if not more and not result and first == last:
        note += ("这次只查了单日。跨日取首条可将 date 换成 date_from、date_to，order=asc, limit=1。"
                 f"看当月活跃日可单查 source=qq, view=overview, month={first:%Y-%m}。")
    elif not before and (not descending or not more or not result):
        note += "查入群日只传 source=qq, view=account。"
        note += _earlier(start)
    if "local_only" in issues:
        note += "部分日期仅查到本机索引，漫游未知，空结果不能证明当天无消息。"
    elif scan.partial:
        note += "QQ 完整性未确认。"
    if issues:
        out["issues"] = sorted(issues)
    out["coverage"] = note
    return out
