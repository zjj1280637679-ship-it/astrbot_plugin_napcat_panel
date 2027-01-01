from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, register
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path

from .archive_entry import archive_state, configure_archive_entry
from .archive_panel import archive_response
from .panel_connection import PanelConnection
from .portable_install import shell_core
from .setup_manager import SetupManager
from .runtime_owner import listener_state


def _build_sandbox_shim(preloaded_credential: str = "", session_token: str = "") -> str:
    cred_js = json.dumps(json.dumps(preloaded_credential)) if preloaded_credential else "null"
    sid_js = json.dumps(session_token) if session_token else "null"
    return f"""<script>
(function () {{
  var preloadTok = {cred_js};
  var proxySid = {sid_js};
  function makeMemStorage() {{
    var store = Object.create(null);
    if (preloadTok) store["token"] = preloadTok;
    return {{
      getItem: function (k) {{ k = String(k); return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; }},
      setItem: function (k, v) {{ store[String(k)] = String(v); }},
      removeItem: function (k) {{ delete store[String(k)]; }},
      clear: function () {{ store = Object.create(null); }},
      key: function (i) {{ var ks = Object.keys(store); return i >= 0 && i < ks.length ? ks[i] : null; }},
      get length() {{ return Object.keys(store).length; }}
    }};
  }}
  function installStorage(prop, mem) {{
    try {{ Object.defineProperty(window, prop, {{ value: mem, configurable: true }}); return; }} catch (_) {{}}
    try {{ Object.defineProperty(Window.prototype, prop, {{ get: function () {{ return mem; }}, configurable: true }}); }} catch (_) {{}}
  }}
  try {{
    var t = "__nc_test__";
    window.localStorage.setItem(t, "1");
    window.localStorage.removeItem(t);
    if (preloadTok) {{
      window.localStorage.setItem("token", preloadTok);
    }}
  }} catch (_) {{
    installStorage("localStorage", makeMemStorage());
    installStorage("sessionStorage", makeMemStorage());
  }}
  try {{
    void document.cookie;
  }} catch (_) {{
    try {{ Object.defineProperty(document, "cookie", {{ get: function () {{ return ""; }}, set: function () {{}}, configurable: true }}); }} catch (__) {{}}
  }}
  try {{
    void navigator.serviceWorker;
  }} catch (_) {{
    var swStub = {{
      register: function () {{ return Promise.resolve({{ unregister: function () {{ return Promise.resolve(true); }}, update: function () {{ return Promise.resolve(); }} }}); }},
      getRegistrations: function () {{ return Promise.resolve([]); }},
      getRegistration: function () {{ return Promise.resolve(undefined); }},
      addEventListener: function () {{}},
      removeEventListener: function () {{}},
      ready: new Promise(function () {{}})
    }};
    try {{ Object.defineProperty(navigator, "serviceWorker", {{ get: function () {{ return swStub; }}, configurable: true }}); }} catch (__) {{}}
    try {{ Object.defineProperty(Navigator.prototype, "serviceWorker", {{ get: function () {{ return swStub; }}, configurable: true }}); }} catch (__) {{}}
  }}
  try {{
    var origPush = history.pushState.bind(history);
    var origReplace = history.replaceState.bind(history);
    history.pushState = function (s, t, u) {{ try {{ return origPush(s, t, u); }} catch (_) {{}} }};
    history.replaceState = function (s, t, u) {{ try {{ return origReplace(s, t, u); }} catch (_) {{}} }};
  }} catch (_) {{}}
  if (proxySid) {{
    var prefix = "/_s/" + proxySid;
    function localRequest(raw) {{
      try {{
        return new URL(String(raw), window.location.href).origin === new URL(window.location.href).origin;
      }} catch (_) {{ return false; }}
    }}
    function rewritePathUrl(rawUrl) {{
      try {{
        var s = String(rawUrl || "");
        if (!s) return s;
        if (s.indexOf(prefix + "/") === 0) return s;
        if (s.charAt(0) === "/" && s.charAt(1) !== "/") return prefix + s;
        var u = new URL(s, window.location.href);
        if ((u.hostname === "127.0.0.1" || u.hostname === "localhost" || u.hostname === "::1") &&
            String(u.port) === String(window.location.port)) {{
          if (u.pathname.indexOf(prefix + "/") !== 0) {{
            u.pathname = prefix + (u.pathname.charAt(0) === "/" ? u.pathname : "/" + u.pathname);
          }}
          return u.toString();
        }}
      }} catch (_) {{}}
      return rawUrl;
    }}
    try {{
      var origFetch = window.fetch.bind(window);
      window.fetch = function (input, init) {{
        if (!localRequest(input instanceof Request ? input.url : input)) return origFetch(input, init);
        init = init ? Object.assign({{}}, init) : {{}};
        var hdrs = new Headers(init.headers || (input instanceof Request ? input.headers : undefined) || {{}});
        if (!hdrs.has("X-NapCat-Session")) hdrs.set("X-NapCat-Session", proxySid);
        init.headers = hdrs;
        init.credentials = "omit";
        if (typeof input === "string") {{
          return origFetch(rewritePathUrl(input), init);
        }}
        if (typeof URL !== "undefined" && input instanceof URL) {{
          return origFetch(rewritePathUrl(input.toString()), init);
        }}
        if (typeof Request !== "undefined" && input instanceof Request) {{
          var nextUrl = rewritePathUrl(input.url);
          if (nextUrl !== input.url) {{
            return origFetch(new Request(nextUrl, input), init);
          }}
          return origFetch(input, init);
        }}
        return origFetch(input, init);
      }};
    }} catch (_) {{}}
    try {{
      var origOpen = XMLHttpRequest.prototype.open;
      var origSend = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) {{
        this.__ncUrl = rewritePathUrl(u);
        var args = Array.prototype.slice.call(arguments);
        args[1] = this.__ncUrl;
        return origOpen.apply(this, args);
      }};
      XMLHttpRequest.prototype.send = function () {{
        if (localRequest(this.__ncUrl)) {{
          try {{ this.setRequestHeader("X-NapCat-Session", proxySid); }} catch (_) {{}}
        }}
        return origSend.apply(this, arguments);
      }};
    }} catch (_) {{}}
    try {{
      if (typeof window.EventSource === "function") {{
        var OrigES = window.EventSource;
        window.EventSource = function (url, cfg) {{ return new OrigES(rewritePathUrl(url), cfg); }};
        window.EventSource.prototype = OrigES.prototype;
      }}
    }} catch (_) {{}}
    try {{
      if (typeof window.WebSocket === "function") {{
        var OrigWS = window.WebSocket;
        window.WebSocket = function (url, protos) {{
          var next = rewritePathUrl(url);
          return protos !== undefined ? new OrigWS(next, protos) : new OrigWS(next);
        }};
        window.WebSocket.prototype = OrigWS.prototype;
      }}
    }} catch (_) {{}}
  }}
}})();
</script>"""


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


