"""Bind one locally running OneBot adapter, only at the user's request."""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .onebot_helpers import build_ob11_ws_url, merge_ob11_reverse_ws_client

_INELIGIBLE = {
    "none": "请先在 AstrBot 创建并启用一个 OneBot v11 机器人。",
    "multiple": "启用了多个 OneBot 机器人，无法自动选择。请只保留一个启用。",
    "adapter": "已存在旧的扫码适配器，请勿重复连接。",
    "unavailable": "请检查 OneBot 是否已正常启动，并使用本机监听地址。",
}
_LOGIN_PENDING = {
    "scanned": "已扫码，请在手机 QQ 上确认登录。",
    "initializing": "QQ 正在登录，请稍候。",
    "disconnected": "QQ 已掉线，请在控制台确认恢复后再连接。",
}


class _Problem(Exception):
    """Only static, user-facing diagnostic text may be placed here."""


def _merge(config, target, token, name):
    """Do not let the legacy name match retarget an unrelated client."""
    if not isinstance(config, dict) or not isinstance(config.get("network"), dict):
        raise _Problem("NapCat 网络配置格式异常，未写入。")
    clients = config["network"].get("websocketClients", [])
    if not isinstance(clients, list) or any(not isinstance(c, dict) for c in clients):
        raise _Problem("已有 WebSocket 客户端格式异常，未写入。")
    aliases = {target, target.replace("127.0.0.1", "localhost").replace("[::1]", "localhost")}
    indices = []
    for i, client in enumerate(clients):
        if str(client.get("url", "")).rstrip("/") in aliases:
            indices.append(i)
        elif client.get("name") == name:
            raise _Problem("同名客户端已指向其他地址，请在 NapCat 核对，未覆盖。")
    if len(indices) > 1:
        raise _Problem("有多个客户端指向这个机器人，请先在 NapCat 核对。")
    if indices:
        # Normalise loopback aliases only in the transient copy.
        clients = list(clients)
        i = indices[0]
        clients[i] = {**clients[i], "url": target}
        source = {**config, "network": {**config["network"], "websocketClients": clients}}
    else:
        source = config
    updated, _ = merge_ob11_reverse_ws_client(
        source, ws_url=target, ws_token=token, client_name=name
    )
    return updated, updated != config


