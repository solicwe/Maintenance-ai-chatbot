"""The logger wrapper must forward stdlib logging kwargs (exc_info/…) as real
parameters, not stuff them into ``extra`` (where they collide with reserved
LogRecord attributes → KeyError, crashing the log call on the very error being
logged). See utils/logger._std.
"""
from utils.logger import _std


def test_std_forwards_exc_info_not_as_extra():
    assert _std({"exc_info": True}) == {"exc_info": True}


def test_std_forwards_all_stdlib_kwargs():
    out = _std({"exc_info": True, "stack_info": True, "stacklevel": 2})
    assert out == {"exc_info": True, "stack_info": True, "stacklevel": 2}


def test_std_routes_non_stdlib_kwargs_to_extra():
    assert _std({"code": "E1000"}) == {"extra": {"code": "E1000"}}


def test_std_mixes_stdlib_and_extra():
    assert _std({"exc_info": True, "code": "E1000"}) == {
        "exc_info": True,
        "extra": {"code": "E1000"},
    }


def test_std_empty_is_empty():
    # No kwargs → nothing passed (not even extra={}), so the plain call is unchanged.
    assert _std({}) == {}


def test_error_with_exc_info_does_not_raise():
    # End-to-end through the real wrapper: this used to raise KeyError.
    from utils.logger import MaintenanceLogger
    log = MaintenanceLogger(name="test_logger_exc_info")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        log.error("handled: %s", "boom", exc_info=True)   # must not raise
