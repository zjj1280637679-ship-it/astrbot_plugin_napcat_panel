from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import time
from collections.abc import Awaitable
from pathlib import Path
from typing import Any, cast

import aiohttp

from astrbot.api import logger
from astrbot.api.platform import PlatformMetadata
from astrbot.core.platform.register import (
    platform_cls_map,
    platform_registry,
    register_platform_adapter,
)
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
    AiocqhttpAdapter,
)

ADAPTER_TYPE = "napcat_qr"
ADAPTER_DISPLAY_NAME = "NapCat QQ (扫码直连)"

NAPCAT_QR_DEFAULT_CONFIG_TMPL: dict[str, Any] = {
    "id": "napcat_qq",
    "type": ADAPTER_TYPE,
    "enable": False,
    "napcat_webui_url": "http://127.0.0.1:6099",
    "napcat_webui_token": "",
    "napcat_shell_dir": "",
    "bot_qq": "",
    "auto_start_napcat": False,
    "try_quick_login": True,
    "auto_sync_ob11": True,
    "ws_reverse_host": "127.0.0.1",
    "ws_reverse_port": 6199,
    "ws_reverse_token": "",
}

NAPCAT_QR_CONFIG_METADATA: dict[str, dict[str, Any]] = {
    "napcat_webui_url": {
        "description": "NapCat WebUI 地址",
        "type": "string",
        "hint": "本机 NapCat WebUI 地址，默认 http://127.0.0.1:6099。",
    },
    "napcat_webui_token": {
        "description": "NapCat WebUI Token（可选）",
        "type": "string",
        "secret": True,
        "hint": "留空且填了 NapCat Shell 根目录时，会自动读取本机 webui.json 中的 Token。",
    },
    "napcat_shell_dir": {
        "description": "NapCat Shell 根目录（可选）",
        "type": "string",
        "hint": "包含 NapCatWinBootMain.exe 与 QQ.exe 的目录；填入后支持自动读取 Token 与无黑框静默拉起 NapCat。",
    },
    "bot_qq": {
        "description": "快捷登录 QQ 号（可选）",
        "type": "string",
        "hint": "留空则直接拉取二维码扫码；填入后优先尝试免扫码快捷登录，失败再自动切二维码。",
    },
    "auto_start_napcat": {
        "description": "随适配器静默启动 NapCat",
        "type": "bool",
        "hint": "开启且填写了 NapCat Shell 根目录时，若 NapCat 离线则自动无黑框拉起。",
    },
    "try_quick_login": {
        "description": "优先尝试免扫码快捷登录",
        "type": "bool",
        "hint": "当填了 bot_qq 且 NapCat 存在有效登录票据时自动秒登，无票据则无缝切换二维码。",
    },
    "auto_sync_ob11": {
        "description": "登录后自动配通 OneBot v11 反向 WS",
        "type": "bool",
        "hint": "QQ 登录成功后自动把本适配器的反向 WS 地址与 Token 同步写入 NapCat，免手动配置网络。",
    },
    "ws_reverse_host": {
        "description": "反向 WebSocket 监听地址",
        "type": "string",
        "hint": "默认 127.0.0.1（若 NapCat 在远程/Docker 中可改为 0.0.0.0）。",
    },
    "ws_reverse_port": {
        "description": "反向 WebSocket 监听端口",
        "type": "int",
        "hint": "默认 6199；多 QQ 号并存时请为每个实例分配不同端口。",
    },
    "ws_reverse_token": {
        "description": "反向 WebSocket 鉴权 Token（可选）",
        "type": "string",
        "secret": True,
        "hint": "开启自动配通时会自动同步到 NapCat 侧，保证两端一致。",
    },
}

