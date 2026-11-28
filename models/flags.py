"""
Condition-monitoring FLAG system.

A per-resident, per-time-step signal engine that raises coloured flags when a
resident's state changes:

    🟢 green   improvement          -> shown to everyone
    🟡 yellow  something is off     -> professional staff (low participation /
                                       instructor concern)
    🔴 red     needs attention now  -> professional staff (metric decline /
                                       mental difficulty)
    ⚫ black   needs the manager    -> escalation of a red flag that persists
                                       across time steps

Each signal has a facility-wide default threshold that the facility manager can
override — both for the whole facility and for an individual resident
(``flag_rules``). Evaluation writes one row per raised flag into ``flag_events``,
stamped with the time step (a date). Re-evaluating a step replaces that step's
rows; earlier steps are left untouched, so a flag "resets only at the next time
step".

The engine only READS plans / executions / measurements — it never changes them.
"""

from __future__ import annotations

import datetime as dt


# ---------------------------------------------------------------------------
# catalog
# ---------------------------------------------------------------------------
# colour -> sort severity + display
SEVERITY = {"green": 0, "yellow": 1, "red": 2, "black": 3}
COLOR_EMOJI = {"green": "🟢", "yellow": "🟡", "red": "🔴", "black": "⚫"}
COLOR_HE = {"green": "ירוק", "yellow": "צהוב", "red": "אדום", "black": "שחור"}

# which permission profiles see each colour on their dashboard.
# instructors (מדריכי תעסוקה) see only engagement / positive flags — never the
# clinical red/black, matching "an instructor should not see medical info".
COLOR_VISIBLE_TO = {
    "green":  {"director", "activity_manager", "clinical", "instructor"},
    "yellow": {"director", "activity_manager", "clinical", "instructor"},
    "red":    {"director", "activity_manager", "clinical"},
    "black":  {"director", "activity_manager", "clinical"},
}

# who the flag is routed TO (for the "מופנה אל" label)
TARGET_HE = {"professional": "הצוות המקצועי", "manager": "מנהל/ת המסגרת",
             "all": "כל הצוות"}

WINDOW_DAYS = 7  # participation / instructor-concern look-back window

# signal_key -> definition. `threshold` is the facility default; `kind` tells
# the manager UI how to render/interpret it.
SIGNALS = {
    "low_participation": {
        "color": "yellow", "target": "professional",
        "threshold": 60.0, "kind": "percent_min",
        "label": "השתתפות נמוכה בפעילויות",
        "desc": "אחוז הפעילויות שבוצעו בשבוע האחרון ירד מתחת לסף.",
    },
    "instructor_concern": {
        "color": "yellow", "target": "professional",
        "threshold": 2.0, "kind": "rating_max",
        "label": "חוות דעת מדריך/ה",
        "desc": "המדריך/ה נתן/ה ציון נמוך או הערה שלילית על השתתפות הדייר/ת.",
    },
    "metric_decline": {
        "color": "red", "target": "professional",
        "threshold": 15.0, "kind": "percent_drop",
        "label": "ירידה במדד תפקודי/קוגניטיבי",
        "desc": "מדד נמדד (תפקוד, קוגניציה, כוח, הליכה) הידרדר בין שתי מדידות.",
    },
    "low_mood": {
        "color": "red", "target": "professional",
        "threshold": 3.0, "kind": "mood_min",
        "label": "קושי נפשי",
        "desc": "מצב רוח נמוך (MOOD) או שאלון דיכאון (PHQ-2) גבוה.",
    },
    "red_persist": {
        "color": "black", "target": "manager",
        "threshold": 30.0, "kind": "percent_drop",
        "label": "החמרה חריפה — מחייב מנהל/ת",
        "desc": "ירידה חריפה במדד (מעל סף ההחמרה) — הדגל האדום הוסלם לטיפול מנהל/ת המסגרת.",
    },
    "improvement": {
        "color": "green", "target": "all",
        "threshold": 10.0, "kind": "percent_gain",
        "label": "שיפור במצב",
        "desc": "מדד השתפר, או השתתפות גבוהה בפעילויות בשבוע האחרון.",
    },
}

# High-participation rate (%) that counts as a positive (green) signal.
GREEN_PARTICIPATION = 85.0

