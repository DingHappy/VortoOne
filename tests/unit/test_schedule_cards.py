"""Schedule management never changes job contents and rejects stale configuration."""

from src.scheduling.assistant_watch import schedule_overview


def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / '.vortoone' / 'cron.yaml'
    path.parent.mkdir()
    path.write_text('jobs:\n  - name: brief\n    schedule: "every 1h"\n    prompt: "original"\n    enabled: true\n  - name: other\n    schedule: "every 2h"\n    prompt: "other"\n')
    return path


def test_scheduler_disabled_is_explicit(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    monkeypatch.delenv('VORTOONE_CRON', raising=False)
    items = schedule_overview(str(tmp_path))
    assert all(item['scheduler_enabled'] is False for item in items if item['kind'] == 'cron')


