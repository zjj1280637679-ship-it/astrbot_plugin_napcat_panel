"""Pure helpers for reusing one existing AstrBot OneBot listener."""

import json
from typing import Any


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
