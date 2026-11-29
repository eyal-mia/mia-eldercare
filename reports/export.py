"""
ElderCare - Report exporters (Word / PDF / Excel).

Each entrypoint takes (conn, elder_id, days_back, lang) and returns the path
to a file written under exports/.
"""

from __future__ import annotations
from pathlib import Path
import datetime as dt
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd
from ui.i18n import t

EXPORT_DIR = ROOT / "exports"
EXPORT_DIR.mkdir(exist_ok=True)


def _summary_frame(conn, elder_id: int, days_back: int) -> dict:
    elder = conn.execute("SELECT * FROM elders WHERE id = ?", (elder_id,)).fetchone()
    cutoff = (dt.date.today() - dt.timedelta(days=days_back)).isoformat()

    plans = pd.read_sql(
        "SELECT * FROM daily_plans WHERE elder_id = ? AND plan_date >= ? ORDER BY plan_date",
        conn, params=(elder_id, cutoff),
    )
    items = pd.read_sql("""
        SELECT pi.*, dp.plan_date,
               COALESCE(ka.name_he, ke.name_he, ep.name,
                        CASE pi.activity_code
                          WHEN 'MEAL_BREAKFAST' THEN 'ארוחת בוקר'
                          WHEN 'MEAL_LUNCH'     THEN 'ארוחת צהריים'
                          WHEN 'MEAL_DINNER'    THEN 'ארוחת ערב'
                        END,
                        SUBSTR(pi.activity_code, 5)) AS name_he,
               COALESCE(ka.name_en, ke.name_en, ep.name,
                        CASE pi.activity_code
                          WHEN 'MEAL_BREAKFAST' THEN 'Breakfast'
                          WHEN 'MEAL_LUNCH'     THEN 'Lunch'
                          WHEN 'MEAL_DINNER'    THEN 'Dinner'
                        END,
                        SUBSTR(pi.activity_code, 5)) AS name_en,
               CASE
                 WHEN pi.activity_code LIKE 'MEAL_%' THEN 'meal'
                 WHEN ka.code IS NOT NULL THEN ka.category
                 WHEN ke.code IS NOT NULL THEN ke.type
                 WHEN ep.id IS NOT NULL  THEN 'external'
                 WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                 WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                 ELSE 'general'
               END AS category
        FROM plan_items pi
        JOIN daily_plans dp ON dp.id = pi.plan_id
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
        LEFT JOIN external_programs ep ON ('EXT_' || ep.id) = pi.activity_code
        WHERE dp.elder_id = ? AND dp.plan_date >= ?
        ORDER BY dp.plan_date, pi.start_time
    """, conn, params=(elder_id, cutoff))
    measurements = pd.read_sql(
        "SELECT * FROM measurements WHERE elder_id = ? AND measurement_date >= ? "
        "ORDER BY measurement_date",
        conn, params=(elder_id, cutoff),
    )

    total = len(items)
    done = int(items["executed"].sum()) if total else 0
    rate = (done / total * 100) if total else 0.0
    return {
        "elder": dict(elder),
        "cutoff": cutoff,
        "plans": plans,
        "items": items,
        "measurements": measurements,
        "total_items": total,
        "done_items": done,
        "completion_rate": rate,
    }


def _filename(elder, ext: str) -> Path:
    safe = "".join(c for c in elder["full_name"] if c.isalnum() or c in " -_")
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return EXPORT_DIR / f"{safe.replace(' ', '_')}-{stamp}.{ext}"


_SLOT_HE = {"morning": "בוקר", "noon": "צהריים", "afternoon": "אחר הצהריים",
            "evening": "ערב", "night": "לילה"}


def _slot_label(slot, he: bool) -> str:
    if not slot:
        return ""
    return _SLOT_HE.get(slot, slot) if he else str(slot)


def _item_name(row, he: bool) -> str:
    """Resolved activity name (name resolution happens in _summary_frame)."""
    primary = row.get("name_he") if he else row.get("name_en")
    if primary is not None and not (isinstance(primary, float) and pd.isna(primary)) \
            and str(primary).strip() and str(primary).lower() != "nan":
        return str(primary)
    return str(row.get("activity_code") or "")