@register(
    "astrbot_plugin_napcat_panel",
    "zjj1280637679-ship-it",
    "在 AstrBot 侧栏装好 NapCat 和 QQ，扫码后点「一键连接机器人」，免填地址和令牌。还可以按群查消息、找附件、收藏原件。支持 Windows x64。",
    "3.5.0",
)
class NapCatPanelPlugin(Star):
    def __init__(self, context: Context) -> None:
        super().__init__(context)
        self.setup = SetupManager(Path(get_astrbot_plugin_data_path()).resolve() / "astrbot_plugin_napcat_panel")
        self.webui_url = "http://127.0.0.1:6099"
        self.control_port = 8131
        self._launch_lock = asyncio.Lock()
        self._closing = False
        self._next_start = 0.0
        self._archive_failed = False
        self._archive_fallback = False
        self.archive_engine = None
        self._archive_control = None
        self._previous_bridge = None
        self.connection = PanelConnection(context, self.webui_url, self._fetch_napcat_credential)
        self._ctrl_token = "nc_loc_" + secrets.token_urlsafe(24)
        self._proxy_session_id = "nc_sid_" + secrets.token_urlsafe(24)
        self._tickets: dict[str, float] = {}
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._http_client: aiohttp.ClientSession | None = None

    def _resolve_webui_config_path(self) -> Path | None:
        shell = self.setup.shell
        if not shell:
            return None
        core = shell_core(shell)
        if core is None:
            return None
        cfg = core / "config" / "webui.json"
        return cfg if cfg.resolve() == cfg else None

    async def _owner(self) -> str:
        return await asyncio.to_thread(listener_state, self.setup.shell)

    async def _require_owner(self) -> None:
        if await self._owner() != "owned":
            raise ValueError("当前监听服务不属于这次安装，猫窝不会接管其他实例。")

    def _read_napcat_token(self) -> str:
        try:
            cfg_path = self._resolve_webui_config_path()
            if cfg_path and cfg_path.exists():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                return str(cfg.get("token") or "").strip()
        except Exception as exc:
            logger.warning(f"[napcat_panel] Could not read webui.json: {exc}")
        return ""

    def _sync_local_auth_js(self) -> None:
        try:
            js_path = Path(__file__).resolve().parent / "views" / "dashboard" / "local_auth.js"
            js_path.parent.mkdir(parents=True, exist_ok=True)
            content = (
                "// Auto-generated loopback-only control token for AstrBot NapCat Panel\n"
                f"window.__NAPCAT_CTRL_BASE__ = {json.dumps(f'http://127.0.0.1:{self.control_port}')};\n"
                f"window.__NAPCAT_CTRL_TOKEN__ = {json.dumps(self._ctrl_token)};\n"
                f"window.__NAPCAT_WEBUI_URL__ = {json.dumps(self.webui_url)};\n"
            )
            js_path.write_text(content, encoding="utf-8")
        except Exception as exc:
            raise RuntimeError("Cannot initialize the local panel connection") from exc

    async def _is_napcat_online(self) -> bool:
        try:
            timeout = aiohttp.ClientTimeout(total=2.0)
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.get(f"{self.webui_url}/webui/", allow_redirects=False) as r:
                    return r.status == 200 and b"napcat" in (await r.content.read(65536)).lower()
        except Exception:
            return False

    async def _start_napcat(self) -> dict[str, Any]:
        if self._closing:
            return {"ok": False, "error": "猫窝正在关闭，已取消启动。"}
        if self._launch_lock.locked() or self.setup.busy:
            return {"ok": False, "error": "安装或启动还没完成，请稍候。"}
        async with self._launch_lock:
            owner = await self._owner()
            if self._closing:
                return {"ok": False, "error": "猫窝正在关闭，已取消启动。"}
            if owner == "owned":
                if self._read_napcat_token() and await self._is_napcat_online():
                    return {"ok": True, "already_running": True, "online": True}
                return {"ok": False, "error": "已启动的程序还未就绪，请稍候再检查。"}
            if owner != "free":
                return {"ok": False, "error": "端口被其他实例占用或归属不明，已停止启动。"}
            if not self.setup.shell:
                return {"ok": False, "error": "还没有安装 NapCat，请先选择安装包。"}
            if time.monotonic() < self._next_start:
                return {"ok": False, "error": "NapCat 正在启动，猫窝会自动检查状态。"}
            try:
                return await self._launch_shell(self.setup.shell)
            except OSError:
                return {"ok": False, "error": "启动失败，请确认程序文件完整且未被占用。"}

    async def _launch_shell(self, shell: Path) -> dict[str, Any]:
        nd = shell_core(shell)
        if nd is None:
            return {"ok": False, "error": "本机程序不完整或目录已变化，无法启动。"}
        boot_exe = nd / "NapCatWinBootMain.exe"
        qq_exe = shell / "QQ.exe"
        hook_dll = nd / "NapCatWinBootHook.dll"
        env = dict(os.environ)
        env["NAPCAT_PATCH_PACKAGE"] = str(nd / "qqnt.json")
        env["NAPCAT_LOAD_PATH"] = str(nd / "loadNapCat.js")
        env["NAPCAT_INJECT_PATH"] = str(hook_dll)
        env["NAPCAT_LAUNCHER_PATH"] = str(boot_exe)
        env["NAPCAT_MAIN_PATH"] = str(nd / "napcat.mjs")
        env.pop("ASTRBOT_ARCHIVE_INBOX", None)
        selected = env.copy()
        extended = not self._archive_failed and await asyncio.to_thread(
            configure_archive_entry, selected, nd, Path(get_astrbot_plugin_data_path())
        )
        self._archive_fallback = not extended
        cmd = [str(boot_exe), str(qq_exe), str(hook_dll)]
        while True:
            # Preparing the entry or retrying the stock launcher gives another
            # instance time to take the port. Recheck before every spawn.
            if await self._owner() != "free" or self._closing:
                return {"ok": False, "error": "启动条件已变化，请刷新猫窝后重试。"}
            try:
                proc = _hidden_popen(cmd, str(nd), env=selected if extended else env)
                break
            except OSError:
                if not extended:
                    raise
                # Only retry once, when no child was created.
                self._archive_failed = self._archive_fallback = True
                extended = False
        self._next_start = time.monotonic() + 45
        try:
            async with asyncio.timeout(15):
                while True:
                    await asyncio.sleep(0.5)
                    if await self._owner() == "owned" and await self._is_napcat_online():
                        return {"ok": True, "online": True}
                    if proc.poll() not in (None, 0):
                        self._next_start = 0
                        if extended:
                            self._archive_failed = True
                            return {"ok": False, "error": "启动程序提前退出。再次启动将使用原版入口。"}
                        return {"ok": False, "error": "启动程序提前退出，请检查 QQ 与 NapCat 版本。"}
        except TimeoutError:
            if extended:
                self._archive_failed = True
        return {"ok": False, "error": "15 秒内未检测到 NapCat，仍会继续检查，请勿重复启动。"}

    def _is_allowed_host(self, host_header: str) -> bool:
        h = (host_header or "").strip().lower()
        allowed = {
            f"127.0.0.1:{self.control_port}",
            f"localhost:{self.control_port}",
            f"[::1]:{self.control_port}",
        }
        return h in allowed

    @staticmethod
    def _is_allowed_origin(origin: str) -> bool:
        raw = (origin or "").strip().lower().rstrip("/")
        if not raw:
            return True
        from urllib.parse import urlsplit
        p = urlsplit(raw)
        if p.scheme not in ("http", "https"):
            return False
        host = (p.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1", "tauri.localhost")

    def _extract_path_session(self, path: str) -> tuple[str, str]:
        """Extract (sid, real_path) from '/_s/<sid>/<rest>' if present, else ('', path)."""
        if not path.startswith("/_s/"):
            return "", path
        rest = path[4:]
        if "/" in rest:
            sid, tail = rest.split("/", 1)
            return sid.strip(), "/" + tail
        return rest.strip(), "/"

    def _has_valid_proxy_session(self, request: web.Request) -> bool:
        path_sid, _ = self._extract_path_session(request.path)
        if path_sid and hmac.compare_digest(path_sid, self._proxy_session_id):
            return True
        hdr_sid = (request.headers.get("X-NapCat-Session") or "").strip()
        if hdr_sid and hmac.compare_digest(hdr_sid, self._proxy_session_id):
            return True
        # Cookie auth is only accepted for non-opaque origins
        req_origin = (request.headers.get("Origin") or "").strip().lower()
        if req_origin == "null":
            return False
        sid = (request.cookies.get("_ncpanel_sid") or "").strip()
        return bool(sid and hmac.compare_digest(sid, self._proxy_session_id))

    def _build_control_app(self) -> web.Application:
        @web.middleware
        async def _cors_and_auth(request: web.Request, handler: Any) -> web.StreamResponse:
            # 1. DNS Rebinding defense: strict loopback Host whitelist
            if not self._is_allowed_host(request.headers.get("Host", "")):
                return web.json_response({"ok": False, "error": "Forbidden host"}, status=403)

            # 2. Strict loopback Origin whitelist + conditional Origin: null for AstrBot sandboxed sidebar
            # (AstrBot PluginViewFrame uses sandbox="allow-scripts allow-forms allow-downloads" without allow-same-origin)
            req_origin = (request.headers.get("Origin") or "").strip()
            is_null_origin = req_origin.lower() == "null"
            if req_origin and not is_null_origin and not self._is_allowed_origin(req_origin):
                return web.json_response({"ok": False, "error": "Forbidden origin"}, status=403)

            cors_headers: dict[str, str] = {"Vary": "Origin"}
            if is_null_origin:
                if request.method == "OPTIONS":
                    acrh = (request.headers.get("Access-Control-Request-Headers") or "").lower()
                    if "x-napcat-ctrl-token" not in acrh and "x-napcat-session" not in acrh:
                        return web.json_response({"ok": False, "error": "Forbidden origin"}, status=403)
                    cors_headers.update(
                        {
                            "Access-Control-Allow-Origin": "null",
                            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, PATCH, OPTIONS",
                            "Access-Control-Allow-Headers": "Accept, Content-Type, Authorization, X-NapCat-Ctrl-Token, X-NapCat-Session, X-Requested-With, Cache-Control, Pragma, Accept-Language, Last-Event-ID",
                        }
                    )
                    return web.Response(status=204, headers=cors_headers)
                # For actual Origin: null requests, NEVER reflect ACAC: true; auth is strictly enforced below
                cors_headers["Access-Control-Allow-Origin"] = "null"
            elif req_origin:
                req_hdrs = (
                    request.headers.get("Access-Control-Request-Headers")
                    or "Authorization, X-NapCat-Ctrl-Token, X-NapCat-Session, Content-Type, Accept"
                )
                cors_headers.update(
                    {
                        "Access-Control-Allow-Origin": req_origin,
                        "Access-Control-Allow-Credentials": "true",
                        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, PATCH, OPTIONS",
                        "Access-Control-Allow-Headers": req_hdrs,
                    }
                )
                if request.method == "OPTIONS":
                    return web.Response(status=204, headers=cors_headers)
            elif request.method == "OPTIONS":
                return web.Response(status=204, headers=cors_headers)

            # 3. Route-specific authentication
            if request.path == "/_ncpanel/enter":
                # Single-use ticket redemption endpoint (validated inside handler)
                pass
            elif request.path.startswith("/_ncpanel/"):
                tok = (
                    request.headers.get("X-NapCat-Ctrl-Token")
                    or ""
                ).strip()
                if not hmac.compare_digest(tok, self._ctrl_token):
                    return web.json_response({"ok": False, "error": "Unauthorized"}, status=401, headers=cors_headers)
            else:
                # Proxy plane /{tail:.*} (HTTP / SSE / WebSocket): require Cookie, X-NapCat-Session, or /_s/<sid>/
                if not self._has_valid_proxy_session(request):
                    return web.json_response(
                        {"ok": False, "error": "Proxy session required"},
                        status=401,
                        headers=cors_headers,
                    )

            if self._closing:
                return web.json_response(
                    {"ok": False, "error": "猫窝正在关闭，请稍后重试。"},
                    status=503, headers=cors_headers,
                )
            try:
                resp = await handler(request)
            except ValueError as exc:
                resp = web.json_response({"ok": False, "error": str(exc)[:220]}, status=400)
            except OSError:
                resp = web.json_response({"ok": False, "error": "无法读写本机文件，请检查磁盘空间。"}, status=500)
            if request.path.startswith("/_ncpanel/") and not resp.prepared:
                resp.headers["Cache-Control"] = "no-store"
            if isinstance(resp, web.StreamResponse) and not isinstance(resp, web.WebSocketResponse) and not resp.prepared:
                for k, v in cors_headers.items():
                    resp.headers[k] = v
            return resp

        app = web.Application(client_max_size=64 * 1024 * 1024, middlewares=[_cors_and_auth])
        app.router.add_get("/_ncpanel/status", self._handle_status)
        app.router.add_post("/_ncpanel/session_ticket", self._handle_session_ticket)
        app.router.add_get("/_ncpanel/enter", self._handle_enter)
        app.router.add_post("/_ncpanel/start", self._handle_start)
        app.router.add_get("/_ncpanel/releases", self._releases)
        app.router.add_post("/_ncpanel/setup", self._submit)
        app.router.add_post("/_ncpanel/import", self._import)
        app.router.add_post("/_ncpanel/recover", self._import)
        app.router.add_post("/_ncpanel/connect", self._connect)
        app.router.add_route("*", "/_ncpanel/archive", self._archive)
        app.router.add_route("*", "/{tail:.*}", self._handle_proxy)
        return app

    async def _fetch_napcat_credential(self) -> str:
        """Exchange local webui.json token for a NapCat WebUI Credential JWT so iframe enters dashboard directly."""
        await self._require_owner()
        nc_tok = self._read_napcat_token()
        if not nc_tok:
            return ""
        if self._http_client is None or self._http_client.closed:
            self._http_client = aiohttp.ClientSession(auto_decompress=True)
        h = hashlib.sha256(f"{nc_tok}.napcat".encode("utf-8")).hexdigest()
        try:
            async with self._http_client.post(
                f"{self.webui_url}/api/auth/login",
                json={"hash": h},
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=4.0),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    cred = str(((data or {}).get("data") or {}).get("Credential") or "").strip()
                    if cred:
                        return cred
        except Exception as exc:
            logger.warning(f"[napcat_panel] NapCat auth/login failed: {exc}")
        return ""

    async def _handle_status(self, _request: web.Request) -> web.Response:
        owner = await self._owner()
        has_token = bool(self._read_napcat_token())
        online = owner == "owned" and has_token and await self._is_napcat_online()
        details = await self.connection.status(online, has_token)
        history = await asyncio.to_thread(archive_state, self.setup.root.parent,
                                          self.setup.version, self._archive_fallback, self._previous_bridge, online)
        return web.json_response({
            "ok": True, "online": online, "has_token": has_token,
            "history": history, "external": owner in ("external", "unknown"),
            "installed": self.setup.shell is not None, "version": self.setup.version,
            "job": self.setup.job, "starting": self._launch_lock.locked(), **details,
        })

    async def _archive(self, request: web.Request) -> web.Response:
        return await archive_response(self._archive_control, request)

    async def _releases(self, _request: web.Request) -> web.Response:
        return web.json_response(await self.setup.catalog())

    async def _require_idle(self) -> None:
        owner = await self._owner()
        if self._closing:
            raise ValueError("猫窝正在关闭，已取消安装。")
        if self._launch_lock.locked() or time.monotonic() < self._next_start or owner == "owned":
            raise ValueError("请先退出当前的 NapCat，再进行全新安装。")
        if owner != "free":
            raise ValueError("6099 端口由其他程序占用或无法确认归属，已保留原状。")

    async def _submit(self, request: web.Request) -> web.Response:
        if not request.content_length or request.content_length > 1024:
            raise ValueError("请重新选择安装来源。")
        data = await request.json()
        await self._require_idle()
        return web.json_response(self.setup.submit(data), status=202)

    async def _import(self, request: web.Request) -> web.Response:
        await self._require_idle()
        received = self.setup.submit_offline(request, recovery=request.path == "/_ncpanel/recover")
        job = self.setup.job
        await received.wait()
        if job["phase"] == "error":
            raise ValueError(job.get("error", "安装未完成。"))
        return web.json_response({"ok": True, "job": job.copy()}, status=202)

    async def _connect(self, _request: web.Request) -> web.Response:
        await self._require_owner()
        if not self.setup.shell or not await self._is_napcat_online():
            raise ValueError("请先在猫窝启动 NapCat 并扫码。")
        if self._closing:
            raise ValueError("猫窝正在关闭，已取消连接。")
        result = await self.connection.connect()
        return web.json_response(result, status=200 if result.get("ok") else 409)

    async def _handle_session_ticket(self, _request: web.Request) -> web.Response:
        """Mint a 30s single-use ticket for iframe bootstrap into /_ncpanel/enter."""
        await self._require_owner()
        now = time.monotonic()
        self._tickets = {k: exp for k, exp in self._tickets.items() if exp > now}
        ticket = "nc_tkt_" + secrets.token_urlsafe(24)
        self._tickets[ticket] = now + 30.0
        return web.json_response({"ok": True, "ticket": ticket, "expires_in": 30})

    async def _handle_enter(self, request: web.Request) -> web.Response:
        """Redeem a single-use ticket, set HttpOnly SameSite=Lax proxy cookie, and redirect to WebUI.
        When embed=1 (AstrBot sandboxed iframe without cookie jar), redirect to /_s/<sid>/webui/."""
        ticket = (request.query.get("ticket") or "").strip()
        now = time.monotonic()
        exp = self._tickets.pop(ticket, None)
        if exp is None or exp <= now:
            return web.json_response({"ok": False, "error": "Invalid or expired ticket"}, status=401)
        await self._require_owner()
        is_embed = str(request.query.get("embed") or "").strip() in ("1", "true", "yes")
        target_loc = f"/_s/{self._proxy_session_id}/webui/" if is_embed else "/webui/"
        resp = web.HTTPFound(
            location=target_loc,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
        resp.set_cookie(
            "_ncpanel_sid",
            self._proxy_session_id,
            httponly=True,
            samesite="Lax",
            path="/",
        )
        return resp

    async def _handle_start(self, _request: web.Request) -> web.Response:
        result = await self._start_napcat()
        return web.json_response(result, status=200 if result["ok"] else 409)

    async def _handle_proxy(self, request: web.Request) -> web.StreamResponse:
        await self._require_owner()
        if self._http_client is None or self._http_client.closed:
            self._http_client = aiohttp.ClientSession(auto_decompress=True)

        path_sid, real_path = self._extract_path_session(request.path)
        query_str = request.query_string
        rel_str = f"{real_path}?{query_str}" if query_str else real_path
        target_http = f"{self.webui_url}{rel_str}"

        if request.headers.get("Upgrade", "").lower() == "websocket":
            ws_server = web.WebSocketResponse()
            await ws_server.prepare(request)
            ws_target = target_http.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
            fwd_hdrs = {
                k: v for k, v in request.headers.items()
                if k.lower() not in ("host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions")
            }
            try:
                async with self._http_client.ws_connect(ws_target, headers=fwd_hdrs) as ws_client:
                    async def _c2s() -> None:
                        async for msg in ws_server:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                await ws_client.send_str(msg.data)
                            elif msg.type == aiohttp.WSMsgType.BINARY:
                                await ws_client.send_bytes(msg.data)
                            elif msg.type == aiohttp.WSMsgType.CLOSE:
                                await ws_client.close()

                    async def _s2c() -> None:
                        async for msg in ws_client:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                await ws_server.send_str(msg.data)
                            elif msg.type == aiohttp.WSMsgType.BINARY:
                                await ws_server.send_bytes(msg.data)
                            elif msg.type == aiohttp.WSMsgType.CLOSE:
                                await ws_server.close()

                    await asyncio.gather(_c2s(), _s2c(), return_exceptions=True)
            except Exception as exc:
                logger.warning(f"[napcat_panel] WS proxy closed ({exc})")
            return ws_server

        fwd_headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower()
            not in (
                "host",
                "accept-encoding",
                "content-length",
                "connection",
                "if-none-match",
                "if-modified-since",
                "x-napcat-session",
                "x-napcat-ctrl-token",
            )
        }
        body = await request.read() if request.can_read_body else None
        try:
            async with self._http_client.request(
                request.method,
                target_http,
                headers=fwd_headers,
                data=body,
                allow_redirects=False,
            ) as upstream:
                ctype = (upstream.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    req_origin = (request.headers.get("Origin") or "").strip()
                    sse_hdrs = {
                        "Content-Type": upstream.headers.get("Content-Type", "text/event-stream"),
                        "Cache-Control": "no-cache",
                        "Vary": "Origin",
                    }
                    if req_origin.lower() == "null":
                        sse_hdrs["Access-Control-Allow-Origin"] = "null"
                    elif req_origin and self._is_allowed_origin(req_origin):
                        sse_hdrs["Access-Control-Allow-Origin"] = req_origin
                        sse_hdrs["Access-Control-Allow-Credentials"] = "true"
                    resp = web.StreamResponse(status=upstream.status, headers=sse_hdrs)
                    await resp.prepare(request)
                    async for chunk in upstream.content.iter_any():
                        await resp.write(chunk)
                    return resp

                raw = await upstream.read()
                resp_headers = {
                    k: v
                    for k, v in upstream.headers.items()
                    if k.lower()
                    not in (
                        "content-encoding",
                        "transfer-encoding",
                        "content-length",
                        "x-frame-options",
                        "content-security-policy",
                        "access-control-allow-origin",
                        "access-control-allow-credentials",
                        "access-control-allow-headers",
                        "access-control-allow-methods",
                        "connection",
                        "etag",
                        "last-modified",
                    )
                }
                embed_sid = self._proxy_session_id if path_sid else ""
                if embed_sid and 300 <= upstream.status < 400:
                    for hk in list(resp_headers.keys()):
                        if hk.lower() == "location":
                            loc_val = resp_headers[hk]
                            if loc_val == "/webui" or loc_val.startswith("/webui/"):
                                resp_headers[hk] = f"/_s/{embed_sid}{loc_val}"
                if "text/html" in ctype:
                    cred = await self._fetch_napcat_credential()
                    shim = _build_sandbox_shim(cred, session_token=embed_sid)
                    html = raw.decode("utf-8", errors="replace")
                    if embed_sid:
                        pfx = f"/_s/{embed_sid}"
                        html = (
                            html.replace('src="/webui/', f'src="{pfx}/webui/')
                            .replace("src='/webui/", f"src='{pfx}/webui/")
                            .replace('href="/webui/', f'href="{pfx}/webui/')
                            .replace("href='/webui/", f"href='{pfx}/webui/")
                        )
                    if "<head>" in html:
                        html = html.replace("<head>", "<head>" + shim, 1)
                    else:
                        html = shim + html
                    html_hdrs = {k: v for k, v in resp_headers.items() if k.lower() not in ("content-type", "cache-control")}
                    html_hdrs["Cache-Control"] = "no-store, no-cache, must-revalidate"
                    html_hdrs["Referrer-Policy"] = "no-referrer"
                    return web.Response(status=upstream.status, text=html, content_type="text/html", headers=html_hdrs)

                if embed_sid and any(t in ctype for t in ("javascript", "ecmascript", "text/css")):
                    asset_txt = raw.decode("utf-8", errors="replace")
                    asset_txt = re.sub(
                        r'basename\s*:\s*(["\'])/webui(/?)\1',
                        lambda m: f'basename:{m.group(1)}/_s/{embed_sid}/webui{m.group(2)}{m.group(1)}',
                        asset_txt,
                    )
                    asset_txt = re.sub(
                        r'(["\'])/webui/\1',
                        lambda m: f'{m.group(1)}/_s/{embed_sid}/webui/{m.group(1)}',
                        asset_txt,
                    )
                    asset_txt = re.sub(
                        r'(["\'\(])/webui/(assets|fonts|images|img|icons|static|favicon|logo)',
                        lambda m: f'{m.group(1)}/_s/{embed_sid}/webui/{m.group(2)}',
                        asset_txt,
                    )
                    asset_hdrs = {k: v for k, v in resp_headers.items() if k.lower() not in ("content-type", "cache-control")}
                    asset_hdrs["Cache-Control"] = "no-store"
                    media_type = ctype.split(";", 1)[0].strip() or "application/javascript"
                    return web.Response(status=upstream.status, text=asset_txt, content_type=media_type, headers=asset_hdrs)

                return web.Response(status=upstream.status, body=raw, headers=resp_headers)
        except Exception as exc:
            return web.json_response({"ok": False, "error": f"NapCat upstream error: {exc}"}, status=502)

    @filter.command("档案库")
    async def control(self, event: AstrMessageEvent, action: str = "状态"):
        """查看本会话收件状态，由管理员调整本会话的归档与子代理取件权限。"""
        engine = self.archive_engine
        if engine is not None:
            async for result in engine.control(event, action):
                yield result

    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE | filter.EventMessageType.PRIVATE_MESSAGE,
        priority=sys.maxsize - 3,
    )
    async def capture(self, event: AstrMessageEvent):
        if self.archive_engine is not None:
            await self.archive_engine.capture(event)

    @filter.on_llm_request(priority=10)
    async def on_request(self, event: AstrMessageEvent, req: ProviderRequest):
        if self.archive_engine is not None:
            await self.archive_engine.on_request(event, req)

    @filter.on_agent_begin()
    async def archive_delegation(self, event, run_context):
        if self.archive_engine is not None:
            self.archive_engine.bind_delegation(event, run_context)

    @filter.on_agent_done()
    async def finish_exports(self, event, run_context, response):
        if self.archive_engine is not None:
            await self.archive_engine.finish_exports(event, run_context, response)

    async def _init_archive(self):
        if self.archive_engine is not None:
            return
        from .archive.settings import LEGACY
        from .archive_migration import prepare_archive
        from .archive.engine import QQArchive
        from .archive.archive_service import ArchiveControl
        registered = getattr(self.context, "get_registered_star", None)
        if registered and getattr(registered(LEGACY), "name", None) == LEGACY:
            raise RuntimeError("检测到旧档案库，禁止同时收件")
        cfg, previous = await asyncio.to_thread(prepare_archive, self.setup.root, self.setup.shell)
        engine = QQArchive(self.context, cfg, self.setup.root / "archive", previous)
        try:
            await engine.initialize()
            self._archive_control = ArchiveControl(engine)
        except BaseException:
            await engine.terminate()
            raise
        self._previous_bridge = previous
        self.archive_engine = engine

    async def initialize(self) -> None:
        self._closing = False
        if self._http_client is None or self._http_client.closed:
            self._http_client = aiohttp.ClientSession(auto_decompress=True)
        if self._runner is None:
            app = self._build_control_app()
            self._runner = web.AppRunner(app, shutdown_timeout=1.0, access_log=None)
            await self._runner.setup()
            self._site = web.TCPSite(self._runner, "127.0.0.1", self.control_port)
            try:
                await self._site.start()
            except OSError:
                self._site = web.TCPSite(self._runner, "127.0.0.1", 0)
                await self._site.start()
                self.control_port = self._runner.addresses[0][1]
            self._sync_local_auth_js()
            logger.info(f"[napcat_panel] Sandbox-compatible NapCat proxy listening on http://127.0.0.1:{self.control_port}")

        try:
            await self._init_archive()
        except Exception as exc:
            # A failed import or migration must not disable the QQ console.
            logger.error("[napcat_panel] 内置档案库未就绪（%s）。请检查旧版冲突、收件设置和数据目录。", type(exc).__name__)

    async def terminate(self) -> None:
        self._closing = True
        engine = self.archive_engine
        self.archive_engine = self._archive_control = None
        if engine is not None:
            await engine.terminate()
        # A launch may have started before the uninstall request. Let it settle
        # before the manager checks which executables hold the data directory.
        async with self._launch_lock:
            pass
        if self.setup.task and not self.setup.task.done():
            if not self.setup.installing:
                self.setup.task.cancel()
            await asyncio.gather(self.setup.task, return_exceptions=True)
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        if self._http_client is not None and not self._http_client.closed:
            await self._http_client.close()
            self._http_client = None


# Disabled plugins are imported without an instance. Bind only on an actual
# AstrBot import so development tools and ordinary package imports stay inert.
if __name__ == "data.plugins.astrbot_plugin_napcat_panel.main":
    from astrbot.core.star.star_tools import StarTools

    from .uninstall import attach_cleanup

    if not attach_cleanup(getattr(StarTools, "_context", None), Path(__file__)):
        logger.warning("[napcat_panel] Uninstall cleanup unavailable. Exit NapCat before deleting plugin data.")
