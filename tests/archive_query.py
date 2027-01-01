"""Run python -I -B tests/archive_query.py PATH_TO_CORE in the AstrBot venv.

Use the installed host classes and temporary databases. The fake history bridge
speaks only calendar and search, and deliberately returns short newest-first pages.
"""
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import io
import logging
import os
from pathlib import Path
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive_refs import (BOT, DAY, MEMBER, MIDNIGHT, MIXED, ROOM, VIDEO, Fixture,
                          caller, event, offline, rejected, schema)
sys.path.pop(0)

ZONE = timezone(timedelta(hours=8))
SPAN = {"date_from": DAY, "date_to": "2025-06-22"}
SECOND = "610002"


async def pages(req, **query):
    """Follow only advertised cursors. An empty QQ page may have a continuation."""
    seen, items, cursors = set(), [], []
    for _ in range(30):
        page = await req.run("search", **query)
        batch = page["messages"]
        assert len(batch) <= query["limit"]
        for item in batch:
            assert item["id"] not in seen, ("repeated message", item)
            seen.add(item["id"])
            items.append(item)
        token = page.get("next_before")
        if not token:
            return items, cursors
        assert token not in cursors, "cursor did not advance"
        cursors.append(token)
        query["before"] = token
    raise AssertionError("pagination did not finish")


async def bounds(f):
    # Two days in Beijing. The day before and after both contain matching text.
    for n, offset in enumerate((-1, 0, 1, 86399, 86400, 172799, 172800)):
        await f.owner.capture(event(101 + n, "时钟", at=offset))
    req = await f.request(event(111, "时钟"))
    opts = dict(keyword="时钟", order="asc", fields=["time", "ts"])
    rows = await req.search(**opts, **SPAN)
    assert [m["ts"] - MIDNIGHT for m in rows] == [0, 1, 86399, 86400, 172799]
    assert (rows[0]["time"], rows[-1]["time"]) == (DAY + " 00:00:00", "2025-06-22 23:59:59")
    assert all(set(m) == {"id", "time", "ts"} for m in rows)
    assert await req.search(**opts, date=DAY) == rows[:3]
    assert await req.search(**opts, **SPAN, start=MIDNIGHT + 1, end=MIDNIGHT + 86400) == rows[1:4]
    assert await req.search(**opts, start=MIDNIGHT, end=MIDNIGHT) == rows[:1]
    assert not await req.search(**opts, date_from="2025-06-30", date_to="2025-07-01")
    assert await req.search(keyword="时钟", fields=[], **SPAN) == await req.search(keyword="时钟", **SPAN)
    f.native.assert_not_awaited()