# test_code -> (Hebrew label, higher_is_better). Drives decline/improvement.
# MOOD / PHQ2 are owned by the low_mood signal, so they're excluded here to
# avoid double-flagging.
TEST_META = {
    "MMSE":    ("מיני-מנטל (קוגניציה)", True),
    "BARTHEL": ("תפקוד יומיומי", True),
    "GRIP":    ("כוח אחיזה", True),
    "GAIT4M":  ("מהירות הליכה", True),
    "TUG":     ("קום-ולך (שניות)", False),
    "STS5":    ("קימה מכיסא ×5 (שניות)", False),
    "FRAILTY": ("שבירות", False),
    "AD8":     ("שאלון AD8 (דמנציה)", False),
}


# ---------------------------------------------------------------------------
# rule resolution: per-elder override -> facility default -> code catalog
# ---------------------------------------------------------------------------
def resolve_rule(conn, org_id, elder_id, signal_key) -> dict:
    """Return {enabled, threshold, description} for a signal, applying the most
    specific flag_rules row that exists (resident > facility > code default)."""
    sig = SIGNALS[signal_key]
    enabled, threshold, desc = True, sig["threshold"], sig["desc"]
    for eid in (elder_id, None):   # resident row wins over facility row
        row = conn.execute(
            "SELECT enabled, threshold, description_he FROM flag_rules "
            "WHERE organization_id IS ? AND elder_id IS ? AND signal_key = ?",
            (org_id, eid, signal_key),
        ).fetchone()
        if row is not None:
            enabled = bool(row["enabled"])
            if row["threshold"] is not None:
                threshold = float(row["threshold"])
            if row["description_he"]:
                desc = row["description_he"]
            break
    return {"enabled": enabled, "threshold": threshold, "description": desc}


def get_flag_note(conn, org_id, elder_id, color) -> str | None:
    """The manager's free-text definition for a flag colour: the resident's own
    note if set, otherwise the facility note."""
    for eid in (elder_id, None):
        row = conn.execute(
            "SELECT note_he FROM flag_notes WHERE organization_id IS ? "
            "AND elder_id IS ? AND flag_color = ?", (org_id, eid, color),
        ).fetchone()
        if row is not None and (row["note_he"] or "").strip():
            return row["note_he"].strip()
    return None


def read_flag_note(conn, org_id, elder_id, color) -> str:
    """The note stored at THIS exact level (for editing), '' if none."""
    row = conn.execute(
        "SELECT note_he FROM flag_notes WHERE organization_id IS ? "
        "AND elder_id IS ? AND flag_color = ?", (org_id, elder_id, color),
    ).fetchone()
    return (row["note_he"] if row and row["note_he"] else "")


