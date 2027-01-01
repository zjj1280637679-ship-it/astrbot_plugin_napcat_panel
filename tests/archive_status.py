"""Offline tool tests. Run python -I -B tests/archive_status.py PATH_TO_CORE."""
import asyncio
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from archive_refs import (BOT, DAY, MIDNIGHT, MIXED, ROOM, Fixture, caller,
                          event, offline, rejected, schema)
from archive_query import bridge, sample
sys.path.pop(0)

ACCOUNT = dict(source="qq", view="account", page=1)


def expect(value, code):
    rejected(value)
    result = json.loads(value.content[0].text)
    assert result["code"] == code and "PRIVATE" not in str(result), result
    return result["state"]["result"]


async def identity(f):
    req = await f.request(event(4120))
    before = schema(req.tools)
    api = req.ev.bot.call_action
    member = dict(user_id=int(BOT), group_id=int(ROOM), join_time=MIDNIGHT + 1, card="PRIVATE")
    api.return_value = member
    data = await req.run("search", **ACCOUNT)
    assert f"date_from={DAY}" in data["coverage"] and f"date_to={data['today']}" in data["coverage"]
    assert "view=messages" in data["coverage"]
    assert (data["joined_on"], data["joined_at"]) == (DAY, DAY + " 00:00:01")
    assert data["state"] == dict(scope="membership", result="known", history_start="unknown")
    assert not any(key in str(data) for key in (BOT, ROOM, "PRIVATE"))
    api.assert_awaited_once_with(action="get_group_member_info", self_id=int(BOT), group_id=int(ROOM),
                                 user_id=int(BOT), no_cache=True)
    for bad in (dict(group_id=8888), dict(user_id=8888), dict(group_id=None)):
        api.return_value = {**member, **bad}
        expect(await req.call("search", **ACCOUNT), "member_unverified")
    for raw in (None, 0, True, -1, [MIDNIGHT], 10**12, "PRIVATE"):
        api.return_value = dict(member, join_time=raw)
        data = await req.run("search", **ACCOUNT)
        assert not data["joined_on"] and data["state"]["result"] == "unknown"
        assert data["issues"] == ["join_time_unknown"]
    api.side_effect = TimeoutError("PRIVATE")
    expect(await req.call("search", **ACCOUNT), "onebot_timeout")
    api.reset_mock()
    expect(await req.call("search", **ACCOUNT, date=DAY), "account_query_conflict")
    for ev in (event(4120, room="770002"), event(4120, account="990009")):
        expect(await req.call("search", caller(ev), **ACCOUNT), "scope_denied")
        another = await f.request(ev)
        assert schema(another.tools) == before
    assert before == schema(req.tools)
    only = await f.request(event(4121), persona=["archive_search"])
    assert '"account"' not in schema(only.tools)
    expect(await only.call("search", **ACCOUNT), "invalid_choice")
    api.assert_not_awaited()
    only.ev.bot.call_action.assert_not_awaited()
    f.native.assert_not_awaited()


async def boundaries(f):
    req = await f.request(event(4220))
    args = dict(source="qq", order="asc", limit=1, page=1)
    expect(await req.call("search", **args), "missing_time_range")
    f.native.assert_not_awaited()
    expect(await req.call("search", source="qq", date=DAY, page=2), "qq_page_unsupported")
    expect(await req.call("search", source="qq", date="xyz"), "invalid_date")
    index = await req.run("search", keyword="none", page=1)
    assert "超出" not in index["coverage"]
    assert index["state"] == dict(result="no_match", scope="local_index", history_start="unknown", continuation="end_of_query")
    f.native.return_value = dict(ok=False, error="timeout")
    expect(await req.call("search", **args, date=DAY), "timeout")
    auto = await req.run("search", source="auto", date=DAY)
    assert auto["source"] == "local" and "timeout" in auto["issues"] and auto["partial"]
    assert auto["state"]["result"] == "inconclusive" and auto["state"]["continuation"] == "unknown"
    empty = dict(ok=True, self_id=BOT, group_id=ROOM, items=[], more=False, partial=False)
    for source, result in (("local", "inconclusive"), ("roam", "no_match"), ("PRIVATE", "inconclusive")):
        f.native.return_value = dict(empty, source=source)
        data = await req.run("search", **args, date=DAY)
        assert data["state"]["result"] == result and "PRIVATE" not in str(data), data
        assert data["range"] == {"from": DAY, "to": DAY}
        assert "date_from" in data["coverage"] and f"month={DAY[:7]}" in data["coverage"]
        assert "date_to=2025-06-20" not in data["coverage"]
        assert data["state"]["history_start"] == "unknown"
    bridge(f, [sample(n, n) for n in range(1, 12)])
    partial = await req.run("search", **args, date=DAY)
    assert not partial["messages"] and partial["state"]["result"] == "pending"
    assert "pending_day" in partial["issues"]
    first = await req.run("search", **args, date=DAY, before=partial["next_before"])
    assert first["messages"][0]["time"] == DAY + " 00:00:01"
    assert first["state"] == dict(result="hits", scope="account_range", history_start="unknown", continuation="more")


