"""Tests for utils/user_store — named per-user account management."""
import pytest

import utils.user_store as us


@pytest.fixture(autouse=True)
def tmp_users(tmp_path, monkeypatch):
    """Redirect data/users.json to a tmpdir so tests don't touch real data."""
    monkeypatch.setattr(us, "_USERS_PATH", str(tmp_path / "users.json"))
    yield


def test_create_and_verify():
    us.create_user("alice", "pw1", "user")
    assert us.verify_user("alice", "pw1") == "user"
    assert us.verify_user("alice", "wrong") is None
    assert us.verify_user("nobody", "pw1") is None


def test_admin_role_preserved():
    us.create_user("bob", "secret", "admin", display_name="Bob Admin")
    assert us.verify_user("bob", "secret") == "admin"
    listed = us.list_users()
    assert any(u["role"] == "admin" and u["display_name"] == "Bob Admin" for u in listed)


def test_no_password_in_list():
    us.create_user("carol", "hunter2", "user")
    for u in us.list_users():
        assert "hash" not in u and "salt" not in u


def test_duplicate_username_raises():
    us.create_user("dave", "pw", "user")
    with pytest.raises(ValueError, match="already exists"):
        us.create_user("dave", "other", "user")


def test_username_lowercased():
    us.create_user("Eve", "pw", "user")
    assert us.verify_user("eve", "pw") == "user"
    assert us.verify_user("Eve", "pw") == "user"


def test_delete_user():
    us.create_user("frank", "pw", "user")
    assert us.delete_user("frank") is True
    assert us.verify_user("frank", "pw") is None
    assert us.delete_user("frank") is False   # already gone


def test_change_password():
    us.create_user("grace", "old", "user")
    assert us.change_password("grace", "new") is True
    assert us.verify_user("grace", "old") is None
    assert us.verify_user("grace", "new") == "user"
    assert us.change_password("nobody", "x") is False


def test_bad_role_raises():
    with pytest.raises(ValueError):
        us.create_user("x", "pw", role="superuser")


def test_empty_credentials_returns_none():
    assert us.verify_user("", "pw") is None
    assert us.verify_user("alice", "") is None
