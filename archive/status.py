"""Stateless interpretation of one receipt. No room data or query plan is retained."""
import json

from mcp.types import CallToolResult, TextContent

from .faults import Fault, LookupFault


def failure(owner, exc):
    if isinstance(exc, (Fault, LookupFault)):
        code, message = exc.code, str(exc)
    elif isinstance(exc, PermissionError) and exc.errno is None:
        code, message = "scope_denied", "无法核实当前会话或操作授权。可在原会话核对可用工具。"
    elif type(exc) is LookupError:
        code, message = "not_in_scope", "当前会话未核实到对应记录。可核对本会话的编号，原件是否过期未知。"
    else:
        # Do not forward SDK/OS exception text, paths, remote fields or tracebacks.
        owner._warn("工具未完成 " + type(exc).__name__)
        if isinstance(exc, OSError):
            code, message = "io_failure", "读写未完成，结果未知。"
        else:
            code, message = "internal_error", "工具内部异常，未取得可核实的结果。"
    result = "unconfirmed" if code == "delivery_unconfirmed" else "failed"
    payload = {"state": {"result": result}, "code": code, "message": message}
    return CallToolResult(isError=True, content=[
        TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    ])


def _actions(data, scope, remote):
    """Explain only actions available to the caller. Keep per-query facts out of schemas."""
    note = ""
    if scope == "local_index":
        if data.get("next_before"):
            direction = "更晚" if data.get("order") == "asc" else "更早"
            note += f"同范围看{direction}记录，把 next_before 填入 before。"
        if remote and "supplement_failed" not in data.get("issues", ()):
            note += "查未收录的群历史可用 source=qq 加 date 或 date_from、date_to。"
            if data.get("order") == "asc" or data.get("view") == "overview" or not data.get("messages"):
                note += "查机器人入群日只传 source=qq, view=account。"
    elif "more" in data:  # Legacy QQ-only tool accepts neither source nor view.
        note += "仅限所选日期。"
        if data.get("next_before_seq"):
            note += "同日查更早记录，把 next_before_seq 填入 before_seq。"
    elif "days" in data and "coverage" not in data:
        note += "查某日消息用 action=search，把日期填入 date。"
    rows = data.get("messages", ())
    if any(a.get("state") == "indexed" for m in rows for a in m.get("attachments", ())):
        note += "indexed 仅有附件索引，原件能否取回未知。"
    elif "more" not in data and any(m.get("text") == "" and "attachments" not in m for m in rows):
        note += "空正文可能有附件，可在 fields 加 attachments 核对。"
    if note:
        data["coverage"] = data.get("coverage", "") + note


def describe(data, *, remote=False):
    """A scan can be empty and incomplete, or have a hit and a cursor simultaneously."""
    fallback = "supplement_failed" in data.get("issues", ())
    if data.get("view") == "account":
        scope = "membership"
        result = "known" if data.get("joined_on") else "unknown"
    elif "calendar" in data or "days" in data:
        scope, result = "calendar", "overview"
    elif "anchor" in data:
        scope, result = "nearby", "window"
    elif data.get("view") == "overview":
        scope, result = "local_index", "overview"
    else:
        scope = "account_range" if "range" in data or data.get("source") != "local" or "more" in data else "local_index"
        if data.get("messages"):
            result = "hits"
        elif data.get("page", 1) > max(1, data.get("total_pages") or 0):
            result = "page_out_of_range"
        elif data.get("next_before") or data.get("next_before_seq"):
            result = "pending"
        elif fallback or (scope == "account_range" and data.get("partial")):
            result = "inconclusive"
        else:
            result = "no_match"
    _actions(data, scope, remote)
    data["state"] = state = {"result": result, "scope": scope, "history_start": "unknown"}
    if "messages" in data and "anchor" not in data:
        more = bool(data.get("next_before") or data.get("next_before_seq"))
        uncertain = fallback or (scope == "account_range" and data.get("partial"))
        state["continuation"] = "more" if more else "unknown" if uncertain else "end_of_query"
    return data
