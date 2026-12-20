"""Behavioral tests for the deploy scripts, systemd units and gitignore rules.

These run without root and never touch host state: the backup and healthcheck
scripts are executed against temporary directories with PATH stubs/local
servers, and the unit files are parsed into their systemd directive semantics.
"""

import base64
import configparser
import contextlib
import http.server
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tarfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy"
BASH = shutil.which("bash")

UNITS = (
    "data-agent.service",
    "data-agent-backup.service",
    "data-agent-backup.timer",
    "data-agent-healthcheck.service",
    "data-agent-healthcheck.timer",
)
SCRIPTS = ("data-agent-backup", "data-agent-healthcheck")

SQLITE_STUB = """\
db=$1
cmd=$2
case "$cmd" in
  ".backup '"*"'")
    dest=${cmd#".backup '"}
    dest=${dest%"'"}
    if [ "${FAKE_SQLITE_BACKUP_FAIL:-}" = "1" ]; then
      printf 'partial' > "$dest"
      exit 1
    fi
    cp "$db" "$dest"
    ;;
  "PRAGMA integrity_check;")
    echo "${FAKE_SQLITE_INTEGRITY:-ok}"
    ;;
  *)
    echo "unexpected sqlite3 command: $cmd" >&2
    exit 2
    ;;
esac
"""


def parse_unit(name):
    parser = configparser.RawConfigParser()
    parser.optionxform = str
    parser.read(DEPLOY / name, encoding="utf-8")
    return parser


