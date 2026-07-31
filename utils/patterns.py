"""Shared regex patterns used across engines and the web app.

Keeping the canonical error-code pattern in ONE place avoids the copies in
rag_engine / run_web / conversation_memory drifting out of sync.
"""

import re

# Industrial error/alarm code: a single letter + exactly 4 digits (e.g. E1035,
# D0005). This is the STRICT shape used for page/appendix detection and history
# scanning. (ocr_engine uses a deliberately broader pattern to also catch bare
# 3–4 digit codes off a noisy photo — that one stays separate on purpose.)
ERROR_CODE_RX = re.compile(r"\b[A-Z]\d{4}\b")
