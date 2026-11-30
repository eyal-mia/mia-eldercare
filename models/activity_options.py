"""
Display helper: where an activity takes place (a specific venue), derived from
its name and category. Shown next to each activity in the daily and weekly plan.

Pure display logic — it does not change what the optimiser schedules. The
optimiser picks the single best-fit activity for the resident; this module only
labels where it happens.
"""

from __future__ import annotations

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
