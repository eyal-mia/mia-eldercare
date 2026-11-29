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

# grid[slot_index][day_index]
GRID = [
    # 09:00
    ["התעמלות בוקר מותאמת", "הידרותרפיה בבריכה", "טאי צ'י ושיווי משקל",
     "התעמלות בכיסא", "יוגה ונשימה", "התעמלות קלה", "מפגש בוקר ותפילה"],
    # 10:15
    ["חוג אקטואליה ועיתון בוקר", "גירוי קוגניטיבי וזיכרון", "ברידג' ומשחקי חשיבה",
     "חוג מחשבים וסמארטפון", "חוג בישול ואפייה", "הכנה לשבת — שירי שבת", "קריאה ושיחה"],
    # 16:00
    ["חוג אמנות ויצירה", "חדר כושר מודרך", "ריפוי בעיסוק קבוצתי",
     "קבוצת רמיניסנציה — סיפור חיים", "חגיגת ימי הולדת החודש", "—", "מפגש חברתי קליל"],
    # 17:15
    ["הרצאת אורח — היסטוריה", "חוג מוזיקה ושירה", "הרצאת בריאות ותזונה",
     "הרצאת אמנות עם מצגת", "הרצאת אקטואליה שבועית", "—", "—"],
    # 19:30
    ["שירה בציבור", "ערב סרט", "מפגש קפה ועוגה",
     "חוג דרמה ותיאטרון", "ערב מוזיקה חיה", "—", "—"],
]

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
        Paragraph(R("מחלקת תרבות ותעסוקה · לוח לדוגמה"), _style(10, align=2,
                  bold_color=colors.HexColor("#56665F"))),
        Spacer(1, 8),
    ]
    cell = _style(8.5, align=1, leading=11)
    hdr = _style(9.5, align=1, bold_color=colors.white, leading=12)
    slot_st = _style(9, align=1, bold_color=BRAND, leading=11)

    # columns left->right: days reversed (ראשון rightmost) then time on far right
    header = [Paragraph(R("שעה"), hdr)] + [Paragraph(R(d), hdr) for d in DAYS]
    header = list(reversed(header))
    rows = [header]
    for si, slot in enumerate(SLOTS):
        line = [Paragraph(slot, slot_st)]
        for di in range(len(DAYS)):
            line.append(Paragraph(R(GRID[si][di]), cell))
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
        "שעות הארוחות: בוקר 08:00 · צהריים 12:00 · ערב 18:00. "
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