def set_flag_note(conn, org_id, elder_id, color, note_he, updated_by="מנהל/ת") -> None:
    note_he = (note_he or "").strip()
    row = conn.execute(
        "SELECT id FROM flag_notes WHERE organization_id IS ? AND elder_id IS ? "
        "AND flag_color = ?", (org_id, elder_id, color),
    ).fetchone()
    if not note_he:
        if row:
            conn.execute("DELETE FROM flag_notes WHERE id = ?", (row["id"],))
            conn.commit()
        return
    if row:
        conn.execute(
            "UPDATE flag_notes SET note_he = ?, updated_by = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (note_he, updated_by, row["id"]))
    else:
        conn.execute(
            "INSERT INTO flag_notes (organization_id, elder_id, flag_color, "
            "note_he, updated_by) VALUES (?, ?, ?, ?, ?)",
            (org_id, elder_id, color, note_he, updated_by))
    conn.commit()


def seed_facility_defaults(conn, org_id, updated_by="system") -> int:
    """Insert facility-wide default rows for every signal (idempotent). Gives the
    manager a concrete set of thresholds to edit on the 'הגדרת דגלים' screen."""
    n = 0
    for key, sig in SIGNALS.items():
        exists = conn.execute(
            "SELECT 1 FROM flag_rules WHERE organization_id IS ? AND elder_id IS NULL "
            "AND signal_key = ?", (org_id, key),
        ).fetchone()
        if exists is None:
            conn.execute(
                "INSERT INTO flag_rules (organization_id, elder_id, signal_key, "
                "flag_color, threshold, enabled, description_he, updated_by) "
                "VALUES (?, NULL, ?, ?, ?, 1, ?, ?)",
                (org_id, key, sig["color"], sig["threshold"], sig["desc"], updated_by),
            )
            n += 1
    conn.commit()
    return n


# ---------------------------------------------------------------------------
# signal measurements
# ---------------------------------------------------------------------------
def _org_of(conn, elder_id):
    row = conn.execute("SELECT organization_id FROM elders WHERE id = ?",
                       (elder_id,)).fetchone()
    return row["organization_id"] if row else None


def _name_of(conn, code):
    row = conn.execute(
        "SELECT COALESCE(ka.name_he, ke.name_he, ?) AS nm "
        "FROM (SELECT ? AS c) x "
        "LEFT JOIN kb_activities ka ON ka.code = x.c "
        "LEFT JOIN kb_exercises ke ON ke.code = x.c",
        (code, code),
    ).fetchone()
    return row["nm"] if row else code


def participation(conn, elder_id, time_step: str, window=WINDOW_DAYS) -> dict:
    """Executed share of (non-meal) planned activities over the look-back window
    ending at the time step. Returns rate% + counts + a few missed examples."""
    end = dt.date.fromisoformat(time_step)
    start = (end - dt.timedelta(days=window - 1)).isoformat()
    rows = conn.execute(
        "SELECT pi.activity_code AS code, pi.executed AS done "
        "FROM daily_plans dp JOIN plan_items pi ON pi.plan_id = dp.id "
        "WHERE dp.elder_id = ? AND dp.plan_date BETWEEN ? AND ?",
        (elder_id, start, time_step),
    ).fetchall()
    acts = [r for r in rows if not str(r["code"]).startswith("MEAL_")]
    total = len(acts)
    done = sum(1 for r in acts if r["done"])
    missed = [r["code"] for r in acts if not r["done"]]
    rate = (100.0 * done / total) if total else None
    return {"rate": rate, "total": total, "done": done,
            "missed_codes": missed}


def instructor_signal(conn, elder_id, time_step: str, window=WINDOW_DAYS) -> dict:
    """Worst instructor rating + any negative review over the window."""
    end = dt.date.fromisoformat(time_step)
    start = (end - dt.timedelta(days=window - 1)).isoformat()
    rows = conn.execute(
        "SELECT pi.instructor_rating AS r, pi.instructor_review AS rev, "
        "pi.activity_code AS code "
        "FROM daily_plans dp JOIN plan_items pi ON pi.plan_id = dp.id "
        "WHERE dp.elder_id = ? AND dp.plan_date BETWEEN ? AND ? "
        "AND pi.instructor_rating IS NOT NULL",
        (elder_id, start, time_step),
    ).fetchall()
    if not rows:
        return {"min_rating": None, "review": None, "code": None, "n": 0}
    worst = min(rows, key=lambda r: r["r"])
    return {"min_rating": worst["r"], "review": worst["rev"],
            "code": worst["code"], "n": len(rows)}


def latest_two(conn, elder_id, test_code, time_step: str):
    """The two most recent measurements (<= time step) for a test: (latest, prev)."""
    rows = conn.execute(
        "SELECT score, measurement_date FROM measurements "
        "WHERE elder_id = ? AND test_code = ? AND measurement_date <= ? "
        "AND score IS NOT NULL ORDER BY measurement_date DESC, id DESC LIMIT 2",
        (elder_id, test_code, time_step),
    ).fetchall()
    if len(rows) < 2:
        return None
    return rows[0]["score"], rows[1]["score"]


def _pct_change_bad(latest, prev, higher_is_better) -> float:
    """Signed 'how much worse' as a percent of the previous value (positive =
    worsened). Returns 0 when it improved or stayed."""
    if prev in (None, 0) or latest is None:
        return 0.0
    if higher_is_better:
        drop = (prev - latest) / abs(prev)
    else:
        drop = (latest - prev) / abs(prev)
    return max(0.0, drop * 100.0)


def _pct_change_good(latest, prev, higher_is_better) -> float:
    """Positive = improved, as a percent of the previous value."""
    if prev in (None, 0) or latest is None:
        return 0.0
    if higher_is_better:
        gain = (latest - prev) / abs(prev)
    else:
        gain = (prev - latest) / abs(prev)
    return max(0.0, gain * 100.0)


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------
def evaluate_flags_for_elder(conn, elder_id, time_step: str, org_id=None) -> list:
    """Compute every signal for one resident at one time step and (re)write its
    flag_events rows. Returns the list of raised events (as dicts)."""
    if org_id is None:
        org_id = _org_of(conn, elder_id)

    def rule(key):
        return resolve_rule(conn, org_id, elder_id, key)

    events: list[dict] = []

    def add(signal_key, reason, detail, value, threshold, source=None):
        sig = SIGNALS[signal_key]
        events.append({
            "signal_key": signal_key, "flag_color": sig["color"],
            "severity": SEVERITY[sig["color"]], "target_role": sig["target"],
            "reason_he": reason, "detail_he": detail,
            "value": value, "threshold": threshold, "source": source,
        })

    # --- yellow: low participation -----------------------------------------
    r = rule("low_participation")
    part = participation(conn, elder_id, time_step)
    if r["enabled"] and part["rate"] is not None and part["total"] >= 3 \
            and part["rate"] < r["threshold"]:
        examples = ", ".join(_name_of(conn, c) for c in part["missed_codes"][:3])
        add("low_participation",
            f"השתתפות נמוכה: {part['rate']:.0f}% מהפעילויות בוצעו בשבוע האחרון",
            f"בוצעו {part['done']} מתוך {part['total']} פעילויות. "
            f"בין שלא בוצעו: {examples}." if examples else
            f"בוצעו {part['done']} מתוך {part['total']} פעילויות.",
            round(part["rate"], 1), r["threshold"], source="participation")

    # --- yellow: instructor concern ----------------------------------------
    r = rule("instructor_concern")
    ins = instructor_signal(conn, elder_id, time_step)
    if r["enabled"] and ins["min_rating"] is not None \
            and ins["min_rating"] <= r["threshold"]:
        rev = f" הערה: \"{ins['review']}\"" if ins["review"] else ""
        add("instructor_concern",
            f"חוות דעת מדריך/ה: ציון נמוך {int(ins['min_rating'])}/5",
            f"המדריך/ה סימן/ה קושי בהשתתפות הדייר/ת.{rev}",
            float(ins["min_rating"]), r["threshold"], source="instructor")

    # --- red: metric decline -----------------------------------------------
    r = rule("metric_decline")
    worst_test = None
    if r["enabled"]:
        worst_drop = 0.0
        for code, (label, hib) in TEST_META.items():
            pair = latest_two(conn, elder_id, code, time_step)
            if not pair:
                continue
            latest, prev = pair
            drop = _pct_change_bad(latest, prev, hib)
            if drop >= r["threshold"] and drop > worst_drop:
                worst_drop = drop
                worst_test = (code, label, latest, prev, drop)
        if worst_test:
            code, label, latest, prev, drop = worst_test
            add("metric_decline",
                f"ירידה במדד «{label}»: מ-{prev:g} ל-{latest:g} ({drop:.0f}%-)",
                f"המדד {label} הידרדר בין שתי המדידות האחרונות. מומלץ בירור מקצועי.",
                round(drop, 1), r["threshold"], source=code)

    # --- red: low mood / mental difficulty ---------------------------------
    r = rule("low_mood")
    if r["enabled"]:
        mood = conn.execute(
            "SELECT score FROM measurements WHERE elder_id = ? AND test_code = 'MOOD' "
            "AND measurement_date <= ? AND score IS NOT NULL "
            "ORDER BY measurement_date DESC, id DESC LIMIT 1",
            (elder_id, time_step),
        ).fetchone()
        phq = conn.execute(
            "SELECT score FROM measurements WHERE elder_id = ? AND test_code = 'PHQ2' "
            "AND measurement_date <= ? AND score IS NOT NULL "
            "ORDER BY measurement_date DESC, id DESC LIMIT 1",
            (elder_id, time_step),
        ).fetchone()
        mood_v = mood["score"] if mood else None
        phq_v = phq["score"] if phq else None
        if mood_v is not None and mood_v <= r["threshold"]:
            add("low_mood",
                f"קושי נפשי: מצב רוח נמוך {mood_v:g}/10",
                "מצב הרוח הנמדד נמוך. מומלץ שיחה והערכה של הצוות המקצועי."
                + (f" שאלון PHQ-2: {phq_v:g}." if phq_v is not None else ""),
                float(mood_v), r["threshold"], source="MOOD")
        elif phq_v is not None and phq_v >= 5:
            add("low_mood",
                f"קושי נפשי: שאלון דיכאון PHQ-2 גבוה ({phq_v:g})",
                "שאלון הדיכאון מצביע על מצוקה. מומלץ הערכה של הצוות המקצועי.",
                float(phq_v), 5.0, source="PHQ2")

    # --- green: improvement ------------------------------------------------
    r = rule("improvement")
    if r["enabled"]:
        best = None
        for code, (label, hib) in TEST_META.items():
            pair = latest_two(conn, elder_id, code, time_step)
            if not pair:
                continue
            latest, prev = pair
            gain = _pct_change_good(latest, prev, hib)
            if gain >= r["threshold"] and (best is None or gain > best[4]):
                best = (code, label, latest, prev, gain)
        if best:
            code, label, latest, prev, gain = best
            add("improvement",
                f"שיפור במדד «{label}»: מ-{prev:g} ל-{latest:g} ({gain:.0f}%+)",
                f"המדד {label} השתפר בין שתי המדידות האחרונות.",
                round(gain, 1), r["threshold"], source=code)
        elif part["rate"] is not None and part["total"] >= 3 \
                and part["rate"] >= GREEN_PARTICIPATION:
            add("improvement",
                f"השתתפות גבוהה: {part['rate']:.0f}% מהפעילויות בוצעו",
                f"בוצעו {part['done']} מתוך {part['total']} פעילויות בשבוע האחרון.",
                round(part["rate"], 1), GREEN_PARTICIPATION, source="participation")

    # --- black: a red that worsened to a critical level (severe decline) ----
    # "stems from a worsening of the red flag": a functional/cognitive decline
    # steep enough to cross the severe threshold is escalated to the manager.
    r = rule("red_persist")
    if r["enabled"] and worst_test is not None and worst_test[4] >= r["threshold"]:
        code, label, latest, prev, drop = worst_test
        add("red_persist",
            f"החמרה חריפה — ירידה של {drop:.0f}% במדד «{label}» מחייבת מנהל/ת",
            f"הירידה במדד {label} מ-{prev:g} ל-{latest:g} חצתה את סף ההחמרה החריפה "
            f"({r['threshold']:.0f}%) ומוסלמת לטיפול מנהל/ת המסגרת.",
            round(drop, 1), r["threshold"], source="escalation")

    # --- persist: replace this step's rows for the resident ----------------
    conn.execute("DELETE FROM flag_events WHERE elder_id = ? AND time_step = ?",
                 (elder_id, time_step))
    for e in events:
        conn.execute(
            "INSERT INTO flag_events (elder_id, time_step, flag_color, signal_key, "
            "severity, target_role, reason_he, detail_he, value, threshold, source_key) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (elder_id, time_step, e["flag_color"], e["signal_key"], e["severity"],
             e["target_role"], e["reason_he"], e["detail_he"], e["value"],
             e["threshold"], e.get("source")),
        )
    conn.commit()
    return events


