import json

import pytest

from bot.dashboard.config import (
    ConfigError,
    is_loopback_host,
    load_settings,
    validate_bind_host,
)


def write_private(path, *, username="freqtrade", password="long-random-password", secret="s" * 40):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "api_server": {
                    "enabled": True,
                    "listen_ip_address": "127.0.0.1",
                    "listen_port": 8080,
                    "CORS_origins": [],
                    "jwt_secret_key": secret,
                    "username": username,
                    "password": password,
                }
            }
        ),
        encoding="utf-8",
    )


def test_load_settings_reads_credentials_from_private_config_and_resolves_paths(tmp_path):
    private = tmp_path / "bot" / "config-private.json"
    write_private(private)

    settings = load_settings(repo_root=tmp_path, private_config=private)

    assert settings.username == "freqtrade"
    assert settings.password == "long-random-password"
    assert settings.session_secret == "s" * 40
    assert settings.host == "127.0.0.1"
    assert settings.port == 8081
    assert settings.bot_api_url == "http://127.0.0.1:8080"
    assert settings.bot_log == tmp_path / "bot" / "bot.log"
    assert settings.interventions == tmp_path / "docs" / "interventions.md"
    assert settings.decisions_dir == tmp_path / "bot" / "user_data" / "audit"
    assert settings.experiments_dir == tmp_path / "docs" / "experiments"
    rendered = settings.safe_repr
    assert "long-random-password" not in rendered
    assert "s" * 40 not in rendered


def test_load_settings_env_overrides_and_custom_paths(tmp_path, monkeypatch):
    private = tmp_path / "private.json"
    write_private(private, password="file-password")
    monkeypatch.setenv("DASHBOARD_USERNAME", "captain")
    monkeypatch.setenv("DASHBOARD_PASSWORD", "env-password")
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET", "z" * 32)

    settings = load_settings(
        repo_root=tmp_path,
        private_config=private,
        bot_log="custom/bot.log",
        interventions="custom/interventions.md",
        experiments_db="data/experiments.sqlite",
        stale_after_seconds=120,
    )

    assert settings.username == "captain"
    assert settings.password == "env-password"
    assert settings.session_secret == "z" * 32
    assert settings.bot_log == tmp_path / "custom" / "bot.log"
    assert settings.interventions == tmp_path / "custom" / "interventions.md"
    assert settings.experiments_db == tmp_path / "data" / "experiments.sqlite"
    assert settings.stale_after_seconds == 120


@pytest.mark.parametrize(
    ("username", "password", "secret"),
    [
        ("freqtrade", "CHANGE_ME_USE_A_LONG_RANDOM_STRING", "s" * 40),
        ("", "password", "s" * 40),
        ("freqtrade", "password", "short"),
        ("freqtrade", "password", "CHANGE_ME_USE_A_LONG_RANDOM_STRING"),
    ],
)
def test_missing_or_placeholder_credentials_are_refused(tmp_path, username, password, secret):
    private = tmp_path / "private.json"
    write_private(private, username=username, password=password, secret=secret)
    with pytest.raises(ConfigError):
        load_settings(repo_root=tmp_path, private_config=private)


def test_missing_private_config_without_env_is_refused(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(repo_root=tmp_path, private_config=tmp_path / "nope.json")


def test_bind_guard_allows_only_loopback():
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("localhost")
    assert is_loopback_host("::1")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.5")

    validate_bind_host("127.0.0.1")
    validate_bind_host("localhost")
    validate_bind_host("::1")
    for host in ("0.0.0.0", "::", "192.168.1.5", "example.com"):
        with pytest.raises(ConfigError):
            validate_bind_host(host)


def test_load_settings_rejects_non_loopback(tmp_path):
    private = tmp_path / "private.json"
    write_private(private)
    with pytest.raises(ConfigError):
        load_settings(repo_root=tmp_path, host="0.0.0.0", private_config=private)


def test_cli_removes_non_loopback_and_insecure_cookie_overrides():
    from bot.dashboard.__main__ import build_parser

    parser = build_parser()
    for flag in ("--allow-non-loopback", "--insecure-cookies"):
        with pytest.raises(SystemExit):
            parser.parse_args([flag])
    assert parser.parse_args(["--secure-cookies"]).secure_cookies is True
