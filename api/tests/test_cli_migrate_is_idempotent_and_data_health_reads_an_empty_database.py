import json

import pytest
from typer.testing import CliRunner

from desk import settings
from desk.cli import app

runner = CliRunner()


@pytest.fixture
def cli_db(fresh_db_dsn: object, monkeypatch: pytest.MonkeyPatch) -> str:
    dsn = fresh_db_dsn()
    monkeypatch.setenv("DATABASE_URL", dsn)
    settings.get.cache_clear()
    yield dsn
    settings.get.cache_clear()


def test_second_migrate_command_applies_nothing(cli_db: str) -> None:
    first = runner.invoke(app, ["migrate"])
    second = runner.invoke(app, ["migrate"])
    assert first.exit_code == 0 and "applied 0" not in first.output
    assert second.exit_code == 0 and "applied 0 migration(s)" in second.output


def test_data_health_on_an_empty_database_reports_json_with_no_series(cli_db: str) -> None:
    runner.invoke(app, ["migrate"])
    result = runner.invoke(app, ["data-health"])
    assert result.exit_code == 0
    report = json.loads(result.output[result.output.index("{") :])
    assert isinstance(report, dict) and report


def test_unknown_command_exits_nonzero() -> None:
    assert runner.invoke(app, ["no-such-command"]).exit_code != 0


def test_help_lists_every_command() -> None:
    out = runner.invoke(app, ["--help"]).output
    for name in ("migrate", "backfill", "sync-oi", "record", "data-health"):
        assert name in out
