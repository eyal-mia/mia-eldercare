"""
Generate representative activity-program PDFs for the demo facility (נווה שקט).

Content is an original, realistic weekly + monthly program modelled on the kinds
of activities Israeli assisted-living homes run (adapted exercise, hydrotherapy,
art, music, lectures, bridge, cognitive groups, reminiscence, trips, holiday and
birthday celebrations). No third-party material is copied.

Run with the project venv (reportlab + python-bidi):
    .venv/Scripts/python.exe demo_programs/build_programs.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
)
from reports.export import _register_hebrew_font

OUT_DIR = os.path.join(ROOT, "demo_programs")
FONT = _register_hebrew_font()
BRAND = colors.HexColor("#155445")
BRAND_LT = colors.HexColor("#E7F0EC")
LINE = colors.HexColor("#CBD5CF")


def R(s):
    from bidi.algorithm import get_display
    try:
        return get_display(str(s))
    except Exception:
        return str(s)


def _style(size, align=2, bold_color=None, leading=None, space_before=0,
           space_after=0):
    return ParagraphStyle(
        f"s{size}{align}", fontName=FONT, fontSize=size, alignment=align,
        leading=leading or size + 4, textColor=bold_color or colors.HexColor("#13201B"),
        spaceBefore=space_before, spaceAfter=space_after)


DAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]
SLOTS = ["09:00–10:00", "10:15–11:15", "16:00–17:00", "17:15–18:15", "19:30–20:15"]

# Each weekday slot offers THREE parallel activities the resident chooses from.
# Options are drawn from a themed pool per slot and rotate across the days so
# every cell shows a distinct trio. Friday/Saturday are lighter (Shabbat).
_POOLS = [
    # 09:00 — movement & health
    ["התעמלות מותאמת בכיסא", "הידרותרפיה בבריכה", "חדר כושר מודרך",
     "טאי צ'י ושיווי משקל", "יוגה ונשימה", "הליכה נורדית", "פלדנקרייז",
     "התעמלות במים"],
    # 10:15 — cognitive & enrichment
    ["חוג אקטואליה ועיתון בוקר", "גירוי קוגניטיבי וזיכרון", "ברידג' ומשחקי חשיבה",
     "חוג מחשבים וסמארטפון", "שחמט ודמקה", "חידון ידע כללי", "לימוד אנגלית בסיסי"],
    # 16:00 — creation & skill
    ["חוג אמנות ויצירה", "בישול ואפייה", "ריפוי בעיסוק קבוצתי",
     "מלאכת יד וסריגה", "גינון טיפולי", "חוג צילום בסמארטפון"],
    # 17:15 — culture & lectures
    ["הרצאת היסטוריה", "הרצאת בריאות ותזונה", "הרצאת אמנות עם מצגת",
     "מועדון קריאה", "סדנת כתיבה וזיכרונות", "מפגש אקטואליה שבועי"],
    # 19:30 — social & leisure
    ["שירה בציבור", "ערב סרט", "מפגש קפה ועוגה", "חוג דרמה ותיאטרון",
     "ערב מוזיקה חיה", "ריקודי עם בישיבה", "משחקי חברה"],
]

# Friday (lighter) and Saturday (Shabbat) options per slot; [] => no session.
_FRI = [["התעמלות קלה", "מתיחות ונשימה", "טיפוח הגוף"],
        ["הכנה לשבת — שירי שבת", "סדנת יצירה לכבוד החג", "קריאת פרשת השבוע"],
        [], [], []]
_SAT = [["מפגש בוקר ותפילה", "תנועה עדינה בישיבה"],
        ["קריאה ושיחה", "מפגש «קפה ועיתון»"],
        ["מפגש חברתי קליל", "האזנה למוזיקה"], [], []]


def _trio(slot_i, day_i):
    """Three distinct parallel options for a weekday cell."""
    pool = _POOLS[slot_i]
    start = (day_i * 2 + slot_i) % len(pool)
    return [pool[(start + k) % len(pool)] for k in range(3)]


def _cell_options(slot_i, day_i):
    if day_i == 5:   # Friday
        return _FRI[slot_i]
    if day_i == 6:   # Saturday
        return _SAT[slot_i]
    return _trio(slot_i, day_i)

CLUBS = [
    ("פעילות גופנית", "התעמלות מותאמת, התעמלות בכיסא, הידרותרפיה בבריכה, חדר כושר "
     "מודרך, טאי צ'י, יוגה והליכה נורדית — בליווי מדריכי ספורט ופיזיותרפיסט."),
    ("קוגניטיבי והעשרה", "גירוי קוגניטיבי וזיכרון, ברידג' ומשחקי חשיבה, חוג מחשבים "
     "וסמארטפון, חוג אקטואליה והרצאות אורח במגוון תחומים."),
    ("יצירה ותרבות", "חוג אמנות ויצירה, חוג מוזיקה ושירה בציבור, דרמה ותיאטרון, "
     "ערבי סרט ומוזיקה חיה."),
    ("חברה ורגש", "קבוצת רמיניסנציה «סיפור חיים», מפגשי «קפה ועוגה», ריפוי בעיסוק "
     "קבוצתי וקבוצות תמיכה."),
    ("קהילה ויציאות", "טיולים ויציאות לקהילה אחת לשבועיים, חגיגות ימי הולדת חודשיות "
     "וחגיגות חגי ישראל."),
]

EVENTS = [
    "חגיגת ימי הולדת החודש — מופע מוזיקלי וכיבוד חגיגי.",
    "טיול חודשי — יציאה לאתר מורשת / טבע בליווי צוות.",
    "ערב הרצאה מרכזי עם מרצה אורח.",
    "סדנת יצירה לכבוד החג הקרוב בלוח העברי.",
    "«בוקר התנדבות» — מפגש בין-דורי עם תלמידי בית הספר בשכונה.",
]


def build_weekly(path):
    doc = SimpleDocTemplate(path, pagesize=landscape(A4),
                            rightMargin=14 * mm, leftMargin=14 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm)
    story = [
        Paragraph(R("נווה שקט · דיור מוגן ובית אבות — באר שבע"),
                  _style(12, align=2, bold_color=BRAND)),
        Paragraph(R("לוח פעילות שבועי"), _style(22, align=2, bold_color=BRAND,
                                                 space_after=2)),
        Paragraph(R("מחלקת תרבות ותעסוקה · לוח לדוגמה · בכל משבצת ניתן לבחור "
                    "אחת משלוש פעילויות המתקיימות במקביל"),
                  _style(10, align=2, bold_color=colors.HexColor("#56665F"))),
        Spacer(1, 8),
    ]
    cell = _style(7.6, align=2, leading=10.5)
    hdr = _style(9.5, align=1, bold_color=colors.white, leading=12)
    slot_st = _style(9, align=1, bold_color=BRAND, leading=11)
    marks = ["א", "ב", "ג", "ד"]

    def cell_para(slot_i, day_i):
        opts = _cell_options(slot_i, day_i)
        if not opts:
            return Paragraph(R("—"), _style(8, align=1,
                             bold_color=colors.HexColor("#9DB5AA")))
        lines = "<br/>".join(R(f"{marks[k]}. {o}") for k, o in enumerate(opts))
        return Paragraph(lines, cell)

    # columns left->right: days reversed (ראשון rightmost) then time on far right
    header = [Paragraph(R("שעה"), hdr)] + [Paragraph(R(d), hdr) for d in DAYS]
    header = list(reversed(header))
    rows = [header]
    for si, slot in enumerate(SLOTS):
        line = [Paragraph(slot, slot_st)]
        for di in range(len(DAYS)):
            line.append(cell_para(si, di))
        rows.append(list(reversed(line)))

    col_w = [34 * mm] + [(238 * mm - 34 * mm) / 7] * 7
    tbl = Table(rows, colWidths=list(reversed(col_w)), repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BRAND_LT]),
        ("BACKGROUND", (-1, 1), (-1, -1), colors.HexColor("#F2F5F3")),
    ]))
    story.append(tbl)
    story.append(Spacer(1, 8))
    story.append(Paragraph(R(
        "בכל משבצת מתקיימות שלוש פעילויות במקביל (א / ב / ג) והדייר/ת בוחר/ת "
        "אחת מהן. שעות הארוחות: בוקר 08:00 · צהריים 12:00 · ערב 18:00. "
        "הפעילויות מותאמות אישית לכל דייר/ת בהתאם לתוכנית הטיפול ולהמלצות הצוות "
        "הרב-מקצועי. ייתכנו שינויים בהתאם לחגים ולמזג האוויר."),
        _style(9, align=2, bold_color=colors.HexColor("#56665F"), leading=13)))
    doc.build(story)


def build_monthly(path):
    doc = SimpleDocTemplate(path, pagesize=A4, rightMargin=18 * mm,
                            leftMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    story = [
        Paragraph(R("נווה שקט · דיור מוגן ובית אבות — באר שבע"),
                  _style(12, align=2, bold_color=BRAND)),
        Paragraph(R("תוכנית חוגים ואירועים — חודשית"),
                  _style(20, align=2, bold_color=BRAND, space_after=2)),
        Paragraph(R("מחלקת תרבות ותעסוקה"), _style(10, align=2,
                  bold_color=colors.HexColor("#56665F"))),
        Spacer(1, 10),
        Paragraph(R("מערך החוגים הקבוע"), _style(14, align=2, bold_color=BRAND,
                  space_after=4)),
    ]
    rows = [[Paragraph(R("תחום"), _style(10, 1, colors.white)),
             Paragraph(R("מה כולל"), _style(10, 1, colors.white))]]
    for area, desc in CLUBS:
        rows.append([Paragraph(R(area), _style(10.5, 2, BRAND, leading=14)),
                     Paragraph(R(desc), _style(10, 2, leading=15))])
    rows = [list(reversed(r)) for r in rows]
    tbl = Table(rows, colWidths=list(reversed([42 * mm, 132 * mm])))
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BRAND_LT]),
    ]))
    story.append(tbl)
    story.append(Spacer(1, 14))
    story.append(Paragraph(R("אירועים מיוחדים החודש"),
                 _style(14, align=2, bold_color=BRAND, space_after=4)))
    for ev in EVENTS:
        story.append(Paragraph(R("•  " + ev), _style(11, align=2, leading=17)))
    story.append(Spacer(1, 12))
    story.append(Paragraph(R(
        "ההשתתפות חופשית ומותאמת אישית. דיירים ובני משפחה מוזמנים להציע רעיונות "
        "לפעילויות ולהצטרף להתנדבות. לפרטים — מחלקת התרבות והתעסוקה."),
        _style(9.5, align=2, bold_color=colors.HexColor("#56665F"), leading=14)))
    doc.build(story)


if __name__ == "__main__":
    os.makedirs(OUT_DIR, exist_ok=True)
    build_weekly(os.path.join(OUT_DIR, "נווה-שקט-לוח-פעילות-שבועי.pdf"))
    build_monthly(os.path.join(OUT_DIR, "נווה-שקט-תוכנית-חוגים-ואירועים-חודשית.pdf"))
    print("built weekly + monthly program PDFs in", OUT_DIR)