class PanelConnection:
    def __init__(
        self, context: Any, webui_url: str, credential: Callable[[], Awaitable[str]]
    ):
        self._context = context
        self._credential = credential
        self._jwt = ""
        self._lock = asyncio.Lock()
        # No userinfo, paths, query parameters, DNS destinations or proxy lookup.
        match = re.fullmatch(
            r"(https?)://(127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?/?",
            webui_url.strip().lower(),
        )
        self._base = ""
        if match and int(match[3] or 1) <= 65535:
            self._base = match[0].rstrip("/").replace("localhost", "127.0.0.1")

    def _bot(self):
        bots = []
        for inst in self._context.platform_manager.platform_insts:
            cfg = inst.config
            if cfg.get("enable") is True and cfg.get("type") in ("aiocqhttp", "napcat_qr"):
                bots.append(inst)
        if len(bots) != 1:
            return ("multiple" if bots else "none"), None, None
        inst = bots[0]
        if inst.config["type"] == "napcat_qr":
            return "adapter", None, None
        if getattr(inst.status, "value", inst.status) != "running":
            return "unavailable", None, None
        if not isinstance(inst.config.get("ws_reverse_token") or "", str):
            return "unavailable", None, None
        host = str(inst.host).strip().lower()
        if host in ("::1", "[::1]", "::", "[::]"):
            host = "[::1]"
        elif host in ("localhost", "127.0.0.1", "0.0.0.0"):
            host = "127.0.0.1"
        else:
            return "unavailable", None, None
        port = int(inst.port)
        if not 1 <= port <= 65535:
            return "unavailable", None, None
        return "ready", inst, build_ob11_ws_url(host, port)

    async def _post(self, session, path, payload=None):
        if not self._base:
            raise _Problem("自动连接仅支持本机 NapCat WebUI。")
        for attempt in range(2):
            if not self._jwt:
                self._jwt = await self._credential()
            if not self._jwt:
                raise _Problem("未取得 NapCat 登录凭据，请检查本机 WebUI 设置。")
            async with session.post(
                self._base + "/api/" + path,
                json=payload or {},
                headers={"Authorization": f"Bearer {self._jwt}"},
                allow_redirects=False,
            ) as res:
                if res.status not in (200, 401, 403):
                    raise _Problem("NapCat WebUI 请求失败，请检查本机服务。")
                data = await res.json() if res.status == 200 else {}
                if res.status != 200 or data.get("message") == "Unauthorized":
                    self._jwt = ""
                    if not attempt and payload is None:
                        continue
                    raise _Problem("NapCat 鉴权失败，请检查本机 WebUI 设置。")
                if data.get("code") != 0:
                    raise _Problem("NapCat 未接受请求，请检查 QQ 登录状态及 OneBot 配置。")
                return data.get("data")

    async def _qq(self, session):
        data = await self._post(session, "QQLogin/CheckLoginStatus")
        # NapCat reports isLogin=false until the QQ core is online, even after scanning.
        phase = data.get("loginPhase")
        if data.get("isOffline") is True or phase in ("offline", "reconnecting"):
            return "disconnected"
        if phase == "qrcode_scanned":
            return "scanned"
        if (
            phase == "initializing" or data.get("qrLoginAccepted") is True
            or (data.get("isLogin") is True and data.get("coreReady") is False)
        ):
            return "initializing"
        if data.get("isLogin") is False:
            return "signed_out"
        if data.get("isLogin") is True and data.get("coreReady", True) is True:
            return "signed_in"
        return "unknown"

    async def _require_login(self, session):
        qq = await self._qq(session)
        if qq != "signed_in":
            raise _Problem(_LOGIN_PENDING.get(qq, "请先在 NapCat 登录 QQ，完成后再连接。"))

    async def _account(self, session):
        info = await self._post(session, "QQLogin/GetQQLoginInfo")
        uin = str(info.get("uin") or "")
        if not uin.isdecimal() or info.get("online") is False:
            raise _Problem("暂时无法确认当前 QQ 账号，请等登录完成后再试。")
        return uin

    @staticmethod
    def _socket(inst, account):
        api = getattr(inst.bot, "_wsr_api_clients", {})
        events = getattr(inst.bot, "_wsr_event_clients", set())
        if not api and not events:
            return "ready"
        if account and account in {str(key) for key in api} and events:
            return "connected"
        return "unavailable"

    async def status(self, online: bool, has_token: bool) -> dict:
        """Read login and live socket state, never OneBot configuration."""
        qq = "unknown" if online else "offline"
        bot, port = "unavailable", None
        async with self._lock:
            try:
                bot, inst, _ = self._bot()
                if inst:
                    port = int(inst.port)
                if not (online and has_token):
                    self._jwt = ""
                else:
                    async with aiohttp.ClientSession(
                        timeout=aiohttp.ClientTimeout(total=4), trust_env=False
                    ) as session:
                        qq = await self._qq(session)
                        if inst and self._socket(inst, None) != "ready":
                            account = await self._account(session) if qq == "signed_in" else None
                            bot = self._socket(inst, account)
            except Exception:
                qq = "unknown" if online else "offline"
        return {
            "qq": qq, "bot": bot, "port": port,
            "can_link": qq == "signed_in" and bot == "ready",
        }

    async def connect(self) -> dict:
        """Provision a reverse WS client. Success does not mean it is online yet."""
        async with self._lock:
            try:
                state, inst, url = self._bot()
                if state != "ready":
                    raise _Problem(_INELIGIBLE[state])
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=6), trust_env=False
                ) as session:
                    await self._require_login(session)
                    account = await self._account(session)
                    state = self._socket(inst, account)
                    if state == "connected":
                        return {"ok": True, "changed": False}
                    if state != "ready":
                        raise _Problem("已有其他账号或未完成的连接，请先核对。")
                    config = await self._post(session, "OB11Config/GetConfig")
                    token = inst.config.get("ws_reverse_token") or ""
                    updated, changed = _merge(config, url, token, f"AstrBot_{inst.config['id']}")
                    if changed:
                        # Both account and adapter may change between the two requests.
                        await self._require_login(session)
                        if await self._account(session) != account:
                            raise _Problem("登录账号已变化，未写入，请刷新后重试。")
                        _, current, destination = self._bot()
                        if (
                            current is not inst or destination != url
                            or self._socket(inst, account) != "ready"
                            or (inst.config.get("ws_reverse_token") or "") != token
                        ):
                            raise _Problem("QQ 或机器人状态已变化，未写入，请刷新后重试。")
                        await self._post(
                            session, "OB11Config/SetConfig",
                            {"config": json.dumps(updated, ensure_ascii=False)},
                        )
                    return {"ok": True, "changed": changed}
            except _Problem as exc:
                return {"ok": False, "error": str(exc)}
            except Exception:
                return {"ok": False, "error": "无法确认连接结果，请检查本机 NapCat 和 OneBot 状态。"}
