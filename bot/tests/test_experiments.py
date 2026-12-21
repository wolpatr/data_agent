import json
import sqlite3

from bot.dashboard.experiments import EMPTY_MESSAGE, load_experiments


def write_run(root, exp_id, payload):
    folder = root / exp_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps(payload), encoding="utf-8")


def test_missing_directory_returns_explicit_empty_state(tmp_path):
    report = load_experiments(tmp_path / "does-not-exist")
    assert report.empty is True
    assert report.runs == []
    assert report.errors == []
    assert report.message == EMPTY_MESSAGE
    assert "No experiment runs yet" in report.message


def test_fixture_run_json_rows_sorted_by_test_fold_sharpe_and_malformed_skipped(tmp_path):
    write_run(
        tmp_path,
        "exp-002",
        {
            "exp_id": "exp-002",
            "trial_id": "trial-2",
            "strategy": "EmaCrossBaseline",
            "model": "baseline",
            "window": "2026-05-10..2026-08-10",
            "git_sha": "2222222222abcdef",
            "config_hash": "bbbbbbbbbbbb",
            "test_fold_sharpe": 0.42,
            "metrics": {
                "annualized_return": 0.11,
                "max_drawdown": -0.08,
                "winrate": 0.5,
                "trade_count": 12,
            },
            "export_path": "exports/exp-002.zip",
        },
    )
    write_run(
        tmp_path,
        "exp-001",
        {
            "trial_id": "trial-1",
            "strategy": "FreqaiEmaExit",
            "freqaimodel": "LightGBMClassifier",
            "window": {"start": "2026-08-10", "end": "2026-11-10"},
            "git_sha": "1111111111abcdef",
            "config_hash": "aaaaaaaaaaaa",
            "metrics": {
                "test_fold_sharpe": 1.35,
                "annualized_return": 0.31,
                "max_drawdown": -0.12,
                "winrate": 0.6,
                "trade_count": 30,
            },
            "export_paths": ["exports/a.zip", "exports/b.zip"],
        },
    )
    bad = tmp_path / "exp-bad"
    bad.mkdir()
    (bad / "run.json").write_text("{broken json", encoding="utf-8")

    report = load_experiments(tmp_path)

    assert report.empty is False
    assert len(report.runs) == 2
    assert [row["exp_id"] for row in report.runs] == ["exp-001", "exp-002"]
    top = report.runs[0]
    assert top["trial_id"] == "trial-1"
    assert top["strategy"] == "FreqaiEmaExit"
    assert top["model"] == "LightGBMClassifier"
    assert top["window"] == "2026-08-10..2026-11-10"
    assert top["git_sha"] == "1111111111abcdef"
    assert top["config_hash"] == "aaaaaaaaaaaa"
    assert top["test_fold_sharpe"] == 1.35
    assert top["annualized_return"] == 0.31
    assert top["max_drawdown"] == -0.12
    assert top["winrate"] == 0.6
    assert top["trade_count"] == 30
    assert top["export_path"] == "exports/a.zip, exports/b.zip"
    assert top["source"] == "run.json"
    assert len(report.errors) == 1
    assert "exp-bad" in report.errors[0]


def test_read_only_sqlite_ledger_rows_merge_and_file_is_untouched(tmp_path):
    experiments_dir = tmp_path / "experiments"
    write_run(
        experiments_dir,
        "exp-001",
        {"exp_id": "exp-001", "trial_id": "t1", "test_fold_sharpe": 1.0},
    )
    ledger = tmp_path / "ledger.sqlite"
    connection = sqlite3.connect(ledger)
    try:
        connection.execute(
            "CREATE TABLE trials (trial_id TEXT, exp_id TEXT, git_sha TEXT, config_hash TEXT, "
            "window TEXT, test_fold_sharpe REAL, metrics TEXT)"
        )
        connection.execute(
            "INSERT INTO trials VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "t9",
                "exp-ledger",
                "9999999999",
                "cccccccc",
                "2026-01-01..2026-04-01",
                2.25,
                json.dumps(
                    {
                        "annualized_return": 0.4,
                        "max_drawdown": -0.05,
                        "winrate": 0.75,
                        "trade_count": 40,
                    }
                ),
            ),
        )
        connection.commit()
    finally:
        connection.close()
    before_bytes = ledger.read_bytes()
    before_stat = ledger.stat()

    report = load_experiments(experiments_dir, ledger)

    assert report.empty is False
    assert report.ledger_available is True
    assert report.ledger_path == str(ledger)
    assert [row["exp_id"] for row in report.runs] == ["exp-ledger", "exp-001"]
    ledger_row = report.runs[0]
    assert ledger_row["trial_id"] == "t9"
    assert ledger_row["test_fold_sharpe"] == 2.25
    assert ledger_row["annualized_return"] == 0.4
    assert ledger_row["max_drawdown"] == -0.05
    assert ledger_row["winrate"] == 0.75
    assert ledger_row["trade_count"] == 40
    assert ledger_row["source"] == "ledger"
    assert ledger.read_bytes() == before_bytes
    assert ledger.stat().st_size == before_stat.st_size
    assert list(tmp_path.glob("*.sqlite-*")) == []


def test_ledger_without_trials_table_is_reported_not_fatal(tmp_path):
    ledger = tmp_path / "ledger.sqlite"
    connection = sqlite3.connect(ledger)
    try:
        connection.execute("CREATE TABLE other (id INTEGER)")
        connection.commit()
    finally:
        connection.close()
    report = load_experiments(tmp_path / "empty-experiments", ledger)
    assert report.empty is True
    assert report.ledger_available is False
    assert any("no 'trials' table" in err for err in report.errors)
