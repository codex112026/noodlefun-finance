"""NFF <-> NoodleFun Vault daily revenue synchronization."""
import json
import urllib.error
import urllib.parse
import urllib.request

CHANNELS = ("cash", "card", "lieferando", "foodora", "wolt")


def _request(url: str, token: str, method: str = "GET", payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "X-NFF-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as exc:
        # Cloudflare/Vault often returns a useful JSON error body with 401/403.
        # Surface only diagnostic fields; never include request headers or token.
        raw = exc.read(4096)
        detail = ""
        try:
            body = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(body, dict):
                parts = [body.get(key) for key in ("code", "error", "message", "detail")]
                detail = "; ".join(str(value).strip() for value in parts if value not in (None, ""))
        except (ValueError, TypeError):
            detail = raw.decode("utf-8", errors="replace").strip()
        detail = " ".join(detail.split())[:500]
        path = urllib.parse.urlsplit(url).path
        message = f"Vault API 请求失败：{method} {path} → HTTP {exc.code} {exc.reason}"
        if detail:
            message += f"\n服务器说明：{detail}"
        raise RuntimeError(message) from None
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        raise RuntimeError(f"Vault API 网络连接失败：{method} {urllib.parse.urlsplit(url).path}\n{reason[:300]}") from None

    if status not in (200, 201):
        path = urllib.parse.urlsplit(url).path
        raise RuntimeError(f"Vault API 请求失败：{method} {path} → HTTP {status}")
    try:
        result = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RuntimeError(f"Vault API 返回了无法解析的响应（{method} {urllib.parse.urlsplit(url).path}）") from None
    if not result.get("ok", True):
        detail = result.get("error") or result.get("message") or result.get("detail") or "未提供原因"
        raise RuntimeError(f"Vault API 未确认操作成功：{str(detail)[:500]}")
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