def _score_str(score, max_score) -> str:
    if score is None or (isinstance(score, float) and pd.isna(score)):
        return "—"
    s = f"{score:g}" if isinstance(score, (int, float)) else str(score)
    if max_score is not None and not (isinstance(max_score, float) and pd.isna(max_score)) \
            and max_score:
        s += f" / {max_score:g}"
    return s


# ---------- WORD ----------
def elder_summary_docx(conn, elder_id: int, days_back: int, lang: str) -> str:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement

    data = _summary_frame(conn, elder_id, days_back)
    elder = data["elder"]
    he = (lang == "he")

    def L(he_text, en_text):
        return he_text if he else en_text

    doc = Document()
    doc.add_heading(f"{t('report_summary', lang)} - {elder['full_name']}", level=0)

    info = doc.add_paragraph()
    info.add_run(
        f"{t('birth_date', lang)}: {elder.get('birth_date') or '-'}    "
        f"{t('room_number', lang)}: {elder.get('room_number') or '-'}    "
        f"{t('report_period_days', lang)}: {days_back}")

    doc.add_heading(t("report_executions", lang), level=1)
    p = doc.add_paragraph()
    p.add_run(f"{t('items_scheduled', lang)}: {data['total_items']}\n")
    p.add_run(f"{t('executed_total', lang)}: {data['done_items']}\n")
    p.add_run(f"{t('completion_rate', lang)}: {data['completion_rate']:.1f}%")

    if not data["items"].empty:
        doc.add_heading(t("nav_daily_plan", lang), level=1)
        table = doc.add_table(rows=1, cols=5)
        table.style = "Light Grid Accent 1"
        for c, txt in zip(table.rows[0].cells, [
                L("תאריך", "Date"), L("משבצת", "Slot"), L("פעילות", "Activity"),
                L("משך (דק')", "Min"), L("בוצע", "Done")]):
            c.text = txt
        for _, row in data["items"].iterrows():
            r = table.add_row().cells
            r[0].text = str(row["plan_date"])
            r[1].text = _slot_label(row["time_slot"], he)
            r[2].text = _item_name(row, he)
            r[3].text = str(int(row["duration_min"])) if pd.notna(row["duration_min"]) else ""
            r[4].text = t("yes", lang) if row["executed"] else t("no", lang)

    if not data["measurements"].empty:
        doc.add_heading(t("report_measurements_trend", lang), level=1)
        table = doc.add_table(rows=1, cols=4)
        table.style = "Light Grid Accent 1"
        for c, txt in zip(table.rows[0].cells, [
                L("תאריך", "Date"), L("מדד", "Test"), L("ציון", "Score"),
                L("הערות", "Notes")]):
            c.text = txt
        for _, row in data["measurements"].iterrows():
            r = table.add_row().cells
            r[0].text = str(row["measurement_date"])
            r[1].text = _TEST_HE.get(row["test_code"], row["test_code"]) if he \
                else str(row["test_code"])
            r[2].text = _score_str(row["score"], row["max_score"])
            r[3].text = str(row.get("notes") or "")

    # right-to-left for the whole document (headings, paragraphs and tables)
    if he:
        for para in doc.paragraphs:
            para.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            para._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
        for table in doc.tables:
            table._tbl.tblPr.append(OxmlElement("w:bidiVisual"))

    out = _filename(elder, "docx")
    doc.save(out)
    return str(out)


# A Hebrew-capable TrueType font so the PDF shows real Hebrew (reportlab's
# built-in fonts have no Hebrew glyphs — that's what made the export look
# garbled). First existing path wins; falls back to Helvetica if none is found.
_HEBREW_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\david.ttf",
    r"C:\Windows\Fonts\tahoma.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansHebrew-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansHebrew-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

_TEST_HE = {
    "MMSE": "מיני-מנטל (קוגניציה)", "AD8": "שאלון AD8", "PHQ2": "שאלון דיכאון PHQ-2",
    "FRAILTY": "שבירות", "BARTHEL": "תפקוד יומיומי", "TUG": "קום-ולך (שנ')",
    "STS5": "קימה מכיסא ×5 (שנ')", "GAIT4M": "מהירות הליכה", "GRIP": "כוח אחיזה",
    "MOOD": "מצב רוח",
}

