"""Public model names. Compatibility is local to the archive's own candidates."""

FETCH = "fetch_qq_attachment_original"
OLD_FETCH = "archive_fetch"
RENAME = {
    "archive_search": "search_qq_chat_history",
    "archive_read": "read_qq_message_or_attachment",
    "archive_manage": "manage_qq_archive",
    "archive_deliver": "send_or_export_qq_attachments",
    OLD_FETCH: FETCH,
}


def projected(selection):
    """Resolve a temporary copy. AstrBot still checks type, source and plugin ID."""
    if not isinstance(selection, list):
        return selection
    renamed = []
    for item in selection:
        if isinstance(item, str):
            item = RENAME.get(item, item)
        elif isinstance(item, dict) and item.get("kind") == "tool" and isinstance(item.get("items"), list):
            names = [RENAME.get(n, n) if isinstance(n, str) else n for n in item["items"]]
            item = {**item, "items": names}
        renamed.append(item)
    return renamed
