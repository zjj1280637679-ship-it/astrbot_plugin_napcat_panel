"""Two download lanes. One entry per runnable room; each room owns its own durable work."""

import asyncio
import contextvars
import json
import os
import sqlite3
import time
from collections import Counter, OrderedDict
from functools import partial

from . import qq

_RETRIES = (30, 120, 600)
_IMMEDIATE = (0, False)


def _socket(event):
    clients = getattr(event.bot, "_wsr_api_clients", None)
    if isinstance(clients, dict):
        return clients.get(str(event.get_self_id()))


class Inbox:
    def __init__(self, owner, voice_delays):
        self.owner = owner
        self.store = owner.store
        self.voices = voice_delays
        self.stats, self.failed = Counter(), Counter()
        self._rooms, self._active = {}, {}
        self._changed = asyncio.Event()
        self._alarm = self._rescan = None
        # Only recent live arrivals need their ephemeral OneBot envelope.
        # Losing a reference never loses the pending row or authorizes lookup.
        self._recent = OrderedDict()
        self._writing = set()
        self._epoch, self._revoking = {}, {}

    @property
    def running(self):
        return len(self._active)

    async def recover(self):
        if self.owner.closed:
            return
        try:
            scopes, errors = await asyncio.to_thread(self.store.pending_scopes)
        except (OSError, RuntimeError, sqlite3.Error):
            scopes, errors = {}, 1
        if self.owner.closed:
            return
        for scope, count in scopes.items():
            if scope not in self._rooms and scope not in self._active:
                self.stats["recovered"] += count
                self._rooms[scope] = _IMMEDIATE
        if errors:
            self.owner._warn("部分待办库暂时不可读，将稍后重查")
            self._rescan = asyncio.get_running_loop().call_later(30, self._retry_scan)
        self.wake()

    def _retry_scan(self):
        self._rescan = asyncio.create_task(self.recover())

    async def ingest(self, event, scope, msg):
        from .recovery_route import route_for
        if self.owner.closed:
            return
        epoch = self._epoch.get(scope, 0)
        def allowed():
            return (epoch == self._epoch.get(scope, 0)
                    and self.owner.modes.get(scope, self.owner.cfg.get("group_archive", True)))
        barrier = self._revoking.get(scope)
        if barrier:
            await asyncio.shield(barrier)
            if not allowed() or self.owner.closed:
                return
        prepared = None
        socket = _socket(event)
        if self.owner.quota and msg["attachments"]:
            route = route_for(event, scope)
            prepared = json.dumps(route, separators=(",", ":")), self.owner._want_cache
        # A hot reload must not finish before the old writer has committed.
        write = asyncio.get_running_loop().run_in_executor(
            None, partial(self.store.ingest, scope, msg, pending=prepared, allowed=allowed))
        self._writing.add(write)

        def committed(done):
            self._writing.discard(done)
            if not done.cancelled() and not done.exception() and allowed():
                self._queue(scope, event, socket, done.result().get("_queued"))

        write.add_done_callback(committed)
        await asyncio.shield(write)

    def _queue(self, scope, event, socket, ids):
        if not ids or self.owner.closed:
            return
        self.stats["accepted"] += len(ids)
        for aid in ids:
            self._recent[scope, aid] = event, socket
            if len(self._recent) > 64:
                self._recent.popitem(last=False)
        self._rooms[scope] = _IMMEDIATE
        self.wake()

    def revoke(self, scope):
        self._epoch[scope] = self._epoch.get(scope, 0) + 1
        # Keep new arrivals behind the cancellation without blocking other rooms.
        prior = self._revoking.get(scope)

        async def cancel_pending():
            if prior and not prior.done():
                await asyncio.gather(prior, return_exceptions=True)
            self.stats["revoked"] += await asyncio.to_thread(self.store.dismiss, scope)
            if self._revoking.get(scope) is asyncio.current_task():
                self._revoking.pop(scope)

        task = self._revoking[scope] = asyncio.create_task(cancel_pending())
        self._writing.add(task)
        task.add_done_callback(self._writing.discard)
        self._rooms.pop(scope, None)
        for key in list(self._recent):
            if key[0] == scope:
                del self._recent[key]
        self._changed.set()
        return task

    async def settle_revoke(self, scope):
        barrier = self._revoking.get(scope)
        if barrier is None:
            return
        # Fail closed on a locked database. A fresh administrator action can
        # retry the failed cancellation, without ever reviving its old queue.
        if barrier.done() and (barrier.cancelled() or barrier.exception() is not None):
            barrier = self.revoke(scope)
        await asyncio.shield(barrier)

    async def prune(self):
        await self._prune(lambda scope, entry: self.owner.quota and self.owner._want_cache(entry))

    async def prune_defaults(self):
        """Revoking the default never touches a room with its own explicit policy."""
        if not self.owner.cfg.get("group_archive", True):
            await self._prune(lambda scope, entry: scope in self.owner.modes
                              or self.owner.cfg.get("group_archive", True))

    async def _prune(self, keep):
        # Include accepted writes and paused/deferred rooms even without a current worker.
        await asyncio.shield(asyncio.gather(*self._writing, return_exceptions=True))
        persisted, errors = await asyncio.to_thread(self.store.pending_scopes)
        for scope in set(persisted) | set(self._rooms) | set(self._active):
            disabled = await asyncio.to_thread(
                self.store.prune, scope, lambda entry: keep(scope, entry))
            self.stats["revoked"] += len(disabled)
            for aid in disabled:
                self._recent.pop((scope, aid), None)
        self.wake()
        if errors:
            raise RuntimeError("部分会话库暂不可读，待办取消情况需要复核")

    def wake(self):
        self._changed.set()
        if self.owner.closed or self.owner.cfg.get("paused", False):
            return
        if self._alarm:
            self._alarm.cancel()
            self._alarm = None
        if self._rooms and not self.owner.jobs:
            # Don't inherit the current request's frozen AstrBot profile.
            self.owner.jobs.add(asyncio.create_task(self._drain(), context=contextvars.Context()))

    async def close(self):
        for handle in (self._alarm, self._rescan):
            if handle:
                handle.cancel()
        jobs = list(self.owner.jobs)
        if isinstance(self._rescan, asyncio.Task):
            jobs.append(self._rescan)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, *self._writing, return_exceptions=True)
        self.owner.jobs.clear()
        self._rooms.clear()
        self._recent.clear()

    async def _drain(self):
        # In-flight work stays in SQLite until Store.save commits its blob.
        # Exactly one dispatcher owns a room; shutdown needs no lease reset.
        try:
            while not self.owner.closed:
                self._changed.clear()
                for scope, task in list(self._active.items()):
                    if not task.done():
                        continue
                    del self._active[scope]
                    try:
                        again = task.result()
                    except Exception as exc:
                        self.owner._warn("待办暂缓 " + type(exc).__name__)
                        self.stats["error"] += 1
                        again = time.time() + 15, False
                    if again is not None:
                        self._rooms.setdefault(scope, again)
                delay, stay = None, False
                if not self.owner.cfg.get("paused", False):
                    now = time.time()
                    for scope, (due, local) in list(self._rooms.items()):
                        if self.running >= 2:
                            break
                        if scope in self._active:
                            continue
                        if due > now:
                            stay |= local
                            delay = min(delay, due - now) if delay is not None else due - now
                            continue
                        del self._rooms[scope]
                        task = self._active[scope] = asyncio.create_task(self._one(scope))
                        task.add_done_callback(lambda _: self._changed.set())
                if not self._active and not stay:
                    if delay is not None:
                        self._alarm = asyncio.get_running_loop().call_later(delay, self.wake)
                    return
                try:
                    async with asyncio.timeout(delay):
                        await self._changed.wait()
                except TimeoutError:
                    pass
        finally:
            for task in self._active.values():
                task.cancel()
            await asyncio.gather(*self._active.values(), return_exceptions=True)
            self._active.clear()
            self.owner.jobs.discard(asyncio.current_task())
            if self._changed.is_set() and not self._alarm:
                self.wake()

    async def _one(self, scope):
        epoch = self._epoch.get(scope, 0)
        barrier = self._revoking.get(scope)
        if barrier:
            await asyncio.shield(barrier)
        item = await asyncio.to_thread(self.store.next_pending, scope)
        if epoch != self._epoch.get(scope, 0):
            return
        if not item:
            if scope not in self._rooms:
                for key in list(self._recent):
                    if key[0] == scope:
                        del self._recent[key]
            return
        info, work = item
        aid, kind = info["id"], info["kind"]
        now = time.time()
        if work["due"] > now and work["expires"] > now:
            return work["due"], work["reason"] == "voice" and work["due"] - now < 10
        if self.owner.cfg.get("paused", False):
            return _IMMEDIATE
        attempt = work["attempts"]
        local = work["reason"] == "voice"

        async def dismiss(reason):
            if self.owner.closed:
                return None  # Keep unfinished work for the next instance.
            self._recent.pop((scope, aid), None)
            if await asyncio.to_thread(self.store.dismiss, scope, aid):
                self.stats[reason] += 1
                if reason not in ("revoked", "saved"):
                    self.failed[kind] += 1
            return _IMMEDIATE

        async def retry(seconds, count, reason):
            await asyncio.to_thread(self.store.defer, scope, aid, time.time() + seconds, count, reason)
            self.stats["retry"] += 1
            return _IMMEDIATE

        if info["saved"]:
            return await dismiss("saved")
        if work["expires"] <= now:
            return await dismiss("expired")
        if (not self.owner.quota or not self.owner._want_cache(info)
                or not self.owner.modes.get(scope, self.owner.cfg.get("group_archive", True))):
            return await dismiss("revoked")
        event, socket = self._recent.get((scope, aid), (None, None))

        def enabled():
            return (not self.owner.closed and epoch == self._epoch.get(scope, 0)
                    and self.owner.modes.get(scope, self.owner.cfg.get("group_archive", True))
                    and self.owner.quota and self.owner._want_cache(info)
                    and time.time() < work["expires"])

        def connected():
            if not isinstance(getattr(event.bot, "_wsr_api_clients", None), dict):
                return socket is None
            platform = self.owner.context.get_platform_inst(event.get_platform_id())
            return (socket is not None and getattr(platform, "bot", None) is event.bot
                    and _socket(event) is socket)

        def valid():
            from .recovery_route import permitted
            return enabled() and connected() and permitted(self.owner, event)

        try:
            if event is not None and not connected():
                self._recent.pop((scope, aid), None)
                event = None
            if event is None:
                from .recovery_route import resume_event
                route = json.loads(work["route"])
                if route is not None:
                    event = await resume_event(self.owner, scope, route, info)
                if event is None:
                    return await retry(15, attempt, work["reason"] or "offline")
                socket = _socket(event)

            if not valid():
                raise PermissionError
            if self.owner.cfg.get("paused", False):
                return _IMMEDIATE
            async with self.owner.cache_slots:
                result = await self.owner.original(
                    event, scope, aid, _local_voice_only=local, _pending=valid)
            if result is not None:
                self.stats["cached"] += 1
                self._recent.pop((scope, aid), None)
                return _IMMEDIATE
        except (LookupError, ValueError, OSError) as exc:
            # A socket swap invalidates the result, not the authorized job.
            # Rebind from scratch; never reuse the previous connection's bytes.
            if event is not None and enabled() and not connected():
                self._recent.pop((scope, aid), None)
                return await retry(15, attempt, "offline")
            if isinstance(exc, PermissionError):
                return await dismiss("revoked")
            if isinstance(exc, ValueError) and str(exc) == qq.SIZE_LIMIT_ERROR:
                return await dismiss("over_limit")
            if local:
                return await dismiss("invalid" if isinstance(exc, ValueError) else "unavailable")
            if kind != "record" or os.name != "nt":
                if isinstance(exc, ValueError):
                    return await dismiss("invalid")
                if attempt >= len(_RETRIES):
                    return await dismiss("unavailable")
                return await retry(_RETRIES[attempt], attempt + 1, "source")
        # NapCat may materialize AMR content after its response. Wait for the
        # directly bound content, without occupying a lane or repeating get_file.
        if attempt < len(self.voices):
            return await retry(self.voices[attempt], attempt + 1, "voice")
        return await dismiss("unavailable")