async def sorting(f):
    # The arrival order is neither the time order nor the native group order.
    for n in (7, 1, 4, 0, 8, 5, 2, 6, 3):
        await f.owner.capture(event(210 + n, f"相邻{n}", at=n // 6, seq=1100 + n))
    req = await f.request(event(221))
    for order in ("asc", "desc"):
        for size in (1, 3, 5):
            rows, tokens = await pages(req, **SPAN, keyword="相邻", order=order,
                                       fields=["text"], limit=size)
            expected = [f"相邻{n}" for n in range(9)]
            assert [row["text"] for row in rows] == (expected if order == "asc" else expected[::-1])
            assert len(tokens) == 8 // size and all(s.startswith("m_") for s in tokens)
    default = await req.search(**SPAN, keyword="相邻", limit=5)
    assert default == await req.search(**SPAN, keyword="相邻", order="desc", limit=5)
    f.native.assert_not_awaited()


async def filters(f):
    file_video = (("file", "私人镜头.MP4", VIDEO),)
    for e in (event(301, "旧胶片", files=file_video, at=-1),
              event(302, "旧胶片", files=file_video, sender=SECOND),
              event(303, "旧胶片", files=MIXED[:1]),
              event(304, "另一部", files=file_video),
              event(305, "旧胶片" + "省略" * 200, files=file_video)):
        await f.owner.capture(e)
    req = await f.request(event(306))
    criteria = dict(keyword="旧胶片", sender=MEMBER, kind="video", **SPAN)
    row, = await req.search(**criteria)
    assert row["attachments"][0]["media_kind"] == "video"
    key = row["id"]
    assert (await req.search(**{**criteria, "sender": "测试员" + MEMBER}, fields=["id"])) == [{"id": key}]
    assert not await req.search(keyword="私人镜头", kind="image")
    await req.run("manage", action="note", id=key, key="片名", value="琥珀标记")
    await req.run("manage", action="note", id=row["attachments"][0]["id"], key="内部", value="附件标记")
    note, = await req.search(keyword="琥珀标记", fields=["note"])
    assert "琥珀标记" in note["note"] and note["id"] == key
    card, = await req.search(keyword="附件标记", fields=["time"])
    assert set(card) == {"id", "time"} and card["id"] == key
    detail, = await req.search(**criteria, fields=["sender", "nick"])
    assert detail == dict(id=key, sender=MEMBER, nick="测试员" + MEMBER)
    clip, = await req.search(keyword="附件标记", fields=["attachments"])
    assert clip["attachments"][0]["id"] == row["attachments"][0]["id"]
    assert all(word not in str(clip) for word in ("旧胶片", "琥珀标记", "附件标记", MEMBER, "测试员"))
    assert not await req.search(kind="text", keyword="旧胶片", sender="610005")
    assert not await req.search(keyword="author")
    nearby = await req.search(around=key, order="desc", fields=["delta_seconds", "ts"])
    assert all(set(m) == {"id", "ts", "delta_seconds"} for m in nearby)
    assert [m["ts"] for m in nearby] == sorted([m["ts"] for m in nearby], reverse=True)
    f.native.assert_not_awaited()
    req.ev.bot.call_action.assert_not_awaited()


async def permissions(f):
    one = await f.request(event(401, "群甲内容", files=MIXED))
    await f.owner.capture(event(402, "群甲第二条"))
    req = await f.request(event(403))
    body = schema(req.tools)
    page = await req.run("search", **SPAN, order="asc", limit=1)
    key = page["next_before"]
    assert key == page["messages"][0]["id"]
    assert not any(c in body for c in (MEMBER, ROOM, BOT, "群甲内容", key, str(f.root)))
    assert schema(one.tools) == body
    for change in (dict(room="770002"), dict(account="810002"), dict(platform="qa2")):
        other = await f.request(event(401, "群乙内容", **change))
        assert schema(other.tools) == body
        rejected(await req.call("search", caller(other.ev), **SPAN))
        rejected(await other.call("search", before=key, **SPAN))
        assert not await other.search(keyword="群甲", **SPAN)
    only = await f.request(event(404), persona=["archive_search"])
    for source in ("qq", "auto", "calendar"):
        rejected(await only.call("search", source=source, **SPAN))
    limited = await f.request(event(405), persona=["archive_read"])
    assert not limited.tools.get_tool("archive_search")
    assert not limited.tools.get_tool("search_qq_chat_history")
    assert schema(req.tools) == body
    await f.mode("关闭")
    rejected(await req.call("search", **SPAN))
    f.native.assert_not_awaited()


async def invalid(f):
    req = await f.request(event(501))
    for query in (dict(date_from="2025-06-31", date_to="2025-07-01"),
                  dict(date_from="2025-06-22", date_to=DAY), dict(start=40, end=39),
                  dict(start=True), dict(limit=True), dict(order="other"),
                  dict(fields="text"), dict(fields=[["nick"]]), dict(fields=["path"]),
                  dict(fields=["sender", None]), dict(around="current", **SPAN),
                  dict(source="qq", group_id="770002", **SPAN), dict(source="qq", fields=["blob"], **SPAN),
                  dict(source="qq", sender="测试员", **SPAN), dict(source="qq", kind="record", **SPAN)):
        rejected(await req.call("search", **query))
    f.native.assert_not_awaited()
    req.ev.bot.call_action.assert_not_awaited()


def bridge(f, samples, *, incomplete_calendar=False):
    """Return at most two native messages at once, even for a larger request."""
    identity = dict(group_id=ROOM, self_id=BOT)

    def day(row):
        return datetime.fromtimestamp(row["time"], ZONE).date().isoformat()

    async def query(route, args):
        assert all(args[k] == v for k, v in identity.items())
        if route == "/calendar":
            days = {day(s) for s in samples if day(s).startswith(args["month"])}
            return dict(ok=True, **identity, days=[] if incomplete_calendar else sorted(days),
                        partial=incomplete_calendar, source="local" if incomplete_calendar else "roam")
        assert route == "/search" and args["limit"] > 0
        cap = min(2, args["limit"])
        matches = sorted((s for s in samples if day(s) == args["date"]
                          and int(s["seq"]) < int(args.get("before_seq") or 2**32)
                          and (not args.get("sender_id") or s["sender_id"] == args["sender_id"])
                          and (not args.get("keyword") or args["keyword"] in s["text"])
                          and (args.get("kind") in ("all", "text")
                               or any(a["kind"] == args["kind"] for a in s["attachments"]))),
                         key=lambda s: -int(s["seq"]))
        reply = dict(ok=True, **identity, source="sequence" if args.get("before_seq") else "roam",
                     items=matches[:cap], more=len(matches) > cap, partial=True)
        if reply["more"]:
            reply["next_before_seq"] = matches[cap - 1]["seq"]
        return reply

    f.native.side_effect = query


def sample(n, at, sender=MEMBER, **kw):
    return dict(seq=str(2000 + n), msg_id=str(88000 + n), sender_id=sender,
                time=MIDNIGHT + at, text=f"旧档{n}", attachments=[
                    dict(index=0, kind="image", name=f"图{n}.png")], **kw)


async def remote(f):
    req = await f.request(event(601))
    # More than four native pages in the same second. Neither reversing the
    # newest page nor treating a short page as exhausted returns the oldest hit.
    bridge(f, [sample(n, 86399 if n < 11 else 86400) for n in range(14)]
           + [sample(15, 86402, sender=SECOND), sample(16, 172800)])
    for order in ("asc", "desc"):
        args = dict(source="qq", sender=MEMBER, order=order, fields=["text"],
                    keyword="旧档", kind="image", limit=3, **SPAN)
        rows, tokens = await pages(req, **args)
        assert tokens and all(t.startswith("q_") for t in tokens)
        expected = [f"旧档{i}" for i in range(14)]
        assert [m["text"] for m in rows] == (expected if order == "asc" else expected[::-1])
        assert all(set(m) == {"id", "text"} for m in rows)
        outside = await f.request(event(601, room="770002"))
        calls = f.native.await_count
        rejected(await outside.call("search", before=tokens[0], **args))
        for changed in (dict(sender=SECOND), dict(keyword="新档"), dict(kind="video"),
                        dict(date_from=SPAN["date_to"]), dict(order="asc" if order == "desc" else "desc")):
            rejected(await req.call("search", before=tokens[0], **{**args, **changed}))
        assert calls == f.native.await_count
    assert {v.args[1]["date"] for v in f.native.await_args_list if v.args[0] == "/search"} == {DAY, SPAN["date_to"]}
    assert not await outside.search(keyword="旧档")
    exact, _ = await pages(req, source="qq", order="asc", sender=MEMBER, limit=2,
                           start=MIDNIGHT + 86400, end=MIDNIGHT + 86400, fields=["text"])
    assert [x["text"] for x in exact] == ["旧档11", "旧档12", "旧档13"]
    req.ev.bot.call_action.assert_not_awaited()


async def endpoints(f):
    """Switch from a recent page to the oldest hit without walking intervening pages."""
    req = await f.request(event(606))
    bridge(f, [sample(n, 86400 * n + 1) for n in range(1, 10)])
    opts = dict(source="qq", date_from=DAY, date_to="2025-06-30", sender=MEMBER,
                fields=["time", "text"], kind="text", limit=1)
    latest = await req.run("search", **opts)
    assert latest["messages"][0]["text"] == "旧档9"
    assert latest["next_before"] and "asc" in latest["coverage"]
    assert "更早" in latest["coverage"] and "before" in latest["coverage"]
    f.native.reset_mock()
    earliest = await req.run("search", order="asc", **opts)
    assert earliest["messages"][0]["text"] == "旧档1"
    assert "desc" in earliest["coverage"]
    for token in ("更晚", "before", "date_from", "date_to", "2025-06-20", "view=account"):
        assert token in earliest["coverage"], (token, earliest["coverage"])
    assert [c.args[1]["date"] for c in f.native.await_args_list
            if c.args[0] == "/search"] == ["2025-06-22"]
    assert set(earliest["messages"][0]) == {"id", "time", "text"}
    # Taking the next page in ascending order never goes outside this range.
    later = await req.run("search", order="asc", before=earliest["next_before"], **opts)
    assert later["messages"][0]["text"] == "旧档2" and later["range"] == earliest["range"]
    req.ev.bot.call_action.assert_not_awaited()


async def calendar(f):
    req = await f.request(event(602))
    opts = dict(source="qq", date_from="2025-06-28", date_to="2025-07-02",
                sender=MEMBER, order="asc", fields=["time", "attachments"], limit=1)
    for incomplete in (False, True):
        bridge(f, [sample(1, 8 * 86400), sample(2, 10 * 86400)], incomplete_calendar=incomplete)
        rows, _ = await pages(req, **opts)
        assert [m["time"] for m in rows] == ["2025-06-29 00:00:00", "2025-07-01 00:00:00"]
        assert [m["attachments"][0]["name"] for m in rows] == ["图1.png", "图2.png"]
        assert all(set(m) == {"id", "time", "attachments"} for m in rows)


async def combined(f):
    # The local hit sorts after more than one native page. A continuation must
    # retain it even when the next request uses a QQ cursor.
    await f.owner.capture(event(605, "旧档本地", at=20))
    req = await f.request(event(606))
    bridge(f, [sample(n, 30 + n) for n in range(5)])
    rows, tokens = await pages(req, source="auto", **SPAN, sender=MEMBER, keyword="旧档",
                               order="desc", fields=["text"], limit=2)
    assert tokens and [m["text"] for m in rows] == [f"旧档{n}" for n in range(4, -1, -1)] + ["旧档本地"]


async def ties(f):
    # The native sequence for the first record equals the local key of the second.
    # No native hits must leave the local order intact, even with missing sequences.
    for n in range(7):
        await f.owner.capture(event(701 + n, f"同秒{n}", at=10, seq=2 if n == 0 else None))
    req = await f.request(event(710))
    bridge(f, [])
    for order in ("asc", "desc"):
        opts = dict(**SPAN, keyword="同秒", order=order, limit=10)
        local = await req.search(source="local", **opts)
        assert len(local) == 7 and local == await req.search(source="auto", **opts)
        assert all(not {"_local_seq", "real_seq"} & row.keys() for row in local)


async def denied(f):
    req = await f.request(event(603))
    opts = dict(source="qq", order="asc", fields=["text"], **SPAN)
    for mismatch in (dict(group_id="770002"), dict(self_id="810002")):
        bridge(f, [sample(1, 0), sample(2, 0, **mismatch)])
        rejected(await req.call("search", **opts))
        assert not await req.search(keyword="旧档")

    async def revoke(route, args):
        await f.mode("关闭")
        return dict(ok=True, self_id=BOT, group_id=ROOM, items=[sample(3, 0)], source="roam")

    f.native.side_effect = revoke
    rejected(await req.call("search", **opts))
    await f.mode("开启")
    assert not await (await f.request(event(604))).search(keyword="旧档")


async def verify(root):
    from astrbot.core import db_helper
    from astrbot_plugin_napcat_panel.archive import find

    assert Path(find.__file__).resolve().parents[1] == Path(__file__).resolve().parents[1]
    assert Path(db_helper.db_path).resolve().is_relative_to(root)
    errors = []
    try:
        for check in (bounds, sorting, filters, permissions, invalid, remote, endpoints, calendar, combined, ties, denied):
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
        raise ExceptionGroup("Query regression failures", errors)


if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__ and len(sys.argv) == 2):
        raise SystemExit("Run python -I -B tests/archive_query.py PATH_TO_CORE")
    host = Path(sys.argv[1]).resolve(strict=True)
    assert (host / "astrbot/core/agent/tool.py").is_file()
    base = Path(__file__).resolve().parents[2]
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="query-") as tmp:
        root = Path(tmp).resolve()
        os.environ.update(ASTRBOT_ROOT=str(root), ASTRBOT_RELOAD="0", TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        tempfile.tempdir = tmp
        sys.path[:0] = [str(base), str(host)]
        with contextlib.chdir(root), asyncio.Runner() as runner, contextlib.redirect_stdout(io.StringIO()):
            sys.addaudithook(offline)
            runner.run(verify(root))
    assert not root.exists()
