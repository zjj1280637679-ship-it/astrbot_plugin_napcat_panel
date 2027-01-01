"""Resolve explicit addresses in one QQ event. Only the store issues stable IDs."""
import asyncio
import re

from . import qq
from .faults import Fault, LookupFault

_REF = re.compile(
    r"(current|reply|qq:-?[1-9][0-9]{0,18}|[ma]_[0-9a-f]{20})"
    r"(?:\.(image|video|record|file|attachment)\[([1-9][0-9]{0,8})\])?"
)


def _pick(files, kind, number, source):
    if not files:
        raise Fault("no_attachments", "这条消息没有可用附件。")
    layout = source["attachments"] if source else files
    pos = None
    if not kind:
        if len(layout) == len(files) == 1 and files[0]["index"] == 0:
            return files[0]
    elif kind == "attachment":
        pos = number - 1
    else:
        # A deletion leaves a gap in the original positions. Never renumber
        # surviving files through it without a verified original layout.
        for i, item in enumerate(layout):
            if item.get("index", i) != i:
                break
            if kind in (item["kind"], qq.media_kind(item)):
                number -= 1
                if not number:
                    pos = i
                    break
    for item in files:
        if item["index"] == pos:
            return item
    reason = "这条消息原有多个附件" if not kind else "指定序号的附件不存在或顺序无法核实"
    choices = "、".join(f"{a['id']}（{qq.media_kind(a)}）" for a in files[:8])
    code = "attachment_index_unverified" if kind else "attachment_ambiguous"
    raise Fault(code, f"{reason}，请明确选择附件号，可用 {choices}。")


def _matches(row, source):
    if any(row[k] != source[k] for k in ("mid", "sender", "ts", "text", "reply")):
        return False
    layout = source["attachments"]
    for a in row["attachments"]:
        i = a["index"]
        if not 0 <= i < len(layout) or any(a[k] != layout[i][k] for k in ("kind", "name")):
            return False
    return True


async def resolve(owner, event, scope, ref, *, attachment=False, local_only=False) -> dict:
    """Resolve one address. Local searches must never fetch or index a missing message."""
    owner.check(event, scope)
    match = _REF.fullmatch(ref.strip()) if isinstance(ref, str) else None
    if not match:
        raise Fault("invalid_reference", "请用 current、reply、qq:消息号、完整 m_ 消息号或 a_ 附件号。附件序号从 1 起，如 reply.image[1]。")
    base, kind, number = match.groups()
    db = owner.store
    start = event.message_obj
    initial_mid = str(start.message_id)
    frames = source = None

    def check():
        owner.check(event, scope)
        if (event.message_obj is not start or str(start.message_id) != initial_mid
                or (frames and qq.messages(event) != frames)):
            raise PermissionError("本次消息已改变。")

    if base.startswith(("m_", "a_")):
        is_file = base.startswith("a_")
        if is_file and kind:
            raise Fault("invalid_reference", "a_ 已指向单个附件，请直接使用完整附件号。")
        try:
            row = await asyncio.to_thread(db.info if is_file else db.get_message, scope, base)
        except LookupError:
            label = "a_ 附件号" if is_file else "m_ 消息号"
            raise Fault("reference_not_found", f"当前会话找不到这个 {label}，请核对编号或重新检索。") from None
    else:
        frames = qq.messages(event)
        if not frames:
            raise PermissionError()
        current = frames[-1]
        mid = {"current": current["mid"], "reply": current["reply"]}.get(base, base[3:])
        if not mid or (base == "reply" and mid == current["mid"]):
            raise Fault("reply_unavailable", "本条消息没有可核实的 QQ 原生引用，请指定消息号或附件号。")
        source = next((m for m in reversed(frames) if m["mid"] == mid), None)
        try:
            row = await asyncio.to_thread(db.by_mid, scope, mid, real_seq=source and source.get("real_seq"))
        except LookupError:
            check()
            if local_only:
                raise Fault("local_reference_not_found", "本会话的本地档案中没有这条消息，请核对编号或先补录。") from None
            if source is None:
                try:
                    source = await qq.lookup(event, mid)
                except LookupFault:
                    check()
                    raise
                except LookupError:
                    check()
                    raise Fault("message_unverified", "QQ 未能核实本会话的这条消息，请核对消息号或稍后重试。") from None
                check()
            try:
                row = await asyncio.to_thread(db.ingest, scope, source)
            except LookupError:
                raise Fault("reference_deleted", "这条档案已删除，无法重新收录。") from None
    check()
    if source and not _matches(row, source):
        raise Fault("reference_mismatch", "档案与本次 QQ 消息不一致，无法确认引用。")
    if kind or (attachment and "attachments" in row):
        return _pick(row["attachments"], kind, int(number or 0), source)
    return row