def evaluate_all_flags(conn, time_step: str | None = None) -> dict:
    """Evaluate every active resident for a time step (default: today)."""
    time_step = time_step or dt.date.today().isoformat()
    elders = conn.execute(
        "SELECT id, organization_id FROM elders WHERE active = 1"
    ).fetchall()
    counts = {"green": 0, "yellow": 0, "red": 0, "black": 0}
    for e in elders:
        evs = evaluate_flags_for_elder(conn, e["id"], time_step, e["organization_id"])
        for ev in evs:
            counts[ev["flag_color"]] = counts.get(ev["flag_color"], 0) + 1
    return {"time_step": time_step, "elders": len(elders), "counts": counts}


# ---------------------------------------------------------------------------
# dashboard queries
# ---------------------------------------------------------------------------
def latest_step(conn) -> str | None:
    row = conn.execute("SELECT MAX(time_step) AS s FROM flag_events").fetchone()
    return row["s"] if row and row["s"] else None


def active_flags(conn, time_step: str | None = None) -> list:
    """All flag rows for the (latest) step, joined with resident name, severity
    first. Returns a list of sqlite Rows."""
    time_step = time_step or latest_step(conn)
    if not time_step:
        return []
    return conn.execute(
        "SELECT fe.*, e.full_name, e.room_number "
        "FROM flag_events fe JOIN elders e ON e.id = fe.elder_id "
        "WHERE fe.time_step = ? AND e.active = 1 "
        "ORDER BY fe.severity DESC, fe.elder_id",
        (time_step,),
    ).fetchall()