# exercise `type` values that aren't in the activity-category labels
_EXERCISE_TYPE_HE = {
    "strength": "כוח", "aerobic": "אירובי", "balance": "שיווי משקל",
    "flexibility": "גמישות", "endurance": "סיבולת", "mobility": "ניידות",
    "breathing": "נשימה", "coordination": "קואורדינציה",
}


def _category_he(cat, labels_mod) -> str:
    label = labels_mod.category_label(cat)
    if label == (cat or "") and cat in _EXERCISE_TYPE_HE:
        return _EXERCISE_TYPE_HE[cat]
    return label


def _register_hebrew_font() -> str:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if "HE" in pdfmetrics.getRegisteredFontNames():
        return "HE"
    for path in _HEBREW_FONT_CANDIDATES:
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont("HE", path))
                return "HE"
            except Exception:
                continue
    return "Helvetica"


# ---------- PDF (general statistics only, Hebrew-shaped) ----------
def elder_summary_pdf(conn, elder_id: int, days_back: int, lang: str) -> str:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    )
    from ui import labels as _labels

    data = _summary_frame(conn, elder_id, days_back)
    elder = data["elder"]
    he = (lang == "he")
    font_name = _register_hebrew_font()

    def R(s):
        """Shape a logical-order string to visual order so RTL Hebrew reads
        correctly in reportlab (which does no bidi of its own)."""
        s = "" if s is None else str(s)
        if he:
            try:
                from bidi.algorithm import get_display
                return get_display(s)
            except Exception:
                return s
        return s

    out = _filename(elder, "pdf")
    doc = SimpleDocTemplate(str(out), pagesize=A4, rightMargin=28, leftMargin=28,
                            topMargin=32, bottomMargin=32)
    align = 2 if he else 0
    title_style = ParagraphStyle("title", fontName=font_name, fontSize=18,
                                 alignment=align, leading=22,
                                 textColor=colors.HexColor("#124437"))
    body = ParagraphStyle("body", fontName=font_name, fontSize=11,
                          alignment=align, leading=16)
    h2 = ParagraphStyle("h2", fontName=font_name, fontSize=13, alignment=align,
                        leading=18, spaceBefore=12, spaceAfter=4,
                        textColor=colors.HexColor("#155445"))

    def he_table(headers, rows):
        def order(cells):
            return list(reversed(cells)) if he else cells
        tdata = [order([R(h) for h in headers])]
        tdata += [order([R(c) for c in row]) for row in rows]
        tbl = Table(tdata, repeatRows=1, hAlign="RIGHT" if he else "LEFT")
        tbl.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), font_name),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#155445")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#CBD5CF")),
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, colors.HexColor("#F2F5F3")]),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        return tbl

    story = []
    story.append(Paragraph(R(f"{t('report_summary', lang)} — {elder['full_name']}"),
                           title_style))
    story.append(Spacer(1, 8))
    story.append(Paragraph(R(
        f"{t('birth_date', lang)}: {elder.get('birth_date') or '-'}   |   "
        f"{t('room_number', lang)}: {elder.get('room_number') or '-'}   |   "
        f"{t('report_period_days', lang)}: {days_back}"), body))

    # ---- general statistics ----
    story.append(Paragraph(R("נתונים כלליים" if he else "Summary"), h2))
    story.append(he_table(
        [("נתון" if he else "Metric"), ("ערך" if he else "Value")],
        [[t("items_scheduled", lang), str(data["total_items"])],
         [t("executed_total", lang), str(data["done_items"])],
         [t("completion_rate", lang), f"{data['completion_rate']:.1f}%"]]))

    # ---- participation by category (aggregated statistics, not every item) ----
    cat_rows = conn.execute("""
        SELECT COALESCE(ka.category, ke.type, 'general') AS cat,
               COUNT(*) AS sched,
               COALESCE(SUM(pi.executed), 0) AS done
        FROM plan_items pi JOIN daily_plans dp ON dp.id = pi.plan_id
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises ke ON ke.code = pi.activity_code
        WHERE dp.elder_id = ? AND dp.plan_date >= ?
          AND pi.activity_code NOT LIKE 'MEAL_%'
        GROUP BY cat ORDER BY sched DESC
    """, (elder_id, data["cutoff"])).fetchall()
    if cat_rows:
        story.append(Paragraph(R("השתתפות לפי קטגוריה" if he
                                 else "Participation by category"), h2))
        rows = []
        for r in cat_rows:
            sched, done = r["sched"], r["done"]
            pct = f"{(done / sched * 100):.0f}%" if sched else "—"
            rows.append([_category_he(r["cat"], _labels) if he else (r["cat"] or ""),
                         str(sched), str(done), pct])
        story.append(he_table(
            [("קטגוריה" if he else "Category"),
             (t("items_scheduled", lang)), (t("executed_total", lang)),
             (t("completion_rate", lang))], rows))

    # ---- latest measurements (statistics) ----
    meas = data["measurements"]
    if not meas.empty:
        story.append(Paragraph(R("מדדים אחרונים" if he else "Latest measurements"), h2))
        mrows = []
        for tc, grp in meas.groupby("test_code"):
            last = grp.sort_values("measurement_date").iloc[-1]
            val = last["score"]
            mx = last["max_score"]
            val_s = f"{val:g}" + (f" / {mx:g}" if pd.notna(mx) and mx else "")
            label = _TEST_HE.get(tc, tc) if he else tc
            mrows.append([label, val_s, str(last["measurement_date"])])
        story.append(he_table(
            [("מדד" if he else "Test"), ("ערך" if he else "Value"),
             ("תאריך" if he else "Date")], mrows))

    doc.build(story)
    return str(out)


