import utils.auth as auth


def _clear_pw_env(monkeypatch):
    for v in ("MTNBOT_ADMIN_USERNAME", "MTNBOT_USER_USERNAME"):
        monkeypatch.delenv(v, raising=False)


def test_verify_login_env_only(monkeypatch):
    _clear_pw_env(monkeypatch)
    monkeypatch.setenv("MTNBOT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("MTNBOT_USER_PASSWORD", "userpw")
    assert auth.verify_login("admin", "adminpw") == auth.ROLE_ADMIN
    assert auth.verify_login("user", "userpw") == auth.ROLE_USER
    assert auth.verify_login("admin", "wrong") is None
    assert auth.verify_login("", "") is None
    # No built-in defaults — a guessed common password must NOT work.
    assert auth.verify_login("admin", "password123") is None
    assert auth.verify_login("user", "password123") is None


def test_unset_password_disables_account(monkeypatch):
    _clear_pw_env(monkeypatch)
    monkeypatch.delenv("MTNBOT_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("MTNBOT_USER_PASSWORD", raising=False)
    # Disabled accounts reject everything, including an empty password.
    assert auth.verify_login("admin", "") is None
    assert auth.verify_login("admin", "anything") is None
    assert auth.verify_login("user", "") is None


def test_is_user_allowed():
    assert auth.is_user_allowed("POST", "/api/chat")
    assert auth.is_user_allowed("GET", "/api/manual/file")
    assert auth.is_user_allowed("GET", "/api/manual/page-image")
    assert not auth.is_user_allowed("POST", "/api/documents/rebuild")
    assert not auth.is_user_allowed("GET", "/api/settings")


def test_public_paths():
    assert auth.is_public_path("/login")
    assert auth.is_public_path("/static/css/x.css")
    assert not auth.is_public_path("/settings")