def flags_for_elder(conn, elder_id, time_step: str | None = None) -> list:
    time_step = time_step or latest_step(conn)
    if not time_step:
        return []
    return conn.execute(
        "SELECT * FROM flag_events WHERE elder_id = ? AND time_step = ? "
        "ORDER BY severity DESC",
        (elder_id, time_step),
    ).fetchall()


def visible_colors(profile: str) -> set:
    return {c for c, who in COLOR_VISIBLE_TO.items() if profile in who}


# ---------------------------------------------------------------------------
# evidence behind a flag (links a flag to its reason)
# ---------------------------------------------------------------------------
def participation_detail(conn, elder_id, time_step: str, window=WINDOW_DAYS) -> list:
    """Per-activity executed/missed rows over the window — the data behind a
    participation flag."""
    end = dt.date.fromisoformat(time_step)
    start = (end - dt.timedelta(days=window - 1)).isoformat()
    rows = conn.execute(
        "SELECT dp.plan_date AS d, pi.activity_code AS code, pi.executed AS done "
        "FROM daily_plans dp JOIN plan_items pi ON pi.plan_id = dp.id "
        "WHERE dp.elder_id = ? AND dp.plan_date BETWEEN ? AND ? "
        "AND pi.activity_code NOT LIKE 'MEAL_%' "
        "ORDER BY dp.plan_date DESC, pi.start_time",
        (elder_id, start, time_step),
    ).fetchall()
    return [{"date": r["d"], "name": _name_of(conn, r["code"]),
             "done": bool(r["done"])} for r in rows]


