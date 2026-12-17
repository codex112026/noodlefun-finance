"""One-way NFF -> NoodleFun Vault daily revenue synchronization."""
import json
import urllib.error
import urllib.request


def send_day(base_url: str, token: str, day: str, amount_cents: int) -> None:
    if not base_url or not token:
        return
    url = base_url.rstrip("/") + "/api/integrations/nff/revenue"
    payload = json.dumps({"date": day, "amount_cents": int(amount_cents)}).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", "X-NFF-Token": token},
    )
    with urllib.request.urlopen(req, timeout=12) as response:
        if response.status not in (200, 201):
            raise RuntimeError(f"Vault API HTTP {response.status}")
        data = json.loads(response.read().decode("utf-8"))
        if not data.get("ok"):
            raise RuntimeError("Vault API did not confirm the update")


def delete_day(base_url: str, token: str, day: str) -> None:
    if not base_url or not token:
        return
    url = base_url.rstrip("/") + "/api/integrations/nff/revenue/" + day
    req = urllib.request.Request(
        url, method="DELETE",
        headers={"Accept": "application/json", "X-NFF-Token": token},
    )
    with urllib.request.urlopen(req, timeout=12) as response:
        if response.status not in (200, 204):
            raise RuntimeError(f"Vault API HTTP {response.status}")