# ---------- EXCEL ----------
def elder_summary_xlsx(conn, elder_id: int, days_back: int, lang: str) -> str:
    data = _summary_frame(conn, elder_id, days_back)
    elder = data["elder"]
    he = (lang == "he")
    out = _filename(elder, "xlsx")

    def L(he_text, en_text):
        return he_text if he else en_text

    summary_df = pd.DataFrame([{
        t("elder_name", lang): elder["full_name"],
        t("birth_date", lang): elder.get("birth_date"),
        t("room_number", lang): elder.get("room_number"),
        t("report_period_days", lang): days_back,
        t("items_scheduled", lang): data["total_items"],
        t("executed_total", lang): data["done_items"],
        t("completion_rate", lang): f"{data['completion_rate']:.1f}%",
    }])

    items = data["items"]
    items_df = None
    if not items.empty:
        items_df = pd.DataFrame({
            L("תאריך", "Date"): items["plan_date"].astype(str),
            L("משבצת", "Slot"): items["time_slot"].map(lambda s: _slot_label(s, he)),
            L("פעילות", "Activity"): items.apply(lambda r: _item_name(r, he), axis=1),
            L("קטגוריה", "Category"): items["category"].map(
                lambda c: _category_he(c, _labels_mod()) if he else (c or "")),
            L("משך (דק')", "Minutes"): items["duration_min"],
            L("בוצע", "Done"): items["executed"].map(
                lambda e: t("yes", lang) if e else t("no", lang)),
            L("הערת ביצוע", "Notes"): items.get(
                "execution_notes", pd.Series([""] * len(items))).fillna(""),
        })

    meas = data["measurements"]
    meas_df = None
    if not meas.empty:
        meas_df = pd.DataFrame({
            L("תאריך", "Date"): meas["measurement_date"].astype(str),
            L("מדד", "Test"): meas["test_code"].map(
                lambda tc: _TEST_HE.get(tc, tc) if he else tc),
            L("ציון", "Score"): meas.apply(
                lambda r: _score_str(r["score"], r["max_score"]), axis=1),
            L("הערות", "Notes"): meas["notes"].fillna(""),
        })

    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        summary_df.to_excel(xw, sheet_name=L("סיכום", "Summary"), index=False)
        if items_df is not None:
            items_df.to_excel(xw, sheet_name=L("פעילויות", "Plan Items"), index=False)
        if meas_df is not None:
            meas_df.to_excel(xw, sheet_name=L("מדדים", "Measurements"), index=False)
        for ws in xw.book.worksheets:
            if he:
                ws.sheet_view.rightToLeft = True
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col if c.value is not None),
                            default=10)
                ws.column_dimensions[col[0].column_letter].width = min(
                    max(width + 2, 12), 45)
    return str(out)


def _labels_mod():
    from ui import labels as _labels
    return _labels
