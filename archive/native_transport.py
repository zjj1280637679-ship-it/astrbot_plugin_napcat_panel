"""Private, authenticated loopback channel to the optional QQ history extension."""
import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
from pathlib import Path

import aiohttp


class NativeTransport:
    def __init__(self, directory, bridge_root=None):
        self.file = Path(directory) / ".napcat_history.json"
        # A QQ process started before migration still watches the old inbox.
        self._legacy = (NativeTransport(bridge_root)
                        if bridge_root and Path(bridge_root) != self.file.parent else None)
        self._last_call = None
        self._probe_lock = asyncio.Lock()
        self._verified_at = 0
        self._verified_endpoint = None

    def attach(self):
        """Request the optional local bridge only for this active plugin instance."""
        self._mark(create=True)
        if self._legacy:
            try:
                self._legacy._mark(create=False)
            except FileNotFoundError:
                self._legacy = None

    def _mark(self, *, create):
        import os
        root = self.file.parent
        if root.resolve() != root or root.is_symlink() or root.is_junction():
            raise ValueError("档案数据目录异常")
        if create:
            root.mkdir(parents=True, exist_ok=True)
        marker = root / ".napcat_history.active"
        identity = f"{os.getpid()}:{secrets.token_hex(16)}"
        tmp = root / (".active-" + secrets.token_hex(10))
        with tmp.open("x", encoding="ascii") as stream:
            stream.write(identity)
        try:
            tmp.replace(marker)
        finally:
            tmp.unlink(missing_ok=True)
        self._identity = identity

    def detach(self):
        if self._legacy:
            self._legacy.detach()
            self._legacy = None
        marker = self.file.parent / ".napcat_history.active"
        identity = getattr(self, "_identity", None)
        if not identity:
            return
        try:
            if (marker.resolve() == marker and marker.is_file() and marker.stat().st_size < 65
                    and marker.read_bytes() == identity.encode("ascii")):
                marker.unlink()
        except OSError:
            pass
        self._identity = None

    def _endpoint(self):
        # A crashed worker may leave a stale descriptor. It is never a configurable URL.
        if self.file.is_symlink() or self.file.resolve() != self.file:
            raise ValueError
        try:
            st = self.file.stat()
        except FileNotFoundError:
            if self._legacy:
                return self._legacy._endpoint()
            raise
        if st.st_nlink != 1 or st.st_size > 512 or not self.file.is_file():
            raise ValueError
        data = json.loads(self.file.read_bytes())
        port, key = data["port"], data["key"]
        if (type(port) is not int or not 1024 <= port <= 65535 or data["v"] != 1
                or not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key)):
            raise ValueError
        import psutil
        # PID zero can report as live; oversized Windows PIDs can raise OverflowError.
        pid = data["pid"]
        if type(pid) is not int or not 0 < pid < 2**31 or not psutil.pid_exists(pid):
            raise ValueError
        return port, bytes.fromhex(key), self.file.parent

    def available(self):
        try:
            self._endpoint()
            return True
        except (OSError, KeyError, ValueError, TypeError, ImportError):
            return False

    async def verified(self):
        return (await self.probe())["state"] == "ready"

    async def probe(self):
        """v1 handshake. Empty calendar input fails validation *before* any QQ API call.
        Only a signed, expected rejection from this incarnation proves the channel.
        This is never counted as a successful business request.
        """
        state, last = "waiting", 0
        async with self._probe_lock:
            try:
                endpoint = self._endpoint()
                last = self._last_call[1] if self._last_call and self._last_call[0] == endpoint else 0
                if self._verified_endpoint == endpoint and time.monotonic() - self._verified_at < 2:
                    state = "ready"
                else:
                    async with asyncio.timeout(1.3):
                        result = await self.request("/calendar", {})
                    if self._endpoint() != endpoint:
                        state = "unverified"
                    elif result == {"ok":False, "error":"invalid_request"}:
                        self._verified_at = time.monotonic()
                        self._verified_endpoint = endpoint
                        state = "ready"
                    elif result.get("error") == "busy":
                        state = "busy"
                    else:
                        state = "unavailable"
            except FileNotFoundError:
                state = "waiting"
            except (OSError, TypeError, ValueError, KeyError, ImportError, RuntimeError):
                state = "unavailable"
            if state != "ready":
                self._verified_endpoint = None
            return dict(state=state, last_ok=last,
                        methods=["calendar","search","original"] if state=="ready" else [])

    async def request(self, route, payload):
        if route not in ("/calendar", "/search", "/original"):
            return {"ok": False, "error": "unsupported"}
        try:
            port, key, root = endpoint = self._endpoint()
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            if len(data) > 4096:
                return {"ok": False, "error": "invalid_request"}
            nonce = f"{int(time.time())}.{secrets.token_hex(16)}"
            def sign(prefix, body):
                return hmac.new(key, (prefix + "\n" + route + "\n" + nonce + "\n").encode() + body, hashlib.sha256).hexdigest()
            headers = {"Content-Type": "application/json", "X-History-Nonce": nonce,
                       "X-History-Auth": sign("req", data)}
            timeout = aiohttp.ClientTimeout(total=90 if route == "/original" else 45, connect=2)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False, auto_decompress=False) as sess:
                async with sess.post(f"http://127.0.0.1:{port}{route}", data=data, headers=headers, allow_redirects=False) as res:
                    if res.status != 200 or not res.content_length or res.content_length > 2_097_152:
                        raise ValueError
                    raw = await res.content.readexactly(res.content_length)
                    if not hmac.compare_digest(sign("res", raw), res.headers.get("X-History-Auth", "")):
                        raise ValueError
                    out = json.loads(raw)
            if not isinstance(out, dict) or type(out.get("ok")) is not bool:
                raise ValueError
            if out["ok"] and any(out.get(f) != payload.get(f) for f in ("self_id", "group_id")):
                return {"ok": False, "error": "invalid_scope"}
            if endpoint != self._endpoint():
                return {"ok": False, "error": "session_changed"}
            if self._legacy and root == self.file.parent:
                # One-way cutover only after a signed reply from the new process.
                self._legacy.detach()
                self._legacy = None
            if out["ok"] and payload.get("self_id") and payload.get("group_id"):
                self._last_call = (endpoint, int(time.time()))
                if route == "/original":
                    # Never trust a response field for the allowed inbox.
                    out["_inbox"] = root / "native_inbox"
            return out
        except asyncio.TimeoutError:
            return {"ok": False, "error": "timeout"}
        except (OSError, KeyError, ValueError, TypeError, ImportError, aiohttp.ClientError, asyncio.IncompleteReadError):
            return {"ok": False, "error": "unavailable"}
