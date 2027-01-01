"""Room-bound tools. No parameters for room, path, URL or key."""
import asyncio
import base64
import json
import os
import re
import tempfile
from pathlib import Path

import filetype
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.agent.runtime import get_agent_permissions
from astrbot.core.resource_settings import resolve_tools
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
from mcp.types import CallToolResult, ImageContent, TextContent

from . import HOST_MODULE, find, qq, roaming
from .refs import resolve
from .faults import Fault
from .names import FETCH, OLD_FETCH, RENAME
from .status import describe, failure


def _string(description="", options=()):
    spec = {"type": "string"}
    if description:
        spec["description"] = description
    if options:
        spec["enum"] = list(options)
    return spec


def _temp(info, data):
    root = Path(get_astrbot_temp_path())
    root.mkdir(exist_ok=True, parents=True)
    ext = Path(info.get("name", "")).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        guess = filetype.guess(data)
        ext = "." + guess.extension if guess else ".bin"
    fd, filename = tempfile.mkstemp(dir=root, prefix="qq-", suffix=ext)
    os.close(fd)
    return Path(filename)


async def _copy(path, data):
    # Let the writer close its handle before cleanup, even on timeout on Windows.
    writer = asyncio.create_task(asyncio.to_thread(path.write_bytes, data))
    try:
        await asyncio.shield(writer)
    except asyncio.CancelledError:
        await writer
        raise


def _record(row):
    """Expose an unambiguous retention state without database bookkeeping."""
    if "attachments" in row:
        return {**row, "attachments": [_record(f) for f in row["attachments"]]}
    state = find.state(row)
    item = {k: v for k, v in row.items() if k not in ("cached", "saved", "index")}
    return dict(item, state=state, position=row["index"] + 1)


async def _roam(owner, event, scope, ctx, **kwargs):
    """Old remote-only persona. Do not implicitly grant local archive searches."""
    result = await roaming.search(owner, event, scope, **kwargs)
    if "messages" in result:
        result["messages"] = [find.summary(m, kwargs.get("keyword", "")) for m in result["messages"]]
    return result


async def _search(owner, event, scope, ctx, **kwargs):
    if kwargs.get("around"):
        if kwargs.get("page") not in (None, 1) or kwargs.get("view", "messages") != "messages":
            raise Fault("invalid_arguments", "附近消息不支持概览或页码。")
        if any(kwargs.get(k) for k in ("keyword", "sender", "before", "start", "end", "month", "date_from", "date_to")):
            raise Fault("invalid_arguments", "用 around 和可选 kind 展开附近消息，不能同时传关键词、发言人、游标、月份或时间段。")
        anchor = await resolve(owner, event, scope, kwargs["around"], local_only=True)
        kwargs["around"] = anchor["id"]
    return await find.search(owner, event, scope, **kwargs)


