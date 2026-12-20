"""Static checks for the deploy/ artifacts and the documented server runbook.

These run without root and never touch host state: unit files are parsed as
INI, shell scripts are syntax-checked with ``bash -n``, and the playbook/paths
are compared as text.
"""

import configparser
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"
PLAYBOOK = (REPO / "docs" / "playbook.md").read_text(encoding="utf-8")

UNITS = (
    "data-agent.service",
    "data-agent-backup.service",
    "data-agent-backup.timer",
    "data-agent-healthcheck.service",
    "data-agent-healthcheck.timer",
)
SCRIPTS = ("data-agent-backup", "data-agent-healthcheck")


def parse_unit(name):
    parser = configparser.RawConfigParser()
    parser.optionxform = str
    parser.read(DEPLOY / name, encoding="utf-8")
    return parser


def test_deploy_artifacts_exist_with_expected_modes():
    for name in (*UNITS, *SCRIPTS):
        assert (DEPLOY / name).is_file(), f"missing deploy/{name}"

    for name in SCRIPTS:
        assert (DEPLOY / name).stat().st_mode & 0o111, f"deploy/{name} is not executable"


def test_unit_files_parse_and_timers_match_services():
    for name in UNITS:
        unit = parse_unit(name)
        assert unit.sections(), f"{name} has no sections"
        expected_sections = {"Unit", "Install"} if name.endswith(".timer") else {"Unit", "Service"}
        assert expected_sections <= set(unit.sections()), f"{name} missing sections"

    for timer in ("data-agent-backup.timer", "data-agent-healthcheck.timer"):
        unit = parse_unit(timer)
        assert unit["Timer"]["Persistent"] == "true"
        assert unit["Install"]["WantedBy"] == "timers.target"
        assert timer.removesuffix(".timer") + ".service" in UNITS


def test_bot_unit_supervises_with_manual_rearm_safety_defaults():
    unit = parse_unit("data-agent.service")
    service = unit["Service"]

    assert service["Type"] == "notify"
    assert service["NotifyAccess"] == "main"
    assert service["User"] == "hermes"
    assert service["Group"] == "hermes"
    assert service["WorkingDirectory"] == "/home/hermes/work/data_agent"
    assert service["Restart"] == "always"
    assert service["RestartSec"] == "15"
    assert service["WatchdogSec"] == "120"
    assert "network-online.target" in unit["Unit"]["After"]
    assert unit["Install"]["WantedBy"] == "multi-user.target"

    exec_start = service["ExecStart"]
    assert exec_start.startswith("/home/hermes/work/data_agent/.venv/bin/freqtrade trade ")
    for expected in (
        "--config bot/config.json",
        "--config bot/config-private.json",
        "--logfile bot/bot.log",
        "--sd-notify",
    ):
        assert expected in exec_start

    # Manual re-arm policy: no auto start/rearm, no hardcoded initial state.
    assert "initial_state" not in exec_start
    assert "/api/v1/start" not in exec_start
    assert "ExecStartPost" not in service
    assert "ExecStartPre" not in service


def test_backup_and_healthcheck_units_match_installed_commands():
    backup = parse_unit("data-agent-backup.service")
    assert backup["Service"]["Type"] == "oneshot"
    assert backup["Service"]["User"] == "hermes"
    assert backup["Service"]["ExecStart"] == "/home/hermes/bin/data-agent-backup"
    daily = parse_unit("data-agent-backup.timer")["Timer"]
    assert daily["OnCalendar"] == "*-*-* 03:30:00 UTC"

    health = parse_unit("data-agent-healthcheck.service")
    assert health["Service"]["Type"] == "oneshot"
    assert health["Service"]["User"] == "hermes"
    assert health["Service"]["ExecStart"] == "/home/hermes/bin/data-agent-healthcheck"
    assert parse_unit("data-agent-healthcheck.timer")["Timer"]["OnCalendar"] == "*:0/5"


