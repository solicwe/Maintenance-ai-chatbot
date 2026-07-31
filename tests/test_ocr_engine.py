"""เทสตรงของ ocr_engine (เดิม 18% — ถูกมองว่า "network-bound" แต่จริง ๆ logic
ส่วนใหญ่เทสได้ด้วย fake VLM client): crop แถบ error สีแดง, parse JSON ที่โมเดลตอบ
(รวม code fence/ข้อความปน), regex fallback ของ error code, และ fail-safe ทุกทาง
(ภาพพัง / ไม่มีโมเดล / endpoint ล่ม → ตอบ empty ไม่ throw)."""
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from engines import ocr_engine as oe


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _img_with_red_band(w=200, h=120, y0=10, y1=34) -> Image.Image:
    img = Image.new("RGB", (w, h), (240, 240, 240))
    for y in range(y0, y1):
        for x in range(w):
            img.putpixel((x, y), (220, 30, 30))
    return img


class _FakeVLM:
    def __init__(self, reply="", raises=None):
        self.reply, self.raises, self.calls = reply, raises, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def with_options(self, **_k):
        return self

    def _create(self, **kw):
        self.calls.append(kw)
        if self.raises:
            raise self.raises
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=self.reply))])


@pytest.fixture
def vlm(monkeypatch):
    def use(reply="", raises=None, model="qwen-vl"):
        fake = _FakeVLM(reply, raises)
        monkeypatch.setattr("engines.llm_client.get_vision_client", lambda: fake)
        monkeypatch.setattr("engines.llm_client.get_vision_model", lambda: model)
        return fake
    return use


# ── pure helpers ──────────────────────────────────────────────────────────────

def test_crop_red_banner_finds_band_and_none_without():
    band = oe._crop_red_banner(_img_with_red_band())
    assert band is not None and band.height < 120        # ได้เฉพาะแถบ (พร้อม padding)
    assert oe._crop_red_banner(Image.new("RGB", (100, 100), "white")) is None


def test_to_data_url_downscales_wide_images():
    url = oe._to_data_url(Image.new("RGB", (4096, 100), "white"), max_width=1024)
    assert url.startswith("data:image/png;base64,")
    import base64
    img = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert img.width == 1024


def test_extract_codes_dedup_in_order():
    assert oe._extract_codes("E1035 then 0512 then E1035 again") == ["E1035", "0512"]
    assert oe._extract_codes("") == []


# ── analyze_image ─────────────────────────────────────────────────────────────

def test_analyze_parses_model_json(vlm):
    fake = vlm(reply='นี่คือผลลัพธ์ ```{"description": "จอ error", "equipment": "Kawasaki T",'
                     ' "visible_text": "Error E1035 servo", "error_code": "e1035",'
                     ' "error_message": "servo error"}```')
    out = oe.analyze_image(_png(_img_with_red_band()))
    assert out["description"] == "จอ error" and out["equipment"] == "Kawasaki T"
    assert out["error_code"] == "E1035"                  # uppercased
    assert out["codes"][0] == "E1035"
    assert out["red_banner_detected"] is True
    # เจอแถบแดง → แนบภาพ crop เพิ่มให้โมเดล (content มี image สองก้อน)
    imgs = [c for c in fake.calls[0]["messages"][0]["content"] if c["type"] == "image_url"]
    assert len(imgs) == 2


def test_analyze_falls_back_to_raw_when_json_broken(vlm):
    vlm(reply="I saw error D0001 on the screen (no json)")
    out = oe.analyze_image(_png(Image.new("RGB", (60, 60), "white")))
    assert out["visible_text"].startswith("I saw error")  # raw กลายเป็น visible_text
    assert out["error_code"] == "D0001"                   # regex fallback ยังจับ code
    assert out["red_banner_detected"] is False


def test_analyze_degrades_when_endpoint_down(vlm):
    vlm(raises=RuntimeError("connect timeout"))
    out = oe.analyze_image(_png(Image.new("RGB", (60, 60), "white")))
    assert out == oe._empty_vision()                      # ห้าม throw — แชตไปต่อแบบ text-only


def test_analyze_skips_without_model_or_bad_image(vlm):
    vlm(model="")                                         # ยังไม่ตั้ง vision model
    assert oe.analyze_image(_png(Image.new("RGB", (10, 10)))) == oe._empty_vision()
    vlm(model="qwen-vl")
    assert oe.analyze_image(b"not an image") == oe._empty_vision()


# ── verify_page_relevant ──────────────────────────────────────────────────────

def test_verify_true_false_and_failsafe_none(vlm):
    png = _png(Image.new("RGB", (40, 40), "white"))
    vlm(reply='{"relevant": true}')
    assert oe.verify_page_relevant(png, "D0001 คืออะไร", code="D0001") is True
    vlm(reply='{"relevant": false}')
    assert oe.verify_page_relevant(png, "q") is False
    vlm(reply="I think true maybe")                       # ไม่มี JSON → เดาจากคำ
    assert oe.verify_page_relevant(png, "q") is True
    vlm(reply="no idea")                                  # ตีความไม่ได้ → None (เก็บหน้าไว้)
    assert oe.verify_page_relevant(png, "q") is None
    vlm(raises=RuntimeError("down"))
    assert oe.verify_page_relevant(png, "q") is None      # ล่ม → None ไม่ใช่ False
    vlm(model="")
    assert oe.verify_page_relevant(png, "q") is None
    vlm(model="qwen-vl")
    assert oe.verify_page_relevant(b"junk", "q") is None  # ภาพพัง → None


def test_verify_prompt_carries_question_and_code(vlm):
    fake = vlm(reply='{"relevant": true}')
    oe.verify_page_relevant(_png(Image.new("RGB", (40, 40))), "ทำไม E1035 ขึ้น", code="E1035")
    text = json.dumps(fake.calls[0]["messages"][0]["content"], ensure_ascii=False)
    assert "E1035" in text and "ทำไม" in text
