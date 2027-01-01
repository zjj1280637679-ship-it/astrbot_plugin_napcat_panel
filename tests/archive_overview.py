"""Offline tool tests. Run python -I -B tests/archive_overview.py PATH_TO_CORE."""
import asyncio
import contextlib
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive_refs import (BOT, DAY, MEMBER, MIDNIGHT, MIXED, ROOM, Fixture, caller,
                          event, offline, rejected, schema)
from archive_query import bridge, sample
sys.path.pop(0)

SECOND = "610002"
SPAN = dict(date_from=DAY, date_to="2025-06-22")
OVERVIEW = dict(view="overview")
REMOTE = dict(**OVERVIEW, source="qq", date_from="2025-06-30", date_to="2025-07-02",
              keyword="未命中", sender=MEMBER, kind="image", limit=7)


def local(result, count, size, earliest=None, latest=None):
    assert result["source"] == "local" and result["page_jump"] is True
    assert (result["page_size"], result["total"], result["total_pages"]) == (
        size, count, (count + size - 1) // size)
    assert (result["earliest"], result["latest"]) == (earliest, latest)


async def overview(req, **query):
    result = await req.run("search", **OVERVIEW, **query)
    assert not result.get("messages") and not result.get("next_before")
    assert not any(t in str(result) for t in (BOT, MEMBER, ROOM, "测试员", "one.png", "film.mp4"))
    return result


async def boundaries(f):
    from astrbot_plugin_napcat_panel.archive import store

    for i, at in enumerate((-1, 0, 86399, 86400, 172799, 172800)):
        await f.owner.capture(event(101 + i, "同时钟", at=at))
    # The current question is indexed and lies between earlier and later records.
    req = await f.request(event(107, "同时钟", at=3))
    opts = dict(**SPAN, keyword="同时钟", limit=2)
    first, last = DAY + " 00:00:00", "2025-06-22 23:59:59"
    with patch.object(store, "_message", side_effect=AssertionError("Unexpected row read")) as read:
        local(await overview(req, **opts), 4, 2, first, last)
        read.assert_not_called()
    part = await overview(req, **opts, start=MIDNIGHT + 86399, end=MIDNIGHT + 86400)
    local(part, 2, 2, DAY + " 23:59:59", "2025-06-22 00:00:00")
    for page in (2, 1, 3):
        result = await req.run("search", page=page, fields=["ts"], order="asc", **opts)
        local(result, 4, 2, first, last)
        assert result["page"] == page
        assert [r["ts"] - MIDNIGHT for r in result["messages"]] == {
            1: [0, 86399], 2: [86400, 172799], 3: []}[page]
    local(await overview(req, sender=SECOND), 0, 8)
    empty = await req.run("search", page=1, sender=SECOND)
    local(empty, 0, 8)
    assert empty["messages"] == []
    beyond = await req.run("search", page=10**30, **opts)
    local(beyond, 4, 2, first, last)
    assert beyond["messages"] == [] and not beyond.get("next_before")
    f.native.assert_not_awaited()


async def direct_jump(f):
    # Seven same-second messages arrive out of order. Jump to the last page first.
    for n in (3, 1, 5, 0, 6, 2, 4):
        await f.owner.capture(event(201 + n, f"群序号{n}", at=1, seq=301 + n))
    req = await f.request(event(210))
    stamp = DAY + " 00:00:01"
    for order in ("asc", "desc"):
        opts = dict(keyword="群序号", limit=3, fields=["text"], order=order)
        expected = [f"群序号{n}" for n in range(7)]
        if order == "desc":
            expected.reverse()
        for page in (3, 1, 2, 4):
            result = await req.run("search", page=page, **opts)
            local(result, 7, 3, stamp, stamp)
            assert result["page"] == page
            assert all(set(row) == {"id", "text"} for row in result["messages"])
            assert [row["text"] for row in result["messages"]] == expected[(page - 1) * 3:page * 3]
        # The cursor API remains valid without requesting an overview first.
        cursor = (await req.run("search", **opts))["next_before"]
        jumped = await req.run("search", page=2, **opts)
        assert await req.search(before=cursor, **opts) == jumped["messages"]
        assert await req.search(before=jumped["next_before"], **opts) == await req.search(page=3, **opts)
    # A page request should describe the current index even after rows arrive.
    await f.owner.capture(event(211, "群序号7", at=2, seq=308))
    result = await req.run("search", page=4, limit=2, order="asc", keyword="群序号")
    local(result, 8, 2, stamp, DAY + " 00:00:02")
    assert [row["text"] for row in result["messages"]] == ["群序号6", "群序号7"]
    f.native.assert_not_awaited()


async def filters(f):
    for e in (event(301, "雪地脚印", files=MIXED, sender=SECOND),
              event(302, "雪地脚印", files=MIXED[1:2]),
              event(303, "雪地脚印", files=MIXED, at=-1),
              event(304, "仅有标注", files=MIXED, at=0)):
        await f.owner.capture(e)
    # Keep the current message if it carries attachments. Two pictures count as one message.
    req = await f.request(event(305, "雪地脚印", files=MIXED, at=1))
    current = await req.show("current")
    old, = await req.search(keyword="仅有标注")
    await req.run("manage", action="note", id=old["attachments"][0]["id"], key="标记", value="雪地脚印")
    opts = dict(date=DAY, kind="image", keyword="雪地脚印", sender=MEMBER, limit=1)
    result = await overview(req, **opts)
    local(result, 2, 1, DAY + " 00:00:00", DAY + " 00:00:01")
    for token in (current["id"], current["attachments"][0]["id"], old["id"], "雪地脚印", "仅有标注"):
        assert token not in str(result)
    assert await req.search(page=1, fields=["id"], **opts) == [{"id": current["id"]}]
    assert await req.search(page=2, fields=["id"], **opts) == [{"id": old["id"]}]
    f.native.assert_not_awaited()
    req.ev.bot.call_action.assert_not_awaited()


async def isolation(f):
    await f.owner.capture(event(401, "只有甲群有这条", files=MIXED, at=10))
    req = await f.request(event(402))
    shape = schema(req.tools)
    params = req.tools.get_tool("search_qq_chat_history").parameters["properties"]
    assert "overview" in params["view"]["enum"] and params["page"]["type"] == "integer"
    opts = dict(keyword="只有甲群")
    ident = (await req.search(page=1, **opts))[0]["id"]
    assert not any(t in shape for t in (ROOM, MEMBER, BOT, ident, "只有甲群", str(f.root)))
    for switch in (dict(room="770002"), dict(account="810002"), dict(platform="qa2")):
        other = await f.request(event(402, **switch))
        assert schema(other.tools) == shape
        local(await overview(other, **opts), 0, 8)
        assert await other.search(page=1, **opts) == []
        for flags in (OVERVIEW, dict(page=1)):
            rejected(await req.call("search", caller(other.ev), **flags))
            rejected(await req.call("search", caller(req.ev, child=True), **flags))
    assert schema(req.tools) == shape
    limited = await f.request(event(403), persona=["archive_search"])
    rejected(await limited.call("search", **REMOTE))
    assert (await overview(limited, **opts))["total"] == 1
    await f.mode("关闭")
    for flags in (OVERVIEW, dict(page=1)):
        rejected(await req.call("search", **flags))
    f.native.assert_not_awaited()


async def invalid(f):
    req = await f.request(event(501, "禁止错配参数"))
    for flags in (dict(page=0), dict(page=-1), dict(page=True), dict(page="2"), dict(page=1.5),
                  dict(view="all"), dict(**OVERVIEW, page=2), dict(**OVERVIEW, source="qq"),
                  dict(**OVERVIEW, source="qq", date_from=DAY),
                  dict(**OVERVIEW, source="qq", date_from="2025-01-01", date_to=DAY),
                  dict(page=2, source="qq", date=DAY)):
        rejected(await req.call("search", **flags))
    for flags in (OVERVIEW, dict(page=1), dict(page=2)):
        for bad in (dict(limit=0), dict(limit=61), dict(before="m_" + "0" * 20),
                    dict(month="2025-06"), dict(group_id="770002")):
            rejected(await req.call("search", **flags, **bad))
    for bad in (dict(around="current"), dict(source="auto", date=DAY),
                dict(source="calendar", month="2025-06")):
        for flags in (OVERVIEW, dict(**OVERVIEW, page=1), dict(page=2)):
            rejected(await req.call("search", **flags, **bad))
    for extra in (dict(page=2), dict(date=DAY), SPAN, dict(start=MIDNIGHT), dict(end=MIDNIGHT)):
        rejected(await req.call("search", **OVERVIEW, source="qq", month="2025-06", **extra))
    for invalid_month in ("2025-6", "2025-13", "2025-06-21"):
        rejected(await req.call("search", **OVERVIEW, source="qq", page=1, month=invalid_month))
    f.native.assert_not_awaited()
    req.ev.bot.call_action.assert_not_awaited()


def unknown(result):
    assert result["source"] == "qq" and result["partial"] is True
    assert result["page_jump"] is False and result["page_size"] == REMOTE["limit"]
    for key in ("total", "total_pages", "earliest", "latest"):
        assert result[key] is None
    assert not result.get("messages") and not result.get("next_before")
    return result["calendar"]


async def neutral_first_page(f):
    """Strict tool schemas may add page=1 even to calls using a cursor or calendar."""
    for n in (1, 2):
        await f.owner.capture(event(800 + n, f"纸船{n}", at=n))
    req = await f.request(event(803, "提问"))
    opts = dict(keyword="纸船", date=DAY, order="asc", limit=1, fields=["text"])
    first = await req.run("search", page=1, **opts)
    local(first, 2, 1, DAY + " 00:00:01", DAY + " 00:00:02")
    assert first["page"] == 1 and first["messages"][0]["text"] == "纸船1"
    assert await overview(req, page=1, **opts) == await overview(req, **opts)
    after = dict(before=first["next_before"], **opts)
    assert await req.search(page=1, **after) == await req.search(**after)
    assert (await req.search(page=1, **after))[0]["text"] == "纸船2"
    rejected(await req.call("search", page=2, **after))
    for query in (dict(around="current", radius=1), dict(source="auto", **opts)):
        assert await req.run("search", page=1, **query) == await req.run("search", **query)
    f.native.assert_not_awaited()

    bridge(f, [sample(n, n) for n in range(1, 4)])
    calendar = dict(source="calendar", month=DAY[:7])
    assert await req.run("search", page=1, **calendar) == await req.run("search", **calendar)
    native = dict(source="qq", keyword="旧档", date=DAY, limit=1, fields=["text"])
    reply = await req.run("search", page=1, **native)
    assert reply["messages"][0]["text"] == "旧档3"
    assert reply["messages"] == await req.search(**native)
    more = dict(**native, before=reply["next_before"])
    assert (await req.search(page=1, **more))[0]["text"] == "旧档2"
    calls = f.native.await_count
    rejected(await req.call("search", page=2, **more))
    assert f.native.await_count == calls


async def qq_month(f):
    req = await f.request(event(804))
    for month, end in (("2024-02", "29"), ("2025-06", "30"), ("2025-12", "31")):
        start, stop = month + "-01", month + "-" + end
        f.native.return_value = dict(ok=True, group_id=ROOM, self_id=BOT, source="roam",
                                     days=[start, stop], partial=False)
        opts = dict(**OVERVIEW, source="qq", limit=7)
        as_dates = await req.run("search", date_from=start, date_to=stop, **opts)
        for flags in ({}, dict(page=1), dict(page=1, keyword="未命中", sender=MEMBER, kind="image")):
            f.native.reset_mock()
            result = await req.run("search", month=month, **flags, **opts)
            c = unknown(result)
            assert c == as_dates["calendar"] and c["active_days"] == 2
            assert (c["date_from"], c["date_to"]) == (start, stop)
            f.native.assert_awaited_once_with("/calendar", dict(month=month, group_id=ROOM, self_id=BOT))
    local(await overview(req), 0, 8)


async def qq_calendar(f):
    req = await f.request(event(601))
    shape = schema(req.tools)
    for source, partial, empty in (("roam", False, False), ("roam", False, True),
                                   ("roam", True, False), ("local", False, True)):
        async def query(route, args):
            assert route == "/calendar" and args["group_id"] == ROOM and args["self_id"] == BOT
            assert set(args) == {"month", "self_id", "group_id"}
            days = {"2025-06": [DAY, "2025-06-30"], "2025-07": ["2025-07-01", "2025-07-05"]}
            return dict(ok=True, self_id=BOT, group_id=ROOM, source=source,
                        partial=partial, days=[] if empty else days[args["month"]])

        f.native.reset_mock()
        f.native.side_effect = query
        calendar = unknown(await req.run("search", **REMOTE))
        assert f.native.await_count == 2
        assert (calendar["date_from"], calendar["date_to"]) == (REMOTE["date_from"], REMOTE["date_to"])
        incomplete = partial or source != "roam"
        assert calendar["partial"] is incomplete
        assert calendar["active_days"] == (None if incomplete else 0 if empty else 2)
        assert (calendar["first_known"], calendar["last_known"]) == (
            (None, None) if empty else ("2025-06-30", "2025-07-01"))
        assert calendar["partial_months"] == (["2025-06", "2025-07"] if incomplete else [])
    # Losing the June lookup must not turn June into a month with zero activity.
    f.native.side_effect = [
        dict(ok=False, error="timeout"),
        dict(ok=True, self_id=BOT, group_id=ROOM, days=["2025-07-02"], partial=False, source="roam"),
    ]
    calendar = unknown(await req.run("search", **REMOTE))
    assert calendar["partial_months"] == ["2025-06"] and calendar["active_days"] is None
    assert calendar["first_known"] == calendar["last_known"] == "2025-07-02"
    assert schema(req.tools) == shape
    local(await overview(req), 0, 8)
    req.ev.bot.call_action.assert_not_awaited()


async def qq_denied(f):
    req = await f.request(event(701))
    for invalid in (dict(group_id="770002", self_id=BOT), dict(group_id=ROOM, self_id="810002")):
        f.native.reset_mock()
        f.native.return_value = dict(ok=True, days=["2025-06-30"], source="roam", partial=False, **invalid)
        rejected(await req.call("search", **REMOTE))
        assert f.native.await_count == 1

    async def revoke(route, args):
        await f.mode("关闭")
        return dict(ok=True, group_id=ROOM, self_id=BOT, days=["2025-06-30"], source="roam", partial=False)

    f.native.reset_mock()
    f.native.side_effect = revoke
    rejected(await req.call("search", **REMOTE))
    assert f.native.await_count == 1


async def verify(root):
    from astrbot.core import db_helper
    from astrbot_plugin_napcat_panel.archive import find

    assert Path(find.__file__).resolve().parents[1] == Path(__file__).resolve().parents[1]
    assert Path(db_helper.db_path).resolve().is_relative_to(root)
    errors = []
    try:
        for check in (boundaries, direct_jump, filters, isolation, invalid, neutral_first_page,
                      qq_month, qq_calendar, qq_denied):
            fixture = Fixture(root / check.__name__)
            await fixture.start()
            try:
                await check(fixture)
                print("PASS", check.__name__, file=sys.stderr)
            except Exception as exc:
                exc.add_note(check.__name__)
                errors.append(exc)
            finally:
                await fixture.owner.terminate()
    finally:
        await db_helper.engine.dispose()
    if errors:
        raise ExceptionGroup("Archive overview failures", errors)


if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__ and len(sys.argv) == 2):
        raise SystemExit("Run python -I -B tests/archive_overview.py PATH_TO_CORE")
    host = Path(sys.argv[1]).resolve(strict=True)
    assert (host / "astrbot/core/agent/tool.py").is_file()
    base = Path(__file__).resolve().parents[2]
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="overview-") as tmp:
        root = Path(tmp).resolve()
        os.environ.update(ASTRBOT_ROOT=str(root), ASTRBOT_RELOAD="0", TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        tempfile.tempdir = tmp
        sys.path[:0] = [str(base), str(host)]
        with contextlib.chdir(root), asyncio.Runner() as runner, contextlib.redirect_stdout(io.StringIO()):
            sys.addaudithook(offline)
            runner.run(verify(root))
    assert not root.exists()
