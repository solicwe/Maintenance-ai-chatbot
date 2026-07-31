import json
from config import Config


def test_save_keeps_one_backup(tmp_path):
    p = tmp_path / "cfg.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    c = Config(config_file=str(p))   # loads existing, no save yet
    c.set("a", 2)                    # first save → backs up the old file
    bak = tmp_path / "cfg.json.bak"
    assert bak.exists()
    assert json.loads(p.read_text(encoding="utf-8"))["a"] == 2        # new value written
    assert json.loads(bak.read_text(encoding="utf-8"))["a"] == 1      # backup = pre-save state