def install_stub(bin_dir, name, body):
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def run_script(name, env_updates, path_prepend=None):
    assert BASH, "bash is required to run deploy scripts"
    env = os.environ.copy()
    env.update(env_updates)
    if path_prepend is not None:
        env["PATH"] = f"{path_prepend}{os.pathsep}{env['PATH']}"
    return subprocess.run(
        [BASH, str(DEPLOY / name)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def make_backup_app(tmp_path):
    app = tmp_path / "app"
    bot = app / "bot"
    news = bot / "user_data" / "news"
    news.mkdir(parents=True)
    (bot / "tradesv3.dryrun.sqlite").write_bytes(b"sqlite-content")
    (bot / "config-private.json").write_text('{"api_server": {"password": "s3cret"}}\n', encoding="utf-8")
    (bot / "config-private.json").chmod(0o644)
    (news / "archive.jsonl").write_text('{"headline": "test"}\n', encoding="utf-8")
    return app


def run_backup(tmp_path, app, backup_dir, bin_dir=None, extra_env=None):
    env = {
        "APP_DIR": str(app),
        "BACKUP_DIR": str(backup_dir),
    }
    env.update(extra_env or {})
    return run_script("data-agent-backup", env, path_prepend=bin_dir)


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
    assert "network-online.target" in unit["Unit"]["After"].split()
    assert unit["Install"]["WantedBy"] == "multi-user.target"

    argv = shlex.split(service["ExecStart"])
    assert argv[:2] == ["/home/hermes/work/data_agent/.venv/bin/freqtrade", "trade"]

    configs = []
    logfile = None
    sd_notify = False
    index = 2
    while index < len(argv):
        arg = argv[index]
        if arg == "--config":
            configs.append(argv[index + 1])
            index += 2
        elif arg == "--logfile":
            logfile = argv[index + 1]
            index += 2
        elif arg == "--sd-notify":
            sd_notify = True
            index += 1
        else:
            index += 1

    assert configs == ["bot/config.json", "bot/config-private.json"]
    assert logfile == "bot/bot.log"
    assert sd_notify

    # Manual re-arm policy: no auto start/rearm, no hardcoded initial state.
    assert "initial_state" not in argv
    assert all("/api/v1/start" not in arg for arg in argv)
    assert "ExecStartPost" not in service
    assert "ExecStartPre" not in service


def test_backup_and_healthcheck_units_match_installed_commands():
    backup = parse_unit("data-agent-backup.service")
    assert backup["Service"]["Type"] == "oneshot"
    assert backup["Service"]["User"] == "hermes"
    assert shlex.split(backup["Service"]["ExecStart"]) == ["/home/hermes/bin/data-agent-backup"]
    daily = parse_unit("data-agent-backup.timer")["Timer"]
    assert daily["OnCalendar"] == "*-*-* 03:30:00 UTC"

    health = parse_unit("data-agent-healthcheck.service")
    assert health["Service"]["Type"] == "oneshot"
    assert health["Service"]["User"] == "hermes"
    assert shlex.split(health["Service"]["ExecStart"]) == ["/home/hermes/bin/data-agent-healthcheck"]
    assert parse_unit("data-agent-healthcheck.timer")["Timer"]["OnCalendar"] == "*:0/5"


def test_shell_scripts_pass_bash_syntax_check():
    assert BASH, "bash is required to syntax-check deploy scripts"
    for name in SCRIPTS:
        result = subprocess.run(
            [BASH, "-n", str(DEPLOY / name)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"{name} syntax error: {result.stderr}"


def test_backup_writes_db_config_news_with_private_permissions_and_clean_names(tmp_path):
    app = make_backup_app(tmp_path)
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir, "sqlite3", SQLITE_STUB)
    backup_dir = tmp_path / "backups" / "data-agent"

    result = run_backup(tmp_path, app, backup_dir, bin_dir=bin_dir)

    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700

    db_files = list(backup_dir.glob("tradesv3.dryrun-*.sqlite"))
    assert len(db_files) == 1
    stamp = db_files[0].name.removeprefix("tradesv3.dryrun-").removesuffix(".sqlite")
    assert re.fullmatch(r"\d{8}T\d{6}Z", stamp)
    assert db_files[0].read_bytes() == (app / "bot" / "tradesv3.dryrun.sqlite").read_bytes()

    config_file = backup_dir / f"config-private-{stamp}.json"
    assert config_file.read_text(encoding="utf-8") == (app / "bot" / "config-private.json").read_text(
        encoding="utf-8"
    )
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600

    news_file = backup_dir / f"news-{stamp}.tar.gz"
    with tarfile.open(news_file, "r:gz") as archive:
        names = archive.getnames()
        assert "news/archive.jsonl" in names
        member = archive.extractfile("news/archive.jsonl")
        assert member is not None
        assert member.read().decode("utf-8") == '{"headline": "test"}\n'

    assert {p.name for p in backup_dir.iterdir()} == {
        db_files[0].name,
        config_file.name,
        news_file.name,
    }
    assert all(stat.S_IMODE(p.stat().st_mode) & 0o077 == 0 for p in backup_dir.iterdir())


def test_backup_integrity_failure_exits_nonzero_and_publishes_nothing(tmp_path):
    app = make_backup_app(tmp_path)
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir, "sqlite3", SQLITE_STUB)
    backup_dir = tmp_path / "backups" / "data-agent"

    result = run_backup(
        tmp_path,
        app,
        backup_dir,
        bin_dir=bin_dir,
        extra_env={"FAKE_SQLITE_INTEGRITY": "corrupt"},
    )

    assert result.returncode != 0
    assert list(backup_dir.iterdir()) == []


def test_backup_sqlite_failure_leaves_no_final_or_temporary_artifact(tmp_path):
    app = make_backup_app(tmp_path)
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir, "sqlite3", SQLITE_STUB)
    backup_dir = tmp_path / "backups" / "data-agent"

    result = run_backup(
        tmp_path,
        app,
        backup_dir,
        bin_dir=bin_dir,
        extra_env={"FAKE_SQLITE_BACKUP_FAIL": "1"},
    )

    assert result.returncode != 0
    assert list(backup_dir.iterdir()) == []


def test_backup_config_install_failure_leaves_no_final_or_temporary_config(tmp_path):
    app = make_backup_app(tmp_path)
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir, "sqlite3", SQLITE_STUB)
    install_stub(
        bin_dir,
        "install",
        """\
dest="${@: -1}"
printf 'partial' > "$dest"
exit 1
""",
    )
    backup_dir = tmp_path / "backups" / "data-agent"

    result = run_backup(tmp_path, app, backup_dir, bin_dir=bin_dir)

    assert result.returncode != 0
    names = {p.name for p in backup_dir.iterdir()}
    assert not any(name.startswith("config-private-") for name in names)
    assert not any(name.startswith(".") for name in names)
    assert any(name.startswith("tradesv3.dryrun-") for name in names)


def test_backup_tar_failure_leaves_no_partial_archive_or_temporary_files(tmp_path):
    app = make_backup_app(tmp_path)
    bin_dir = tmp_path / "bin"
    install_stub(bin_dir, "sqlite3", SQLITE_STUB)
    install_stub(
        bin_dir,
        "tar",
        """\
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-czf" ]; then
    out=$2
    shift 2
  else
    shift
  fi
done
printf 'partial' > "$out"
exit 1
""",
    )
    backup_dir = tmp_path / "backups" / "data-agent"

    result = run_backup(tmp_path, app, backup_dir, bin_dir=bin_dir)

    assert result.returncode != 0
    names = {p.name for p in backup_dir.iterdir()}
    assert not any(name.startswith("news-") for name in names)
    assert not any(name.startswith(".") for name in names)
    assert any(name.startswith("tradesv3.dryrun-") for name in names)
    assert any(name.startswith("config-private-") for name in names)


