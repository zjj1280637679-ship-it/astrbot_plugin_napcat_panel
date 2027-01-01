"""Optional inline media for a native worker. No provider selection or extra inference."""

from __future__ import annotations

import json
import re
from copy import copy
from types import SimpleNamespace

import filetype

from .faults import Fault
from .names import FETCH, OLD_FETCH

# Keep the inline budget per request, not per tool call.
_LIMIT = 64 * 1024 * 1024
_MIME = {
    "application/pdf", "image/png", "image/jpeg", "image/webp", "image/heic", "image/heif",
    "audio/wav", "audio/mpeg", "audio/ogg", "audio/flac", "audio/aac", "audio/mp4",
    "video/mp4", "video/quicktime", "video/webm", "video/mpeg", "video/x-msvideo",
}
_ALIAS = {"audio/x-wav": "audio/wav", "audio/x-flac": "audio/flac", "audio/m4a": "audio/mp4",
          "audio/x-m4a": "audio/mp4", "audio/mp3": "audio/mpeg", "video/avi": "video/x-msvideo"}


def _runner(ctx):
    """Match this exact live invocation, not a different task from the same group."""
    if not getattr(ctx, "is_subagent", False):
        return None
    try:
        ref = ctx.agent_session
        session = ctx._runtime._sessions.get(("subagent", ref.session_id))
        runner = session._runner
        if (ref.runtime == "astrbot" and not getattr(session, "closed", False)
                and runner.run_context.context is ctx
                and session.umo == ctx.event.unified_msg_origin and not runner.streaming
                and session.conversation.provider_id == runner.provider.provider_config["id"]):
            return runner
    except (AttributeError, KeyError, TypeError):
        pass
    return None


def _live(ctx, provider):
    manager = getattr(getattr(ctx, "context", None), "provider_manager", None)
    registry = getattr(manager, "inst_map", None)
    cfg = provider.provider_config
    return (cfg.get("enable", True) is True and getattr(provider, "client", None) is not None
            and (not isinstance(registry, dict) or registry.get(cfg["id"]) is provider))


def _receipt(response):
    if not response or response.name not in (FETCH, OLD_FETCH):
        return None
    try:
        # AstrBot may append a step-budget notice to the final JSON result.
        item, _ = json.JSONDecoder().raw_decode(response.response["content"].lstrip())
        if isinstance(item, dict) and item.get("attached") is True and isinstance(item.get("id"), str):
            return item["id"]
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


class _Batch:
    """One child runner, one batch. Only its SDK request gets the original bytes."""

    def __init__(self, ctx, runner):
        self.ctx = ctx
        self.runner = runner
        self.source = runner.provider
        self.pending = {}
        self.sending = False
        view = copy(self.source)
        self.forward = view.text_chat
        view.text_chat = self.text_chat
        view._query = self
        runner.provider = view
        # The turn may end after tool dispatch, before the next model call.
        session = ctx._runtime._sessions["subagent", ctx.agent_session.session_id]
        task = getattr(getattr(session, "active_turn", None), "_task", None)
        if task is not None:
            task.add_done_callback(self.release)

    def release(self, _=None):
        self.pending.clear()
        if self.runner and getattr(self.runner.provider, "_query", None) is self:
            self.runner.provider = self.source
        self.runner = self.ctx = self.source = self.forward = None

    async def text_chat(self, *args, **kwargs):
        # One native text_chat may retry several API keys. Keep this batch local.
        self.sending = True
        try:
            return await self.forward(*args, **kwargs)
        finally:
            self.release()

    async def __call__(self, *args, client=None, **kwargs):
        from google.genai import types

        async def send(*, contents, model, **settings):
            runner = _runner(self.ctx)
            if (runner is None or runner is not self.runner or runner.provider._query is not self
                    or not _live(self.ctx, self.source)
                    or not contents or contents[-1].role != "user"):
                raise PermissionError("子代理会话已变化，未交付附件。")
            latest = contents[-1].model_copy(deep=True)
            sent = set()
            for part in list(latest.parts or []):
                response = part.function_response
                ident = _receipt(response)
                if ident not in self.pending or ident in sent:
                    continue
                mime, data, authorized = self.pending[ident]
                if authorized() is False:
                    raise PermissionError("当前会话已关闭附件交付。")
                if re.search(r"(?:^|/)gemini-[3-9]", model.lower()):
                    blob = types.FunctionResponsePart.from_bytes(data=data, mime_type=mime)
                    response.parts = [*(response.parts or []), blob]
                else:
                    latest.parts.append(types.Part.from_bytes(data=data, mime_type=mime))
                sent.add(ident)
            if not sent or sent != self.pending.keys():
                raise PermissionError("附件与工具回执不符，未交付。")
            return await client.models.generate_content(
                contents=[*contents[:-1], latest], model=model, **settings
            )

        # AstrBot keeps its own retry policy. Revalidate on every native SDK attempt.
        proxy = SimpleNamespace(models=SimpleNamespace(generate_content=send))
        try:
            return await self.source._query(*args, client=proxy, **kwargs)
        finally:
            if not self.sending:
                self.release()


def attach(context, info, data, authorized) -> bool:
    """Bind authorized bytes to the current native tool result, or decline unsupported input."""
    runner = _runner(context.context)
    if runner is None:
        return False
    try:
        from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
    except ImportError:
        return False
    if not isinstance(runner.provider, ProviderGoogleGenAI):
        return False
    mime = filetype.guess_mime(data)
    mime = _ALIAS.get(mime, mime)
    if mime not in _MIME:
        return False
    if authorized() is False:
        raise PermissionError("当前会话已关闭附件交付。")
    ident = info["id"]
    query = runner.provider._query
    batch = query if isinstance(query, _Batch) else None
    if not _live(context.context, batch.source if batch else runner.provider):
        raise PermissionError("原提供商已停用或变更。")
    if batch and batch.ctx is not context.context:
        raise PermissionError("子代理会话不匹配。")
    pending = batch.pending if batch else {}
    if ident in pending:
        if pending[ident][1] != data:
            raise Fault("attachment_content_changed", "附件内容已变化，请重新取件。")
        return True
    if len(data) + sum(len(row[1]) for row in pending.values()) > _LIMIT:
        return False
    batch = batch or _Batch(context.context, runner)
    batch.pending[ident] = (mime, data, authorized)
    return True
