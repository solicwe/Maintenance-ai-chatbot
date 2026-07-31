"""Unit tests for the production-posture decisions (utils/runtime_env.py).

These are pure functions (env dict passed in), so the MTNBOT_ENV=production
master switch and each individual override are tested without importing the app.
"""
import pytest

from utils.runtime_env import (
    is_production, https_only, require_non_default_pw,
    allow_multiproc, resolve_workers,
)


# ── is_production ──

def test_is_production_accepts_production_and_prod():
    assert is_production({"MTNBOT_ENV": "production"})
    assert is_production({"MTNBOT_ENV": "Prod"})
    assert is_production({"MTNBOT_ENV": " PRODUCTION "})


def test_is_production_false_for_dev_or_unset():
    assert not is_production({})
    assert not is_production({"MTNBOT_ENV": ""})
    assert not is_production({"MTNBOT_ENV": "dev"})
    assert not is_production({"MTNBOT_ENV": "staging"})


# ── https_only ──

def test_https_only_off_by_default_in_dev():
    assert https_only({}, tls_active=False) is False


def test_https_only_on_in_production_by_default():
    assert https_only({"MTNBOT_ENV": "production"}, tls_active=False) is True


def test_https_only_on_when_tls_active():
    assert https_only({}, tls_active=True) is True


def test_explicit_https_only_wins_over_production():
    # operator forces it OFF even in production (e.g. plain-http internal hop)
    assert https_only({"MTNBOT_ENV": "production", "MTNBOT_HTTPS_ONLY": "0"}, tls_active=True) is False
    # and forces it ON even in dev
    assert https_only({"MTNBOT_HTTPS_ONLY": "1"}, tls_active=False) is True


def test_https_only_blank_env_falls_back_to_default():
    # empty string is treated as "unset", not as false
    assert https_only({"MTNBOT_HTTPS_ONLY": "", "MTNBOT_ENV": "production"}, tls_active=False) is True


# ── require_non_default_pw ──

def test_require_pw_off_by_default():
    assert require_non_default_pw({}) is False


def test_require_pw_on_in_production():
    assert require_non_default_pw({"MTNBOT_ENV": "production"}) is True


def test_require_pw_opt_in_without_production():
    assert require_non_default_pw({"MTNBOT_REQUIRE_NON_DEFAULT_PW": "yes"}) is True
    assert require_non_default_pw({"MTNBOT_REQUIRE_NON_DEFAULT_PW": "0"}) is False


# ── allow_multiproc ──

def test_allow_multiproc_off_by_default():
    assert allow_multiproc({}) is False
    assert allow_multiproc({"MTNBOT_ALLOW_MULTIPROC": ""}) is False
    assert allow_multiproc({"MTNBOT_ALLOW_MULTIPROC": "0"}) is False


def test_allow_multiproc_on_when_acknowledged():
    assert allow_multiproc({"MTNBOT_ALLOW_MULTIPROC": "1"}) is True
    assert allow_multiproc({"MTNBOT_ALLOW_MULTIPROC": "yes"}) is True


# ── resolve_workers ──

def test_resolve_workers_single_is_default():
    assert resolve_workers(None, env={}) == 1
    assert resolve_workers("1", env={}) == 1
    assert resolve_workers("", env={}) == 1


def test_resolve_workers_bad_value_falls_back_to_one():
    assert resolve_workers("garbage", env={}) == 1
    assert resolve_workers("0", env={}) == 1
    assert resolve_workers("-4", env={}) == 1


def test_resolve_workers_refuses_multiproc_without_ack():
    # >1 worker without the acknowledgement is a fail-loud SystemExit: the
    # rate-limit / login-throttle / chat-memory stores are process-local.
    with pytest.raises(SystemExit):
        resolve_workers("4", env={})


def test_resolve_workers_allows_multiproc_when_acknowledged():
    assert resolve_workers("4", env={"MTNBOT_ALLOW_MULTIPROC": "1"}) == 4