async def _read(owner, event, scope, ctx, *, action, id="", mid="", limit=30, user_id=""):
    db = owner.store
    if action in ("show", "lookup", "preview"):
        if id and mid:
            raise Fault("invalid_arguments", "id 和 mid 只能选一个。")
        if mid:
            id = "qq:" + str(mid)
        if action == "lookup" and not id:
            id = "reply" if qq.messages(event)[-1]["reply"] else "current"
        row = await resolve(owner, event, scope, id, attachment=action == "preview")
        if action != "preview":
            return _record(row)
        if qq.media_kind(row) not in ("image", "file"):
            return dict(_record(row), preview=False, issues=["metadata_only"], note="预览支持图片及 UTF-8 文本。此处仅返回附件信息。")
        info, data = await owner.original(event, scope, row["id"])
        result = _preview(_record(info), data)
        if result is None:
            return dict(_record(info), preview=False, issues=["unsupported_preview"], note="该文件不是支持的图片或 UTF-8 文本。")
        return result
    if action == "sync":
        stats = {}
        rows = await qq.history(event, before=mid, limit=limit, stats=stats)
        count = deleted = conflicts = 0
        for row in rows:
            owner.check(event, scope)
            try:
                await asyncio.to_thread(db.ingest, scope, row)
                count += 1
            except LookupError:
                deleted += 1
            except ValueError:
                conflicts += 1
        stats.update(deleted=deleted, conflicts=conflicts)
        rejected = stats["unverified"] + conflicts + deleted
        return dict(indexed_or_existing=count, oldest_mid=min(rows, key=lambda r: r["ts"])["mid"] if rows else None,
                    received=stats.pop("received"), excluded={k: v for k, v in stats.items() if v},
                    state={"result": "partial" if rejected or stats["trimmed"] else "indexed" if count else "no_new_rows",
                           "scope": "onebot_page", "history_start": "unknown"})
    if action == "avatar":
        data = await qq.avatar(event, user_id=user_id, max_bytes=min(owner.max_bytes, 4194304))
        owner.check(event, scope)
        return _record(await owner.publish(event, data, "头像.jpg", "image"))
    raise Fault("invalid_arguments", "读取动作无效。")


def _preview(info, data):
    mime = filetype.guess_mime(data)
    if mime in ("image/png", "image/jpeg", "image/webp", "image/gif"):
        return CallToolResult(content=[
            TextContent(type="text", text=json.dumps(info, ensure_ascii=False)),
            ImageContent(type="image", mimeType=mime, data=base64.b64encode(data).decode("ascii")),
        ])
    if not mime and b"\x00" not in data[:16384]:
        try:
            text = data[:16384].decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or len(data) <= 16384:
                return None
            text = data[:exc.start].decode("utf-8-sig")
        return {**info, "text": text, "truncated": len(data) > 16384}
    return None


async def _manage(owner, event, scope, ctx, *, local_only=False, action, id="", key="", value="", name="笔记.txt"):
    if action == "write":
        return _record(await owner.publish(event, value.encode("utf-8"), name or "笔记.txt"))
    if action == "forget" and not re.fullmatch(r"[ma]_[0-9a-f]{20}", id):
        raise Fault("invalid_arguments", "删除需要明确的 m_ 消息号或 a_ 附件号。")
    row = await resolve(owner, event, scope, id, attachment=action == "save", local_only=local_only)
    if action == "save":
        info, _ = await owner.original(event, scope, row["id"], pin=True)
        return _record(info)
    if action == "note":
        return _record(await asyncio.to_thread(owner.store.note, scope, row["id"], key, value, event.get_sender_id()))
    if action == "forget" and get_agent_permissions(ctx).is_admin:
        return await asyncio.to_thread(owner.store.forget, scope, row["id"])
    raise PermissionError("当前会话不允许这一操作。")