def instructor_detail(conn, elder_id, time_step: str, window=WINDOW_DAYS) -> list:
    """Instructor ratings + reviews over the window — the data behind an
    instructor-concern flag."""
    end = dt.date.fromisoformat(time_step)
    start = (end - dt.timedelta(days=window - 1)).isoformat()
    rows = conn.execute(
        "SELECT dp.plan_date AS d, pi.activity_code AS code, "
        "pi.instructor_rating AS rating, pi.instructor_review AS review, "
        "pi.updated_by AS who "
        "FROM daily_plans dp JOIN plan_items pi ON pi.plan_id = dp.id "
        "WHERE dp.elder_id = ? AND dp.plan_date BETWEEN ? AND ? "
        "AND pi.instructor_rating IS NOT NULL "
        "ORDER BY pi.instructor_rating, dp.plan_date DESC",
        (elder_id, start, time_step),
    ).fetchall()
    return [{"date": r["d"], "name": _name_of(conn, r["code"]),
             "rating": r["rating"], "review": r["review"], "who": r["who"]}
            for r in rows]


def measurement_history(conn, elder_id, test_code, time_step: str, limit=6) -> list:
    """Recent readings for a test (newest first) — the data behind a metric flag."""
    rows = conn.execute(
        "SELECT measurement_date AS d, score, max_score FROM measurements "
        "WHERE elder_id = ? AND test_code = ? AND measurement_date <= ? "
        "AND score IS NOT NULL ORDER BY measurement_date DESC, id DESC LIMIT ?",
        (elder_id, test_code, time_step, limit),
    ).fetchall()
    return [{"date": r["d"], "score": r["score"], "max": r["max_score"]} for r in rows]


def test_label(test_code: str) -> str:
    meta = TEST_META.get(test_code)
    if meta:
        return meta[0]
    return {"MOOD": "מצב רוח (MOOD)", "PHQ2": "שאלון דיכאון PHQ-2"}.get(
        test_code, test_code)
