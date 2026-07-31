"""Chat-intent helpers (manual folder / page requests) — pure functions.

_requested_page is re-exported by run_web (lives in engines.manual_images); the
folder-request helpers now live in services.chat_pipeline.
"""
import run_web as w
from services import chat_pipeline as cp


def test_requested_page():
    assert w._requested_page("ขอ diagram หน้า 2") == 2
    assert w._requested_page("page 405") == 405
    assert w._requested_page("ไม่มีหน้า") is None


def test_requested_category():
    assert cp._requested_category("ขอ diagram") == "Electrical"   # diagram-ish → Electrical (no 'Diagram' category)
    assert cp._requested_category("ขอ troubleshooting") == "Troubleshooting"
    assert cp._requested_category("ขอ maintenance") == "Maintenance"
    assert cp._requested_category("ขอ eis") == "EIS"              # Knowledge category (was SOP)
    assert cp._requested_category("ขอคู่มือทั้งหมด") is None   # generic = whole folder


def test_is_folder_request():
    assert cp._is_folder_request("ขอ folder คู่มือ")
    assert cp._is_folder_request("ขอ diagram")           # category + verb
    assert not cp._is_folder_request("อธิบาย diagram นี้")  # no request verb
    assert not cp._is_folder_request("เครื่องเสียทำไง")


def test_folder_request_does_not_hijack_normal_questions():
    # Regression: "มี" used to be a request verb, so an ordinary question that
    # merely contains a category word + "มี" was mis-routed to the folder browse
    # instead of being answered. It must NOT be treated as a folder request now.
    assert not cp._is_folder_request("parameter ตัวนี้มีค่าเท่าไหร่")
    assert not cp._is_folder_request("การบำรุงรักษามีขั้นตอนอะไรบ้าง")
    # An explicit folder ask still works (leads with the "ขอคู่มือ" cue).
    assert cp._is_folder_request("ขอคู่มือ Manual T Controller")