def test_backup_retention_deletes_only_files_older_than_30_days(tmp_path):
    app = tmp_path / "empty-app"
    backup_dir = tmp_path / "backups" / "data-agent"
    backup_dir.mkdir(parents=True)
    old_file = backup_dir / "tradesv3.dryrun-20200101T000000Z.sqlite"
    recent_file = backup_dir / "tradesv3.dryrun-20990101T000000Z.sqlite"
    old_file.write_text("old", encoding="utf-8")
    recent_file.write_text("recent", encoding="utf-8")
    now = time.time()
    os.utime(old_file, (now - 31 * 86400, now - 31 * 86400))
    os.utime(recent_file, (now - 29 * 86400, now - 29 * 86400))

    result = run_backup(tmp_path, app, backup_dir)

    assert result.returncode == 0, result.stderr
    assert not old_file.exists()
    assert recent_file.exists()
    assert list(backup_dir.iterdir()) == [recent_file]
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700


class _ProbeHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        server.requests.append((self.command, self.path, self.headers.get("Authorization")))
        if self.path == "/api/v1/ping":
            self._respond(server.ping_status, b"pong")
        elif self.path == "/api/v1/show_config":
            if self.headers.get("Authorization") != server.expected_auth:
                self._respond(401, b"unauthorized")
                return
            body = json.dumps({"state": "running", "runmode": "dry_run"}).encode("utf-8")
            self._respond(200, body, content_type="application/json")
        else:
            self._respond(404, b"not found")

    def _respond(self, status, body, content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class _ProbeServer(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ProbeHandler)
        self.requests = []
        self.ping_status = 200
        self.expected_auth = ""


@contextlib.contextmanager
def running_probe_server(expected_auth, ping_status=200):
    server = _ProbeServer()
    server.expected_auth = expected_auth
    server.ping_status = ping_status
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def run_healthcheck(tmp_path, api_base, password="s3cret"):
    app = tmp_path / "app"
    bot = app / "bot"
    bot.mkdir(parents=True, exist_ok=True)
    config = bot / "config-private.json"
    config.write_text(
        json.dumps({"api_server": {"username": "freqtrade", "password": password}}) + "\n",
        encoding="utf-8",
    )
    return run_script(
        "data-agent-healthcheck",
        {
            "APP_DIR": str(app),
            "API_BASE": api_base,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        },
    )


def test_healthcheck_probes_ping_then_authenticated_show_config_only(tmp_path):
    expected_auth = "Basic " + base64.b64encode(b"freqtrade:s3cret").decode()
    with running_probe_server(expected_auth) as server:
        api_base = f"http://127.0.0.1:{server.server_address[1]}"
        result = run_healthcheck(tmp_path, api_base)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "data-agent health: state=running runmode=dry_run"
    assert [(method, path) for method, path, _ in server.requests] == [
        ("GET", "/api/v1/ping"),
        ("GET", "/api/v1/show_config"),
    ]
    assert server.requests[1][2] == expected_auth
    assert all(path != "/api/v1/start" for _, path, _ in server.requests)


def test_healthcheck_fails_when_ping_is_unavailable(tmp_path):
    with running_probe_server("unused", ping_status=503) as server:
        api_base = f"http://127.0.0.1:{server.server_address[1]}"
        result = run_healthcheck(tmp_path, api_base)

    assert result.returncode != 0
    assert [path for _, path, _ in server.requests] == ["/api/v1/ping"]
    assert "data-agent health:" not in result.stdout


def test_healthcheck_fails_when_show_config_authentication_is_rejected(tmp_path):
    expected_auth = "Basic " + base64.b64encode(b"freqtrade:right-password").decode()
    with running_probe_server(expected_auth) as server:
        api_base = f"http://127.0.0.1:{server.server_address[1]}"
        result = run_healthcheck(tmp_path, api_base, password="wrong-password")

    assert result.returncode != 0
    assert [path for _, path, _ in server.requests] == ["/api/v1/ping", "/api/v1/show_config"]
    assert "data-agent health:" not in result.stdout


def test_gitignore_covers_v02_runtime_artifacts():
    ignored = (
        "bot/user_data/news/av/archive.jsonl",
        "bot/user_data/news/cryptopanic/archive.jsonl",
        "bot/user_data/models/lightgbm/model.pkl",
        "bot/user_data/macro/series.json",
    )
    for path in ignored:
        result = subprocess.run(
            ["git", "check-ignore", path],
            cwd=REPO,
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"{path} is not git-ignored"
