from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import os
import re
import secrets
import subprocess
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp
from aiohttp import web

from astrbot.api import AstrBotConfig, logger
from astrbot.api.star import Context, Star, register

from . import napcat_qr_adapter as _napcat_qr_mod

_napcat_qr_mod = importlib.reload(_napcat_qr_mod)
_napcat_qr_mod.register_napcat_qr_adapter()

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
        try {{ this.setRequestHeader("X-NapCat-Session", proxySid); }} catch (_) {{}}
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
    "在 AstrBot 创建机器人里直接扫码登录 NapCat QQ（自动配通 OneBot v11 反向 WS），并在侧栏内嵌完整 NapCat 控制台",
    "2.0.2",
)
class NapCatPanelPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config or {}
        self.webui_url = str(self.config.get("webui_url") or "http://127.0.0.1:6099").rstrip("/")
        shell_dir_raw = str(self.config.get("napcat_shell_dir") or "").strip()
        self.napcat_shell_dir = Path(shell_dir_raw) if shell_dir_raw else None
        self.bot_qq = str(self.config.get("bot_qq") or "").strip()
        webui_cfg_raw = str(self.config.get("webui_config_path") or "").strip()
        self.webui_config_path = Path(webui_cfg_raw) if webui_cfg_raw else None
        self.auto_start_napcat = bool(self.config.get("auto_start_napcat", False))
        self.control_port = int(self.config.get("control_port") or 8131)

        self._ctrl_token = "nc_loc_" + secrets.token_urlsafe(24)
        self._proxy_session_id = "nc_sid_" + secrets.token_urlsafe(24)
        self._tickets: dict[str, float] = {}
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._http_client: aiohttp.ClientSession | None = None
        if not bool(self.config.get("skip_local_auth_sync", False)):
            self._sync_local_auth_js()
        logger.info(
            f"[napcat_panel] Initialized (WebUI={self.webui_url}, control=127.0.0.1:{self.control_port}, auto_start={self.auto_start_napcat})"
        )

    def _resolve_webui_config_path(self) -> Path | None:
        if self.webui_config_path and self.webui_config_path.exists():
            return self.webui_config_path
        if self.napcat_shell_dir and self.napcat_shell_dir.exists():
            cands = sorted((self.napcat_shell_dir / "versions").glob("*/resources/app/napcat/config/webui.json"))
            if cands:
                return cands[-1]
        return self.webui_config_path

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
            logger.warning(f"[napcat_panel] Failed writing local_auth.js: {exc}")

    async def _is_napcat_online(self) -> bool:
        try:
            timeout = aiohttp.ClientTimeout(total=2.0)
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.get(f"{self.webui_url}/webui/") as r:
                    return r.status == 200
        except Exception:
            return False

    async def _start_napcat(self) -> dict[str, Any]:
        if await self._is_napcat_online():
            return {"ok": True, "already_running": True, "online": True}
        if not self.napcat_shell_dir:
            return {"ok": False, "error": "尚未在插件配置中填写 NapCat Shell 根目录 (napcat_shell_dir)"}
        boot_exe = self.napcat_shell_dir / "NapCatWinBootMain.exe"
        if not boot_exe.exists():
            return {"ok": False, "error": f"找不到 {boot_exe}"}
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
            cmd = [str(boot_exe), str(qq_exe), str(hook_dll)] + (["-q", self.bot_qq] if self.bot_qq else [])
        else:
            cmd = [str(boot_exe)] + ([self.bot_qq] if self.bot_qq else [])
        _hidden_popen(cmd, str(self.napcat_shell_dir), env=env)
        logger.info(f"[napcat_panel] Silently launched NapCat ({boot_exe})")
        for _ in range(30):
            await asyncio.sleep(0.5)
            if await self._is_napcat_online():
                return {"ok": True, "already_running": False, "online": True}
        return {"ok": True, "already_running": False, "online": False, "note": "已发出启动指令，正在初始化"}

    async def _restart_napcat(self) -> dict[str, Any]:
        if not self.napcat_shell_dir:
            return {"ok": False, "error": "尚未在插件配置中填写 NapCat Shell 根目录 (napcat_shell_dir)"}
        if os.name == "nt":
            shell_norm = str(self.napcat_shell_dir.resolve()).replace("'", "''")
            ps = (
                f"Get-CimInstance Win32_Process | Where-Object {{ "
                f"$_.ExecutablePath -and $_.ExecutablePath.StartsWith('{shell_norm}', [System.StringComparison]::OrdinalIgnoreCase) "
                f"}} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"
            )
            try:
                await asyncio.to_thread(
                    subprocess.run,
                    ["powershell.exe", "-NoProfile", "-Command", ps],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    timeout=10,
                )
            except Exception as exc:
                logger.warning(f"[napcat_panel] Stop NapCat processes note: {exc}")
            await asyncio.sleep(1.5)
        return await self._start_napcat()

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
                    or request.query.get("token")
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

            resp = await handler(request)
            if isinstance(resp, web.StreamResponse) and not isinstance(resp, web.WebSocketResponse) and not resp.prepared:
                for k, v in cors_headers.items():
                    resp.headers[k] = v
            return resp

        app = web.Application(client_max_size=64 * 1024 * 1024, middlewares=[_cors_and_auth])
        app.router.add_get("/_ncpanel/status", self._handle_status)
        app.router.add_post("/_ncpanel/session_ticket", self._handle_session_ticket)
        app.router.add_get("/_ncpanel/enter", self._handle_enter)
        app.router.add_post("/_ncpanel/reveal_token", self._handle_reveal_token)
        app.router.add_post("/_ncpanel/start", self._handle_start)
        app.router.add_post("/_ncpanel/restart", self._handle_restart)
        app.router.add_post("/_ncpanel/open_browser", self._handle_open_browser)
        app.router.add_route("*", "/{tail:.*}", self._handle_proxy)
        return app

    async def _fetch_napcat_credential(self) -> str:
        """Exchange local webui.json token for a NapCat WebUI Credential JWT so iframe enters dashboard directly."""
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
        online = await self._is_napcat_online()
        nc_tok = self._read_napcat_token()
        proxy_base = f"http://127.0.0.1:{self.control_port}"
        return web.json_response(
            {
                "ok": True,
                "online": online,
                "webui_url": f"{proxy_base}/webui/",
                "has_token": bool(nc_tok),
                "bot_qq": self.bot_qq,
            }
        )

    async def _handle_session_ticket(self, _request: web.Request) -> web.Response:
        """Mint a 30s single-use ticket for iframe bootstrap into /_ncpanel/enter."""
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

    async def _handle_reveal_token(self, _request: web.Request) -> web.Response:
        """Explicit on-demand token retrieval (authenticated via X-NapCat-Ctrl-Token)."""
        nc_tok = self._read_napcat_token()
        return web.json_response({"ok": True, "has_token": bool(nc_tok), "webui_token": nc_tok})

    async def _handle_start(self, _request: web.Request) -> web.Response:
        return web.json_response(await self._start_napcat())

    async def _handle_restart(self, _request: web.Request) -> web.Response:
        return web.json_response(await self._restart_napcat())

    async def _handle_open_browser(self, _request: web.Request) -> web.Response:
        nc_tok = self._read_napcat_token()
        url = (
            f"{self.webui_url}/webui/web_login?token={quote(nc_tok)}"
            if nc_tok
            else f"{self.webui_url}/webui/"
        )
        try:
            webbrowser.open(url)
            return web.json_response({"ok": True})
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=500)

    async def _handle_proxy(self, request: web.Request) -> web.StreamResponse:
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

    async def initialize(self) -> None:
        _napcat_qr_mod.register_napcat_qr_adapter()
        if self._http_client is None or self._http_client.closed:
            self._http_client = aiohttp.ClientSession(auto_decompress=True)
        if self._runner is None:
            app = self._build_control_app()
            self._runner = web.AppRunner(app, shutdown_timeout=1.0)
            await self._runner.setup()
            self._site = web.TCPSite(self._runner, "127.0.0.1", self.control_port)
            await self._site.start()
            logger.info(f"[napcat_panel] Sandbox-compatible NapCat proxy listening on http://127.0.0.1:{self.control_port}")
        if self.auto_start_napcat:
            asyncio.create_task(self._start_napcat())

    async def terminate(self) -> None:
        _napcat_qr_mod.unregister_napcat_qr_adapter()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        if self._http_client is not None and not self._http_client.closed:
            await self._http_client.close()
            self._http_client = None
