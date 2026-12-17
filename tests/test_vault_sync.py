import json
from unittest.mock import patch

from nffinance import vault_sync


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps({"ok": True, "status": "synced", "vault_updates": {}, "conflicts": []}).encode()


def test_reconcile_day_uses_explicit_channel_ids_and_operator():
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["method"] = request.method
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode())
        captured["timeout"] = timeout
        return FakeResponse()

    channels = {"cash": 101, "card": 202, "lieferando": 303, "foodora": 404, "wolt": 505}
    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        result = vault_sync.reconcile_day("https://vault.example/", "secret", "2026-12-17", channels, "operator1")

    assert result["status"] == "synced"
    assert captured["url"] == "https://vault.example/api/integrations/nff/revenue/reconcile"
    assert captured["method"] == "POST"
    assert captured["payload"] == {
        "date": "2026-12-17",
        "operator": "operator1",
        "cash_cents": 101,
        "card_cents": 202,
        "lieferando_cents": 303,
        "foodora_cents": 404,
        "wolt_cents": 505,
        "amount_cents": 1515,
    }


def test_reconcile_day_rejects_negative_amounts_before_network_call():
    with patch("urllib.request.urlopen") as urlopen:
        try:
            vault_sync.reconcile_day("https://vault.example", "secret", "2026-12-17", {"cash": -1})
        except ValueError as exc:
            assert "cash" in str(exc)
        else:
            raise AssertionError("negative channel amount should be rejected")
        urlopen.assert_not_called()
