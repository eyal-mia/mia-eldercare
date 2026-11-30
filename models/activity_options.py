"""
Display helpers for the resident plan: where an activity takes place, and the
two parallel alternatives offered alongside it so each time slot presents three
activities (א / ב / ג) the resident can choose from — mirroring the facility's
weekly activity program. One alternative is an in-facility activity from a
different domain; the other is a community activity (מתנ"ס / עירייה).

Pure display logic — it does not change what the optimiser schedules.
"""

from __future__ import annotations

# -- where an activity takes place (specific venue, derived from name/category) --
_KEYWORD_VENUE = [
    (("מים", "הידרו", "שחייה", "בריכה"), "הבריכה הטיפולית"),
    (("כושר", "אופני"), "חדר הכושר"),
    (("הרצאה", "אקטואליה", "קולנוע", "סרט", "קונצרט", "מוזיקה חיה", "מרצה"),
     "האודיטוריום"),
    (("אמנות", "יצירה", "מלאכה", "סריגה", "ציור", "קרמיקה"), "חדר היצירה"),
    (("בישול", "אפייה"), "מטבח הפעילות"),
    (("גינון", "גינה", "טבע", "טיול", "חצר"), "הגינה הטיפולית"),
    (("מחשב", "סמארטפון", "טאבלט"), "חדר המחשבים"),
    (("תפילה", "תורה", "שבת", "פרשת", "בית כנסת"), "בית הכנסת"),
    (("ברידג'", "משחק", "שחמט", "דמקה", "רמיקוב", "חידון"), "מועדון המשחקים"),
    (("קריאה", "ספר", "ספרייה", "ספריה"), "הספרייה"),
    (("שירה", "מקהלה", "ריקוד"), "מועדון הדיירים"),
]
_CATEGORY_VENUE = {
    "physical": "אולם ההתעמלות", "sport": "אולם ההתעמלות",
    "cognitive": "חדר ההעשרה", "social": "מועדון הדיירים",
    "mental": "חדר הטיפול הרגשי", "external": "בקהילה",
    "holiday": "האולם המרכזי", "family": "פינת המשפחה",
    "meal": "חדר האוכל", "general": "אולם הפעילות",
}


def item_location(category, name, code) -> str:
    code = str(code or "")
    name = str(name or "")
    if code.startswith("MEAL_"):
        return "חדר האוכל"
    if code.startswith("EXT_"):
        return "בקהילה (הסעה מאורגנת)"
    if code.startswith("FAM_"):
        return "פינת המשפחה"
    for kws, venue in _KEYWORD_VENUE:
        if any(k in name for k in kws):
            return venue
    return _CATEGORY_VENUE.get(category or "general", "אולם הפעילות")


# -- parallel alternatives (in-facility, different domain + community) ----------
_ALT_BY_DOMAIN = {
    "physical": [("התעמלות מותאמת בכיסא", "אולם ההתעמלות"),
                 ("טאי צ'י ושיווי משקל", "אולם ההתעמלות"),
                 ("הידרותרפיה בבריכה", "הבריכה הטיפולית")],
    "cognitive": [("ברידג' ומשחקי חשיבה", "מועדון המשחקים"),
                  ("גירוי קוגניטיבי וזיכרון", "חדר ההעשרה"),
                  ("חוג אקטואליה ועיתון בוקר", "חדר ההעשרה")],
    "creative": [("חוג אמנות ויצירה", "חדר היצירה"),
                 ("בישול ואפייה", "מטבח הפעילות"),
                 ("גינון טיפולי", "הגינה הטיפולית")],
    "social": [("מפגש «קפה ועוגה»", "מועדון הדיירים"),
               ("שירה בציבור", "מועדון הדיירים"),
               ("ערב סרט", "האודיטוריום")],
    "culture": [("הרצאת העשרה עם מרצה אורח", "האודיטוריום"),
                ("מועדון קריאה", "הספרייה")],
}
# map a plan-item category to a domain, and the "other" domains to draw an
# in-facility alternative from.
_CAT_DOMAIN = {
    "physical": "physical", "sport": "physical", "cognitive": "cognitive",
    "mental": "social", "social": "social", "holiday": "culture",
    "general": "creative",
}
_OTHER_DOMAIN = {
    "physical": ["cognitive", "creative", "culture"],
    "cognitive": ["creative", "social", "physical"],
    "creative": ["cognitive", "social", "culture"],
    "social": ["creative", "cognitive", "culture"],
    "culture": ["social", "cognitive", "creative"],
}

# community activities (מתנ"ס / עירייה) — the third parallel option
_COMMUNITY = [
    ("חוג העשרה במתנ\"ס באר שבע", "מתנ\"ס באר שבע"),
    ("מפגש במועדון הוותיקים העירוני", "מרכז קהילתי עירוני"),
    ("הרצאה בספרייה העירונית", "הספרייה העירונית"),
    ("פעילות תרבות מטעם העירייה", "מרכז קהילתי עירוני"),
    ("חוג יצירה במתנ\"ס", "מתנ\"ס באר שבע"),
]


def parallel_alternatives(category, name, code, idx: int):
    """Two (name, location) alternatives that run in parallel to the scheduled
    activity: one in-facility from a different domain, one in the community.
    Deterministic in `idx` so the same slot is stable across reruns."""
    domain = _CAT_DOMAIN.get(category or "general", "creative")
    others = _OTHER_DOMAIN.get(domain, ["creative", "social", "culture"])
    other_domain = others[idx % len(others)]
    pool = _ALT_BY_DOMAIN.get(other_domain, _ALT_BY_DOMAIN["creative"])
    fac = pool[idx % len(pool)]
    # avoid repeating the scheduled activity's own name
    if fac[0] == name and len(pool) > 1:
        fac = pool[(idx + 1) % len(pool)]
    comm = _COMMUNITY[idx % len(_COMMUNITY)]
    return [fac, comm]


def options_for_item(category, name, code, idx: int):
    """Three parallel options for a slot: א = scheduled activity (with its venue),
    ב = in-facility alternative, ג = community activity. Returns a list of dicts
    {label, name, location, scheduled}."""
    sched_loc = item_location(category, name, code)
    out = [{"label": "א", "name": name, "location": sched_loc, "scheduled": True}]
    for lbl, (nm, loc) in zip(("ב", "ג"), parallel_alternatives(category, name, code, idx)):
        out.append({"label": lbl, "name": nm, "location": loc, "scheduled": False})
    return out
