import os
import threading
import time

from utils.atomic_io import write_json_atomic, read_json, FileLock


def test_round_trip_unicode(tmp_path):
    p = str(tmp_path / "x.json")
    data = {"a": 1, "ไทย": "ค่า", "list": [1, 2, 3]}
    write_json_atomic(p, data)
    assert read_json(p) == data


def test_read_missing_returns_default(tmp_path):
    assert read_json(str(tmp_path / "nope.json"), default={"d": 1}) == {"d": 1}


def test_read_corrupt_returns_default(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{ not valid json", encoding="utf-8")
    assert read_json(str(p), default=[]) == []


def test_concurrent_writes_with_lock(tmp_path):
    """Concurrent writes via FileLock never corrupt the file or lose appends."""
    p = str(tmp_path / "data.json")
    write_json_atomic(p, [])
    errors = []

    def writer(i):
        try:
            for _ in range(10):
                # Generous timeout: this asserts lock CORRECTNESS, not speed — 50
                # serialized acquisitions can exceed the 5s default under full-suite
                # CPU load (a real deadlock would still fail at 30s).
                with FileLock(p, timeout=30):
                    data = read_json(p, default=[])
                    data.append(i)
                    write_json_atomic(p, data)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(read_json(p, default=[])) == 50   # 5 threads × 10 appends each


def test_filelock_is_exclusive(tmp_path):
    """Second acquisition must wait until first releases."""
    p = str(tmp_path / "shared.json")
    order = []
    entered = threading.Event()

    def slow_writer():
        with FileLock(p):
            order.append("entered")
            entered.set()          # สัญญาณว่า writer ถือ lock แล้ว
            time.sleep(0.12)       # คงหน้าต่างไว้: ถ้า lock ไม่ exclusive, "second" จะแทรกก่อน "exiting"
            order.append("exiting")

    def fast_checker():
        # รอจน writer ถือ lock ก่อนค่อยแย่ง — กัน race ภายใต้โหลด (แทนการ sleep เดา)
        assert entered.wait(5)
        with FileLock(p):
            order.append("second")

    t1 = threading.Thread(target=slow_writer)
    t2 = threading.Thread(target=fast_checker)
    t1.start(); t2.start()
    t1.join(); t2.join()

    assert order == ["entered", "exiting", "second"]


def test_stale_lock_recovered(tmp_path):
    """A .lock file older than 30 s is removed automatically."""
    p = str(tmp_path / "data.json")
    lock_p = p + ".lock"
    open(lock_p, "w").close()
    os.utime(lock_p, (time.time() - 60, time.time() - 60))
    with FileLock(p, timeout=1.0):
        pass
    assert not os.path.exists(lock_p)
