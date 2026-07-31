from utils.conversation_memory import get_memory, clear_memory, _THAI_COMBINING


def test_add_snapshot_and_openai_messages():
    sid = "test-mem-1"
    clear_memory(sid)
    m = get_memory(sid)
    m.add_message("รหัส E1035 คืออะไร", "E1035 = Encoder error")
    m.add_message("อะไหล่ตัวไหน", "เปลี่ยน encoder")
    snap = m.snapshot()
    assert len(snap) == 2
    assert snap[0]["user"] == "รหัส E1035 คืออะไร"
    msgs = m.get_chat_messages()
    roles = [x["role"] for x in msgs]
    assert roles == ["user", "assistant", "user", "assistant"]
    clear_memory(sid)
    assert get_memory(sid).snapshot() == []


def test_get_chat_messages_feeds_only_last_2_pairs():
    # curbing long-chat garble: only the last 2 turns are fed back to the model
    sid = "test-mem-2"
    clear_memory(sid)
    m = get_memory(sid)
    for i in range(5):
        m.add_message(f"q{i}", f"a{i}")
    msgs = m.get_chat_messages()
    assert [x["role"] for x in msgs] == ["user", "assistant", "user", "assistant"]  # 2 pairs
    assert msgs[0]["content"] == "q3" and msgs[2]["content"] == "q4"               # the latest two
    assert m.snapshot() and len(m.snapshot()) == 5                                  # full history still retained
    clear_memory(sid)


def test_get_chat_messages_truncates_long_prior_answer():
    sid = "test-mem-3"
    clear_memory(sid)
    m = get_memory(sid)
    m.add_message("q", "X" * 2000)
    msgs = m.get_chat_messages(assistant_head=600)
    assistant = msgs[-1]["content"]
    assert assistant.startswith("X" * 600) and assistant.endswith("(ย่อ)") and len(assistant) < 2000
    clear_memory(sid)


def test_truncation_never_splits_thai_grapheme_cluster():
    # Regression: a raw bot[:assistant_head] slice can land BETWEEN a Thai base
    # consonant (น U+0E19) and its combining vowel (ี U+0E35), orphaning the mark —
    # the malformed Thai then gets fed back as the assistant's own prior words and
    # the local model imitates/amplifies the corruption ("tone marks vanish after
    # 3+ chats"). The cut must extend forward through trailing combining marks so it
    # always ends on a COMPLETE cluster.
    sid = "test-mem-thai"
    clear_memory(sid)
    m = get_memory(sid)
    unit = "นี"                      # น = U+0E19 (base), ี = U+0E35 (combining mark)
    m.add_message("q", unit * 400)   # 800 chars; index 601 lands ON a combining mark
    msgs = m.get_chat_messages(assistant_head=601)
    core = msgs[-1]["content"].replace(" …(ย่อ)", "")
    # Last char must NOT be a base consonant whose mark was cut off.
    assert ord(core[-1]) in _THAI_COMBINING, "truncation ended on a bare base — mark orphaned"
    assert core.endswith(unit)       # complete cluster preserved
    assert len(core) == 602          # cut extended 601 -> 602 to keep the mark
    clear_memory(sid)


def test_get_chat_messages_image_turn_uses_text_marker_not_image_block():
    # The answer is authored by the TEXT chat model; image bytes must not be fed
    # back into history (the text model can't use them and it bloats the prompt).
    # An image turn should appear as a plain-text user message with a marker.
    sid = "test-mem-img"
    clear_memory(sid)
    m = get_memory(sid)
    m.add_message("รหัสนี้คืออะไร", "นี่คือ E1035", image="data:image/png;base64,AAAA")
    msgs = m.get_chat_messages()
    user_msg = msgs[0]
    assert isinstance(user_msg["content"], str)              # NOT a multimodal content list
    assert "รูปภาพ" in user_msg["content"]                    # marker present
    assert "base64" not in user_msg["content"]               # raw image not re-fed
    clear_memory(sid)