NAPCAT_QR_I18N_RESOURCES: dict[str, dict[str, dict[str, str]]] = {
    "zh-CN": {
        k: {"description": v["description"], "hint": v["hint"]}
        for k, v in NAPCAT_QR_CONFIG_METADATA.items()
    },
    "en-US": {
        "napcat_webui_url": {
            "description": "NapCat WebUI URL",
            "hint": "Local NapCat WebUI base URL, default http://127.0.0.1:6099.",
        },
        "napcat_webui_token": {
            "description": "NapCat WebUI Token (Optional)",
            "hint": "Leave empty if NapCat Shell Directory is set to auto-read webui.json.",
        },
        "napcat_shell_dir": {
            "description": "NapCat Shell Directory (Optional)",
            "hint": "Directory containing NapCatWinBootMain.exe and QQ.exe for auto-token & silent launch.",
        },
        "bot_qq": {
            "description": "Quick-Login QQ UIN (Optional)",
            "hint": "Leave empty for QR login, or set a QQ number to try quick-login first.",
        },
        "auto_start_napcat": {
            "description": "Auto-Start NapCat Silently",
            "hint": "Silently start NapCat Shell when offline if NapCat Shell Directory is configured.",
        },
        "try_quick_login": {
            "description": "Prefer Quick Login Before QR",
            "hint": "Attempt NapCat quick-login when bot_qq is provided; falls back to QR automatically.",
        },
        "auto_sync_ob11": {
            "description": "Auto-Sync OneBot v11 Reverse WS",
            "hint": "Automatically write matching Reverse WS endpoint and token into NapCat after QQ login.",
        },
        "ws_reverse_host": {
            "description": "Reverse WebSocket Bind Host",
            "hint": "Default 127.0.0.1 (use 0.0.0.0 if NapCat connects from Docker/LAN).",
        },
        "ws_reverse_port": {
            "description": "Reverse WebSocket Bind Port",
            "hint": "Default 6199; assign distinct ports when running multiple QQ accounts.",
        },
        "ws_reverse_token": {
            "description": "Reverse WebSocket Token (Optional)",
            "hint": "Automatically synced to NapCat when Auto-Sync OneBot v11 is enabled.",
        },
    },
}


def build_ob11_ws_url(ws_host: str, ws_port: int) -> str:
    host = str(ws_host or "127.0.0.1").strip()
    if host in ("", "0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    return f"ws://{host}:{int(ws_port)}/ws"


def merge_ob11_reverse_ws_client(
    ob11_cfg: dict[str, Any],
    *,
    ws_url: str,
    ws_token: str,
    client_name: str = "AstrBot_AutoQR",
) -> tuple[dict[str, Any], bool]:
    """Ensure NapCat OB11 config contains an enabled reverse WS client matching ws_url & ws_token.
    Returns (updated_config, changed)."""
    cfg = json.loads(json.dumps(ob11_cfg or {}))
    network = cfg.setdefault("network", {})
    clients = network.setdefault("websocketClients", [])
    if not isinstance(clients, list):
        clients = []
        network["websocketClients"] = clients

    norm_target = ws_url.rstrip("/")
    for item in clients:
        if not isinstance(item, dict):
            continue
        cur_url = str(item.get("url") or "").rstrip("/")
        if cur_url == norm_target or str(item.get("name") or "") == client_name:
            changed = False
            desired = {
                "enable": True,
                "url": ws_url,
                "messagePostFormat": "array",
                "token": ws_token,
            }
            for k, v in desired.items():
                if item.get(k) != v:
                    item[k] = v
                    changed = True
            return cfg, changed

    clients.append(
        {
            "enable": True,
            "name": client_name,
            "url": ws_url,
            "reportSelfMessage": False,
            "messagePostFormat": "array",
            "token": ws_token,
            "debug": False,
            "heartInterval": 30000,
            "reconnectInterval": 5000,
        }
    )
    return cfg, True


def _hidden_popen(cmd: list[str], cwd: str, env: dict[str, str] | None = None) -> subprocess.Popen[Any]:
    si = None
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
    return subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        startupinfo=si,
        close_fds=True,
    )


