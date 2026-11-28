"""Launch helper for run.bat.

Exit code 0  -> the database needs seeding (missing, or no residents yet).
Exit code 1  -> the database is already populated; the launcher can skip the
                heavy demo regeneration and start the app immediately.

Keeping the full demo re-seed out of every launch is what makes the window
appear in a second or two instead of after ~90 seconds. The app still seeds a
cold database and shifts demo plans to the current week on its own startup.
"""

import os
import sqlite3
import sys

DB = os.path.join(os.path.dirname(__file__), "data", "eldercare.db")

need = True
if os.path.exists(DB):
    try:
        con = sqlite3.connect(DB)
        has_table = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='elders'"
        ).fetchone()
        if has_table and con.execute(
                "SELECT COUNT(*) FROM elders WHERE active = 1").fetchone()[0] > 0:
            need = False
        con.close()
    except Exception:
        need = True

sys.exit(0 if need else 1)
