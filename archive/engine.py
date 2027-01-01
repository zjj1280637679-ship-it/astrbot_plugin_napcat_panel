"""OneBot message index and event-scoped access to original attachments."""
import asyncio
import json
import os
import re
import secrets
import time
from pathlib import Path
from weakref import WeakValueDictionary

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context
from astrbot.core.agent.tool import ToolSet
from astrbot.core.resource_settings import resolve_tools

from . import HOST_MODULE, NAME, qq, roaming
from .inbox import Inbox
from .native_transport import NativeTransport
from .store import Store
from .tools import ArchiveFetch, _Tool, make_tools

MIB = 1024 * 1024
_VOICE_DELAYS = (0.4, 1.0, 2.0, 3.0, 4.0)
MODES = {"关闭": 0, "开启": 1, "关闭委派": 1, "开启委派": 2, "默认": None}


def _room_tool(tool):
    # A retained permission wrapper may still point to the pre-reload class.
    kind = type(getattr(tool, "_wrapped", tool))
    return kind.__module__ == _Tool.__module__ and kind.__qualname__ == _Tool.__qualname__


class QQArchive:
    """Per-panel archive engine, owned and shut down by the single host plugin."""

    def __init__(self, context: Context, config, root: Path, bridge_root: Path | None = None):
        self.context = context
        self.cfg = config
        root = Path(root)
        self.store = Store(root / "rooms")
        self.native = NativeTransport(root, bridge_root)
        self.settings = root / "rooms.json"
        self.modes = json.loads(self.settings.read_text("utf-8")) if self.settings.exists() else {}
        self.closed = False
        self.jobs = set()
        self.cache_slots = asyncio.Semaphore(2)
        self.max_bytes = min(512, max(1, int(self.cfg.get("max_file_mib", 64)))) * MIB
        self.quota = max(0, int(self.cfg.get("cache_mib", 512))) * MIB
        self.warning_after = 0
        self.fetch_tool = ArchiveFetch(self)
        self.attachment_sink = None
        self._exports = {}
        self.inbox = Inbox(self, _VOICE_DELAYS)
        self._locks = WeakValueDictionary()

    async def initialize(self):
        # This is the only registered tool. It never stores a caller or a room.
        # add_llm_tools replaces by name. Never displace a different plugin.
        manager = getattr(self.context, "get_llm_tool_manager", lambda: None)()
        matches = [t for t in getattr(manager, "func_list", ()) if t.name == self.fetch_tool.name]
        if any(not ArchiveFetch.owns(t) for t in matches):
            self.fetch_tool.active = False
            logger.warning("archive_fetch is already owned by another plugin. Archive delegation disabled.")
        elif not any(t is self.fetch_tool for t in matches):
            self.context.add_llm_tools(self.fetch_tool)
            # The manager may infer a submodule in an unregistered context.
            self.fetch_tool.handler_module_path = HOST_MODULE
            for previous in matches:
                previous.active = False
        try:
            from .media_adapter import attach
        except ImportError:
            pass  # Media adapters are optional. Native previews and files still work.
        else:
            self.attachment_sink = attach
        try:
            await asyncio.to_thread(self.native.attach)
        except (OSError, ValueError, RuntimeError):
            logger.warning("猫窝的群历史通道暂不可用，本地索引仍可使用。")

        await self.inbox.recover()

    def access(self, event):
        scope = qq.scope_of(event)
        plugins = getattr(event, "plugins_name", None)
        if (self.closed or not scope
                or (plugins is not None and "*" not in plugins and NAME not in plugins)):
            return None, 0
        from .recovery_route import permitted
        if getattr(event, "unified_msg_origin", None) and not permitted(self, event):
            return None, 0
        if scope in self.modes:
            return scope, self.modes[scope]
        if self.cfg.get("group_archive", True) and event.get_group_id():
            return scope, 2 if self.cfg.get("allow_delegation") is True else 1
        return scope, 0

    def check(self, event, scope):
        current, mode = self.access(event)
        if not mode or current != scope:
            raise PermissionError("当前会话没有档案访问权限。")

    def delegation_enabled(self, event):
        if self.access(event)[1] != 2:
            return False
        cfg = self.context.get_config(umo=event.unified_msg_origin)
        sub = cfg.get("agent", {}).get("config", {}).get("subagents", {})
        return sub.get("enabled") is True and self.fetch_tool.active

    def check_attachment(self, event, id):
        """Recheck delegation and return the room key. Only fetch verifies membership."""
        if not self.delegation_enabled(event):
            raise PermissionError("当前会话未授权子代理取件。")
        if not isinstance(id, str) or not re.fullmatch("a_[0-9a-f]{20}", id):
            raise ValueError("需要档案库的 a_ 附件号。")
        scope, _ = self.access(event)
        return scope

    async def fetch_attachment(self, event, id):
        """Resolve a verified original in the caller's room without a file path."""
        scope = self.check_attachment(event, id)
        info, data = await self.original(event, scope, id)
        if self.check_attachment(event, id) != scope:
            raise PermissionError("本次取件的会话已改变。")
        return info, data

    def _set(self, scope, mode):
        updated = self.modes.copy()
        if mode is None:
            updated.pop(scope, None)
        else:
            updated[scope] = mode
        temp = self.settings.with_suffix(".tmp")
        temp.write_text(json.dumps(updated), encoding="utf-8")
        os.replace(temp, self.settings)
        self.modes = updated
        if mode == 0:
            return self.inbox.revoke(scope)

    async def control(self, event: AstrMessageEvent, action: str = "状态"):
        """当前 QQ 会话的归档开关，仅 AstrBot 管理员可更改。"""
        scope, mode = self.access(event)
        if not scope:
            return
        event.stop_event()
        if action in MODES:
            if not event.is_admin():
                yield event.plain_result("仅 AstrBot 管理员可以更改当前会话的档案设置。")
                return
            await self.inbox.settle_revoke(scope)
            barrier = None
            if action != "关闭委派" or mode:
                barrier = self._set(scope, MODES[action])
            _, mode = self.access(event)
            if action == "默认" and not mode:
                barrier = self.inbox.revoke(scope)
            if barrier:
                await asyncio.shield(barrier)
        status = "已开启" if mode else "已关闭"
        delegate = "已关闭"
        if mode == 2:
            delegate = "已开启" if self.delegation_enabled(event) else "已授权，子代理或取件工具未启用"
        bridge = "未启用"
        if mode and event.get_group_id():
            verified = getattr(self.native, "verified", None)
            bridge = "签名通道可达" if verified and await verified() else "未确认连通，本地检索可用"
        yield event.plain_result(
            f"QQ 群历史扩展{bridge}。\n"
            f"本会话归档{status}，子代理取件{delegate}。关闭后已有资料保留。\n"
            "/档案库 状态｜开启｜开启委派｜关闭委派｜关闭｜默认\n"
            "开启委派会同时开启归档，允许子代理按本会话的附件号取回原件。"
        )

    def _warn(self, reason):
        if time.monotonic() >= self.warning_after:
            logger.warning(f"消息档案库 {reason}。一分钟内相同类型的提醒将合并。")
            self.warning_after = time.monotonic() + 60

    async def capture(self, event: AstrMessageEvent):
        scope, mode = self.access(event)
        if not mode:
            return
        try:
            for msg in qq.messages(event):
                if msg["text"].lstrip("/ ").startswith("档案库"):
                    continue
                try:
                    await self.inbox.ingest(event, scope, msg)
                except LookupError:
                    continue  # A forgotten message must stay deleted.
                except ValueError:
                    self._warn("跳过与档案不一致的单条记录")
                    continue  # A stale quote must not discard the current message.
        except Exception as exc:
            self._warn("本条归档失败 " + type(exc).__name__)

    def _want_cache(self, entry):
        kind = entry["kind"]
        if self.cfg.get("cache_" + kind, kind in ("image", "video", "record", "file")):
            return True
        return kind == "file" and self.cfg.get("cache_video", True) and Path(entry["name"]).suffix.lower() in {
            ".mp4", ".m4v", ".webm", ".mov", ".avi", ".mpeg", ".mpg", ".mkv",
        }

    async def original(self, event, scope, ident, *, pin=False, _local_voice_only=False, _pending=None):
        # Manual requests and prefetches for the same attachment converge here.
        # Authorization is checked independently for each caller after waiting.
        self.check(event, scope)
        lock = self._locks.setdefault((scope, ident), asyncio.Lock())
        async with lock:
            self.check(event, scope)
            if _pending is not None and not _pending():
                raise PermissionError("待办已取消")
            return await self._original(event, scope, ident, pin, _local_voice_only, _pending)

    async def _original(self, event, scope, ident, pin, _local_voice_only, pending):
        info = await asyncio.to_thread(self.store.source_info, scope, ident)
        path = await asyncio.to_thread(self.store.blob, scope, ident)
        repair = None
        if path:
            if info["size"] > self.max_bytes:
                raise ValueError("已超出当前单件读取上限。")
            data = await asyncio.to_thread(path.read_bytes)
            proof = await asyncio.to_thread(self.store.origin, scope, ident)
            try:
                await asyncio.to_thread(qq.validate_original, info, data, **proof)
            except ValueError:
                if not info["cached"]:
                    raise ValueError("已收藏原件与 QQ 校验信息冲突，保留收藏并停止交付。") from None
                repair, path = path.name, None
        if not path:
            self.check(event, scope)
            ref = await asyncio.to_thread(self.store.native_ref, scope, ident)
            self.check(event, scope)
            limit = self.max_bytes
            if pending is not None:
                if not pending():
                    raise PermissionError("待办已取消")
                limit = min(limit, self.quota)
            if _local_voice_only:
                if ref:
                    return  # Never bypass an authoritative native reference.
                data = await qq.late_voice(event, info, limit)
                if data is None:
                    return  # Still being written, nothing to commit yet.
            elif ref and (info["mid"].startswith("nt:") or self.native.available()):
                data = await roaming.original(self, event, scope, info, ref)
            else:
                data = await qq.fetch(event, info, limit)
            proof = await asyncio.to_thread(self.store.origin, scope, ident)
            await asyncio.to_thread(qq.validate_original, info, data, **proof)
        self.check(event, scope)
        if not path or pin:
            qq._check_size(len(data), self.max_bytes)
            guard = None
            if pending is not None:
                def guard():
                    if not pending():
                        return False
                    qq._check_size(len(data), min(self.max_bytes, self.quota))
                    return True
                if not guard():
                    raise PermissionError("待办已取消")
            elif not pin and len(data) > self.quota:
                # A manual read beyond cache capacity need not evict other originals.
                return await asyncio.to_thread(self.store.info, scope, ident), data
            info = await asyncio.to_thread(self.store.save, scope, ident, data, cached=not pin,
                                           repair=repair, pending=guard)
            if not pin:
                await asyncio.to_thread(self.store.trim, scope, self.quota)
                info = await asyncio.to_thread(self.store.info, scope, ident)
        self.check(event, scope)
        info.pop("real_seq", None)
        info.pop("ts", None)
        return info, data

    async def publish(self, event, data: bytes, name: str, kind: str = "file"):
        """Import bytes produced by another plugin without granting filesystem access."""
        scope, _ = self.access(event)
        self.check(event, scope)
        if not isinstance(data, bytes) or not 0 < len(data) <= self.max_bytes:
            raise ValueError("内容为空或超出单件上限。")
        msg = dict(mid="local-" + secrets.token_hex(12), ts=int(time.time()),
                   sender=event.get_self_id(), nick="档案库", text="",
                   attachments=[dict(kind=kind, name=name)])
        item = await asyncio.to_thread(self.store.ingest, scope, msg)
        try:
            self.check(event, scope)
            return await asyncio.to_thread(self.store.save, scope, item["attachments"][0]["id"], data)
        except Exception:
            await asyncio.to_thread(self.store.forget, scope, item["id"])
            raise

    async def on_request(self, event: AstrMessageEvent, req: ProviderRequest):
        # Some runners carry a previous request's tools forward. Drop these
        # event-bound instances even when this room has no archive permission.
        if req.func_tool:
            allowed = self.delegation_enabled(event)
            req.func_tool = ToolSet([
                t for t in req.func_tool.tools if not _room_tool(t)
                and (not ArchiveFetch.owns(t)
                     or (allowed and getattr(t, "_wrapped", t) is self.fetch_tool))
            ])
        scope, mode = self.access(event)
        if not mode:
            return
        # Never add room-bound tools to the host's potentially shared registry.
        tools = ToolSet(list(req.func_tool.tools) if req.func_tool else [])
        candidates = list(make_tools(self, event, scope, tools))
        if req.conversation:
            _, selected, _ = await self.context.persona_manager.resolve_selected_persona(
                umo=event.unified_msg_origin, platform_name=event.get_platform_name(),
            )
            candidates = resolve_tools(selected.get("tools") if selected else None, candidates)
        for tool in candidates:
            if not tools.get_tool(tool.name):
                tools.add_tool(tool)
        req.func_tool = tools

    async def finish_exports(self, event, run_context, response):
        """A child can outlive the parent QQ event. Release files on its own turn."""
        for path in self._exports.pop(id(run_context.context), ()):
            path.unlink(missing_ok=True)

    async def terminate(self):
        self.closed = True
        self.attachment_sink = None
        self.fetch_tool.active = False
        for paths in self._exports.values():
            for path in paths:
                path.unlink(missing_ok=True)
        self._exports.clear()
        if isinstance(self.native, NativeTransport):
            await asyncio.to_thread(self.native.detach)
        await self.inbox.close()