def test_shell_scripts_pass_bash_syntax_check():
    bash = shutil.which("bash")
    assert bash, "bash is required to syntax-check deploy scripts"
    for name in SCRIPTS:
        result = subprocess.run([bash, "-n", str(DEPLOY / name)], check=False, capture_output=True, text=True)
        assert result.returncode == 0, f"{name} syntax error: {result.stderr}"


def test_backup_script_uses_sqlite_backup_integrity_check_and_retention():
    script = (DEPLOY / "data-agent-backup").read_text(encoding="utf-8")

    assert 'sqlite3 "$DB" ".backup ' in script
    assert "PRAGMA integrity_check;" in script
    assert "grep -qx ok" in script
    assert 'find "$BACKUP_DIR" -type f -mtime +30 -delete' in script
    assert "APP_DIR=/home/hermes/work/data_agent" in script
    assert "BACKUP_DIR=/home/hermes/backups/data-agent" in script
    assert "config-private.json" in script
    assert "bot/user_data/news" in script


def test_healthcheck_script_is_loopback_only_and_never_rearms():
    script = (DEPLOY / "data-agent-healthcheck").read_text(encoding="utf-8")

    assert "APP_DIR=/home/hermes/work/data_agent" in script
    assert "http://127.0.0.1:8080/api/v1/ping" in script
    assert "http://127.0.0.1:8080/api/v1/show_config" in script
    assert "/api/v1/start" not in script
    assert "0.0.0.0" not in script


def test_paths_in_units_scripts_and_playbook_agree():
    unit = parse_unit("data-agent.service")["Service"]
    app_dir = unit["WorkingDirectory"]
    bin_dir = str(Path(parse_unit("data-agent-backup.service")["Service"]["ExecStart"]).parent)

    assert f"APP_DIR={app_dir}" in PLAYBOOK
    assert f"APP_DIR={app_dir}" in (DEPLOY / "data-agent-backup").read_text(encoding="utf-8")
    assert f"APP_DIR={app_dir}" in (DEPLOY / "data-agent-healthcheck").read_text(encoding="utf-8")
    backup_script = (DEPLOY / "data-agent-backup").read_text(encoding="utf-8")
    assert "BACKUP_DIR=/home/hermes/backups/data-agent" in backup_script
    assert "/home/hermes/backups/data-agent" in PLAYBOOK

    assert bin_dir == "/home/hermes/bin"
    assert "/home/hermes/bin/" in PLAYBOOK


def test_playbook_documents_server_deployment_and_tailscale():
    assert "## 9. Server deployment and Tailscale" in PLAYBOOK

    expected = (
        "uv sync --locked",
        "freqtrade install-ui",
        "bot/config-private.json",
        "never commit secrets",
        "initial_state",
        "STOPPED",
        "POST /api/v1/start",
        "docs/interventions.md",
        "sudo systemctl enable --now data-agent.service",
        "tailscale up",
        "MagicDNS",
        "sudo ufw allow in on tailscale0",
        "sudo tailscale serve --bg --https=8443 http://127.0.0.1:8080",
        "443",
        "Caddy",
        "127.0.0.1",
        "Never run `tailscale funnel`",
        "show_config",
        "/api/v1/pause",
        "/api/v1/stop",
        "/api/v1/forceexit",
        "/api/v1/locks",
        "data-agent-backup.timer",
        "data-agent-backup.service",
        "data-agent-healthcheck.timer",
        "Restore",
        "8081",
        "later PR",
    )
    for needle in expected:
        assert needle in PLAYBOOK, f"playbook deployment section missing: {needle!r}"

    for name in (*UNITS, *SCRIPTS):
        assert name in PLAYBOOK, f"playbook does not reference deploy/{name}"


def test_gitignore_covers_v02_runtime_artifacts():
    ignored = (
        "bot/user_data/news/av/archive.jsonl",
        "bot/user_data/news/cryptopanic/archive.jsonl",
        "bot/user_data/models/lightgbm/model.pkl",
        "bot/user_data/macro/series.json",
    )
    for path in ignored:
        result = subprocess.run(["git", "check-ignore", path], cwd=REPO, check=False, capture_output=True, text=True)
        assert result.returncode == 0, f"{path} is not git-ignored"