async def pending_span(f):
    req = await f.request(event(4251))
    initial = schema(req.tools)
    bridge(f, [sample(1, 3600)])
    args = dict(source="qq", date_from="2025-01-01", date_to="2025-12-31",
                order="asc", limit=1, page=1)
    p = await req.run("search", **args)
    assert not p["messages"] and p["state"]["result"] == "pending"
    assert "view=account" in p["coverage"] and "2025-05-01" in p["coverage"]
    assert p["progress"]["next_day"] == "2025-05-01"
    result = await req.run("search", before=p["next_before"], **args)
    assert result["messages"][0]["time"] == DAY + " 01:00:00"
    req.ev.bot.call_action.assert_not_awaited()
    assert initial == schema(req.tools)


async def widen(f):
    """A new time window and continuation are independent choices on a fresh thread."""
    req = await f.request(event(4261))
    before = schema(req.tools)
    bridge(f, [sample(1, -2), sample(2, 1), sample(3, 10)])
    args = dict(source="qq", order="asc", limit=1, page=1)
    recent = await req.run("search", **args, date=DAY)
    assert recent["messages"][0]["time"] == DAY + " 00:00:01"
    assert "更晚" in recent["coverage"] and "2025-06-20" in recent["coverage"]
    same = await req.run("search", **args, date=DAY, before=recent["next_before"])
    assert same["messages"][0]["time"] == DAY + " 00:00:10"
    earlier = dict(date_from="2025-06-19", date_to="2025-06-20")
    rejected(await req.call("search", **args, **earlier, before=recent["next_before"]))
    wider = await req.run("search", **args, **earlier)
    assert wider["messages"][0]["time"] == "2025-06-20 23:59:58"
    assert wider["state"]["history_start"] == "unknown"
    exact = await req.run("search", **args, start=MIDNIGHT + 2, end=MIDNIGHT + 59)
    assert f"end={MIDNIGHT + 1}" in exact["coverage"], exact["coverage"]
    floor = await req.run("search", **args, date="2000-01-01")
    assert "1999-12-31" not in floor["coverage"]
    assert schema(req.tools) == before
    req.ev.bot.call_action.assert_not_awaited()


async def delivery(f):
    from astrbot.core.platform.astr_message_event import event_context
    from astrbot_plugin_napcat_panel.archive.status import failure
    expect(failure(f.owner, PermissionError(13, "PRIVATE")), "io_failure")
    expect(failure(f.owner, PermissionError("PRIVATE")), "scope_denied")

    ev = event(4310, files=MIXED)
    req = await f.request(ev)
    ev.bot.call_action.return_value = dict(messages=[event(4311, "sample").message_obj.raw_message,
                                                    event(4312, "PRIVATE", room="770002").message_obj.raw_message])
    synced = await req.run("read", action="sync")
    assert synced["received"] == 2 and synced["indexed_or_existing"] == 1
    assert synced["excluded"] == {"unverified": 1} and "PRIVATE" not in str(synced)
    expect(await req.call("read", action="show", id="reply"), "reply_unavailable")
    with event_context(ev):
        ev.bot._wsr_api_clients = {}
        args = dict(target="qq", ids=["current.image[1]"])
        assert expect(await req.call("deliver", **args), "delivery_offline") == "failed"
        ev.send.assert_not_awaited()
        ev.bot._wsr_api_clients[BOT] = object()
        ev.send.side_effect = ConnectionError("PRIVATE")
        assert expect(await req.call("deliver", **args), "delivery_unconfirmed") == "unconfirmed"
        ev.send.assert_awaited_once()


async def verify(root):
    from astrbot.core import db_helper
    from astrbot_plugin_napcat_panel.archive import find

    assert Path(find.__file__).resolve().parents[1] == Path(__file__).resolve().parents[1]
    assert Path(db_helper.db_path).resolve().is_relative_to(root)
    errors = []
    try:
        for check in (identity, boundaries, pending_span, widen, delivery):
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
        raise ExceptionGroup("Archive status failures", errors)


if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and __debug__ and len(sys.argv) == 2):
        raise SystemExit("Run python -I -B tests/archive_status.py PATH_TO_CORE")
    host = Path(sys.argv[1]).resolve(strict=True)
    assert (host / "astrbot/core/agent/tool.py").is_file()
    base = Path(__file__).resolve().parents[2]
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="status-") as tmp:
        root = Path(tmp).resolve()
        os.environ.update(ASTRBOT_ROOT=str(root), ASTRBOT_RELOAD="0", TEMP=tmp, TMP=tmp, TMPDIR=tmp)
        tempfile.tempdir = tmp
        sys.path[:0] = [str(base), str(host)]
        with contextlib.chdir(root), asyncio.Runner() as runner, contextlib.redirect_stdout(io.StringIO()):
            sys.addaudithook(offline)
            runner.run(verify(root))
    assert not root.exists()