class NapCatQRAdapter(AiocqhttpAdapter):
    """AstrBot native platform adapter wrapping AiocqhttpAdapter (OneBot v11) with
    built-in NapCat WebUI QR-code login exposure (`get_stats()['napcat_qr']`)
    and automatic bidirectional OneBot v11 Reverse WebSocket provisioning."""

    def __init__(
        self,
        platform_config: dict[str, Any],
        platform_settings: dict[str, Any],
        event_queue: asyncio.Queue,
    ) -> None:
        cfg = dict(platform_config or {})
        cfg.setdefault("ws_reverse_host", "127.0.0.1")
        cfg.setdefault("ws_reverse_port", 6199)
        cfg.setdefault("ws_reverse_token", "")
        super().__init__(cfg, platform_settings, event_queue)

        # Keep metadata.name == "aiocqhttp" so 100% of existing QQ plugins recognize events natively!
        self.metadata = PlatformMetadata(
            name="aiocqhttp",
            description="通过 NapCat WebUI 在 AstrBot 机器人页面直接扫码登录 QQ，并自动配通 OneBot v11 反向 WebSocket。",
            id=cast(str, self.config.get("id") or "napcat_qq"),
            adapter_display_name=ADAPTER_DISPLAY_NAME,
            logo_path="logo.png",
            support_streaming_message=False,
        )

        self.napcat_webui_url = str(
            cfg.get("napcat_webui_url") or "http://127.0.0.1:6099"
        ).rstrip("/")
        self.napcat_webui_token = str(cfg.get("napcat_webui_token") or "").strip()
        shell_raw = str(cfg.get("napcat_shell_dir") or "").strip()
        self.napcat_shell_dir = Path(shell_raw) if shell_raw else None
        self.bot_qq = str(cfg.get("bot_qq") or "").strip()
        self.auto_start_napcat = bool(cfg.get("auto_start_napcat", False))
        self.try_quick_login = bool(cfg.get("try_quick_login", True))
        self.auto_sync_ob11 = bool(cfg.get("auto_sync_ob11", True))
        self.ws_reverse_token = str(cfg.get("ws_reverse_token") or "")

        # Live QR & supervisor telemetry exposed via get_stats()
        self._qr_url: str | None = None
        self._qr_status: str = "正在连接 NapCat WebUI..."
        self._qr_error: str | None = None
        self._napcat_online: bool = False
        self._qq_logged_in: bool = False
        self._logged_in_uin: str = ""
        self._ob11_synced: bool = False
        self._ws_connected: bool = False
        self._credential: str = ""
        self._quick_login_attempted: bool = False
        self._last_qr_refresh_ts: float = 0.0
        self._last_launch_ts: float = 0.0
        self._launch_cooldown_s: float = 45.0
        self._launch_lock = asyncio.Lock()
        self._supervisor_stop = asyncio.Event()
        self._supervisor_task: asyncio.Task[Any] | None = None

        @self.bot.on_websocket_connection
        def _on_nc_ws_connected(_) -> None:
            self._ws_connected = True
            logger.info(f"[napcat_qr] OneBot v11 reverse WS connected (id={self.metadata.id}).")

    def _resolve_napcat_token(self) -> str:
        if self.napcat_webui_token:
            return self.napcat_webui_token
        if self.napcat_shell_dir and self.napcat_shell_dir.exists():
            cands = sorted(
                (self.napcat_shell_dir / "versions").glob(
                    "*/resources/app/napcat/config/webui.json"
                )
            )
            if cands:
                try:
                    data = json.loads(cands[-1].read_text(encoding="utf-8-sig"))
                    tok = str(data.get("token") or "").strip()
                    if tok:
                        return tok
                except Exception as exc:
                    logger.warning(f"[napcat_qr] Failed reading webui.json: {exc}")
        return ""

    async def _napcat_login_jwt(self, sess: aiohttp.ClientSession) -> str:
        tok = self._resolve_napcat_token()
        if not tok:
            self._qr_error = "未配置 NapCat WebUI Token（请填写 napcat_webui_token 或 napcat_shell_dir）"
            self._qr_status = "缺少 NapCat Token"
            return ""
        h = hashlib.sha256(f"{tok}.napcat".encode("utf-8")).hexdigest()
        async with sess.post(
            f"{self.napcat_webui_url}/api/auth/login",
            json={"hash": h},
            timeout=aiohttp.ClientTimeout(total=5.0),
        ) as resp:
            if resp.status == 200:
                data = await resp.json()
                cred = str(((data or {}).get("data") or {}).get("Credential") or "").strip()
                if cred:
                    self._credential = cred
                    self._qr_error = None
                    return cred
            self._qr_error = f"NapCat WebUI Token 鉴权失败 (HTTP {resp.status})"
            self._qr_status = "NapCat 鉴权失败"
            return ""

    async def _nc_post(
        self,
        sess: aiohttp.ClientSession,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self._credential:
            if not await self._napcat_login_jwt(sess):
                return None
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._credential}"}
            async with sess.post(
                f"{self.napcat_webui_url}{path}",
                json=payload or {},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=6.0),
            ) as resp:
                if resp.status == 401 and attempt == 0:
                    self._credential = ""
                    if not await self._napcat_login_jwt(sess):
                        return None
                    continue
                if resp.status != 200:
                    return None
                return await resp.json()
        return None

    def _is_napcat_process_running(self) -> bool:
        if os.name != "nt":
            return False
        try:
            res = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq NapCatWinBootMain.exe", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=3.0,
            )
            return "NapCatWinBootMain.exe" in (res.stdout or "")
        except Exception:
            return False

    async def _maybe_launch_napcat(self) -> bool:
        if not self.auto_start_napcat or not self.napcat_shell_dir:
            return False
        async with self._launch_lock:
            now = time.monotonic()
            if self._last_launch_ts > 0.0 and (now - self._last_launch_ts) < self._launch_cooldown_s:
                return False
            boot_exe = self.napcat_shell_dir / "NapCatWinBootMain.exe"
            if not boot_exe.exists():
                return False
            if await asyncio.to_thread(self._is_napcat_process_running):
                self._last_launch_ts = now
                return False
            qq_exe = self.napcat_shell_dir / "QQ.exe"
            hook_dll = self.napcat_shell_dir / "NapCatWinBootHook.dll"
            env = dict(os.environ)
            napcat_dirs = list((self.napcat_shell_dir / "versions").glob("*/resources/app/napcat"))
            if napcat_dirs:
                nd = napcat_dirs[0]
                env["NAPCAT_PATCH_PACKAGE"] = str(nd / "qqnt.json")
                env["NAPCAT_LOAD_PATH"] = str(nd / "loadNapCat.js")
                env["NAPCAT_INJECT_PATH"] = str(hook_dll)
                env["NAPCAT_LAUNCHER_PATH"] = str(boot_exe)
                env["NAPCAT_MAIN_PATH"] = str(nd / "napcat.mjs")
            if qq_exe.exists() and hook_dll.exists():
                cmd = [str(boot_exe), str(qq_exe), str(hook_dll)] + (
                    ["-q", self.bot_qq] if self.bot_qq else []
                )
            else:
                cmd = [str(boot_exe)] + ([self.bot_qq] if self.bot_qq else [])
            _hidden_popen(cmd, str(self.napcat_shell_dir), env=env)
            self._last_launch_ts = now
            logger.info(f"[napcat_qr] Silently launched NapCat from {boot_exe}")
            return True

    async def _sync_ob11_config_if_needed(self, sess: aiohttp.ClientSession) -> None:
        if not self.auto_sync_ob11 or self._ob11_synced:
            return
        res = await self._nc_post(sess, "/api/OB11Config/GetConfig")
        if not res or res.get("code") != 0 or not isinstance(res.get("data"), dict):
            return
        ws_url = build_ob11_ws_url(str(self.host), int(self.port))
        updated, changed = merge_ob11_reverse_ws_client(
            res["data"],
            ws_url=ws_url,
            ws_token=self.ws_reverse_token,
            client_name=f"AstrBot_{self.metadata.id}",
        )
        if changed:
            set_res = await self._nc_post(
                sess,
                "/api/OB11Config/SetConfig",
                {"config": json.dumps(updated, ensure_ascii=False)},
            )
            if set_res and set_res.get("code") == 0:
                self._ob11_synced = True
                logger.info(f"[napcat_qr] Synced NapCat OB11 reverse WS -> {ws_url}")
            else:
                logger.warning(f"[napcat_qr] OB11Config SetConfig returned: {set_res}")
        else:
            self._ob11_synced = True

    async def _poll_once(self, sess: aiohttp.ClientSession) -> None:
        try:
            async with sess.get(
                f"{self.napcat_webui_url}/webui/",
                timeout=aiohttp.ClientTimeout(total=2.5),
            ) as r:
                online = r.status == 200
        except Exception:
            online = False

        self._napcat_online = online
        if not online:
            self._qq_logged_in = False
            self._ws_connected = False
            self._qr_url = None
            self._qr_status = "NapCat 离线，等待启动..."
            await self._maybe_launch_napcat()
            return

        status_res = await self._nc_post(sess, "/api/QQLogin/CheckLoginStatus")
        if not status_res or status_res.get("code") != 0:
            return
        data = status_res.get("data") or {}
        is_login = bool(data.get("isLogin"))
        phase = str(data.get("loginPhase") or "")
        qr_url = str(data.get("qrcodeurl") or "").strip()
        login_err = str(data.get("loginError") or "").strip()

        if is_login:
            self._qq_logged_in = True
            self._qr_url = None
            self._qr_error = None
            if not self._logged_in_uin:
                info_res = await self._nc_post(sess, "/api/QQLogin/GetQQLoginInfo")
                if info_res and info_res.get("code") == 0:
                    info = info_res.get("data") or {}
                    self._logged_in_uin = str(info.get("uin") or "").strip()
            uin_hint = f" (QQ {self._logged_in_uin})" if self._logged_in_uin else ""
            self._qr_status = f"已登录{uin_hint}"
            await self._sync_ob11_config_if_needed(sess)
            return

        # Not logged in yet
        self._qq_logged_in = False
        self._ob11_synced = False
        self._ws_connected = False
        if login_err:
            self._qr_error = login_err

        # Try one-shot quick login when bot_qq is configured
        if self.bot_qq and self.try_quick_login and not self._quick_login_attempted:
            self._quick_login_attempted = True
            ql_res = await self._nc_post(sess, "/api/QQLogin/GetQuickLoginList")
            ql_list = (ql_res or {}).get("data") or []
            available_uins = {
                str(x.get("uin") or "") for x in ql_list if isinstance(x, dict)
            }
            if self.bot_qq in available_uins:
                self._qr_status = f"正在尝试快捷登录 QQ {self.bot_qq}..."
                await self._nc_post(sess, "/api/QQLogin/SetQuickLogin", {"uin": self.bot_qq})
                return

        # Fetch or periodically refresh QQ QR code
        now = time.time()
        if not qr_url:
            qr_res = await self._nc_post(sess, "/api/QQLogin/GetQQLoginQrcode")
            qr_url = str(((qr_res or {}).get("data") or {}).get("qrcode") or "").strip()
            if qr_url:
                self._last_qr_refresh_ts = now
        elif (now - self._last_qr_refresh_ts) >= 85.0 and phase == "waiting_qrcode":
            await self._nc_post(sess, "/api/QQLogin/RefreshQRcode")
            self._last_qr_refresh_ts = now

        if qr_url:
            self._qr_url = qr_url

        if phase == "qrcode_scanned":
            self._qr_status = "已扫码，请在手机 QQ 上点击确认登录..."
        elif phase == "initializing":
            self._qr_status = "登录确认成功，正在初始化 QQ 核心..."
        elif self._qr_url:
            self._qr_status = "请使用手机 QQ 扫描下方二维码登录"
        else:
            self._qr_status = f"等待 NapCat 生成二维码 ({phase or 'init'})..."

    async def _supervisor_loop(self) -> None:
        async with aiohttp.ClientSession() as sess:
            while not self._supervisor_stop.is_set():
                try:
                    await self._poll_once(sess)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._qr_error = str(exc)
                    logger.warning(f"[napcat_qr] Supervisor poll warning: {exc}")
                interval = 12.0 if self._qq_logged_in else 2.5
                try:
                    await asyncio.wait_for(self._supervisor_stop.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass

    def _live_ws_connected(self) -> bool:
        api_clients = getattr(self.bot, "_wsr_api_clients", None)
        event_clients = getattr(self.bot, "_wsr_event_clients", None)
        if isinstance(api_clients, dict) or isinstance(event_clients, (set, list, tuple)):
            live = bool(api_clients) or bool(event_clients)
            self._ws_connected = live
            return live
        return self._ws_connected

    def get_stats(self) -> dict[str, Any]:
        stat = super().get_stats()
        stat["napcat_qr"] = {
            "qr_status": self._qr_status,
            "qrcode": self._qr_url,
            "qrcode_img_content": self._qr_url,
            "qr_error": self._qr_error,
            "napcat_online": self._napcat_online,
            "qq_logged_in": self._qq_logged_in,
            "uin": self._logged_in_uin,
            "ob11_synced": self._ob11_synced,
            "ws_connected": self._live_ws_connected(),
        }
        return stat

    def run(self) -> Awaitable[Any]:
        ws_coro = super().run()
        self._supervisor_stop.clear()

        async def _combined() -> None:
            self._supervisor_task = asyncio.create_task(self._supervisor_loop())
            try:
                await ws_coro
            finally:
                self._ws_connected = False
                self._supervisor_stop.set()
                if self._supervisor_task and not self._supervisor_task.done():
                    self._supervisor_task.cancel()
                    await asyncio.gather(self._supervisor_task, return_exceptions=True)

        return _combined()

    async def terminate(self) -> None:
        self._ws_connected = False
        self._supervisor_stop.set()
        if self._supervisor_task and not self._supervisor_task.done():
            self._supervisor_task.cancel()
            await asyncio.gather(self._supervisor_task, return_exceptions=True)
        await super().terminate()


def unregister_napcat_qr_adapter() -> None:
    to_remove = [pm for pm in platform_registry if pm.name == ADAPTER_TYPE]
    for pm in to_remove:
        platform_registry.remove(pm)
    platform_cls_map.pop(ADAPTER_TYPE, None)


def register_napcat_qr_adapter() -> None:
    """Idempotently register the NapCat QR platform adapter (safe across plugin hot-reloads)."""
    unregister_napcat_qr_adapter()
    register_platform_adapter(
        ADAPTER_TYPE,
        "在 AstrBot 机器人页面直接扫码登录 QQ（自动连接 NapCat 并同步 OneBot v11 反向 WS，100% 兼容所有 QQ 插件）。",
        default_config_tmpl=dict(NAPCAT_QR_DEFAULT_CONFIG_TMPL),
        adapter_display_name=ADAPTER_DISPLAY_NAME,
        logo_path="logo.png",
        support_streaming_message=False,
        i18n_resources=NAPCAT_QR_I18N_RESOURCES,
        config_metadata=NAPCAT_QR_CONFIG_METADATA,
    )(NapCatQRAdapter)
    logger.info(f"[napcat_qr] Registered native platform adapter '{ADAPTER_TYPE}' ({ADAPTER_DISPLAY_NAME})")