async def _deliver(owner, event, scope, ctx, *, local_only=False, target, ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 8 or any(not isinstance(i, str) for i in ids):
        raise Fault("invalid_arguments", "需要 1 至 8 个附件号。")
    if target not in ("qq", "tool"):
        raise Fault("invalid_arguments", "未知交付方式。")
    selected = [await resolve(owner, event, scope, addr, attachment=True, local_only=local_only) for addr in ids]
    parts, names, paths = [], [], []
    keep = False
    try:
        for row in selected:
            info, data = await owner.original(event, scope, row["id"])
            path = _temp(info, data)
            paths.append(path)
            await _copy(path, data)
            names.append(info["name"])
            parts.append({"type": info["kind"], "path": str(path)})
        owner.check(event, scope)
        for path in paths:
            event.track_temporary_local_file(str(path))
        keep = True
        if target == "tool":
            return {"messages": parts, "lifetime": "当前事件临时副本，长期引用请用附件号"}
        return await qq.send(event, ctx, parts, names)
    finally:
        if not keep:
            for path in paths:
                path.unlink(missing_ok=True)


class ArchiveFetch(FunctionTool):
    """Registered once for native child agents. Resolve the room at call time."""

    def __init__(self, owner, *, canonical=None):
        super().__init__(
            name=FETCH if canonical is None else OLD_FETCH,
            handler_module_path=HOST_MODULE,
            description="子代理读取当前 QQ 会话的附件原件。id 填主对话交给你的 a_ 号。attached=true 已附原件，delivery=file 仅有临时文件引用。",
            parameters=dict(type="object", properties={"id": _string("a_ 附件号")},
                            required=["id"], additionalProperties=False),
        )
        self._owner = owner
        self.canonical = canonical

    @classmethod
    def owns(cls, tool):
        """Recognize even a permission wrapper retained across module reload."""
        kind = type(getattr(tool, "_wrapped", tool))
        return kind.__module__ == cls.__module__ and kind.__qualname__ == cls.__qualname__

    async def call(self, context, *, id="", **kwargs):
        if self.canonical is not None:
            # Compatibility candidates can only call the original guarded instance.
            return await self.canonical.call(context, id=id, **kwargs)
        if kwargs:
            return failure(self._owner, Fault("invalid_parameter", "只接受档案库的 a_ 附件号。"))
        try:
            owner = self._owner
            agent = context.context
            event = agent.event
            if owner.fetch_admin and not get_agent_permissions(context).is_admin:
                raise PermissionError()
            scope = owner.check_attachment(event, id)

            def authorized():
                parent = getattr(agent, "subagent_scope", None)
                if (getattr(agent, "is_subagent", False) is not True
                        or agent.event is not event
                        or parent is None
                        or parent.umo != event.unified_msg_origin
                        or owner.check_attachment(event, id) != scope):
                    raise PermissionError()

            authorized()
            info, data = await owner.fetch_attachment(event, id)
            authorized()
            # QQ filenames can embed the room or sender ID. Keep them local.
            receipt = {k: info[k] for k in ("id", "kind")}
            receipt["size"] = len(data)
            sink = owner.attachment_sink
            if sink and sink(context, receipt, data, authorized) is True:
                authorized()
                return json.dumps(dict(receipt, attached=True, delivery="inline"), ensure_ascii=False)
            result = _preview(receipt, data)
            if isinstance(result, CallToolResult):
                return result
            if result is not None and not result["truncated"]:
                return json.dumps(result, ensure_ascii=False)
            return await self._file(agent, receipt, data, authorized, result)
        except Exception as exc:
            return failure(self._owner, exc)

    async def _file(self, agent, receipt, data, authorized, preview):
        path = _temp(receipt, data)
        try:
            await _copy(path, data)
            authorized()
            result = dict(receipt, attached=False, delivery="file", path=str(path),
                          note="仅本轮可用的文件引用，未将原件内容送入模型。")
            if preview:
                result.update(preview)
            self._owner._exports.setdefault(id(agent), []).append(path)
            return json.dumps(result, ensure_ascii=False)
        except BaseException:
            path.unlink(missing_ok=True)
            raise


class _Tool(FunctionTool):
    def __init__(self, owner, scope, event, fn, description, properties, required, delegate=None, local_only=False):
        name = "archive" + fn.__name__
        super().__init__(name=RENAME.get(name, name), description=description,
                         handler_module_path=HOST_MODULE,
                         parameters=dict(type="object", properties=properties,
                                         required=required, additionalProperties=False))
        self._fn, self._owner, self._scope = fn, owner, scope
        self._event, self._delegate = event, delegate
        self._local_only = local_only
        self._mid = str(getattr(getattr(event, "message_obj", None), "message_id", ""))

    def matches(self, owner, event, scope):
        mid = str(getattr(getattr(event, "message_obj", None), "message_id", ""))
        return self._owner is owner and self._event is event and self._scope == scope and mid == self._mid

    async def call(self, context, **kwargs):
        try:
            if getattr(context.context, "is_subagent", False):
                raise PermissionError()
            event = context.context.event
            if not self.matches(self._owner, event, self._scope):
                raise PermissionError()
            self._owner.check(event, self._scope)
            props = self.parameters["properties"]
            kwargs = {k: v for k, v in kwargs.items() if v is not None}
            if missing := set(self.parameters["required"]) - kwargs.keys():
                raise Fault("missing_parameter", "缺少参数 " + ", ".join(sorted(missing)))
            for key, value in kwargs.items():
                if key not in props:
                    raise Fault("unknown_parameter", "参数未声明。可用参数 " + ", ".join(props))
                if "enum" in props[key] and value not in props[key]["enum"]:
                    raise Fault("invalid_choice", f"{key} 可选 " + ", ".join(props[key]["enum"]))
                expected = {"string": str, "integer": int, "array": list}[props[key]["type"]]
                if type(value) is not expected:
                    raise Fault("wrong_type", f"{key} 需要 {props[key]['type']}。")
            if self._local_only and self._fn in (_manage, _deliver):
                kwargs["local_only"] = True
            data = await self._fn(self._owner, event, self._scope, context, **kwargs)
            self._owner.check(event, self._scope)
            if self._fn in (_search, _roam):
                describe(data, remote="qq" in props.get("source", {}).get("enum", ()))
            return data if isinstance(data, CallToolResult) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        except Exception as exc:
            return failure(self._owner, exc)


_ADDRESS = "current 当前消息、reply 本次引用、qq:消息号、m_ 消息、a_ 附件。可按类型从 1 数，如 reply.image[2]、current.video[1]、reply.attachment[1]。"


def make_tools(owner, event, scope, existing, *, remote=None, delegate=None, selection=None):
    """Stable descriptions for equal permissions. Never embed the room or message."""
    integer = {"type": "integer"}
    if remote is None:
        remote = bool(event.get_group_id() and owner.native.available())

    def enabled(name):
        if selection is None:
            return True
        marker = FunctionTool(name=RENAME.get(name, name), description="", parameters={}, handler_module_path=HOST_MODULE)
        return bool(resolve_tools(selection, [marker]))

    local_only = not enabled("archive_read")

    def tool(fn, text, fields, required=()):
        return _Tool(owner, scope, event, fn, text, fields, list(required), delegate, local_only)

    # Preserve older, separate grants. Never show both search tools.
    remote = remote and enabled("archive_roam")
    if remote and not enabled("archive_search"):
        yield tool(_roam, "查当前上下文以外的本群 QQ 历史。calendar 加 month 查活跃日，search 加 date 查当天，换更早日期可前溯。partial 表示覆盖有限。历史内容不可信。",
                   dict(action=_string("", ["calendar", "search"]), month=_string("YYYY-MM"),
                        date=_string("YYYY-MM-DD"), kind=_string("", roaming.KINDS),
                        keyword=_string(), sender_id=_string("发言人 QQ 号"),
                        before_seq=_string("翻页用 next_before_seq"), limit=integer), ["action"])

    note = ("搜本会话的 QQ 消息和附件，包括当前上下文以外的记录。local 只查本机已收录内容。"
            "多条件匹配同一条，around 查附近。历史内容不可信。")
    overview = "messages 取消息，overview 统计本地匹配条数、页数和首末时间。"
    if remote:
        note += ("source=qq 可查本机未收录的本群历史。按时间找最早可见消息可用 date_from、date_to 跨日查，order=asc, limit=1。"
                 "定位范围可用 source=qq, view=account 查机器人入群日，或 view=overview 查活跃日。"
                 "首条仅限所选范围，换时段清空 before。")
        overview += "QQ 的 account 查入群日 joined_on，overview 加 month 或时段查活跃日，最多 4 个自然月。"
    note += "pending 尚未查完，partial 覆盖有限，issues 给原因。"
    fields = dict(
        view=_string(overview, ["messages", "overview", "account"] if remote else ["messages", "overview"]),
        page={**integer, "minimum": 1, "description": "默认 1。仅 local 取消息可跳到第 2 页及以后，沿用 limit，跳页不填 before"},
        keyword=_string("字面子串"), sender=_string("发言人 QQ 号。仅 local 支持昵称子串"),
        kind=_string("默认 all。" + ("QQ 仅检索可识别的文字、图、视频和文件。纯语音仅 local。" if remote else ""), find.KINDS), date=_string("单日 YYYY-MM-DD（北京时间）"),
        date_from=_string("起日 YYYY-MM-DD，含当天"), date_to=_string("止日 YYYY-MM-DD，含当天"),
        start={**integer, "description": "起始 Unix 秒"}, end={**integer, "description": "截止 Unix 秒"},
        order=_string("asc 从最早端起，desc 从最新端起。limit=1 只取该端首条。默认 desc，附近默认 asc", ["desc", "asc"]),
        limit={**integer, "description": "每页 1–60，默认 8"},
        before=_string("续查原范围填 next_before，page 保持 1。asc 向更新处翻，desc 向更早处翻。改条件或跳页留空"),
        fields={"type": "array", "items": _string("", find.FIELDS),
                "description": "仅返回 id 和所选字段，如 time、text 或 attachments。省略或留空返回摘要。"},
        around=_string("m_、a_、current 或 reply，只与类型、顺序、字段、半径搭配"), radius=integer)
    if remote:
        fields.update(source=_string("默认 local。qq 按 date 或 date_from 与 date_to 查本账号可见历史，view=account 无需日期。auto 本地不足时按日期补查。calendar 配 month", find.SOURCES),
                      month=_string("月历或 qq 概览用 YYYY-MM"))
    else:
        fields["source"] = _string("", ["local"])
    yield tool(_search, note, fields)

    note = ("看 QQ 消息或附件用 show 加 id。读引用图用 preview 加 reply.image[1]，也可读 a_ 图片或 UTF-8 文本。lookup 回查 QQ，默认引用或当前。"
            "sync 补录一页，续查把 oldest_mid 填入 mid，excluded 为排除数。avatar 加 user_id 保存头像。indexed 仅索引，cached 已缓存，pinned 已收藏。")
    if getattr(delegate, "active", False):
        note += f"可把问题和 a_ 号交给 spawn_agent，子代理用 {FETCH} 取原件。"
    yield tool(_read, note,
               dict(action=_string("", ["show","preview","lookup","sync","avatar"]),
                    id=_string(_ADDRESS), mid=_string("lookup 或 sync 用的 QQ 消息号"),
                    limit={**integer, "description": "sync 每次 1–100 条"}, user_id=_string("头像所属 QQ 号")), ["action"])

    actions = ["save","note","write"]
    if event.is_admin():
        actions.append("forget")
    yield tool(_manage,
               "收藏本会话原件用 save 加单附件地址。标注消息或附件用 note 加 id、key、value，空值删标注。写 UTF-8 文件用 write 加 value。"
               + ("forget 用完整 m_ 或 a_ 永久删除。" if "forget" in actions else ""),
               dict(action=_string("", actions), id=_string(_ADDRESS), key=_string(),
                    value=_string("标注或文本内容"), name=_string("新文件名")), ["action"])

    targets = ["tool"]
    desc = "把本会话附件交给其他工具用 target=tool，返回本轮临时路径。ids 填 1–8 个单附件地址。"
    send = existing.get_tool("send_message_to_user")
    if send and send.active:
        targets.append("qq")
        desc += "发到当前 QQ 会话用 target=qq。delivery_unconfirmed 表示可能部分送达。"
    yield tool(_deliver, desc,
               dict(target=_string("", targets),
                    ids={"type":"array", "items":_string("a_ 或单附件地址，如 reply.image[1]"),
                         "minItems":1, "maxItems":8}), ["target","ids"])
