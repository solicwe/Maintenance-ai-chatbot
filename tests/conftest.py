"""Test bootstrap: put the app root on sys.path and run from it so relative
paths (config.json, data/, db/) resolve the same way the app sees them."""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
os.chdir(_ROOT)

# Make the suite deterministic regardless of a developer .env that config.py
# auto-loads (load_dotenv). Pin the production/TLS/local-endpoint overrides to a
# plain dev posture BEFORE run_web is imported. load_dotenv(override=False) keeps
# these because they're already present in os.environ.
os.environ["MTNBOT_HTTPS_ONLY"] = "0"          # http session cookie (TestClient is http)
for _k in ("MTNBOT_ENV", "MTNBOT_LOCAL_BASE_URL", "MTNBOT_LOCAL_API_KEY", "MTNBOT_SSL_CERT", "MTNBOT_SSL_KEY"):
    os.environ[_k] = ""
