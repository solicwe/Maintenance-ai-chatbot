import threading
from collections import OrderedDict
from typing import List, Dict, Optional, Any
from utils.logger import logger

# Thai combining marks (Unicode category Mn): upper/lower vowels + tone marks.
# These attach to a preceding base consonant; a truncation that cuts BETWEEN a
# base and its mark orphans the mark and corrupts the grapheme. Used to keep
# head-truncation cluster-safe (see get_chat_messages).
#   U+0E31, U+0E34–U+0E3A (vowels/diacritics), U+0E47–U+0E4E (tone marks etc.)
_THAI_COMBINING = frozenset({0x0E31} | set(range(0x0E34, 0x0E3B)) | set(range(0x0E47, 0x0E4F)))

class ConversationMemory:
    def __init__(self, max_history: int = 10):
        # Heterogeneous values: user/bot text (str), the image sentinel (str|None),
        # and image_dropped (bool) — so the value type is Any, not str.
        self.history: List[Dict[str, Any]] = []
        self.max_history = max_history
        # Guards history: the same browser session (same sid) can have two
        # concurrent requests (e.g. two tabs), and append/reassign racing
        # get_chat_messages' iteration would otherwise corrupt history or
        # raise "list changed size during iteration".
        self._lock = threading.RLock()

    def add_message(self, user_query: str, bot_response: str, response_type: str = "normal", image: Optional[str] = None):
        """Add a new message to conversation history.

        `image` (optional) is the data-URL of an image the user attached this turn.
        We do NOT keep the bytes: the image is consumed in the same turn (vision
        analysis → vision_block) and is never re-read from history, so we store only
        a tiny sentinel flag ("was an image attached?") — keeping the full multi-MB
        data-URL per turn could pin gigabytes across many sessions. When a newer
        image arrives, the older flag becomes an "earlier image" marker.
        """
        with self._lock:
            if image:
                for m in self.history:
                    if m.get("image"):
                        m["image"] = None
                        m["image_dropped"] = True

            self.history.append({
                "user": user_query,
                "bot": bot_response,
                "type": response_type,
                "image": "1" if image else None,   # sentinel only — never the bytes
                "timestamp": str(len(self.history))
            })

            # Keep only recent messages
            if len(self.history) > self.max_history:
                self.history = self.history[-self.max_history:]

            logger.debug(f"Added message to history. Total: {len(self.history)}")

    def get_chat_messages(self, max_pairs: int = 2, assistant_head: int = 600) -> List[Dict]:
        """Build chat messages (OpenAI-compatible format) from history for multi-turn conversation.

        Only the last ``max_pairs`` turns are fed back, and each prior assistant answer
        is head-truncated to ``assistant_head`` chars. Rationale: the LOCAL model garbles
        Thai MORE as its input grows over a long chat; feeding 2 short prior answers
        instead of 3 full ones keeps continuity while cutting input, which curbs the
        degradation. User turns are kept whole (they're short and carry the question).
        The agent still recovers older error codes via ``snapshot()``, so scoping survives.

        Turns that involved an image keep a short TEXT marker (so a follow-up can
        still reference "the picture"). We deliberately do NOT re-feed raw image
        bytes here: the chat answer is authored by the TEXT chat model
        (ai.local.chat_model) — in this deployment vision runs on a SEPARATE model
        & endpoint — so an image_url block in history can't help the text model and
        only bloats the prompt (which itself worsens the model's Thai on long
        chats). Image understanding reaches the answer via the vision text summary
        built in run_web (vision_block), not through history.
        """
        messages = []
        with self._lock:
            recent = self.history[-max_pairs:] if (max_pairs and max_pairs > 0) else self.history
            for msg in recent:
                user_text = msg["user"] or ""
                if msg.get("image"):
                    user_text = (user_text + " [ผู้ใช้แนบรูปภาพในข้อความนี้]").strip()
                elif msg.get("image_dropped"):
                    user_text = (user_text + " [ผู้ใช้แนบรูปภาพในข้อความก่อนหน้า]").strip()
                messages.append({"role": "user", "content": user_text or "(แนบรูปภาพ)"})
                bot = msg["bot"] or ""
                if assistant_head and len(bot) > assistant_head:
                    # Cluster-safe head-truncation. A raw code-point slice
                    # (bot[:assistant_head]) can land BETWEEN a Thai base consonant
                    # and its combining tone/vowel mark, orphaning the mark; that
                    # malformed Thai is then fed back as the assistant's own prior
                    # words and the local model imitates & amplifies it over a few
                    # turns (the "tone marks go missing after 3+ chats" bug). Extend
                    # the cut forward through any trailing combining marks so it
                    # always ends on a complete grapheme cluster.
                    end = assistant_head
                    while end < len(bot) and ord(bot[end]) in _THAI_COMBINING:
                        end += 1
                    bot = bot[:end].rstrip() + " …(ย่อ)"
                messages.append({"role": "assistant", "content": bot})
        return messages

    def snapshot(self) -> List[Dict]:
        """Thread-safe shallow copy of history (oldest→newest) for read-only scans.

        Used by the agent to recover the last error code discussed earlier in the
        session when a follow-up question omits it (e.g. 'อะไหล่อะไรพัง')."""
        with self._lock:
            return list(self.history)

    def clear_history(self):
        """Clear conversation history"""
        with self._lock:
            self.history.clear()
        logger.info("Conversation history cleared")

# Global conversation memory instance (used by the CLI / single-user mode)
conversation_memory = ConversationMemory()


# ── Per-session memory registry (web, multi-user) ──────────────────────
# Each browser session gets its own ConversationMemory so users on the
# internet-exposed web app don't share chat context. Capped to avoid
# unbounded growth; least-recently-created sessions are evicted first.
DEFAULT_SESSION = "__default__"
_MAX_SESSIONS = 500

_registry: "OrderedDict[str, ConversationMemory]" = OrderedDict()
_registry_lock = threading.Lock()


def get_memory(session_id: str = DEFAULT_SESSION) -> ConversationMemory:
    """Return the ConversationMemory for a session, creating it on first use."""
    if not session_id:
        session_id = DEFAULT_SESSION
    with _registry_lock:
        mem = _registry.get(session_id)
        if mem is None:
            mem = ConversationMemory()
            _registry[session_id] = mem
            if len(_registry) > _MAX_SESSIONS:
                evicted, _ = _registry.popitem(last=False)
                logger.info(f"Evicted oldest chat session from memory: {evicted}")
        else:
            _registry.move_to_end(session_id)
        return mem


def clear_memory(session_id: str = DEFAULT_SESSION):
    """Clear (and drop) the memory for a single session."""
    if not session_id:
        session_id = DEFAULT_SESSION
    with _registry_lock:
        _registry.pop(session_id, None)
