"""CLI 参数与退出码测试（不连数据库）。"""

from app import cli
from app.service.discovery import DiscoveryAlreadyRunningError, DiscoveryReport


def test_cli_run_prints_summary(monkeypatch, capsys):
    async def fake_execute(**kwargs):
        return DiscoveryReport(
            run_id=7,
            status="completed",
            candidate_count=3,
            snapshot_count=3,
            task_count=1,
            failed_count=0,
        )

    monkeypatch.setattr(cli, "execute_discovery", fake_execute)

    code = cli.main(["run"])

    assert code == 0
    out = capsys.readouterr().out
    assert "run #7 completed" in out
    assert "candidates=3" in out


def test_cli_run_returns_2_when_already_running(monkeypatch, capsys):
    async def fake_execute(**kwargs):
        raise DiscoveryAlreadyRunningError("busy")

    monkeypatch.setattr(cli, "execute_discovery", fake_execute)

    assert cli.main(["run"]) == 2
    assert "busy" in capsys.readouterr().err


def test_cli_run_returns_1_when_failed(monkeypatch, capsys):
    async def fake_execute(**kwargs):
        return DiscoveryReport(
            run_id=8,
            status="failed",
            error_kind="target_unavailable",
            error_detail="boom",
        )

    monkeypatch.setattr(cli, "execute_discovery", fake_execute)

    assert cli.main(["run"]) == 1
    captured = capsys.readouterr()
    assert "target_unavailable" in captured.err
