from pathlib import Path


def test_month_sync_handler_resets_manual_sync_status():
    source = (Path(__file__).parents[1] / "nffinance" / "app.py").read_text(encoding="utf-8")
    start = source.index("    def on_vault_month_sync_done(")
    end = source.index("    def set_lang(", start)
    handler = source[start:end]

    assert 'if not automatic:' in handler
    assert 'self.statusBar().showMessage(' in handler
    assert '信息库同步完成：{month}' in handler
    assert ', 5000' in handler
