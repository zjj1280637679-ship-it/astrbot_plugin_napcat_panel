"""Privacy-filtered controls for the archive embedded in NapCat Panel."""

from __future__ import annotations

import asyncio
import json
import re

from aiohttp import web

_KINDS = ("image", "video", "record", "file")
_FLAGS = ("paused", *("cache_" + k for k in _KINDS))
_DEFAULTS = ("group_archive", "allow_delegation")
_LIMITS = {"cache_mib": (0, 16384), "max_file_mib": (1, 512)}
_STATES = ("waiting", "ready", "unverified", "unavailable", "busy")
_REASONS = ("unavailable", "expired", "over_limit", "invalid", "error")
_ERRORS = {
    "offline": "猫窝收件暂未就绪，请稍后刷新。",
    "invalid": "猫窝收件状态不完整，请刷新后重试。",
    "timeout": "收件状态读取超时，请刷新重试。",
    "error": "本次操作未能确认，请刷新核对收件状态。",
}


def _valid(changes) -> bool:
    if type(changes) is not dict or not changes:
        return False
    for key, value in changes.items():
        if key in _FLAGS and type(value) is bool:
            continue
        if key in _LIMITS and type(value) is int and _LIMITS[key][0] <= value <= _LIMITS[key][1]:
            continue
        return False
    return True


def _policy_request(changes) -> bool:
    return (type(changes) is dict and set(changes) == {"expected", "defaults"}
            and all(type(obj) is dict and set(obj) == set(_DEFAULTS)
                    and all(type(v) is bool for v in obj.values()) for obj in changes.values()))


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _counts(data, keys):
    result = {k: data[k] for k in keys}
    if any(type(n) is not int or not 0 <= n <= 2**53 - 1 for n in result.values()):
        raise ValueError()
    return result


def _public(data):
    """Project known fields only. No group names, file metadata, tokens or raw errors."""
    version = data["version"]
    if (type(data["v"]) is not int or data["v"] != 1 or not isinstance(version, str)
            or not re.fullmatch(r"v?\d{1,4}\.\d{1,4}\.\d{1,4}", version)):
        raise ValueError()
    config = {k: data["config"][k] for k in (*_FLAGS, *_LIMITS)}
    if not _valid(config):
        raise ValueError()
    for k in _DEFAULTS:
        if type(data["config"][k]) is not bool:
            raise ValueError()
        config[k] = data["config"][k]
    bridge = data["bridge"]
    if bridge["state"] not in _STATES or not isinstance(bridge["methods"], (tuple, list)):
        raise ValueError()
    return {
        "v": 1, "version": version, "config": config,
        "bridge": {
            "state": bridge["state"], **_counts(bridge, ("last_ok",)),
            "methods": [m for m in ("calendar", "search", "original") if m in bridge["methods"]],
        },
        **_counts(data, ("rooms", "messages", "cache_bytes", "pinned_bytes", "skipped",
                         "last_event", "running", "pending")),
        "counts": {k: _counts(data["counts"][k], ("indexed", "cached", "pinned",
                                                 "pending", "failed")) for k in _KINDS},
        "reasons": _counts(data["reasons"], [k for k in _REASONS if k in data["reasons"]]),
    }


async def archive_response(handle, request: web.Request) -> web.Response:
    write = request.method == "POST"
    if request.method not in ("GET", "POST"):
        return web.json_response({"ok": False, "error": "不支持该操作。"}, status=405)
    changes = None
    policy = False
    if write:
        try:
            if (request.content_type != "application/json" or not request.content_length
                    or request.content_length > 512 or request.headers.get("Content-Encoding")):
                raise ValueError()
            changes = json.loads(await request.read(), object_pairs_hook=_unique)
            policy = _policy_request(changes)
            if not policy and not _valid(changes):
                raise ValueError()
        except (LookupError, TypeError, ValueError, RecursionError):
            return web.json_response({"ok": False, "error": "请检查设置内容，默认权限须单独保存。"}, status=400)

    def failure(state):
        if write:
            return web.json_response({"ok": False, "error": _ERRORS[state]}, status=503)
        return web.json_response({"ok": True, "archive": None, "state": state})

    if handle is None:
        return failure("offline")
    try:
        # Avoid cancelling an in-flight disk write or repeating an ambiguous save.
        async with asyncio.timeout(None if write else 5):
            if policy:
                try:
                    data = await handle.defaults(changes["expected"], changes["defaults"])
                except ValueError:
                    return web.json_response({"ok": False, "error": "默认权限已变化，请刷新核对后再保存。"}, status=409)
            else:
                data = await handle.configure(changes) if write else await handle.status()
    except TimeoutError:
        return failure("timeout")
    except Exception:
        return failure("error")
    try:
        payload = _public(data)
    except (AttributeError, TypeError, KeyError, ValueError):
        return failure("invalid")
    applied = changes["defaults"] if policy else changes
    if write and any(payload["config"][k] != v for k, v in applied.items()):
        return failure("error")
    return web.json_response({"ok": True, "archive": payload})
