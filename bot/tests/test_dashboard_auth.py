from dashboard_helpers import extract_csrf, login, make_app
from fastapi.testclient import TestClient

from bot.dashboard.auth import create_session, verify_login_csrf, verify_session


def test_unauthenticated_requests_redirect_to_login_and_api_returns_401(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        page = client.get("/", follow_redirects=False)
        assert page.status_code == 303
        assert page.headers["location"] == "/login"

        api = client.get("/api/overview")
        assert api.status_code == 401
        assert api.json() == {"error": "authentication required"}

        post = client.post("/actions/start", data={"confirm": "yes", "reason": "x"}, follow_redirects=False)
        assert post.status_code == 303
        assert post.headers["location"] == "/login"


def test_login_page_sets_login_csrf_and_security_headers(tmp_path):
    app, settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.get("/login")
        assert response.status_code == 200
        assert extract_csrf(response.text)
        assert settings.password not in response.text
        assert settings.session_secret not in response.text
        headers = response.headers
        assert "default-src 'self'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["x-frame-options"] == "DENY"
        assert headers["cache-control"] == "no-store"


def test_login_rejects_missing_or_wrong_csrf_and_bad_credentials(tmp_path):
    app, settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        missing = client.post(
            "/login",
            data={"username": "captain", "password": "s3cret-pass"},
            follow_redirects=False,
        )
        assert missing.status_code == 403

        page = client.get("/login")
        extract_csrf(page.text)
        wrong = client.post(
            "/login",
            data={"csrf_token": "not-the-token", "username": "captain", "password": "s3cret-pass"},
            follow_redirects=False,
        )
        assert wrong.status_code == 403

        fresh_page = client.get("/login")
        fresh_token = extract_csrf(fresh_page.text)
        bad_password = client.post(
            "/login",
            data={"csrf_token": fresh_token, "username": "captain", "password": "wrong"},
            follow_redirects=False,
        )
        assert bad_password.status_code == 401
        assert "Invalid username or password" in bad_password.text
        assert settings.password not in bad_password.text
        assert all(cookie.name != "da_dashboard_session" for cookie in client.cookies.jar)


def test_successful_login_sets_session_cookie_flags_and_renders_overview(tmp_path):
    app, settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        response = login(client)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        set_cookie = response.headers.get("set-cookie", "")
        assert "da_dashboard_session=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=strict" in set_cookie.lower() or "samesite=strict" in set_cookie.lower()
        assert "Secure" not in set_cookie

        overview = client.get("/")
        assert overview.status_code == 200
        assert settings.password not in overview.text
        assert settings.session_secret not in overview.text
        assert "SECRET_STRATEGY_SOURCE_CODE" not in overview.text
        assert "default-src 'self'" in overview.headers["content-security-policy"]


def test_secure_cookie_flag_under_https(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        page = client.get("/login")
        assert "Secure" in page.headers.get("set-cookie", "")
        response = login(client)
        assert response.status_code == 303
        set_cookie = response.headers.get("set-cookie", "")
        assert "da_dashboard_session=" in set_cookie
        assert "Secure" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "samesite=strict" in set_cookie.lower()


def test_tampered_or_expired_session_cookie_is_rejected():
    secret = "k" * 32
    token = create_session("captain", secret, now=1000, ttl=60)
    assert verify_session(token, secret, now=1010)["u"] == "captain"
    assert verify_session(token, secret, now=2000) is None
    assert verify_session(token + "x", secret, now=1010) is None
    assert verify_session(token, "different-secret", now=1010) is None
    assert verify_session(None, secret, now=1010) is None


def test_non_ascii_tokens_fail_closed_without_raising():
    secret = "k" * 32
    assert verify_session("é.x", secret) is None
    assert verify_session(".é", secret) is None
    assert verify_session("é.é", secret) is None
    assert verify_login_csrf(".é", secret) is False
    assert verify_login_csrf("é.é", secret) is False


def test_logout_requires_csrf_and_clears_session(tmp_path):
    app, _settings, _bot = make_app(tmp_path)
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        csrf = extract_csrf(client.get("/").text)

        missing = client.post("/logout", data={}, follow_redirects=False)
        assert missing.status_code == 403
        assert client.get("/").status_code == 200

        response = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"
        after = client.get("/", follow_redirects=False)
        assert after.status_code == 303
        assert after.headers["location"] == "/login"


def test_authenticated_action_requires_csrf(tmp_path):
    app, _settings, bot = make_app(tmp_path)
    bot.state = "stopped"
    with TestClient(app, base_url="http://testserver") as client:
        login(client)
        missing = client.post(
            "/actions/start",
            data={"confirm": "yes", "reason": "re-arm"},
            follow_redirects=False,
        )
        assert missing.status_code == 403
        wrong = client.post(
            "/actions/start",
            data={"confirm": "yes", "reason": "re-arm", "csrf_token": "bad"},
            follow_redirects=False,
        )
        assert wrong.status_code == 403
        assert not any(call["method"] == "POST" and call["path"] == "/api/v1/start" for call in bot.calls)
