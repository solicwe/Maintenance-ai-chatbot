"""Standalone read-only SQL → local-file sync (for a daily scheduled task).

Run it from the project folder (where config.json lives), with the read-only
SQL password in the environment:

    set MTNBOT_MSSQL_PASSWORD=...        (Windows: setx for persistence)
    python sync_sources.py

Schedule it daily with Windows Task Scheduler (see the deploy notes). It only
issues SELECT statements — it cannot modify/delete anything in the database.
"""

from engines import source_sync

if __name__ == "__main__":
    try:
        meta = source_sync.sync_all()
        print(f"[sync_sources] OK {meta.get('synced_at')} — {meta.get('counts')}")
    except Exception as e:
        print(f"[sync_sources] FAILED: {e}")
        raise SystemExit(1)
