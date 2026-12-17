"""NFF <-> NoodleFun Vault daily revenue synchronization."""
import json
import urllib.request

CHANNELS = ("cash", "card", "lieferando", "foodora", "wolt")


def _request(url: str, token: str, method: str = "GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "X-NFF-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as response:
        if response.status not in (200, 201):
            raise RuntimeError(f"Vault API HTTP {response.status}")
        result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok", True):
            raise RuntimeError("Vault API did not confirm the operation")
        return result


def send_day(base_url: str, token: str, day: str, channels: dict) -> None:
    if not base_url or not token:
        return
    payload = {"date": day}
    total = 0
    for channel in CHANNELS:
        value = int(channels.get(channel, 0))
        if value < 0:
            raise ValueError(f"{channel} cannot be negative")
        payload[f"{channel}_cents"] = value
        total += value
    payload["amount_cents"] = total
    _request(base_url.rstrip("/") + "/api/integrations/nff/revenue", token, "POST", payload)


def read_month(base_url: str, token: str, month: str) -> list:
    if not base_url or not token:
        return []
    result = _request(base_url.rstrip("/") + "/api/integrations/nff/revenue?month=" + month, token)
    return result.get("days", [])


def reconcile_day(base_url: str, token: str, day: str, channels: dict, operator: str = "NFF") -> dict:
    if not base_url or not token:
        return {"status": "disabled", "vault_updates": {}, "conflicts": []}
    payload = {"date": day, "operator": operator}
    total = 0
    for channel in CHANNELS:
        value = int(channels.get(channel, 0))
        if value < 0:
            raise ValueError(f"{channel} cannot be negative")
        payload[f"{channel}_cents"] = value
        total += value
    payload["amount_cents"] = total
    return _request(base_url.rstrip("/") + "/api/integrations/nff/revenue/reconcile", token, "POST", payload)


def resolve_conflicts(base_url: str, token: str, day: str, resolutions: list, operator: str) -> dict:
    payload = {"date": day, "resolutions": resolutions, "operator": operator}
    return _request(base_url.rstrip("/") + "/api/integrations/nff/revenue/resolve", token, "POST", payload)


def delete_day(base_url: str, token: str, day: str) -> None:
    if not base_url or not token:
        return
    _request(base_url.rstrip("/") + "/api/integrations/nff/revenue/" + day, token, "DELETE")
