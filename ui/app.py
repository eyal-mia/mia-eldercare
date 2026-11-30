"""
ElderCare - Streamlit UI (user + manager).

Three persona views via sidebar:
- Caregiver: profile + daily + weekly plan + execution + measurements + import
- Manager:   org dashboard + reports
- Knowledge: knowledge banks viewer + refresh

Launch:  streamlit run ui/app.py
"""

from __future__ import annotations
from pathlib import Path
import sys
import datetime as dt
import html as _html
import json

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import streamlit as st
import pandas as pd

from data.schema import init_database, get_connection, refresh_knowledge_banks
from models.optimizer import (
    generate_plan_for_elder,
    generate_weekly_plan_for_elder,
    week_start_sunday,
)
import models.flags as _flags
import models.activity_options as _actopts
from ui.i18n import t, SUPPORTED, is_rtl
from ui import file_import
from ui import styling
from ui import permissions as perms
from ui import labels
from reports import export as report_export


# ---------------- bootstrap ----------------
# "expanded": the ONLY state that reliably keeps the sidebar in the DOM inside
# the Streamlit Cloud iframe (with "auto" the cloud drops the whole sidebar +
# its reopen control, stranding the nav). On phones the mobile CSS below turns
# it into a fixed right-side overlay so it never squeezes the content.
st.set_page_config(page_title="MIA", layout="wide", initial_sidebar_state="expanded")


@st.cache_resource(show_spinner=False)
def _init_database_once() -> bool:
    """Create tables and load the Excel knowledge banks ONCE per server process,
    not on every click (that reload took ~1s per interaction). The knowledge
    banks screen's "refresh from Excel" button still reloads them on demand,
    and a restart / redeploy reloads them too."""
    init_database()
    return True


_init_database_once()


def _ensure_demo_seeded() -> None:
    """On a fresh host (e.g. Streamlit Community Cloud) the database starts
    empty. Seed the demo residents + care goals + this-week plans once so the
    shared link is populated immediately. Guarded by an emptiness check, so it
    runs only on a cold start, never on ordinary reruns."""
    conn = get_connection()
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM elders WHERE active = 1"
        ).fetchone()[0]
    finally:
        conn.close()
    if n == 0:
        with st.spinner("טוען נתוני דמו (פעם ראשונה בלבד, עשוי לקחת עד דקה)..."):
            import seed_demo_elders
            seed_demo_elders.seed(verbose=False)


def _ensure_plans_current() -> None:
    """Keep the demo showing THIS week's plans without re-running the optimizer.

    The repo ships a pre-seeded database (so the hosted app loads instantly with
    no heavy first-run computation). Its plans are for one specific week; when
    real time moves past that week, shift every plan forward by whole weeks so it
    lands on the current Sun–Sat. This is a cheap SQL date update — day-of-week is
    preserved because the shift is always a multiple of 7 days."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT MAX(plan_date) FROM daily_plans").fetchone()
        maxd = row[0] if row else None
        if not maxd:
            return
        today = dt.date.today()
        cur_sun = today - dt.timedelta(days=(today.weekday() + 1) % 7)
        seeded_last = dt.date.fromisoformat(maxd)
        seeded_sun = seeded_last - dt.timedelta(
            days=(seeded_last.weekday() + 1) % 7)
        delta = (cur_sun - seeded_sun).days
        if delta > 0 and delta % 7 == 0:
            conn.execute(
                "UPDATE daily_plans SET plan_date = date(plan_date, ?)",
                (f"+{delta} days",),
            )
            conn.commit()
    except Exception:
        pass  # never block app load on this
    finally:
        conn.close()


def _ensure_demo_instructor() -> None:
    """Demo: make sure there is one activity instructor (מדריך/ת תעסוקה), so the
    role-based permissions can be shown. Runs once; never touches existing staff."""
    conn = get_connection()
    try:
        has = conn.execute(
            "SELECT COUNT(*) FROM org_staff WHERE role_key = 'instructor'"
        ).fetchone()[0]
        if has:
            return
        org = conn.execute(
            "SELECT organization_id, COUNT(*) FROM org_staff WHERE active = 1 "
            "GROUP BY organization_id ORDER BY 2 DESC LIMIT 1"
        ).fetchone()
        if not org:
            return
        conn.execute(
            "INSERT INTO org_staff (organization_id, role_key, role_label, name, "
            "phone, email, notes, sort_order, active) VALUES (?,?,?,?,?,?,?,?,1)",
            (org[0], "instructor", "מדריכת תעסוקה", "שירה אלון", "", "",
             "משתמשת לדוגמה להצגת הרשאות", 99),
        )
        conn.commit()
    finally:
        conn.close()


try:
    _ensure_demo_seeded()
    _ensure_plans_current()
    _ensure_demo_instructor()
except Exception as _seed_err:  # never let seeding block the app from loading
    st.warning(f"טעינת נתוני הדמו דילגה: {_seed_err}")


HEBREW_DAYS = ["day_sunday", "day_monday", "day_tuesday", "day_wednesday",
               "day_thursday", "day_friday", "day_saturday"]
HEBREW_MONTHS = ["", "ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
                 "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def hebrew_date(d: dt.date) -> str:
    return f"{d.day} {HEBREW_MONTHS[d.month]}"


def day_index_hebrew(d: dt.date) -> int:
    """0 = Sunday ... 6 = Saturday"""
    return (d.weekday() + 1) % 7


# ---------------- session state ----------------
if "lang" not in st.session_state:
    st.session_state.lang = "he"
if "elder_id" not in st.session_state:
    st.session_state.elder_id = None
if "view" not in st.session_state:
    st.session_state.view = "caregiver"
if "week_start" not in st.session_state:
    st.session_state.week_start = week_start_sunday(dt.date.today())


# Inject CSS at the TOP LEVEL (into the main document), NOT inside the sidebar.
# Injecting inside the sidebar meant the styles vanished whenever the sidebar
# collapsed/unmounted — which broke RTL and hid the menu.
LANG = st.session_state.lang
styling.inject(LANG)


def _esc(v) -> str:
    """Escape user-entered text before it goes into raw HTML."""
    return _html.escape(str(v if v is not None else ""), quote=True)


def _current_user() -> str:
    """Name of the currently 'logged-in' role-holder — used to attribute the
    plans / tracking that a staff member enters ('who entered what')."""
    return (st.session_state.get("current_user_name") or "").strip()


def _stamp_plan_author(conn, elder_id, plan_date_iso) -> None:
    """Record who generated/entered this day's plan (attribution)."""
    u = _current_user()
    if u:
        conn.execute(
            "UPDATE daily_plans SET generated_by=? WHERE elder_id=? AND plan_date=?",
            (u, elder_id, plan_date_iso),
        )
        conn.commit()


def _initials(name: str) -> str:
    parts = [p for p in (name or "").split()
             if p and p[0].isalpha() and not any(ch in p for ch in '״"\'.')]
    return "".join(p[0] for p in parts[:2]) or "?"


def _render_user_login() -> None:
    """Sidebar: choose which institution role-holder you are — like a user
    login. Whatever you then enter (plans, tracking) is attributed to you, and
    the role decides which screens and actions are available (ui/permissions)."""
    conn = get_connection()
    staff = conn.execute(
        "SELECT id, organization_id, role_key, role_label, name, phone, email, notes "
        "FROM org_staff WHERE active = 1 ORDER BY sort_order, id"
    ).fetchall()
    conn.close()

    st.markdown(f"<div class='sb-group'>{t('sb_staff_title', LANG)}</div>",
                unsafe_allow_html=True)
    if staff:
        ids = [s["id"] for s in staff]
        names = {s["id"]: f"{s['name']} · {s['role_label']}" for s in staff}
        if st.session_state.get("current_user_id") not in ids:
            st.session_state.current_user_id = ids[0]
        st.selectbox("מחובר/ת כ:", options=ids,
                     format_func=lambda i: names.get(i, "-"),
                     key="current_user_id")
        person = next(
            (s for s in staff if s["id"] == st.session_state.current_user_id), staff[0])
        st.session_state.current_user_name = person["name"]
        st.session_state.current_user_role = person["role_label"]
        st.session_state.current_user_profile = perms.profile_of(person["role_key"])
        prof = perms.PROFILES[st.session_state.current_user_profile]
        st.markdown(
            f"<div class='sb-user'>"
            f"<div class='sb-avatar' aria-hidden='true'>{_esc(_initials(person['name']))}</div>"
            f"<div class='sb-user-text'><div class='sb-user-name'>{_esc(person['name'])}</div>"
            f"<div class='sb-user-role'>{_esc(person['role_label'])}</div></div></div>"
            f"<div class='sb-perm' title='{_esc(prof['desc'])}'>"
            f"<span>{t('sb_permission', LANG)}:</span> <b>{_esc(prof['label'])}</b></div>",
            unsafe_allow_html=True,
        )
    else:
        st.session_state.current_user_name = ""
        st.session_state.current_user_profile = "director"
        st.caption("אין בעלי תפקידים — הוסף/י במסך ״בעלי תפקידים והרשאות״.")


def _render_add_resident() -> None:
    """Sidebar expander: add a new resident (same fields as before)."""
    conn = get_connection()
    has_elders = conn.execute(
        "SELECT COUNT(*) FROM elders WHERE active = 1").fetchone()[0]
    with st.expander("➕ " + t("add_elder", LANG), expanded=not has_elders):
        with st.form("add_elder_form"):
            name = st.text_input(t("elder_name", LANG))
            birth = st.date_input(
                t("birth_date", LANG),
                value=dt.date(1940, 1, 1),
                min_value=dt.date(1900, 1, 1),
                max_value=dt.date.today(),
            )
            gender = st.selectbox(
                t("gender", LANG),
                options=["female", "male"],
                format_func=lambda v: t(v, LANG),
            )
            room = st.text_input(t("room_number", LANG))
            national_id = st.text_input('מספר ת"ז')
            lang_pref = st.selectbox(
                t("primary_language", LANG),
                options=list(SUPPORTED.keys()),
                format_func=lambda c: SUPPORTED[c],
            )
            if st.form_submit_button(t("save", LANG), type="primary"):
                if name.strip():
                    cur = conn.cursor()
                    cur.execute(
                        "INSERT INTO elders (organization_id, full_name, birth_date, gender, room_number, primary_language, national_id) "
                        "VALUES ((SELECT id FROM organizations LIMIT 1), ?, ?, ?, ?, ?, ?)",
                        (name.strip(), birth.isoformat(), gender, room, lang_pref,
                         (national_id or "").strip()),
                    )
                    elder_id = cur.lastrowid
                    cur.execute(
                        "INSERT INTO elder_profile (elder_id) VALUES (?)",
                        (elder_id,),
                    )
                    conn.commit()
                    st.session_state.elder_id = elder_id
                    st.session_state.view = "caregiver"
                    st.toast(t("elder_added", LANG))
                    conn.close()
                    st.rerun()
    conn.close()


NAV_ICONS = {
    "flags": ":material/emoji_flags:",
    "caregiver": ":material/person:",
    "goals": ":material/flag:",
    "weekly": ":material/calendar_view_week:",
    "daily": ":material/today:",
    "tracking": ":material/task_alt:",
    "manager": ":material/monitoring:",
    "rules": ":material/rule:",
    "knowledge": ":material/menu_book:",
    "resources": ":material/hub:",
    "staff": ":material/badge:",
    "accessibility": ":material/accessibility_new:",
}
NAV_LABEL_KEYS = {
    "flags": "nav_flags",
    "caregiver": "nav_profile", "goals": "nav_goals", "weekly": "nav_weekly_plan",
    "daily": "nav_daily_plan", "tracking": "nav_tracking", "manager": "nav_admin",
    "rules": "nav_rules", "knowledge": "nav_knowledge", "resources": "nav_resources",
    "staff": "nav_staff", "accessibility": "nav_accessibility",
}


# ---------------- sidebar ----------------
with st.sidebar:
    st.markdown(
        '<div class="brand-logo">'
        '<span class="brand-mark" aria-hidden="true">M</span>'
        '<span><span class="logo-name">MIA</span>'
        '<span class="logo-tag">Maximizing of Independence &amp; Autonomy</span></span>'
        '</div>',
        unsafe_allow_html=True,
    )

    # logged-in staff user (role-holder) — attribution + permissions
    _render_user_login()

    # if the role cannot open the current screen, move to its first screen
    if not perms.can_view(st.session_state.view):
        st.session_state.view = perms.allowed_views()[0]

    def _nav_button(view_key: str):
        if not perms.can_view(view_key):
            return
        active = st.session_state.view == view_key
        if st.button(
            t(NAV_LABEL_KEYS[view_key], LANG),
            key=f"nav_{view_key}",
            icon=NAV_ICONS[view_key],
            width="stretch",
            type="primary" if active else "secondary",
        ):
            st.session_state.view = view_key
            st.rerun()

    # ----- condition-monitoring FLAGS dashboard (every role) -----
    st.markdown(f"<div class='sb-group'>{t('nav_group_dashboard', LANG)}</div>",
                unsafe_allow_html=True)
    _nav_button("flags")

    # ----- ELDER DATA: resident switcher + the resident's screens -----
    st.markdown(f"<div class='sb-group'>{t('nav_group_elder', LANG)}</div>",
                unsafe_allow_html=True)

    # This is the single, app-wide "current resident" control. It stays in sync
    # with st.session_state.elder_id even when other views change it (e.g. the
    # manager directory click-through), via a shadow value that detects external
    # changes — so we never clobber the user's dropdown pick and never ignore an
    # external switch.
    _sc = get_connection()
    _sb_elders = _sc.execute(
        "SELECT id, full_name FROM elders WHERE active = 1 ORDER BY full_name"
    ).fetchall()
    _sc.close()
    if _sb_elders:
        _sb_ids = [e["id"] for e in _sb_elders]
        _sb_names = {e["id"]: e["full_name"] for e in _sb_elders}
        st.session_state._elder_ids = _sb_ids

        # sync the picker from elder_id ONLY when elder_id was changed elsewhere
        if (st.session_state.elder_id != st.session_state.get("_elder_id_shadow")
                and st.session_state.elder_id in _sb_ids):
            st.session_state.nav_elder_pick = st.session_state.elder_id
        if st.session_state.get("nav_elder_pick") not in _sb_ids:
            st.session_state.nav_elder_pick = (
                st.session_state.elder_id
                if st.session_state.elder_id in _sb_ids else _sb_ids[0]
            )

        def _shift_resident(delta: int):
            ids = st.session_state.get("_elder_ids", [])
            if not ids:
                return
            i = ids.index(st.session_state.nav_elder_pick)
            st.session_state.nav_elder_pick = ids[min(max(i + delta, 0), len(ids) - 1)]

        st.selectbox(
            t("current_resident", LANG),
            options=_sb_ids,
            format_func=lambda i: _sb_names.get(i, "-"),
            key="nav_elder_pick",
        )
        _cur_i = _sb_ids.index(st.session_state.nav_elder_pick)
        _pick = st.columns(2)
        _pick[0].button(t("prev_short", LANG), key="sb_prev_res", width="stretch",
                        icon=":material/chevron_right:",
                        disabled=_cur_i == 0, on_click=_shift_resident, args=(-1,),
                        help=t("prev_resident", LANG))
        _pick[1].button(t("next_short", LANG), key="sb_next_res", width="stretch",
                        icon=":material/chevron_left:",
                        disabled=_cur_i >= len(_sb_ids) - 1,
                        on_click=_shift_resident, args=(1,),
                        help=t("next_resident", LANG))
        # commit the pick as the app-wide current resident
        st.session_state.elder_id = st.session_state.nav_elder_pick
        st.session_state._elder_id_shadow = st.session_state.elder_id

    for _vk in ("caregiver", "goals", "weekly", "daily", "tracking"):
        _nav_button(_vk)
    if perms.can("edit_resident"):
        _render_add_resident()

    # ----- GENERAL (institution-wide) DATA -----
    if any(perms.can_view(v)
           for v in ("manager", "rules", "knowledge", "resources", "staff")):
        st.markdown(f"<div class='sb-group'>{t('nav_group_general', LANG)}</div>",
                    unsafe_allow_html=True)
    for _vk in ("manager", "rules", "knowledge", "resources", "staff"):
        _nav_button(_vk)

    st.markdown("<div class='sb-sep'></div>", unsafe_allow_html=True)
    _nav_button("accessibility")
    st.selectbox(
        "Language / שפה",
        options=list(SUPPORTED.keys()),
        format_func=lambda c: SUPPORTED[c],
        key="lang",
    )
    LANG = st.session_state.lang


# ---------------- helpers ----------------
def _list_elders(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, full_name, room_number, primary_language, active "
        "FROM elders WHERE active = 1 ORDER BY full_name"
    ).fetchall()
    return [dict(r) for r in rows]


def _label_map(rows, name_field: str, with_code: bool = False) -> dict:
    """code -> display label, built once per widget (a linear search per option
    made the 2,288-activity picker slow)."""
    out = {}
    for r in rows:
        name = r[name_field] or r["code"]
        out[r["code"]] = f"{name} ({r['code']})" if with_code else f"{name}"
    return out


def _bilingual_label_map(rows, name_field: str) -> dict:
    """code -> 'Hebrew · Latin' label so the foreign/Latin drug and disease
    names are visible and searchable in the picker even in Hebrew mode."""
    out = {}
    for r in rows:
        primary = r[name_field] or r["code"]
        try:
            other = r["name_en"] if name_field == "name_he" else r["name_he"]
        except (KeyError, IndexError):
            other = None
        if other and other.strip() and other.strip() != str(primary).strip():
            out[r["code"]] = f"{primary} · {other}"
        else:
            out[r["code"]] = f"{primary}"
    return out


def _split(csv: str | None) -> list[str]:
    if not csv:
        return []
    return [p.strip() for p in csv.replace(",", ";").split(";") if p.strip()]


def _join(items: list[str]) -> str:
    return ";".join(items)


def _get_or_create_plan(conn, elder_id: int, plan_date_iso: str) -> int:
    """Return the daily_plans.id for (elder_id, plan_date), creating a blank
    one if it doesn't exist yet. Lets manual additions land in a date that
    hasn't been auto-generated."""
    row = conn.execute(
        "SELECT id FROM daily_plans WHERE elder_id = ? AND plan_date = ?",
        (elder_id, plan_date_iso),
    ).fetchone()
    if row:
        return row["id"]
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO daily_plans (elder_id, plan_date, optimizer_version, objective_score) "
        "VALUES (?, ?, ?, ?)",
        (elder_id, plan_date_iso, "manual", 0.0),
    )
    conn.commit()
    return cur.lastrowid


def _add_item_to_plan(conn, elder_id: int, plan_date_iso: str,
                      activity_code: str, time_slot: str,
                      start_time: str, duration_min: int,
                      rationale: str) -> bool:
    """Insert a plan_item. Returns False if the same code is already in the
    plan for that date (to avoid duplicates)."""
    plan_id = _get_or_create_plan(conn, elder_id, plan_date_iso)
    existing = conn.execute(
        "SELECT id FROM plan_items WHERE plan_id = ? AND activity_code = ?",
        (plan_id, activity_code),
    ).fetchone()
    if existing:
        return False
    conn.execute(
        "INSERT INTO plan_items "
        "(plan_id, time_slot, start_time, activity_code, duration_min, rationale) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (plan_id, time_slot, start_time, activity_code, duration_min, rationale),
    )
    conn.commit()
    return True


def _infer_slot_from_time(hhmm: str) -> str:
    try:
        h = int(hhmm.split(":")[0])
    except Exception:
        return "morning"
    if h < 12:
        return "morning"
    if h < 15:
        return "noon"
    if h < 18:
        return "afternoon"
    return "evening"


# =====================================================================
# SHARED: current-resident resolution + banner for the resident sub-views
# =====================================================================
def _current_elder_id(conn) -> int | None:
    """The app-wide selected resident (set by the sidebar switcher). Falls back
    to the first active resident so sub-views always have someone to show."""
    eid = st.session_state.get("elder_id")
    row = conn.execute(
        "SELECT id FROM elders WHERE id = ? AND active = 1", (eid,)
    ).fetchone() if eid else None
    if not row:
        row = conn.execute(
            "SELECT id FROM elders WHERE active = 1 ORDER BY full_name LIMIT 1"
        ).fetchone()
        if row:
            st.session_state.elder_id = row["id"]
    return row["id"] if row else None


def _resident_banner(conn, elder_id, LANG) -> None:
    """Compact banner naming the resident these sub-view figures belong to.
    Keeps every sub-screen in sync with the sidebar resident switcher."""
    row = conn.execute(
        "SELECT full_name, room_number FROM elders WHERE id = ?", (elder_id,)
    ).fetchone()
    if not row:
        return
    room = row["room_number"] or "-"
    st.markdown(
        f"<div class='resident-banner'>"
        f"<span class='rb-avatar' aria-hidden='true'>{_esc(_initials(row['full_name']))}</span>"
        f"<b>{_esc(row['full_name'])}</b>"
        f"<span class='rb-room'>{t('room_number', LANG)} {_esc(room)}</span>"
        f"<span class='rb-hint'>{t('current_resident', LANG)}</span></div>",
        unsafe_allow_html=True,
    )


CHART_PAIR = ["#A9CDBD", "#1D6A56"]   # scheduled (light) / done (brand)
CHART_ONE = "#1D6A56"

PAGE_ICONS = {
    "flags": "emoji_flags",
    "caregiver": "person", "goals": "flag", "weekly": "calendar_view_week",
    "daily": "today", "tracking": "task_alt", "manager": "monitoring",
    "rules": "rule", "knowledge": "menu_book", "resources": "hub", "staff": "badge",
    "accessibility": "accessibility_new",
}


def _page_header(view_key: str, title: str, subtitle: str | None = None) -> None:
    """Uniform page title: icon tile + title + one-line description."""
    icon = PAGE_ICONS.get(view_key, "dashboard")
    sub = f"<p>{_esc(subtitle)}</p>" if subtitle and not subtitle.startswith("ph_") else ""
    st.markdown(
        f"<div class='page-head'><span class='ph-icon' aria-hidden='true'>{icon}</span>"
        f"<div class='ph-text'><h1>{_esc(title)}</h1>{sub}</div></div>",
        unsafe_allow_html=True,
    )


# =====================================================================
# CAREGIVER VIEW
# =====================================================================
def view_caregiver(LANG: str):
    conn = get_connection()
    elders = _list_elders(conn)
    _page_header("caregiver", t("nav_profile", LANG), t("ph_caregiver", LANG))

    if not elders:
        st.info(t("no_elder_selected", LANG))
        conn.close()
        return

    elder_id = _current_elder_id(conn)
    elder = conn.execute("SELECT * FROM elders WHERE id = ?", (elder_id,)).fetchone()
    profile = conn.execute("SELECT * FROM elder_profile WHERE elder_id = ?", (elder_id,)).fetchone()

    # ---- ORGANIZATION (institution) details FIRST, then the resident box ----
    org = conn.execute("""
        SELECT o.* FROM organizations o
        JOIN elders e ON e.organization_id = o.id
        WHERE e.id = ?
    """, (elder_id,)).fetchone()
    if org:
        def _g(key):
            try:
                v = org[key]
                return v if v else ""
            except (KeyError, IndexError):
                return ""
        org_emoji = _g("logo_emoji") or "🏥"
        org_name = _g("name")
        org_addr = _g("address")
        org_city = _g("city")
        org_phone = _g("phone")
        org_email = _g("email")
        org_contact = _g("contact_person")
        org_manager = _g("manager_name")
        org_desc = _g("description")
        addr_full = ", ".join(p for p in (org_addr, org_city) if p)
        # rules come from the Word file (global rules bank), with DB rules as fallback
        try:
            from models import rules_doc as _rd
            org_rules = "\n".join(_rd.read_rules())
        except Exception:
            org_rules = _g("institution_rules")
        # The person shown in the header = whoever is currently logged in
        _cur_u = _current_user()
        _cur_role = (st.session_state.get("current_user_role") or "").strip()
        if _cur_u:
            _who = _cur_u + (f" · {_cur_role}" if _cur_role else "")
            contact_html = (f'<span class="org-chip">👤 משתמש/ת מחובר/ת: '
                            f'{_esc(_who)}</span>')
        elif org_contact:
            contact_html = f'<span class="org-chip">👤 {_esc(org_contact)}</span>'
        else:
            contact_html = ''
        st.markdown(
            f"""
            <div class="org-banner">
              <div class="org-banner-top">
                <span class="org-banner-name">{_esc(org_emoji)} {_esc(org_name)}</span>
                {f'<span class="org-banner-manager">👔 {_esc(org_manager)}</span>' if org_manager else ''}
              </div>
              <div class="org-banner-row">
                {f'<span class="org-chip">📍 {_esc(addr_full)}</span>' if addr_full else ''}
                {f'<span class="org-chip">📞 <span class="ltr-text">{_esc(org_phone)}</span></span>' if org_phone else ''}
                {f'<span class="org-chip">✉️ <span class="ltr-text">{_esc(org_email)}</span></span>' if org_email else ''}
                {contact_html}
              </div>
              {f'<div class="org-banner-desc">{_esc(org_desc)}</div>' if org_desc else ''}
            </div>
            """,
            unsafe_allow_html=True,
        )
        if org_rules and org_rules.strip():
            rules_lines = [ln.strip() for ln in org_rules.split("\n") if ln.strip()]
            with st.expander(f"📋 כללי המוסד ({len(rules_lines)})", expanded=False):
                for ln in rules_lines:
                    st.markdown(f"• {ln}")

    # ---- RESIDENT card (name + ת"ז + room), AFTER the institution details ----
    age = ""
    if elder["birth_date"]:
        try:
            _bd = dt.date.fromisoformat(elder["birth_date"])
            age = f"{(dt.date.today() - _bd).days // 365} שנים"
        except Exception:
            pass
    _nid = elder["national_id"] if "national_id" in elder.keys() and elder["national_id"] else ""
    _meta = [f"{t('room_number', LANG)} {_esc(elder['room_number'] or '-')}"]
    if _nid and perms.can("view_sensitive"):
        _meta.append('🪪 ת"ז ' + _esc(_nid))
    if age:
        _meta.append(age)
    _meta.append(_esc(t(elder['gender'] or 'other', LANG)))
    _meta.append(_esc(SUPPORTED.get(elder['primary_language'], '-')))
    # flag marker next to the name when this resident has an active (visible) flag
    _fvis = _flags.visible_colors(st.session_state.get("current_user_profile", "director"))
    _efl = [fr for fr in _flags.flags_for_elder(conn, elder_id)
            if fr["flag_color"] in _fvis]
    _flagmark = ""
    if _efl:
        _topfl = max(_efl, key=lambda fr: fr["severity"])
        _flagmark = (f"<span class='name-flag'>{styling.flag_html(_topfl['flag_color'])}"
                     f"</span>")
    st.markdown(
        f"""<div class="eldercare-header">
        <div class="eh-avatar" aria-hidden="true">{_esc(_initials(elder['full_name']))}</div>
        <div class="eh-body"><h2>{_esc(elder['full_name'])}{_flagmark}</h2>
        <div class="subtitle">{''.join(f'<span class="eh-chip">{m}</span>' for m in _meta)}</div>
        </div></div>""",
        unsafe_allow_html=True,
    )

    # condition-monitoring flags — shown BELOW the institution + resident details
    render_elder_flags_banner(conn, elder_id, LANG)

    # ---- participation summary (overall activity participation data) ----
    _pc = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    _prow = conn.execute("""
        SELECT COUNT(*) AS sched,
               COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END),0) AS done,
               COALESCE(SUM(CASE WHEN pi.executed=0 AND pi.skipped_reason IS NOT NULL
                             THEN 1 ELSE 0 END),0) AS skipped,
               AVG(pi.instructor_rating) AS avg_rating
        FROM plan_items pi JOIN daily_plans dp ON dp.id = pi.plan_id
        WHERE dp.elder_id = ? AND dp.plan_date >= ?
          AND pi.activity_code NOT LIKE 'MEAL_%'
    """, (elder_id, _pc)).fetchone()
    st.markdown(f"<div class='section-label'>📊 {t('participation_title', LANG)} (30 יום)</div>",
                unsafe_allow_html=True)
    sched = _prow["sched"] or 0
    pcols = st.columns(4)
    pcols[0].metric(t("tracking_summary_done", LANG), _prow["done"] or 0)
    pcols[1].metric(t("tracking_summary_skipped", LANG), _prow["skipped"] or 0)
    pcols[2].metric(t("completion_rate", LANG),
                    f"{((_prow['done'] or 0)/sched*100) if sched else 0:.0f}%")
    pcols[3].metric("⭐ " + t("instructor_review_title", LANG),
                    f"{_prow['avg_rating']:.1f}" if _prow["avg_rating"] else "—")
    with st.expander(f"📊 {t('participation_by_category', LANG)}", expanded=False):
        catrows = conn.execute("""
            SELECT CASE
                     WHEN ka.code IS NOT NULL THEN ka.category
                     WHEN ke.code IS NOT NULL THEN 'sport'
                     WHEN ep.id IS NOT NULL THEN 'external'
                     WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                     WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                     ELSE 'general' END AS cat,
                   COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END),0) AS done
            FROM plan_items pi JOIN daily_plans dp ON dp.id = pi.plan_id
            LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
            LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
            LEFT JOIN external_programs ep ON ('EXT_'||ep.id)=pi.activity_code
            WHERE dp.elder_id = ? AND dp.plan_date >= ?
              AND pi.activity_code NOT LIKE 'MEAL_%'
            GROUP BY cat ORDER BY total DESC
        """, (elder_id, _pc)).fetchall()
        if catrows:
            catmap = {"sport": "🏃 ספורט", "physical": "💪 פיזית",
                      "cognitive": "🧠 קוגניטיבית", "social": "👥 חברתית",
                      "mental": "🌿 נפשית", "external": "🏛️ חיצונית",
                      "holiday": "🎉 חג", "general": "📌 כללי"}
            dfp = pd.DataFrame([{
                "קטגוריה": catmap.get(r["cat"], r["cat"]),
                "מתוזמן": r["total"], "בוצע": r["done"],
            } for r in catrows])
            st.bar_chart(dfp.set_index("קטגוריה")[["מתוזמן", "בוצע"]], color=CHART_PAIR, height=260)
        else:
            st.caption("אין עדיין נתוני השתתפות.")

    # The resident file is split into tabs by domain. The four profile tabs
    # (medical, social, living, preferences) are ONE record: each tab has a save
    # button and every button saves the whole profile, exactly as before.
    tabs = st.tabs([
        "🩺 " + t("tab_medical", LANG),
        "👨‍👩‍👧 " + t("tab_social_family", LANG),
        "🕊️ " + t("tab_short_culture", LANG),
        "🏠 " + t("tab_living_meals", LANG),
        "⭐ " + t("tab_prefs_weights", LANG),
        "📈 " + t("tab_short_tests", LANG),
        "🏛️ " + t("tab_short_external", LANG),
        "📥 " + t("tab_short_import", LANG),
    ])

    kb = _profile_kb(conn)
    saves = []
    with tabs[0]:
        v_med = _profile_section_medical(kb, profile, LANG)
        saves.append(_profile_save_button("med", LANG))
    with tabs[1]:
        v_soc = _profile_section_social(kb, profile, LANG)
        saves.append(_profile_save_button("soc", LANG))
        st.markdown(f"<div class='section-label'>👨‍👩‍👧 {t('family_contacts', LANG)}</div>",
                    unsafe_allow_html=True)
        _render_family_tab(conn, elder_id, LANG)
    with tabs[2]:
        _render_culture_tab(conn, elder_id, profile, LANG)
    with tabs[3]:
        v_liv = _profile_section_living(elder_id, profile, LANG)
        saves.append(_profile_save_button("liv", LANG))
    with tabs[4]:
        v_pref = _profile_section_prefs(kb, elder_id, profile, LANG)
        saves.append(_profile_save_button("pref", LANG))
    with tabs[5]:
        _render_measurements_tab(conn, elder_id, LANG)
    with tabs[6]:
        _render_external_tab(conn, elder_id, LANG)
    with tabs[7]:
        _render_import_tab(conn, elder_id, LANG)

    if any(saves):
        _save_profile(conn, elder_id, {**v_med, **v_soc, **v_liv, **v_pref})
        st.toast(t("profile_saved", LANG), icon="✅")

    conn.close()


# ---------- PROFILE TABS (one profile record, split by domain) ----------
_DIM_TO_FIELD = {
    "nursing": "nursing_codes",
    "cognitive": "cognitive_codes",
    "mental": "mental_codes",
    "social": "social_codes",
    "family": "family_codes",
    # cultural codes are managed in the dedicated Culture & Religion tab
}


def _profile_kb(conn) -> dict:
    conditions = conn.execute(
        "SELECT code, name_he, name_en, dimension FROM kb_conditions ORDER BY dimension, name_he"
    ).fetchall()
    cond_by_dim = {}
    for r in conditions:
        cond_by_dim.setdefault(r["dimension"], []).append(r)
    return {
        "diseases": conn.execute("SELECT code, name_he, name_en FROM kb_diseases ORDER BY name_he").fetchall(),
        "meds": conn.execute("SELECT code, name_he, name_en FROM kb_medications ORDER BY name_he").fetchall(),
        "cond_by_dim": cond_by_dim,
        "activities": conn.execute("SELECT code, name_he, name_en, category FROM kb_activities ORDER BY category, name_he").fetchall(),
    }


def _profile_save_button(tag: str, LANG) -> bool:
    return st.button("💾 " + t("save", LANG), type="primary", key=f"profile_save_{tag}",
                     disabled=not perms.can("edit_resident"),
                     help=perms.help_if_denied("edit_resident"))


def _pget_row(profile, key, default=None):
    if not profile:
        return default
    try:
        return profile[key]
    except (KeyError, IndexError):
        return default


def _condition_selects(kb, profile, LANG, dims) -> dict:
    name_field = "name_he" if LANG == "he" else "name_en"
    cond_by_dim = kb["cond_by_dim"]
    out = {}
    vis = [d for d in dims if d in cond_by_dim]
    cols = st.columns(2)
    for i, dim in enumerate(vis):
        rows = cond_by_dim[dim]
        with cols[i % 2]:
            current = _split(_pget_row(profile, _DIM_TO_FIELD[dim]))
            label_key = f"dim_{dim}"
            label = t(label_key, LANG) if t(label_key, LANG) != label_key else dim
            out[dim] = st.multiselect(
                label,
                options=[r["code"] for r in rows],
                format_func=lambda c, m=_label_map(rows, name_field): m.get(c, c),
                default=current,
            )
    return out


def _profile_section_medical(kb, profile, LANG) -> dict:
    name_field = "name_he" if LANG == "he" else "name_en"
    diseases, meds = kb["diseases"], kb["meds"]
    st.markdown(f"#### 🏥 {t('diseases_codes', LANG)} / 💊 {t('medications_codes', LANG)}")
    cc = st.columns(2)
    with cc[0]:
        sel_diseases = st.multiselect(
            t("diseases_codes", LANG),
            options=[r["code"] for r in diseases],
            format_func=lambda c, m=_bilingual_label_map(diseases, name_field): m.get(c, c),
            default=_split(profile["medical_codes"]) if profile else [],
        )
    with cc[1]:
        sel_meds = st.multiselect(
            t("medications_codes", LANG),
            options=[r["code"] for r in meds],
            format_func=lambda c, m=_bilingual_label_map(meds, name_field): m.get(c, c),
            default=_split(profile["medication_codes"]) if profile else [],
        )
    st.markdown(f"#### 🧩 {t('conditions_codes', LANG)}")
    by_dim = _condition_selects(kb, profile, LANG, ["nursing", "cognitive", "mental"])
    return {"medical_codes": sel_diseases, "medication_codes": sel_meds, "dims": by_dim}


def _profile_section_social(kb, profile, LANG) -> dict:
    st.markdown(f"#### 👥 {t('dim_social', LANG)} / {t('dim_family', LANG)}")
    by_dim = _condition_selects(kb, profile, LANG, ["social", "family"])
    return {"dims_social": by_dim}


def _profile_section_living(elder_id, profile, LANG) -> dict:
    # ---------- LIVING ENVIRONMENT (= demographic dimension) ----------
    st.markdown(f"#### 🏠 {t('dim_demographic', LANG)} — {t('living_section', LANG)}")
    st.caption(t("living_help", LANG))

    def _pget(key, default=None):
        return _pget_row(profile, key, default)

    lcols = st.columns(4)
    arrangement_opts = ["home_alone", "home_family", "assisted_living",
                        "nursing_home", "day_center"]
    current_arr = _pget("living_arrangement") or "assisted_living"
    if current_arr not in arrangement_opts:
        current_arr = "assisted_living"
    living_arrangement = lcols[0].selectbox(
        t("living_arrangement", LANG),
        options=arrangement_opts,
        index=arrangement_opts.index(current_arr),
        format_func=lambda v: t(f"living_{v}", LANG)
                              if t(f"living_{v}", LANG) != f"living_{v}" else v,
    )
    residence_floor = lcols[1].number_input(
        t("residence_floor", LANG),
        min_value=0, max_value=40,
        value=int(_pget("residence_floor", 0) or 0),
        step=1,
    )
    has_elevator = lcols[2].checkbox(
        t("has_elevator", LANG),
        value=bool(int(_pget("has_elevator", 1) or 0)),
    )
    outdoor_opts = ["full", "limited", "none"]
    current_out = _pget("outdoor_accessibility") or "full"
    if current_out not in outdoor_opts:
        current_out = "full"
    outdoor_accessibility = lcols[3].selectbox(
        t("outdoor_accessibility", LANG),
        options=outdoor_opts,
        index=outdoor_opts.index(current_out),
        format_func=lambda v: t(f"outdoor_{v}", LANG)
                              if t(f"outdoor_{v}", LANG) != f"outdoor_{v}" else v,
    )

    if residence_floor > 2 and not has_elevator and outdoor_accessibility != "none":
        st.warning("⚠️ קומה גבוהה ללא מעלית - האופטימייזר יחסום פעילויות חוץ אוטומטית")
    if outdoor_accessibility == "none":
        st.info("ℹ️ אין נגישות לחוץ - פעילויות בחוץ (טיולים, חצר) ייחסמו")

    # ---------- MEAL TIMES (auto-blocked in the plan) ----------
    st.markdown(f"#### 🍽️ {t('meals_section', LANG)}")
    st.caption(t("meals_help", LANG))

    def _parse_time(s, fallback):
        try:
            h, m = map(int, str(s).split(":"))
            return dt.time(hour=h, minute=m)
        except Exception:
            return fallback

    meals = {}
    bcols = st.columns(3)
    for col, (key, icon, label, dflt) in zip(bcols, [
        ("breakfast", "🌅", "meal_breakfast", dt.time(8, 0)),
        ("lunch", "☀️", "meal_lunch", dt.time(12, 0)),
        ("dinner", "🌙", "meal_dinner", dt.time(18, 0)),
    ]):
        with col:
            st.markdown(f"**{icon} {t(label, LANG)}**")
            meals[f"{key}_time"] = st.time_input(
                t("meal_time", LANG),
                value=_parse_time(_pget(f"{key}_time"), dflt),
                key=f"meal_{key[0]}_t_{elder_id}",
            )
            meals[f"{key}_duration"] = st.number_input(
                t("meal_duration", LANG),
                min_value=10, max_value=120,
                value=int(_pget(f"{key}_duration", 60) or 60),
                step=5,
                key=f"meal_{key[0]}_d_{elder_id}",
            )
    return {
        "living_arrangement": living_arrangement,
        "residence_floor": int(residence_floor),
        "has_elevator": int(bool(has_elevator)),
        "outdoor_accessibility": outdoor_accessibility,
        **meals,
    }


def _profile_section_prefs(kb, elder_id, profile, LANG) -> dict:
    name_field = "name_he" if LANG == "he" else "name_en"
    activities = kb["activities"]
    st.markdown(f"#### ⚖️ {t('weights_section', LANG)}")
    st.caption(t("weights_help", LANG))

    def _safe_weight(p, key, fallback=5.0):
        v = _pget_row(p, key, None)
        if v is None:
            return float(fallback)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return float(fallback)
        return max(1.0, min(10.0, v))

    # 5 discrete levels — easier than a slider, very clear semantics
    WEIGHT_LEVELS = [
        (1.0,  "1 · " + t("weight_level_minimal", LANG)),
        (3.0,  "3 · " + t("weight_level_low", LANG)),
        (5.0,  "5 · " + t("weight_level_medium", LANG)),
        (7.0,  "7 · " + t("weight_level_high", LANG)),
        (10.0, "10 · " + t("weight_level_critical", LANG)),
    ]

    def _closest_level_idx(value: float) -> int:
        return min(range(len(WEIGHT_LEVELS)),
                   key=lambda i: abs(WEIGHT_LEVELS[i][0] - value))

    weight_fields = [
        ("weight_medical", "dim_medical"),
        ("weight_medication", "dim_medication"),
        ("weight_nursing", "dim_nursing"),
        ("weight_cognitive", "dim_cognitive"),
        ("weight_mental", "dim_mental"),
        ("weight_social", "dim_social"),
        ("weight_family", "dim_family"),
        ("weight_demographic", "dim_demographic"),
        ("weight_cultural", "dim_cultural"),
    ]

    wcols = st.columns(3)
    weight_values = {}
    for i, (field, label) in enumerate(weight_fields):
        with wcols[i % 3]:
            current = _safe_weight(profile, field, 5.0)
            chosen_idx = st.selectbox(
                t(label, LANG),
                options=list(range(len(WEIGHT_LEVELS))),
                format_func=lambda i: WEIGHT_LEVELS[i][1],
                index=_closest_level_idx(current),
                key=f"sel_{field}_{elder_id}",   # per-elder key so switching elder
                                                  # rebinds to that elder's value
            )
            weight_values[field] = WEIGHT_LEVELS[chosen_idx][0]

    # preference weight — separate row
    pref_current = _safe_weight(profile, "weight_preference", 6.0)
    pref_idx = st.selectbox(
        t("dim_preference", LANG),
        options=list(range(len(WEIGHT_LEVELS))),
        format_func=lambda i: WEIGHT_LEVELS[i][1],
        index=_closest_level_idx(pref_current),
        key=f"sel_weight_preference_{elder_id}",
    )
    weight_values["weight_preference"] = WEIGHT_LEVELS[pref_idx][0]

    st.markdown(f"#### 🎯 {t('capability_level', LANG)} & {t('preferences_categories', LANG)}")
    st.caption(t("capability_help", LANG))
    cap_default = 3
    try:
        _cv = _pget_row(profile, "capability_level")
        if _cv is not None:
            cap_default = max(1, min(5, int(_cv)))
    except (TypeError, ValueError):
        cap_default = 3
    CAP_LEVELS = [
        (1, "1 · " + t("cap_level_full_dep", LANG)),
        (2, "2 · " + t("cap_level_high_dep", LANG)),
        (3, "3 · " + t("cap_level_mid_dep", LANG)),
        (4, "4 · " + t("cap_level_mostly_indep", LANG)),
        (5, "5 · " + t("cap_level_full_indep", LANG)),
    ]
    cap_idx = st.selectbox(
        t("capability_level", LANG),
        options=list(range(len(CAP_LEVELS))),
        format_func=lambda i: CAP_LEVELS[i][1],
        index=cap_default - 1,
        key=f"sel_capability_{elder_id}",
    )
    cap = CAP_LEVELS[cap_idx][0]

    cat_options = sorted({r["category"] for r in activities})
    cc2 = st.columns(2)
    with cc2[0]:
        pref_cats = st.multiselect(
            t("preferences_categories", LANG),
            options=cat_options,
            format_func=lambda c: t(f"cat_{c}", LANG) if t(f"cat_{c}", LANG) != f"cat_{c}" else c,
            default=_split(profile["preferences_categories"]) if profile else [],
        )
    with cc2[1]:
        slot_opts = ["morning", "noon", "afternoon", "evening"]
        pref_slots = st.multiselect(
            t("preferences_time_slots", LANG),
            options=slot_opts,
            format_func=lambda s: t(f"time_{s}", LANG),
            default=_split(profile["preferences_time_slots"]) if profile else [],
        )

    # backward compat: profile column may be either new (preferred) or old (avoid).
    if profile:
        _pkeys = profile.keys()
        if "preferred_activity_codes" in _pkeys:
            _preferred_default = _split(profile["preferred_activity_codes"])
        elif "avoid_activity_codes" in _pkeys:
            _preferred_default = _split(profile["avoid_activity_codes"])
        else:
            _preferred_default = []
    else:
        _preferred_default = []

    st.markdown(f"#### ⭐ {t('preferred_activities', LANG)}")
    st.caption(t("preferred_activities_help", LANG))
    preferred = st.multiselect(
        t("preferred_activities", LANG),
        options=[r["code"] for r in activities],
        format_func=lambda c, m=_label_map(activities, name_field): m.get(c, c),
        default=_preferred_default,
        label_visibility="collapsed",
    )
    return {"weights": weight_values, "capability_level": cap,
            "preferences_categories": pref_cats, "preferences_time_slots": pref_slots,
            "preferred_activity_codes": preferred}


def _save_profile(conn, elder_id, v: dict) -> None:
    """Save the whole profile record (same columns as the original single
    save button)."""
    dims = {**v.get("dims", {}), **v.get("dims_social", {})}
    w = v["weights"]
    cur = conn.cursor()
    cur.execute("""
        UPDATE elder_profile SET
          medical_codes = ?, medication_codes = ?,
          nursing_codes = ?, cognitive_codes = ?, mental_codes = ?,
          social_codes = ?, family_codes = ?,
          preferences_categories = ?, preferences_time_slots = ?,
          preferred_activity_codes = ?,
          weight_medical = ?, weight_medication = ?, weight_nursing = ?,
          weight_cognitive = ?, weight_mental = ?, weight_social = ?,
          weight_family = ?, weight_demographic = ?, weight_cultural = ?,
          weight_preference = ?,
          capability_level = ?,
          living_arrangement = ?, residence_floor = ?,
          has_elevator = ?, outdoor_accessibility = ?,
          breakfast_time = ?, breakfast_duration = ?,
          lunch_time = ?, lunch_duration = ?,
          dinner_time = ?, dinner_duration = ?,
          updated_at = CURRENT_TIMESTAMP
        WHERE elder_id = ?
    """, (
        _join(v["medical_codes"]), _join(v["medication_codes"]),
        _join(dims.get("nursing", [])),
        _join(dims.get("cognitive", [])),
        _join(dims.get("mental", [])),
        _join(dims.get("social", [])),
        _join(dims.get("family", [])),
        _join(v["preferences_categories"]), _join(v["preferences_time_slots"]),
        _join(v["preferred_activity_codes"]),
        w["weight_medical"], w["weight_medication"],
        w["weight_nursing"], w["weight_cognitive"],
        w["weight_mental"], w["weight_social"],
        w["weight_family"], w["weight_demographic"],
        w["weight_cultural"],
        w["weight_preference"],
        v["capability_level"],
        v["living_arrangement"], v["residence_floor"],
        v["has_elevator"], v["outdoor_accessibility"],
        v["breakfast_time"].strftime("%H:%M"), int(v["breakfast_duration"]),
        v["lunch_time"].strftime("%H:%M"), int(v["lunch_duration"]),
        v["dinner_time"].strftime("%H:%M"), int(v["dinner_duration"]),
        elder_id,
    ))
    conn.commit()


# ---------- FAMILY CONTACTS TAB ----------
RELATION_OPTIONS = [
    "son", "daughter", "wife", "husband", "spouse",
    "grandchild", "sibling", "niece", "nephew",
    "neighbor", "friend", "other",
]


def _render_family_tab(conn, elder_id, LANG):
    contacts = conn.execute(
        "SELECT * FROM family_contacts WHERE elder_id = ? "
        "ORDER BY is_primary DESC, name",
        (elder_id,),
    ).fetchall()

    if not contacts:
        st.info(t("family_no_contacts", LANG))
    else:
        # render colored cards (primary contact highlighted)
        for c in contacts:
            primary_cls = " primary" if c["is_primary"] else ""
            primary_badge = (
                f'<span class="primary-badge">⭐ {t("primary_badge", LANG)}</span>'
                if c["is_primary"] else ""
            )
            lives_with = "🏠 " + t("family_lives_with", LANG) + "  " if c["lives_with_elder"] else ""
            relation_label = t(f"rel_{c['relation']}", LANG)
            if relation_label == f"rel_{c['relation']}":
                relation_label = c["relation"] or ""

            phone_html = (
                f'<div class="phone">📞 <span class="ltr-text">{c["phone"]}</span></div>'
                if c["phone"] else ""
            )
            email_html = (
                f'<div class="phone" style="font-size:0.95rem;">✉️ '
                f'<span class="ltr-text">{c["email"]}</span></div>'
                if c["email"] else ""
            )
            notes_html = (
                f'<div class="notes">{c["notes"]}</div>' if c["notes"] else ""
            )

            st.markdown(
                f"""
                <div class="family-card{primary_cls}">
                  {primary_badge}
                  <span class="name">👤 {c["name"]}</span>
                  <span class="relation"> · {relation_label}</span>
                  <div style="margin-top:0.3rem;color:#92400e;font-size:0.9rem;">{lives_with}</div>
                  {phone_html}
                  {email_html}
                  {notes_html}
                </div>
                """,
                unsafe_allow_html=True,
            )
            # action buttons
            bcols = st.columns([1, 1, 6])
            with bcols[0]:
                if st.button("🗑️ " + t("delete", LANG), key=f"fc_del_{c['id']}"):
                    conn.execute("DELETE FROM family_contacts WHERE id = ?", (c["id"],))
                    conn.commit()
                    st.rerun()
            with bcols[1]:
                if not c["is_primary"]:
                    if st.button("⭐ " + t("family_is_primary", LANG), key=f"fc_pri_{c['id']}"):
                        conn.execute(
                            "UPDATE family_contacts SET is_primary = 0 WHERE elder_id = ?",
                            (elder_id,),
                        )
                        conn.execute(
                            "UPDATE family_contacts SET is_primary = 1 WHERE id = ?",
                            (c["id"],),
                        )
                        conn.commit()
                        st.rerun()

    # add new contact form
    st.markdown("---")
    st.markdown(f"### ➕ {t('family_add', LANG)}")
    with st.form(f"add_family_{elder_id}", clear_on_submit=True):
        cols = st.columns([2, 2, 2, 1])
        new_name = cols[0].text_input(t("family_name", LANG))
        new_relation = cols[1].selectbox(
            t("family_relation", LANG),
            options=RELATION_OPTIONS,
            format_func=lambda r: (
                t(f"rel_{r}", LANG)
                if t(f"rel_{r}", LANG) != f"rel_{r}" else r
            ),
        )
        new_phone = cols[2].text_input(t("family_phone", LANG))
        new_primary = cols[3].checkbox(t("family_is_primary", LANG))

        cols2 = st.columns([3, 1, 2])
        new_email = cols2[0].text_input(t("family_email", LANG))
        new_lives = cols2[1].checkbox(t("family_lives_with", LANG))
        new_notes = cols2[2].text_input(t("family_notes", LANG))

        if st.form_submit_button("💾 " + t("save", LANG), type="primary"):
            if new_name.strip():
                cur = conn.cursor()
                if new_primary:
                    cur.execute(
                        "UPDATE family_contacts SET is_primary = 0 WHERE elder_id = ?",
                        (elder_id,),
                    )
                cur.execute(
                    "INSERT INTO family_contacts "
                    "(elder_id, relation, name, phone, email, is_primary, lives_with_elder, notes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (elder_id, new_relation, new_name.strip(), new_phone,
                     new_email, int(new_primary), int(new_lives), new_notes),
                )
                conn.commit()
                st.success(t("saved_ok", LANG))
                st.rerun()


# ---------- CULTURE & RELIGION TAB ----------
RELIGION_OPTIONS = ["none", "jewish", "muslim", "christian", "hindu"]
RELIGIOSITY_OPTIONS = ["very_observant", "observant", "secular"]


def _render_culture_tab(conn, elder_id, profile, LANG):
    from models.optimizer import religion_tags  # local import to avoid cycle on cold start

    st.markdown(f"### 🕊️ {t('nav_culture', LANG)}")
    st.caption(t("culture_help", LANG))

    def _pget(key, default=None):
        if not profile:
            return default
        try:
            return profile[key]
        except (KeyError, IndexError):
            return default

    # --- cultural identities (CON_cultural codes) ---
    cultural_rows = conn.execute(
        "SELECT code, name_he, name_en FROM kb_conditions "
        "WHERE dimension = 'cultural' ORDER BY name_he"
    ).fetchall()
    name_field = "name_he" if LANG == "he" else "name_en"
    st.markdown(f"#### 🌍 {t('cultural_identities', LANG)}")
    current_cultural = _split(_pget("cultural_codes") or "")
    sel_cultural = st.multiselect(
        t("cultural_identities", LANG),
        options=[r["code"] for r in cultural_rows],
        format_func=lambda c, m=_label_map(cultural_rows, name_field): m.get(c, c),
        default=current_cultural,
        label_visibility="collapsed",
    )

    st.markdown("---")

    # --- religion + observance ---
    st.markdown(f"#### 🛐 {t('religion_section', LANG)}")
    rcols = st.columns(2)
    current_religion = _pget("religion") or "none"
    if current_religion not in RELIGION_OPTIONS:
        current_religion = "none"
    new_religion = rcols[0].selectbox(
        t("religion", LANG),
        options=RELIGION_OPTIONS,
        index=RELIGION_OPTIONS.index(current_religion),
        format_func=lambda v: t(f"religion_{v}", LANG)
                              if t(f"religion_{v}", LANG) != f"religion_{v}" else v,
    )

    new_religiosity = "secular"
    if new_religion != "none":
        current_level = _pget("religiosity_level") or "observant"
        if current_level not in RELIGIOSITY_OPTIONS:
            current_level = "observant"
        new_religiosity = rcols[1].selectbox(
            t("religiosity_level", LANG),
            options=RELIGIOSITY_OPTIONS,
            index=RELIGIOSITY_OPTIONS.index(current_level),
            format_func=lambda v: t(f"religiosity_{v}", LANG)
                                  if t(f"religiosity_{v}", LANG) != f"religiosity_{v}" else v,
        )

    # --- live preview of derived tags ---
    rtags = religion_tags(new_religion, new_religiosity)
    if rtags["limitations"] or rtags["needs"]:
        st.markdown(f"#### 📋 {t('religion_preview', LANG)}")
        pcols = st.columns(2)
        with pcols[0]:
            st.markdown(f"**🚫 {t('religion_limitations_label', LANG)}**")
            if rtags["limitations"]:
                for lim in rtags["limitations"]:
                    st.markdown(
                        f"<span style='background:#fee2e2;color:#7f1d1d;"
                        f"padding:3px 9px;border-radius:6px;margin-left:4px;"
                        f"display:inline-block;margin-bottom:4px;'>"
                        f"{lim}</span>",
                        unsafe_allow_html=True,
                    )
            else:
                st.caption(t("religion_no_limits", LANG))
        with pcols[1]:
            st.markdown(f"**✨ {t('religion_needs_label', LANG)}**")
            if rtags["needs"]:
                for need in rtags["needs"]:
                    st.markdown(
                        f"<span style='background:#d1fae5;color:#065f46;"
                        f"padding:3px 9px;border-radius:6px;margin-left:4px;"
                        f"display:inline-block;margin-bottom:4px;'>"
                        f"{need}</span>",
                        unsafe_allow_html=True,
                    )

    st.markdown("---")
    if st.button("💾 " + t("save", LANG), type="primary", key="save_culture"):
        cur = conn.cursor()
        cur.execute("""
            UPDATE elder_profile SET
              cultural_codes = ?,
              religion = ?,
              religiosity_level = ?,
              updated_at = CURRENT_TIMESTAMP
            WHERE elder_id = ?
        """, (
            _join(sel_cultural),
            new_religion,
            new_religiosity if new_religion != "none" else None,
            elder_id,
        ))
        conn.commit()
        st.success(t("saved_ok", LANG))
        st.rerun()


# ---------- EXTERNAL PROGRAMS TAB ----------
DAY_KEY_TO_LABEL = {
    "sun": "א", "mon": "ב", "tue": "ג", "wed": "ד",
    "thu": "ה", "fri": "ו", "sat": "ש",
}


def _render_external_tab(conn, elder_id, LANG):
    enrolled_ids = {
        r["program_id"] for r in conn.execute(
            "SELECT program_id FROM elder_program_enrollment WHERE elder_id = ?",
            (elder_id,),
        ).fetchall()
    }
    programs = conn.execute("""
        SELECT * FROM external_programs
        WHERE source_kind IN ('assisted_living', 'city')
        ORDER BY source_kind, name
    """).fetchall()

    by_source = {"assisted_living": [], "city": []}
    for p in programs:
        by_source.setdefault(p["source_kind"], []).append(p)

    titles = {
        "he": {"assisted_living": "🏠 פעילויות הדיור המוגן",
               "city": "🏛️ פעילויות העירייה"},
        "en": {"assisted_living": "🏠 Assisted-Living Programs",
               "city": "🏛️ City Programs"},
        "ru": {"assisted_living": "🏠 Программы пансионата",
               "city": "🏛️ Городские программы"},
    }[LANG]

    for source, progs in by_source.items():
        if not progs:
            continue
        org_name = progs[0]["organization"] or ""
        st.markdown(f"### {titles[source]} — {org_name}")

        for p in progs:
            enrolled = p["id"] in enrolled_ids
            day_chips = " ".join(
                f'<span style="background:#e0f2fe;color:#0c4a6e;padding:2px 8px;'
                f'border-radius:6px;margin-left:3px;font-size:0.85rem;">'
                f"{DAY_KEY_TO_LABEL[d.strip()]}</span>"
                for d in (p["recurring_days"] or "").split(";")
                if d.strip() in DAY_KEY_TO_LABEL
            )
            with st.container(border=True):
                cols = st.columns([4, 1])
                with cols[0]:
                    st.markdown(
                        f"**{'✅ ' if enrolled else ''}{p['name']}**  "
                        f"<span style='color:#4b5563'>· {p['category']}</span>",
                        unsafe_allow_html=True,
                    )
                    st.markdown(
                        f"🕐 {p['start_time']} · ⏱️ {p['duration_min']} דק'  "
                        f"&nbsp; {day_chips}",
                        unsafe_allow_html=True,
                    )
                    if p["address"]:
                        st.caption(f"📍 {p['address']}")
                    if p["contact"]:
                        st.caption(f"📞 {p['contact']}")
                    if p["notes"]:
                        st.caption(f"📝 {p['notes']}")
                with cols[1]:
                    if enrolled:
                        if st.button("❌ הסר הרשמה", key=f"unenroll_{p['id']}",
                                     width="stretch"):
                            conn.execute(
                                "DELETE FROM elder_program_enrollment "
                                "WHERE elder_id = ? AND program_id = ?",
                                (elder_id, p["id"]),
                            )
                            conn.commit()
                            st.rerun()
                    else:
                        if st.button("➕ הרשם", key=f"enroll_{p['id']}",
                                     type="primary", width="stretch"):
                            conn.execute(
                                "INSERT OR IGNORE INTO elder_program_enrollment "
                                "(elder_id, program_id) VALUES (?, ?)",
                                (elder_id, p["id"]),
                            )
                            conn.commit()
                            st.rerun()

                    with st.popover("📅 הוסף ליום",
                                    width="stretch"):
                        chosen_date = st.date_input(
                            "תאריך", value=dt.date.today(),
                            key=f"add_date_{p['id']}",
                        )
                        if st.button("➕ הוסף", key=f"do_add_{p['id']}",
                                     type="primary"):
                            time_slot = _infer_slot_from_time(p["start_time"] or "")
                            ok = _add_item_to_plan(
                                conn, elder_id, chosen_date.isoformat(),
                                activity_code=f"EXT_{p['id']}",
                                time_slot=time_slot,
                                start_time=p["start_time"] or "10:00",
                                duration_min=int(p["duration_min"] or 60),
                                rationale=f"🏛️ {p['organization']}: {p['name']}",
                            )
                            if ok:
                                st.success(f"נוסף ל-{chosen_date.isoformat()}")
                            else:
                                st.info("כבר קיים בתוכנית")
                            st.rerun()


# ---------- DAILY PLAN TAB ----------
def _render_daily_plan_tab(conn, elder_id, LANG):
    c1, c2, c3 = st.columns([2, 1, 1])
    with c1:
        if "_goto_plan_date" in st.session_state:      # opened from a weekly day card
            st.session_state.plan_date = st.session_state.pop("_goto_plan_date")
        elif "plan_date" not in st.session_state:
            st.session_state.plan_date = dt.date.today()
        plan_date = st.date_input(t("plan_for_date", LANG), key="plan_date")
    plan_date_iso = plan_date.isoformat()

    plan = conn.execute(
        "SELECT * FROM daily_plans WHERE elder_id = ? AND plan_date = ?",
        (elder_id, plan_date_iso),
    ).fetchone()

    with c2:
        if st.button("✨ " + t("generate_plan", LANG), type="primary", width="stretch",
                     disabled=not perms.can("generate_plans"),
                     help=perms.help_if_denied("generate_plans")):
            try:
                result = generate_plan_for_elder(elder_id, plan_date_iso)
                _stamp_plan_author(conn, elder_id, plan_date_iso)
                st.success(
                    f"{t('plan_generated', LANG)} - "
                    f"{len(result['items'])} {t('activities_count', LANG)}"
                )
                st.rerun()
            except Exception as e:
                import traceback as _tb
                st.error(t("error_generic", LANG) + str(e))
                with st.expander("פרטי שגיאה (טכני)"):
                    st.code(_tb.format_exc())
    with c3:
        if plan and st.button("🔄 " + t("regenerate", LANG), width="stretch",
                              disabled=not perms.can("generate_plans"),
                              help=perms.help_if_denied("generate_plans")):
            try:
                generate_plan_for_elder(elder_id, plan_date_iso)
                _stamp_plan_author(conn, elder_id, plan_date_iso)
                st.rerun()
            except Exception as e:
                import traceback as _tb
                st.error(t("error_generic", LANG) + str(e))
                with st.expander("פרטי שגיאה (טכני)"):
                    st.code(_tb.format_exc())

    # who entered this plan (attribution)
    if plan is not None:
        _gb = plan["generated_by"] if "generated_by" in plan.keys() else None
        if _gb:
            st.markdown(
                f"<div class='entered-by'>📝 התוכנית הוזנה ע\"י <b>{_esc(_gb)}</b></div>",
                unsafe_allow_html=True,
            )

    # manual add picker — visible whether a plan exists or not
    if perms.can("generate_plans"):
        with st.expander("➕ הוסף פעילות ידנית"):
            src = st.radio(
                "מקור",
                options=["activities", "exercises", "external", "custom"],
                format_func=lambda s: {
                    "activities": "📚 מבנק פעילויות",
                    "exercises": "🏃 מבנק תרגילים",
                    "external": "🏛️ מתוכניות חיצוניות",
                    "custom": "👨‍👩‍👧 מפגש / אירוע משפחתי",
                }[s],
                horizontal=True,
                key=f"manual_src_{plan_date_iso}",
            )
            custom_name = None
            rows = []
            if src == "custom":
                custom_name = st.text_input(
                    "שם המפגש / האירוע",
                    placeholder="לדוגמה: ביקור משפחה, פגישה עם רופא, אירוע משפחתי, יום הולדת",
                    key=f"manual_custom_{plan_date_iso}",
                )
                _cn = (custom_name or "").strip()
                chosen_code = ("FAM_" + _cn) if _cn else None
            elif src == "activities":
                rows = conn.execute(
                    "SELECT code, name_he, name_en, duration_min "
                    "FROM kb_activities ORDER BY name_he LIMIT 500"
                ).fetchall()
            elif src == "exercises":
                rows = conn.execute(
                    "SELECT code, name_he, name_en, duration_min "
                    "FROM kb_exercises ORDER BY name_he LIMIT 500"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT 'EXT_' || id AS code, name AS name_he, "
                    "name AS name_en, duration_min "
                    "FROM external_programs ORDER BY name"
                ).fetchall()

            name_field = "name_he" if LANG == "he" else "name_en"
            if src != "custom":
                chosen_code = st.selectbox(
                    "פעילות",
                    options=[r["code"] for r in rows],
                    format_func=lambda c, m=_label_map(rows, name_field, with_code=True): m.get(c, c),
                    key=f"manual_pick_{plan_date_iso}",
                )
            mcols = st.columns([2, 2, 2, 1])
            slot_choice = mcols[0].selectbox(
                "חלון זמן",
                options=["morning", "noon", "afternoon", "evening"],
                format_func=lambda s: t(f"time_{s}", LANG),
                key=f"manual_slot_{plan_date_iso}",
            )
            time_input = mcols[1].text_input(
                "שעה (HH:MM)", value={"morning": "10:00", "noon": "12:30",
                                      "afternoon": "16:00", "evening": "19:00"}[slot_choice],
                key=f"manual_time_{plan_date_iso}",
            )
            chosen_row = next((r for r in rows if r["code"] == chosen_code), None)
            # sqlite3.Row doesn't support .get() — read by key with a try/except
            default_dur = 60 if src == "custom" else 30
            if chosen_row is not None:
                try:
                    default_dur = int(chosen_row["duration_min"] or 30)
                except (KeyError, IndexError, TypeError, ValueError):
                    default_dur = 30
            manual_dur = mcols[2].number_input(
                "משך (דק')", min_value=5, max_value=180,
                value=default_dur,
                key=f"manual_dur_{plan_date_iso}",
            )
            if mcols[3].button("➕ הוסף", type="primary",
                               key=f"manual_add_{plan_date_iso}"):
                if src == "custom" and not (custom_name or "").strip():
                    st.warning("יש להזין שם למפגש / האירוע")
                else:
                    if src == "custom":
                        chosen_name = custom_name.strip()
                        chosen_code = "FAM_" + chosen_name
                        rationale = f"👨‍👩‍👧 אירוע משפחתי: {chosen_name}"
                    else:
                        try:
                            chosen_name = chosen_row[name_field] if chosen_row else chosen_code
                        except (KeyError, IndexError):
                            chosen_name = chosen_code
                        chosen_name = chosen_name or ""
                        rationale = f"➕ הוסף ידנית: {chosen_name}"
                    ok = _add_item_to_plan(
                        conn, elder_id, plan_date_iso,
                        activity_code=chosen_code,
                        time_slot=slot_choice,
                        start_time=time_input,
                        duration_min=int(manual_dur),
                        rationale=rationale,
                    )
                    if ok:
                        st.success("נוסף לתוכנית")
                    else:
                        st.info("כבר קיים בתוכנית")
                    st.rerun()

    if not plan:
        st.info(t("no_plan_today", LANG))
        return

    items = conn.execute("""
        SELECT pi.*,
               COALESCE(ka.name_he, ke.name_he,
                        ep.name,
                        CASE pi.activity_code
                          WHEN 'MEAL_BREAKFAST' THEN 'ארוחת בוקר'
                          WHEN 'MEAL_LUNCH'     THEN 'ארוחת צהריים'
                          WHEN 'MEAL_DINNER'    THEN 'ארוחת ערב'
                        END,
                        SUBSTR(pi.activity_code, 5)) AS name_he,
               COALESCE(ka.name_en, ke.name_en,
                        ep.name,
                        CASE pi.activity_code
                          WHEN 'MEAL_BREAKFAST' THEN 'Breakfast'
                          WHEN 'MEAL_LUNCH'     THEN 'Lunch'
                          WHEN 'MEAL_DINNER'    THEN 'Dinner'
                        END,
                        SUBSTR(pi.activity_code, 5)) AS name_en,
               COALESCE(ka.description_he, ke.description_he,
                        ep.notes, '') AS description_he,
               CASE
                 WHEN pi.activity_code LIKE 'MEAL_%' THEN 'meal'
                 WHEN ka.code IS NOT NULL THEN ka.category
                 WHEN ke.code IS NOT NULL THEN 'sport'
                 WHEN ep.id IS NOT NULL  THEN 'external'
                 WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                 WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                 ELSE 'general'
               END AS category
        FROM plan_items pi
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
        LEFT JOIN external_programs ep
               ON ('EXT_' || ep.id) = pi.activity_code
        WHERE pi.plan_id = ?
        ORDER BY CASE pi.time_slot
            WHEN 'morning' THEN 1 WHEN 'noon' THEN 2
            WHEN 'afternoon' THEN 3 WHEN 'evening' THEN 4 ELSE 5 END,
            pi.start_time
    """, (plan["id"],)).fetchall()

    if not items:
        st.warning("האופטימייזר לא הצליח לבחור פעילויות לפרופיל הנוכחי - בדוק שיש לדייר/ת לפחות אבחנה אחת בפרופיל.")
        return

    done_count = sum(1 for i in items if i["executed"])
    mcols = st.columns(3)
    mcols[0].metric(t("activities_count", LANG), len(items))
    mcols[1].metric(t("completed_count", LANG), done_count)
    mcols[2].metric(t("obj_score", LANG), f"{plan['objective_score']:.1f}")

    name_field = "name_he" if LANG == "he" else "name_en"
    current_slot = None
    for it in items:
        if it["time_slot"] != current_slot:
            current_slot = it["time_slot"]
            st.markdown(f"### 🕐 {t(f'time_{current_slot}', LANG)}")

        category = it["category"] or "general"
        c = styling.category_color(category)
        cat_label = t(f"cat_{category}", LANG)
        if cat_label == f"cat_{category}":
            cat_label = labels.category_label(category)

        with st.container(border=True):
            cols = st.columns([3, 1, 1], vertical_alignment="center")
            with cols[0]:
                title = labels.item_name(it["activity_code"], it[name_field])
                _code = str(it["activity_code"])
                _loc = _actopts.item_location(category, title, _code)
                done_marker = "<span class='done-tick'>✓</span>" if it["executed"] else ""
                st.markdown(
                    f"<div class='plan-item' style='--cat:{c['border']}'>"
                    f"<span class='pi-time'>{_esc(it['start_time'])}</span>"
                    f"<span class='pi-title'>{done_marker}{_esc(title)}</span></div>",
                    unsafe_allow_html=True,
                )
                # Pill + meta as a wrapping flex row so the category pill and the
                # duration/rationale chips never sit on top of each other.
                st.markdown(
                    "<div class='pi-meta'>"
                    + styling.render_category_pill(category, cat_label)
                    + f"<span class='pi-loc'>📍 {_esc(_loc)}</span>"
                    + f"<span class='pi-dur'>⏱️ {it['duration_min']} {t('duration_min', LANG)}</span>"
                    + (f"<span class='why'>{t('why_label', LANG)}</span>"
                       + labels.rationale_html(it['rationale'])
                       if it['rationale'] and not str(it['activity_code']).startswith("MEAL_")
                       else "")
                    + "</div>",
                    unsafe_allow_html=True,
                )
                # three parallel activities to choose from (א/ב/ג), each with its
                # venue — for real activities (not meals / external / family).
                if not _code.startswith(("MEAL_", "EXT_", "FAM_", "HOL_")):
                    _opts = _actopts.options_for_item(category, title, _code, it["id"])
                    _rows = ""
                    for _o in _opts:
                        _tag = ("<span class='opt-tag'>משובץ</span>"
                                if _o["scheduled"] else "")
                        _rows += (f"<div class='pi-opt{' sched' if _o['scheduled'] else ''}'>"
                                  f"<b>{_o['label']}.</b> {_esc(_o['name'])}"
                                  f"<span class='opt-loc'>📍 {_esc(_o['location'])}</span>"
                                  f"{_tag}</div>")
                    st.markdown(
                        "<div class='pi-options'><div class='pi-opt-head'>"
                        "⇄ שלוש פעילויות במקביל — ניתן לבחור:</div>"
                        f"{_rows}</div>", unsafe_allow_html=True)
                if it["description_he"]:
                    st.caption(it["description_he"])
                if it["execution_notes"]:
                    st.info(f"📝 {it['execution_notes']}")
                if it["skipped_reason"]:
                    st.warning(f"⚠️ {t('skip_reason', LANG)}: {t(it['skipped_reason'], LANG)}")
            with cols[1]:
                if not it["executed"]:
                    if st.button("✅ " + t("mark_done", LANG), key=f"done_{it['id']}", width="stretch"):
                        conn.execute(
                            "UPDATE plan_items SET executed=1, executed_at=CURRENT_TIMESTAMP WHERE id=?",
                            (it["id"],),
                        )
                        conn.commit()
                        st.rerun()
            with cols[2]:
                if not it["executed"]:
                    with st.popover("❌ " + t("mark_skipped", LANG), width="stretch"):
                        reason = st.selectbox(
                            t("skip_reason", LANG),
                            options=["refused", "unavailable", "weather", "other"],
                            format_func=lambda r: t(r, LANG),
                            key=f"reason_sel_{it['id']}",
                        )
                        note = st.text_input(t("execution_notes", LANG), key=f"note_{it['id']}")
                        if st.button(t("save", LANG), key=f"skip_save_{it['id']}"):
                            conn.execute(
                                "UPDATE plan_items SET skipped_reason=?, execution_notes=? WHERE id=?",
                                (reason, note, it["id"]),
                            )
                            conn.commit()
                            st.rerun()


# ---------- WEEKLY PLAN TAB ----------
def _render_weekly_plan_tab(conn, elder_id, LANG):
    week_start = st.session_state.week_start

    # week navigator
    ncols = st.columns([1, 3, 1, 1], vertical_alignment="center")
    with ncols[0]:
        if st.button(t("prev_week", LANG), icon=":material/chevron_right:",
                     width="stretch", key="prev_wk"):
            st.session_state.week_start = week_start - dt.timedelta(days=7)
            st.rerun()
    with ncols[1]:
        end = week_start + dt.timedelta(days=6)
        st.markdown(
            f"<div class='week-title'>{t('week_range', LANG)} "
            f"<b>{hebrew_date(week_start)} – {hebrew_date(end)}</b></div>",
            unsafe_allow_html=True,
        )
    with ncols[2]:
        if st.button(t("current_week", LANG), width="stretch", key="this_wk"):
            st.session_state.week_start = week_start_sunday(dt.date.today())
            st.rerun()
    with ncols[3]:
        if st.button(t("next_week", LANG), icon=":material/chevron_left:",
                     width="stretch", key="next_wk"):
            st.session_state.week_start = week_start + dt.timedelta(days=7)
            st.rerun()

    if st.button("✨ " + t("generate_weekly", LANG), type="primary", key="gen_weekly",
                 disabled=not perms.can("generate_plans"),
                 help=perms.help_if_denied("generate_plans")):
        with st.spinner(t("generating", LANG)):
            try:
                generate_weekly_plan_for_elder(elder_id, st.session_state.week_start)
                st.success(t("plan_generated", LANG))
                st.rerun()
            except Exception as e:
                import traceback as _tb
                st.error(t("error_generic", LANG) + str(e))
                with st.expander("פרטי שגיאה (טכני)"):
                    st.code(_tb.format_exc())

    name_field = "name_he" if LANG == "he" else "name_en"
    today_iso = dt.date.today().isoformat()

    # Render 7 day cards in 3 columns (one row of 3, one of 3, one of 1)
    for row_start in (0, 3, 6):
        row_cols = st.columns(3)
        for offset in range(3):
            idx = row_start + offset
            if idx >= 7:
                break
            current = st.session_state.week_start + dt.timedelta(days=idx)
            with row_cols[offset]:
                _render_day_card(conn, elder_id, current, idx, LANG, name_field, today_iso)


def _render_day_card(conn, elder_id, day_date, day_idx, LANG, name_field, today_iso):
    plan = conn.execute(
        "SELECT * FROM daily_plans WHERE elder_id = ? AND plan_date = ?",
        (elder_id, day_date.isoformat()),
    ).fetchone()
    items = []
    done = 0
    if plan:
        items = conn.execute("""
            SELECT pi.*,
                   COALESCE(ka.name_he, ke.name_he,
                            ep.name, SUBSTR(pi.activity_code, 5)) AS name_he,
                   COALESCE(ka.name_en, ke.name_en,
                            ep.name, SUBSTR(pi.activity_code, 5)) AS name_en,
                   CASE
                     WHEN pi.activity_code LIKE 'MEAL_%' THEN 'meal'
                     WHEN ka.code IS NOT NULL THEN ka.category
                     WHEN ke.code IS NOT NULL THEN 'sport'
                     WHEN ep.id IS NOT NULL  THEN 'external'
                     WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                     WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                     ELSE 'general'
                   END AS category
            FROM plan_items pi
            LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
            LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
            LEFT JOIN external_programs ep
                   ON ('EXT_' || ep.id) = pi.activity_code
            WHERE pi.plan_id = ?
            ORDER BY CASE pi.time_slot
                WHEN 'morning' THEN 1 WHEN 'noon' THEN 2
                WHEN 'afternoon' THEN 3 WHEN 'evening' THEN 4 ELSE 5 END,
                pi.start_time
        """, (plan["id"],)).fetchall()
        done = sum(1 for i in items if i["executed"])

    is_today = day_date.isoformat() == today_iso
    today_cls = " day-today" if is_today else ""
    day_name = t(HEBREW_DAYS[day_idx], LANG)
    date_str = hebrew_date(day_date)

    inner_items_html = ""
    for it in items:
        cat = it["category"] or "general"
        c = styling.category_color(cat)
        done_cls = " done" if it["executed"] else ""
        title = labels.item_name(it["activity_code"], it[name_field])
        _loc = _actopts.item_location(cat, title, it["activity_code"])
        inner_items_html += (
            f'<div class="activity-item{done_cls}" style="--cat:{c["border"]};">'
            f'<span class="activity-time">{_esc(it["start_time"])}</span>'
            f'<span class="activity-icon" aria-hidden="true">{c["icon"]}</span>'
            f'<span class="activity-name">{_esc(title)}'
            f'<span class="activity-loc">📍 {_esc(_loc)}</span></span>'
            f'</div>'
        )
    if not items:
        inner_items_html = (
            f'<div class="day-empty">{t("no_activities_day", LANG)}</div>'
        )

    st.markdown(
        f"""
        <div class="day-card{today_cls}">
          <div class="day-card-header">
            <div class="day-badge">
              <span class="day-number">{day_idx + 1}</span>
              <span>{day_name}</span>
              <span class="day-date">{date_str}</span>
            </div>
            <div class="day-stats">{done}/{len(items)} {t('completed_count', LANG)}</div>
          </div>
          {inner_items_html}
        </div>
        """,
        unsafe_allow_html=True,
    )

    # action buttons per day (regenerate single day)
    bcol = st.columns([1, 1])
    with bcol[0]:
        if st.button("✨ " + t("generate", LANG),
                     key=f"day_gen_{day_date.isoformat()}", width="stretch",
                     disabled=not perms.can("generate_plans"),
                     help=perms.help_if_denied("generate_plans")):
            try:
                generate_plan_for_elder(elder_id, day_date.isoformat())
                _stamp_plan_author(conn, elder_id, day_date.isoformat())
                st.rerun()
            except Exception as e:
                st.error(str(e))
    with bcol[1]:
        if plan and st.button(t("open_day", LANG), icon=":material/open_in_new:",
                              key=f"day_open_{day_date.isoformat()}", width="stretch",
                              help=t("nav_daily_plan", LANG)):
            st.session_state._goto_plan_date = day_date
            st.session_state.view = "daily"
            st.rerun()


# ---------- MEASUREMENTS TAB ----------
# Assessment tests. Based on the day-center measurement tool (Prof. Sharon Barak)
# plus the classic geriatric tests. Each: code, Hebrew name, max_score (or None),
# interpretation note.
MEASUREMENT_TESTS = [
    ("MMSE",    "MMSE - מבחן קוגניציה", 30,
     "0-30 · ציון גבוה = טוב יותר · <24 חשד לירידה קוגניטיבית"),
    ("AD8",     "AD8 - זיכרון וריכוז (8 שאלות)", 8,
     "0-8 · ציון גבוה = יותר ירידה · ≥2 חשד לדמנציה"),
    ("PHQ2",    "PHQ-2 - דיכאון והנאה", 6,
     "0-6 · ≥3 יתכן דיכאון, צורך בהערכה נוספת"),
    ("FRAILTY", "שבריריות - מודל Fried", 5,
     "0=איתן · 1-2=טרום-שברירי · 3-5=שברירי"),
    ("BARTHEL", "אינדקס ברתל - תפקוד יומיום", 100,
     "0-100 · ציון גבוה = עצמאי יותר"),
    ("TUG",     "מבדק קום ולך (TUG) - שניות", None,
     "שניות · נמוך = טוב יותר · ≥12 שנ' סיכון נפילה"),
    ("STS5",    "קימה מישיבה 5 פעמים - שניות", None,
     "שניות · נמוך = טוב יותר · ≥15 שנ' חולשת שרירים"),
    ("GAIT4M",  "מהירות הליכה 4 מטר - מ'/שנייה", None,
     "מ'/שנייה · גבוה = טוב יותר · <0.8 הליכה איטית"),
    ("GRIP",    "כוח אחיזה - ק\"ג", None,
     "ק\"ג · גבוה = טוב יותר (כוח שרירים)"),
    ("MOOD",    "מצב רוח", 10,
     "1-10 · גבוה = טוב יותר"),
    ("PAIN",    "כאב", 10,
     "0-10 · נמוך = טוב יותר"),
]


def _render_measurements_tab(conn, elder_id, LANG):
    tests = MEASUREMENT_TESTS
    name_of = {c: nm for c, nm, _, _ in tests}
    max_of = {c: mx for c, _, mx, _ in tests}
    note_of = {c: note for c, _, _, note in tests}

    with st.form("add_measurement"):
        cols = st.columns([3, 2, 2, 1])
        code = cols[0].selectbox(
            t("measurement_test", LANG),
            options=[c for c, _, _, _ in tests],
            format_func=lambda c: name_of[c],
        )
        score = cols[1].number_input(t("measurement_score", LANG), value=0.0, step=0.5)
        mdate = cols[2].date_input(t("measurement_date", LANG), value=dt.date.today())
        submitted = cols[3].form_submit_button("➕ " + t("add_measurement", LANG))
        st.caption("ℹ️ " + note_of.get(code, ""))
        if submitted:
            conn.execute(
                "INSERT INTO measurements (elder_id, measurement_date, test_code, score, max_score) "
                "VALUES (?, ?, ?, ?, ?)",
                (elder_id, mdate.isoformat(), code, score, max_of.get(code)),
            )
            conn.commit()
            st.rerun()

    rows = conn.execute(
        "SELECT * FROM measurements WHERE elder_id = ? ORDER BY measurement_date DESC LIMIT 300",
        (elder_id,),
    ).fetchall()
    if not rows:
        st.info("אין עדיין מדידות. הוסף מדידה ראשונה למעלה.")
        return

    df = pd.DataFrame([dict(r) for r in rows])
    df["מבחן"] = df["test_code"].map(lambda c: name_of.get(c, c))
    st.dataframe(
        df[["measurement_date", "מבחן", "score", "max_score", "notes"]].rename(
            columns={"measurement_date": "תאריך", "score": "ציון",
                     "max_score": "מקסימום", "notes": "הערות"}),
        width="stretch", hide_index=True,
    )

    # trend per test — one chart at a time (drawing every test's chart on each
    # click was the slowest part of the profile screen)
    trend_codes = [c for c in df["test_code"].unique()
                   if (df["test_code"] == c).sum() >= 2]
    if trend_codes:
        test_code = st.selectbox(
            "📈 גרף מגמה",
            options=trend_codes,
            format_func=lambda c: name_of.get(c, c),
            key=f"trend_pick_{elder_id}",
        )
        sub = df[df["test_code"] == test_code].sort_values("measurement_date")
        st.caption("ℹ️ " + note_of.get(test_code, ""))
        st.line_chart(sub.set_index("measurement_date")["score"], color=CHART_ONE, height=220)


# ---------- IMPORT TAB ----------
def _render_import_tab(conn, elder_id, LANG):
    st.info(t("import_help", LANG))
    upload = st.file_uploader(
        t("import", LANG),
        type=["pdf", "docx", "xlsx", "xls", "txt"],
    )
    if upload is None:
        return
    text = file_import.extract_text(upload.name, upload.read())
    with st.expander("📄 " + upload.name):
        st.text_area("", text[:5000], height=200, label_visibility="collapsed")

    matches = file_import.match_codes_in_text(text, conn)
    cols = st.columns(3)
    name_field = "name_he" if LANG == "he" else "name_en"

    apply_buckets = {"diseases": [], "medications": [], "conditions": []}
    for col, key, label_key in [
        (cols[0], "diseases", "diseases_codes"),
        (cols[1], "medications", "medications_codes"),
        (cols[2], "conditions", "conditions_codes"),
    ]:
        with col:
            st.markdown(f"**{t(label_key, LANG)}** ({len(matches[key])})")
            for m in matches[key]:
                if st.checkbox(
                    f"{m[name_field]} ({m['code']})",
                    key=f"imp_{key}_{m['code']}",
                    value=True,
                ):
                    apply_buckets[key].append(m["code"])

    if st.button("➕ " + t("save", LANG), type="primary"):
        profile = conn.execute(
            "SELECT * FROM elder_profile WHERE elder_id = ?", (elder_id,)
        ).fetchone()
        existing_medical = set(_split(profile["medical_codes"]))
        existing_meds = set(_split(profile["medication_codes"]))
        new_medical = sorted(existing_medical | set(apply_buckets["diseases"]))
        new_meds = sorted(existing_meds | set(apply_buckets["medications"]))

        cond_codes = apply_buckets["conditions"]
        dim_updates = {}
        if cond_codes:
            placeholders = ",".join("?" * len(cond_codes))
            rows = conn.execute(
                f"SELECT code, dimension FROM kb_conditions WHERE code IN ({placeholders})",
                cond_codes,
            ).fetchall()
            for r in rows:
                dim_updates.setdefault(r["dimension"], []).append(r["code"])

        dim_field = {
            "nursing": "nursing_codes", "cognitive": "cognitive_codes",
            "mental": "mental_codes", "social": "social_codes",
            "family": "family_codes", "demographic": "demographic_codes",
        }
        cur = conn.cursor()
        cur.execute(
            "UPDATE elder_profile SET medical_codes = ?, medication_codes = ? WHERE elder_id = ?",
            (_join(new_medical), _join(new_meds), elder_id),
        )
        for dim, codes in dim_updates.items():
            field = dim_field.get(dim)
            if not field:
                continue
            existing = set(_split(profile[field]))
            merged = sorted(existing | set(codes))
            cur.execute(
                f"UPDATE elder_profile SET {field} = ? WHERE elder_id = ?",
                (_join(merged), elder_id),
            )
        conn.commit()
        st.success(t("saved_ok", LANG))


# =====================================================================
# MANAGER VIEW
# =====================================================================
def _goal_achievement(conn, elder_id: int, days_back: int = 30) -> list[dict]:
    """For each active care goal, what fraction of the scheduled activities that
    advance it (share a target tag) were actually executed. Returns a list of
    {goal, priority, planned, done, pct}."""
    from models import goals as goals_mod
    goals = goals_mod.load_goals(conn, elder_id, active_only=True)
    if not goals:
        return []
    cutoff = (dt.date.today() - dt.timedelta(days=days_back)).isoformat()
    rows = conn.execute("""
        SELECT pi.executed AS executed,
               COALESCE(ka.strengthens, ke.strengthens, ep.strengthens, '') AS tags
        FROM plan_items pi JOIN daily_plans dp ON dp.id = pi.plan_id
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
        LEFT JOIN external_programs ep ON ('EXT_' || ep.id) = pi.activity_code
        WHERE dp.elder_id = ? AND dp.plan_date >= ?
          AND pi.activity_code NOT LIKE 'MEAL_%'
    """, (elder_id, cutoff)).fetchall()

    def _tags(s):
        return {t.strip() for t in (s or "").replace(",", ";").split(";") if t.strip()}

    items = [(r["executed"], _tags(r["tags"])) for r in rows]
    out = []
    for g in goals:
        gtags = _tags(g["target_tags"])
        planned = [(ex, tg) for ex, tg in items if tg & gtags]
        n = len(planned)
        done = sum(1 for ex, _ in planned if ex)
        out.append({
            "goal": g["goal_text"], "priority": int(g["priority"]),
            "planned": n, "done": done,
            "pct": (done / n * 100) if n else None,
        })
    return out


def _generate_facility_weekly(conn):
    """Build ONE weekly GROUP-activities board for the whole institution, chosen
    to give the best combined coverage of every resident's needs + care goals.

    Greedy weighted set-cover: each slot picks the group activity that serves the
    most *under-served* residents (a resident already scheduled this week counts
    for less), so coverage spreads across everyone rather than piling onto the
    same few. Returns (board, resident_cover)."""
    from models.optimizer import load_elder_context
    from models import goals as goals_mod

    elders = conn.execute(
        "SELECT id, full_name FROM elders WHERE active = 1 ORDER BY full_name"
    ).fetchall()
    residents = []
    for e in elders:
        try:
            ctx = load_elder_context(conn, e["id"])
        except Exception:
            continue
        gtags = set()
        for g in goals_mod.load_goals(conn, e["id"], active_only=True):
            for tg in (g.get("target_tags") or "").replace(",", ";").split(";"):
                tg = tg.strip()
                if tg:
                    gtags.add(tg)
        residents.append({
            "id": e["id"], "name": e["full_name"],
            "cap": int(getattr(ctx, "capability_level", 3) or 3),
            "tags": (set(ctx.needs) | gtags) - {""},
        })
    if not residents:
        return [], []

    # candidate GROUP activities — dedup by base family, keep group-friendly ones
    rows = conn.execute(
        "SELECT code, name_he, category, strengthens, min_capability_level, "
        "group_size_max, duration_min FROM kb_activities WHERE group_size_max >= 6"
    ).fetchall()
    seen_fam, candidates = set(), []
    for a in rows:
        fam = (a["name_he"] or "").split(" - ")[0].strip()
        if fam in seen_fam:
            continue
        seen_fam.add(fam)
        tags = set((a["strengthens"] or "").replace(",", ";").split(";")) - {""}
        if not tags:
            continue
        candidates.append({
            "name": a["name_he"] or a["code"], "family": fam,
            "category": a["category"] or "general", "tags": tags,
            "min_cap": int(a["min_capability_level"] or 1),
            "dur": int(a["duration_min"] or 45),
        })

    today = dt.date.today()
    week_start = today - dt.timedelta(days=(today.weekday() + 1) % 7)
    DAY_NAMES = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]
    WEEK_SLOTS = [("בוקר", "09:00", "morning"), ("צהריים", "11:00", "cognitive"),
                  ("אחר הצהריים", "16:30", "social")]
    FRI_SLOTS = [("בוקר", "10:00", "morning")]
    SAT_SLOTS = [("אחר הצהריים", "16:30", "social")]

    def _slot_bonus(cat, kind):
        return {
            ("physical", "morning"): 1.0, ("cognitive", "cognitive"): 1.0,
            ("social", "social"): 1.0, ("mental", "social"): 0.6,
            ("cognitive", "morning"): 0.3, ("social", "cognitive"): 0.3,
        }.get((cat, kind), 0.0)

    cover = {r["id"]: 0 for r in residents}
    fam_used, board = {}, []

    for di in range(7):
        d = week_start + dt.timedelta(days=di)
        wd = d.weekday()
        slots = FRI_SLOTS if wd == 4 else (SAT_SLOTS if wd == 5 else WEEK_SLOTS)
        day_entry = {"name": DAY_NAMES[di], "date": d.isoformat(), "sessions": []}
        used_cat_today = set()
        for label, tm, kind in slots:
            best, best_score, best_served = None, -1.0, []
            for c in candidates:
                if fam_used.get(c["family"], 0) >= 2:
                    continue
                if c["category"] in used_cat_today:
                    continue
                served = [r for r in residents
                          if r["cap"] >= c["min_cap"] and (r["tags"] & c["tags"])]
                if not served:
                    continue
                score = sum(1.0 / (1 + cover[r["id"]]) for r in served)
                score += _slot_bonus(c["category"], kind)
                if score > best_score:
                    best, best_score, best_served = c, score, served
            if best is None:
                continue
            for r in best_served:
                cover[r["id"]] += 1
            fam_used[best["family"]] = fam_used.get(best["family"], 0) + 1
            used_cat_today.add(best["category"])
            day_entry["sessions"].append({
                "time": tm, "label": label, "name": best["name"],
                "category": best["category"], "served": len(best_served),
                "served_names": [r["name"] for r in best_served],
            })
        board.append(day_entry)

    resident_cover = sorted(
        [{"name": r["name"], "count": cover[r["id"]]} for r in residents],
        key=lambda x: x["count"],
    )
    return board, resident_cover


def view_manager(LANG: str):
    conn = get_connection()
    _page_header("manager", t('nav_admin', LANG), t("ph_manager", LANG))

    elders = _list_elders(conn)

    # the period applies to the overview, the charts and the reports
    _pc = st.columns([2, 3])
    with _pc[0]:
        days_back = st.slider(t("report_period_days", LANG), 1, 90, 14)
    cutoff = (dt.date.today() - dt.timedelta(days=days_back)).isoformat()

    mtabs = st.tabs([
        "📊 " + t("mgr_tab_overview", LANG),
        "🎯 " + t("mgr_tab_goals", LANG),
        "🗓️ " + t("mgr_tab_planning", LANG),
        "📈 " + t("mgr_tab_charts", LANG),
        "📄 " + t("mgr_tab_reports", LANG),
    ])

    with mtabs[0]:
        cols = st.columns(4)
        cols[0].metric("👥 " + t("active_residents", LANG), len(elders))

        items_total = conn.execute("""
            SELECT COUNT(*) FROM plan_items pi
            JOIN daily_plans dp ON dp.id = pi.plan_id
            WHERE dp.plan_date >= ?
        """, (cutoff,)).fetchone()[0]
        items_done = conn.execute("""
            SELECT COUNT(*) FROM plan_items pi
            JOIN daily_plans dp ON dp.id = pi.plan_id
            WHERE dp.plan_date >= ? AND pi.executed = 1
        """, (cutoff,)).fetchone()[0]
        rate = (items_done / items_total * 100) if items_total else 0

        cols[1].metric(t("executed_total", LANG), items_done)
        cols[2].metric(t("items_scheduled", LANG), items_total)
        cols[3].metric(t("completion_rate", LANG), f"{rate:.0f}%")

        # active condition-monitoring flags, at a glance
        _render_flags_summary(conn, LANG)

        # ---- RESIDENT DIRECTORY: click a name → open that resident's page ----
        st.markdown(f"#### 👥 {t('manager_directory', LANG)}")
        st.caption(t("manager_open_resident", LANG))
        cutoff30 = (dt.date.today() - dt.timedelta(days=30)).isoformat()
        dir_cols = st.columns(3)
        for i, e in enumerate(elders):
            # quick participation rate for the badge
            row = conn.execute("""
                SELECT COUNT(*) AS sched,
                       COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END),0) AS done
                FROM plan_items pi JOIN daily_plans dp ON dp.id = pi.plan_id
                WHERE dp.elder_id = ? AND dp.plan_date >= ?
                  AND pi.activity_code NOT LIKE 'MEAL_%'
            """, (e["id"], cutoff30)).fetchone()
            sched, doned = row["sched"], row["done"]
            rate = (doned / sched * 100) if sched else 0
            with dir_cols[i % 3]:
                if st.button(
                    f"🧓 {e['full_name']}  ·  {rate:.0f}%",
                    key=f"dir_{e['id']}", width="stretch",
                    help=f"חדר {e['room_number'] or '-'}",
                ):
                    st.session_state.elder_id = e["id"]
                    st.session_state.view = "caregiver"
                    st.rerun()

        st.markdown("#### " + t("per_elder_summary", LANG))
        per_elder = []
        for e in elders:
            sched = conn.execute("""
                SELECT COUNT(*) FROM plan_items pi
                JOIN daily_plans dp ON dp.id = pi.plan_id
                WHERE dp.plan_date >= ? AND dp.elder_id = ?
            """, (cutoff, e["id"])).fetchone()[0]
            done = conn.execute("""
                SELECT COUNT(*) FROM plan_items pi
                JOIN daily_plans dp ON dp.id = pi.plan_id
                WHERE dp.plan_date >= ? AND dp.elder_id = ? AND pi.executed = 1
            """, (cutoff, e["id"])).fetchone()[0]
            per_elder.append({
                "id": e["id"],
                t("elder_name", LANG): e["full_name"],
                t("room_number", LANG): e["room_number"] or "-",
                t("items_scheduled", LANG): sched,
                t("executed_total", LANG): done,
                t("completion_rate", LANG): f"{(done/sched*100) if sched else 0:.0f}%",
            })
        if per_elder:
            st.dataframe(pd.DataFrame(per_elder).drop(columns=["id"]),
                         width="stretch", hide_index=True)

    with mtabs[1]:
        # ---- GOAL ACHIEVEMENT per resident ----------------------------------
        st.markdown("#### 🎯 מידת השגת יעדי הטיפול")
        st.caption("לכל יעד: אחוז הפעילויות שמקדמות אותו שבוצעו בפועל (30 יום)")
        ga_elder = st.selectbox(
            t("select_elder", LANG),
            options=[e["id"] for e in elders] if elders else [],
            format_func=lambda i: next(e["full_name"] for e in elders if e["id"] == i),
            key="ga_elder_picker",
        ) if elders else None
        if ga_elder:
            ach = _goal_achievement(conn, ga_elder, 30)
            if not ach:
                st.info("לדייר/ת זה אין עדיין יעדים. צור יעדים בלשונית 🎯 יעדי תוכנית הטיפול.")
            else:
                # overall (priority-weighted) achievement
                wsum = sum(g["priority"] for g in ach if g["pct"] is not None)
                wach = sum(g["priority"] * g["pct"] for g in ach if g["pct"] is not None)
                overall = (wach / wsum) if wsum else 0
                st.metric("מדד השגה כולל (משוקלל לפי עדיפות)", f"{overall:.0f}%")
                for g in ach:
                    stars = "⭐" * g["priority"]
                    if g["pct"] is None:
                        st.markdown(f"**{g['goal']}** {stars}")
                        st.caption("אין עדיין פעילויות מתוזמנות שמקדמות יעד זה")
                    else:
                        st.markdown(
                            f"**{g['goal']}** {stars} — "
                            f"{g['done']}/{g['planned']} בוצעו ({g['pct']:.0f}%)")
                        st.progress(min(1.0, g["pct"] / 100))

    with mtabs[2]:
        # ---- bulk regenerate plans -----------------------------------------
        with st.expander("🔄 צור תוכניות לכל הדיירים (לכל ימי השבוע)"):
            st.caption("מפעיל את האופטימייזר עבור כל דייר/ת לכל יום בשבוע הנוכחי")
            if st.button("✨ צור תוכניות עכשיו", type="primary", key="bulk_regen",
                         disabled=not perms.can("bulk_plans"),
                         help=perms.help_if_denied("bulk_plans")):
                import datetime as _dt
                import traceback as _tb
                from models.optimizer import generate_plan_for_elder as _gen
                today = _dt.date.today()
                week_start = today - _dt.timedelta(days=(today.weekday() + 1) % 7)
                ok_count = 0
                fail_count = 0
                errors = []
                progress = st.progress(0.0, text="מתחיל...")
                total = len(elders) * 7
                done = 0
                for e in elders:
                    for i in range(7):
                        plan_date = (week_start + _dt.timedelta(days=i)).isoformat()
                        done += 1
                        progress.progress(
                            done / total,
                            text=f"{e['full_name']} · {plan_date}",
                        )
                        try:
                            res = _gen(e["id"], plan_date)
                            ok_count += 1
                        except Exception as ex:
                            fail_count += 1
                            errors.append(
                                f"{e['full_name']} {plan_date}: "
                                f"{type(ex).__name__}: {ex}"
                            )
                progress.empty()
                st.success(f"✅ הצליח: {ok_count} תוכניות   ❌ נכשל: {fail_count}")
                if errors:
                    with st.expander("🐛 פרטי השגיאות"):
                        for err in errors[:20]:
                            st.code(err)

        # ---- FACILITY-WIDE WEEKLY GROUP-ACTIVITIES BOARD --------------------
        st.markdown("#### 🗓️ לוח פעילויות קבוצתיות שבועי למוסד")
        st.caption("לוח שבועי אחד לכל המוסד, שנבנה לתת את המענה הקבוצתי המיטבי "
                   "לצרכים וליעדי הטיפול של כלל הדיירים. לכל פעילות מוצג כמה דיירים "
                   "היא משרתת, וכיסוי המפגשים מתחלק באופן הוגן בין הדיירים.")
        if st.button("✨ צור לוח קבוצתי שבועי מיטבי", type="primary",
                     key="gen_facility_weekly",
                     disabled=not perms.can("bulk_plans"),
                     help=perms.help_if_denied("bulk_plans")):
            with st.spinner("בונה לוח שבועי לכלל הדיירים..."):
                fb, fc = _generate_facility_weekly(conn)
                st.session_state["facility_board"] = fb
                st.session_state["facility_cover"] = fc

        fb = st.session_state.get("facility_board")
        if fb:
            fc = st.session_state.get("facility_cover", [])
            if fc:
                counts = [r["count"] for r in fc]
                mcol = st.columns(3)
                mcol[0].metric("ממוצע מפגשים לדייר/ת בשבוע",
                               f"{sum(counts) / len(counts):.1f}")
                mcol[1].metric("מינימום לדייר/ת", min(counts))
                mcol[2].metric("מקסימום לדייר/ת", max(counts))
            CAT_HE = {"physical": "🏃 גופני", "cognitive": "🧠 קוגניטיבי",
                      "social": "👥 חברתי", "mental": "🌿 רגשי", "general": "📌 כללי"}
            for day in fb:
                if not day["sessions"]:
                    continue
                st.markdown(f"**📆 יום {day['name']}**  ·  {day['date']}")
                for s in day["sessions"]:
                    catlab = CAT_HE.get(s["category"], s["category"])
                    names = "، ".join(s["served_names"][:14])
                    more = (f" +{len(s['served_names']) - 14}"
                            if len(s["served_names"]) > 14 else "")
                    st.markdown(
                        f"<div class='board-session'>"
                        f"<div class='bs-top'>"
                        f"<span class='bs-time'>{_esc(s['time'])}</span>"
                        f"<b>{_esc(s['name'])}</b>"
                        f"<span class='bs-label'>{_esc(s['label'])} · {catlab}</span>"
                        f"<span class='bs-count'>👥 {s['served']} דיירים</span>"
                        f"</div>"
                        f"<div class='bs-names'>{_esc(names)}{more}</div></div>",
                        unsafe_allow_html=True,
                    )
            with st.expander("👥 כיסוי לפי דייר/ת (מס' מפגשים קבוצתיים בשבוע)"):
                st.dataframe(
                    pd.DataFrame(fc).rename(columns={
                        "name": "דייר/ת", "count": "מפגשים קבוצתיים בשבוע"}),
                    hide_index=True, width="stretch",
                )

    with mtabs[3]:
        # ---- STATISTICS CHARTS ---------------------------------------------
        st.markdown("#### 📈 גרפים סטטיסטיים")
        chart_view = st.radio(
            "סוג גרף",
            options=["by_elder", "by_date", "by_category"],
            horizontal=True,
            format_func=lambda v: {
                "by_elder": "👤 לפי דייר/ת",
                "by_date": "📅 לפי תאריך",
                "by_category": "🎯 לפי סוג פעילות",
            }[v],
            label_visibility="collapsed",
        )

        if chart_view == "by_elder":
            df_elder = pd.read_sql("""
                SELECT e.full_name AS elder,
                       COUNT(pi.id) AS scheduled,
                       COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END), 0) AS done
                FROM elders e
                LEFT JOIN daily_plans dp ON dp.elder_id = e.id AND dp.plan_date >= ?
                LEFT JOIN plan_items pi ON pi.plan_id = dp.id
                WHERE e.active = 1
                GROUP BY e.id, e.full_name
                ORDER BY scheduled DESC
            """, conn, params=(cutoff,))

            if df_elder.empty or df_elder["scheduled"].sum() == 0:
                st.info("אין עדיין מספיק נתונים לגרף.")
            else:
                df_elder.columns = ["דייר/ת", "מתוזמן", "בוצע"]
                st.markdown("#### פעילויות מתוכננות לעומת בוצעו")
                st.bar_chart(df_elder.set_index("דייר/ת")[["מתוזמן", "בוצע"]], color=CHART_PAIR,
                             height=320)

                df_elder["אחוז ביצוע"] = (
                    df_elder["בוצע"] / df_elder["מתוזמן"].clip(lower=1) * 100
                ).round(1)
                st.markdown("#### אחוז ביצוע (%)")
                st.bar_chart(df_elder.set_index("דייר/ת")["אחוז ביצוע"], color=CHART_ONE, height=280)

        elif chart_view == "by_date":
            df_date = pd.read_sql("""
                SELECT dp.plan_date AS plan_date,
                       COUNT(pi.id) AS scheduled,
                       COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END), 0) AS done
                FROM daily_plans dp
                LEFT JOIN plan_items pi ON pi.plan_id = dp.id
                WHERE dp.plan_date >= ?
                GROUP BY dp.plan_date
                ORDER BY dp.plan_date
            """, conn, params=(cutoff,))

            if df_date.empty:
                st.info("אין עדיין מספיק נתונים לגרף.")
            else:
                df_date.columns = ["תאריך", "מתוזמן", "בוצע"]
                st.markdown("#### פעילויות לפי תאריך")
                st.line_chart(df_date.set_index("תאריך")[["מתוזמן", "בוצע"]], color=CHART_PAIR,
                              height=320)

                df_date["אחוז ביצוע"] = (
                    df_date["בוצע"] / df_date["מתוזמן"].clip(lower=1) * 100
                ).round(1)
                st.markdown("#### אחוז ביצוע יומי (%)")
                st.area_chart(df_date.set_index("תאריך")["אחוז ביצוע"], color=CHART_ONE, height=240)

        else:  # by_category
            df_cat = pd.read_sql("""
                SELECT
                  CASE
                    WHEN ka.code IS NOT NULL THEN ka.category
                    WHEN ke.code IS NOT NULL THEN 'sport'
                    WHEN ep.id IS NOT NULL  THEN 'external'
                    WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                    WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                    ELSE 'general'
                  END AS category,
                  COUNT(pi.id) AS total,
                  COALESCE(SUM(CASE WHEN pi.executed=1 THEN 1 ELSE 0 END), 0) AS done
                FROM plan_items pi
                JOIN daily_plans dp ON dp.id = pi.plan_id
                LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
                LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
                LEFT JOIN external_programs ep ON ('EXT_' || ep.id) = pi.activity_code
                WHERE dp.plan_date >= ?
                GROUP BY category
                ORDER BY total DESC
            """, conn, params=(cutoff,))

            if df_cat.empty:
                st.info("אין עדיין מספיק נתונים לגרף.")
            else:
                cat_labels = {
                    "sport": "🏃 ספורט", "physical": "💪 פיזית",
                    "cognitive": "🧠 קוגניטיבית", "social": "👥 חברתית",
                    "mental": "🌿 נפשית", "medical": "🏥 רפואית",
                    "nursing": "🩺 סיעודית", "external": "🏛️ חיצונית",
                    "holiday": "🎉 חג", "general": "📌 כללי",
                }
                df_cat["category"] = df_cat["category"].map(
                    lambda c: cat_labels.get(c, c)
                )
                df_cat.columns = ["קטגוריה", "סהכ", "בוצעו"]

                # pie chart via Altair
                try:
                    import altair as alt
                    st.markdown("#### חלוקה לפי קטגוריה")
                    pie = (
                        alt.Chart(df_cat)
                        .mark_arc(innerRadius=50, outerRadius=130)
                        .encode(
                            theta=alt.Theta("סהכ:Q"),
                            color=alt.Color("קטגוריה:N",
                                            legend=alt.Legend(title="קטגוריה")),
                            tooltip=["קטגוריה", "סהכ", "בוצעו"],
                        )
                        .properties(height=380)
                    )
                    st.altair_chart(pie, width="stretch")
                except Exception as e:
                    st.caption("לא ניתן להציג את תרשים העוגה")

                st.markdown("#### עמודות - סך הכל ובוצעו")
                st.bar_chart(df_cat.set_index("קטגוריה")[["סהכ", "בוצעו"]], color=CHART_PAIR,
                             height=320)

                df_cat["אחוז ביצוע"] = (
                    df_cat["בוצעו"] / df_cat["סהכ"].clip(lower=1) * 100
                ).round(1)
                st.markdown("#### אחוז ביצוע לפי קטגוריה (%)")
                st.bar_chart(df_cat.set_index("קטגוריה")["אחוז ביצוע"], color=CHART_ONE, height=260)

    with mtabs[4]:
        st.markdown("#### " + t("report_summary", LANG))
        target_id = st.selectbox(
            t("select_elder", LANG),
            options=[e["id"] for e in elders] if elders else [],
            format_func=lambda i: next(e["full_name"] for e in elders if e["id"] == i),
        ) if elders else None

        ecols = st.columns(3)
        if target_id:
            # Generate the file when the button is clicked and keep the bytes in
            # session_state, so the download button stays put across the rerun it
            # triggers (a download_button nested inside the generate button's
            # `if` block vanishes on rerun — the file then never downloads).
            _exporters = [
                (ecols[0], "word", "📄 " + t("report_export_word", LANG),
                 report_export.elder_summary_docx,
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                (ecols[1], "pdf", "📕 " + t("report_export_pdf", LANG),
                 report_export.elder_summary_pdf, "application/pdf"),
                (ecols[2], "excel", "📊 " + t("report_export_excel", LANG),
                 report_export.elder_summary_xlsx,
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ]
            for _col, _key, _label, _fn, _mime in _exporters:
                with _col:
                    _sk = f"report_file_{_key}"
                    if st.button(_label, key=f"gen_{_key}",
                                 disabled=not perms.can("export_reports"),
                                 help=perms.help_if_denied("export_reports"),
                                 width="stretch"):
                        try:
                            out = _fn(conn, target_id, days_back, LANG)
                            with open(out, "rb") as f:
                                st.session_state[_sk] = {
                                    "name": Path(out).name, "data": f.read(),
                                    "elder": target_id}
                        except Exception as _ex:
                            st.session_state.pop(_sk, None)
                            st.error(f"{t('report_export_failed', LANG)}: {_ex}")
                    _rf = st.session_state.get(_sk)
                    if _rf and _rf.get("elder") == target_id:
                        st.download_button(
                            "⬇️ " + t("download", LANG), _rf["data"],
                            file_name=_rf["name"], mime=_mime,
                            key=f"dl_{_key}", width="stretch")

    conn.close()


# =====================================================================
# KNOWLEDGE VIEW
# =====================================================================
def view_knowledge(LANG: str):
    conn = get_connection()
    _page_header("knowledge", t('nav_knowledge', LANG), t("ph_knowledge", LANG))

    if st.button("🔄 " + t("refresh_kb", LANG), disabled=not perms.can("edit_kb"),
                 help=perms.help_if_denied("edit_kb")):
        counts = refresh_knowledge_banks(conn)
        st.success(json.dumps(counts))

    cols = st.columns(5)
    cols[0].metric(t("kb_diseases_count", LANG),
                   conn.execute("SELECT COUNT(*) FROM kb_diseases").fetchone()[0])
    cols[1].metric(t("kb_medications_count", LANG),
                   conn.execute("SELECT COUNT(*) FROM kb_medications").fetchone()[0])
    cols[2].metric(t("kb_conditions_count", LANG),
                   conn.execute("SELECT COUNT(*) FROM kb_conditions").fetchone()[0])
    cols[3].metric(t("kb_activities_count", LANG),
                   conn.execute("SELECT COUNT(*) FROM kb_activities").fetchone()[0])
    cols[4].metric(t("kb_exercises_count", LANG),
                   conn.execute("SELECT COUNT(*) FROM kb_exercises").fetchone()[0])

    tabs = st.tabs(["🦠 " + t("kb_tab_diseases", LANG), "💊 " + t("kb_tab_medications", LANG),
                    "🩺 " + t("kb_tab_conditions", LANG), "🎯 " + t("kb_tab_activities", LANG),
                    "🏃 " + t("exercises_section", LANG)])
    for tab, table in zip(tabs, ["kb_diseases", "kb_medications", "kb_conditions",
                                  "kb_activities", "kb_exercises"]):
        with tab:
            df = pd.read_sql(f"SELECT * FROM {table}", conn)
            st.dataframe(df, width="stretch", hide_index=True)

    # ---- 🌐 ONLINE DATA SOURCES ----------------------------------------
    st.markdown("---")
    st.markdown("### 🌐 מאגרי מידע מקוונים")
    st.caption("קישורים למאגרי ידע חיצוניים (מרשמי תרופות, סיווגי מחלות, מאגרי "
               "מחקר והנחיות). ניתן להוסיף ולמחוק מאגרים לפי הצורך.")

    CAT_LABELS = {
        "diseases": "🦠 מחלות", "medications": "💊 תרופות",
        "conditions": "🩺 מצבים", "activities": "🎯 פעילויות",
        "research": "🔬 מחקר", "general": "🌐 כללי",
    }
    src_rows = conn.execute(
        "SELECT * FROM kb_online_sources WHERE active = 1 ORDER BY id"
    ).fetchall()

    if src_rows:
        for s in src_rows:
            c1, c2 = st.columns([11, 1])
            with c1:
                cat = CAT_LABELS.get(s["category"], s["category"] or "🌐 כללי")
                desc = (f"<div style='color:#4b5563;font-size:0.9rem;"
                        f"margin-top:0.2rem;'>{s['description']}</div>"
                        if s["description"] else "")
                st.markdown(
                    f"<div style='padding:0.6rem 0.9rem;background:#f9fafb;"
                    f"border-right:5px solid #4f46e5;border-radius:8px;"
                    f"margin-bottom:0.5rem;'>"
                    f"<span style='background:#eef2ff;color:#4338ca;"
                    f"border-radius:999px;padding:0.1rem 0.6rem;font-size:0.8rem;"
                    f"font-weight:700;'>{cat}</span> "
                    f"<b>{s['name']}</b><br>"
                    f"<a href='{s['url']}' target='_blank' class='ltr-text' "
                    f"style='color:#4f46e5;'>{s['url']}</a>{desc}</div>",
                    unsafe_allow_html=True,
                )
            with c2:
                if st.button("🗑️", key=f"del_src_{s['id']}", help="מחק מאגר",
                             disabled=not perms.can("edit_kb")):
                    conn.execute("DELETE FROM kb_online_sources WHERE id = ?",
                                 (s["id"],))
                    conn.commit()
                    st.rerun()
    else:
        st.info("אין עדיין מאגרים מקוונים. הוסף מאגר ראשון למטה.")

    with st.expander("➕ הוספת מאגר מידע מקוון"):
        with st.form("add_online_source", clear_on_submit=True):
            nm = st.text_input("שם המאגר",
                               placeholder="לדוגמה: מאגר התרופות – משרד הבריאות")
            url = st.text_input("כתובת (URL)", placeholder="https://...")
            cat = st.selectbox("קטגוריה", options=list(CAT_LABELS.keys()),
                               format_func=lambda k: CAT_LABELS[k])
            desc = st.text_area("תיאור קצר",
                                placeholder="על מה המאגר ולמה הוא שימושי")
            if st.form_submit_button("➕ הוסף מאגר", type="primary",
                                     disabled=not perms.can("edit_kb")):
                if nm.strip() and url.strip():
                    u = url.strip()
                    if not (u.startswith("http://") or u.startswith("https://")):
                        u = "https://" + u
                    conn.execute(
                        "INSERT INTO kb_online_sources "
                        "(name, url, category, description) VALUES (?, ?, ?, ?)",
                        (nm.strip(), u, cat, desc.strip()),
                    )
                    conn.commit()
                    st.success("המאגר נוסף ✓")
                    st.rerun()
                else:
                    st.warning("יש להזין שם וכתובת")

    st.info("📋 כללי המוסד עברו ללשונית נפרדת בתפריט הצדדי: "
            "**📋 כללי המוסד**.")
    conn.close()


# =====================================================================
# COMMUNITY PROGRAMS & LINKS  (🌐 תוכניות וקישורים)
# =====================================================================
_RES_DOC_CATS = {
    "schedule": "🗓️ לוח פעילות שבועי", "program": "📘 תוכנית / חוברת",
    "flyer": "📣 פלייר / הודעה", "other": "📎 אחר",
}
_RES_LINK_CATS = {
    "municipality": "🏛️ עירייה", "community_center": "🎭 מתנ\"ס",
    "association": "🤝 עמותה לקשיש", "government": "🏢 ממשלה / זכויות",
    "other": "🔗 אחר",
}
_RES_LINK_COLOR = {
    "municipality": "#2E68A8", "community_center": "#7A4FAA",
    "association": "#1D6A56", "government": "#A15F0C", "other": "#56665F",
}


def _human_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def view_resources(LANG: str):
    conn = get_connection()
    _page_header("resources", t('nav_resources', LANG), t("ph_resources", LANG))
    can_manage = perms.can("manage_resources")
    org_id = _flag_org_id(conn)

    rtabs = st.tabs(["📄 " + t("res_tab_docs", LANG), "🔗 " + t("res_tab_links", LANG)])

    # ---- facility activity-program documents (uploads) -------------------
    with rtabs[0]:
        st.caption(t("res_docs_help", LANG))
        if can_manage:
            with st.form("res_upload", clear_on_submit=True):
                up = st.file_uploader(
                    t("res_upload_label", LANG),
                    type=["pdf", "xlsx", "xls", "docx", "doc", "png", "jpg",
                          "jpeg", "csv", "txt", "pptx"])
                uc = st.columns([2, 1.4])
                title = uc[0].text_input(t("res_doc_title", LANG))
                cat = uc[1].selectbox(t("res_doc_category", LANG),
                                      options=list(_RES_DOC_CATS.keys()),
                                      format_func=lambda k: _RES_DOC_CATS[k])
                if st.form_submit_button("⬆️ " + t("res_upload_btn", LANG),
                                         type="primary"):
                    if up is not None:
                        data = up.read()
                        conn.execute(
                            "INSERT INTO facility_documents (organization_id, title, "
                            "category, filename, mime, size, data, uploaded_by) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (org_id, title.strip() or up.name, cat, up.name,
                             up.type, len(data), data, _current_user() or ""))
                        conn.commit()
                        st.success(t("res_uploaded", LANG))
                        st.rerun()
                    else:
                        st.warning(t("res_pick_file", LANG))
        else:
            st.caption("ℹ️ " + perms.NO_PERMISSION)

        docs = conn.execute(
            "SELECT id, title, category, filename, mime, size, uploaded_by, "
            "uploaded_at FROM facility_documents WHERE organization_id IS ? "
            "ORDER BY uploaded_at DESC", (org_id,)).fetchall()
        if not docs:
            st.info(t("res_no_docs", LANG))
        for d in docs:
            c1, c2, c3 = st.columns([7, 2, 1])
            with c1:
                meta = " · ".join(p for p in (
                    _RES_DOC_CATS.get(d["category"], d["category"] or ""),
                    _esc(d["filename"] or ""), _human_size(d["size"]),
                    (f"העלה/תה {_esc(d['uploaded_by'])}" if d["uploaded_by"] else ""),
                ) if p)
                st.markdown(
                    f"<div class='flag-sumrow'>📄 <b>{_esc(d['title'] or d['filename'])}"
                    f"</b> <span class='fc-room'>{meta}</span></div>",
                    unsafe_allow_html=True)
            with c2:
                blob = conn.execute(
                    "SELECT data FROM facility_documents WHERE id = ?",
                    (d["id"],)).fetchone()["data"]
                st.download_button("⬇️ " + t("download", LANG), blob,
                                   file_name=d["filename"] or "document",
                                   mime=d["mime"] or "application/octet-stream",
                                   key=f"resdl_{d['id']}", width="stretch")
            with c3:
                if can_manage and st.button("🗑️", key=f"resdel_{d['id']}",
                                            help=t("delete", LANG)):
                    conn.execute("DELETE FROM facility_documents WHERE id = ?",
                                 (d["id"],))
                    conn.commit()
                    st.rerun()

    # ---- community links -------------------------------------------------
    with rtabs[1]:
        st.caption(t("res_links_help", LANG))
        links = conn.execute(
            "SELECT * FROM community_links WHERE organization_id IS ? AND active = 1 "
            "ORDER BY sort_order, id", (org_id,)).fetchall()
        if not links:
            st.info(t("res_no_links", LANG))
        for s in links:
            c1, c2 = st.columns([11, 1])
            with c1:
                cat = _RES_LINK_CATS.get(s["category"], s["category"] or "🔗 אחר")
                color = _RES_LINK_COLOR.get(s["category"], "#56665F")
                desc = (f"<div style='color:var(--muted);font-size:.9rem;"
                        f"margin-top:.2rem;'>{_esc(s['description'])}</div>"
                        if s["description"] else "")
                st.markdown(
                    f"<div style='padding:.6rem .9rem;background:var(--card);"
                    f"border-inline-start:5px solid {color};border:1px solid var(--line);"
                    f"border-radius:10px;margin-bottom:.5rem;'>"
                    f"<span style='background:{color}1A;color:{color};"
                    f"border-radius:999px;padding:.1rem .6rem;font-size:.8rem;"
                    f"font-weight:700;'>{cat}</span> "
                    f"<b>{_esc(s['name'])}</b><br>"
                    f"<a href='{_esc(s['url'])}' target='_blank' rel='noopener' "
                    f"class='ltr-text' style='color:{color};'>{_esc(s['url'])}</a>"
                    f"{desc}</div>",
                    unsafe_allow_html=True)
            with c2:
                if can_manage and st.button("🗑️", key=f"reslink_del_{s['id']}",
                                            help=t("delete", LANG)):
                    conn.execute("DELETE FROM community_links WHERE id = ?",
                                 (s["id"],))
                    conn.commit()
                    st.rerun()

        if can_manage:
            with st.expander("➕ " + t("res_add_link", LANG)):
                with st.form("add_comm_link", clear_on_submit=True):
                    nm = st.text_input(t("res_link_name", LANG),
                                       placeholder="לדוגמה: עיריית באר שבע")
                    url = st.text_input("URL", placeholder="https://...")
                    cat = st.selectbox(t("res_doc_category", LANG),
                                       options=list(_RES_LINK_CATS.keys()),
                                       format_func=lambda k: _RES_LINK_CATS[k])
                    desc = st.text_area(t("res_link_desc", LANG))
                    if st.form_submit_button("➕ " + t("save", LANG), type="primary"):
                        if nm.strip() and url.strip():
                            u = url.strip()
                            if not (u.startswith("http://") or u.startswith("https://")):
                                u = "https://" + u
                            conn.execute(
                                "INSERT INTO community_links (organization_id, name, "
                                "url, category, description) VALUES (?, ?, ?, ?, ?)",
                                (org_id, nm.strip(), u, cat, desc.strip()))
                            conn.commit()
                            st.success(t("res_link_added", LANG))
                            st.rerun()
                        else:
                            st.warning(t("res_need_name_url", LANG))

    conn.close()


# =====================================================================
# RULES VIEW  (📋 כללי המוסד) — dedicated tab
# =====================================================================
def view_rules(LANG: str):
    from models import rules_doc
    from models.optimizer import parse_institution_rules

    _page_header("rules", t('nav_rules', LANG), t("ph_rules", LANG))
    st.caption(
        "בנק הכללים נשמר בקובץ Word: `knowledge_banks/rules_bank.docx`. "
        "האופטימייזר קורא אותו מחדש בכל יצירת תוכנית. "
        "כל שורה היא כלל אחד."
    )

    rules_list = rules_doc.read_rules()

    # ---- (A) FREE-TEXT EDITOR (primary - one rule per line) ----
    st.markdown("### 📝 עריכת הכללים (מלל חופשי - שורה לכל כלל)")
    bulk_text = st.text_area(
        "כללי המוסד",
        value="\n".join(rules_list),
        height=280,
        key="rules_bulk_editor",
        label_visibility="collapsed",
        placeholder=(
            "כל שורה = כלל אחד. לדוגמה:\n"
            "אין פעילות אחרי 20:00\n"
            "אין פעילות לפני 08:00\n"
            "ארוחת ערב ב-18:00 בחדר האוכל המרכזי\n"
            "ביקור משפחה - עד 3 איש בו זמנית\n"
            "אין פעילות חיצונית ביום שבת"
        ),
    )
    bcols = st.columns([2, 2, 6])
    if bcols[0].button("💾 שמור כללים", type="primary",
                       key="rules_save", width="stretch",
                       disabled=not perms.can("edit_rules"),
                       help=perms.help_if_denied("edit_rules")):
        rules_doc.set_rules_from_text(bulk_text)
        st.success("הכללים נשמרו לקובץ Word ✓")
        st.rerun()
    if bcols[1].button("🗑️ מחק הכל", key="rules_clear_all",
                       width="stretch", disabled=not perms.can("edit_rules"),
                       help=perms.help_if_denied("edit_rules")):
        rules_doc.write_rules([])
        st.success("כל הכללים נמחקו")
        st.rerun()

    st.markdown("---")

    # ---- (B) QUICK-ADD a single rule ----
    st.markdown("### ➕ הוספת כלל מהירה")
    with st.form("rules_quick_add", clear_on_submit=True):
        acols = st.columns([6, 1])
        new_rule = acols[0].text_input(
            "כלל חדש",
            placeholder="לדוגמה: אין פעילות אחרי 20:00",
            label_visibility="collapsed",
        )
        if acols[1].form_submit_button("➕ הוסף", type="primary",
                                       width="stretch",
                                       disabled=not perms.can("edit_rules")):
            if new_rule.strip():
                rules_doc.add_rule(new_rule.strip())
                st.toast("✓ הכלל נוסף")
                st.rerun()
            else:
                st.warning("יש להזין טקסט")

    st.markdown("---")

    # ---- (C) RULES LIST with per-rule delete + enforcement badge ----
    st.markdown(f"### 📜 הכללים הקיימים ({len(rules_list)})")
    if rules_list:
        import re as _re_ui
        for idx, rule in enumerate(rules_list):
            rcols = st.columns([9, 1])
            with rcols[0]:
                has_time = bool(_re_ui.search(r"\d{1,2}:\d{2}", rule))
                has_forbid = any(k in rule for k in
                                 ("אין", "אסור", "no ", "not "))
                has_when = any(k in rule for k in
                               ("אחרי", "after", "לפני", "before", "עד "))
                is_enforced = has_time and has_forbid and has_when
                badge = "🤖 נאכף אוטומטית" if is_enforced else "👁️ לידיעת הצוות"
                badge_color = "#059669" if is_enforced else "#4b5563"
                st.markdown(
                    f"<div style='padding:0.6rem 0.9rem;background:#f9fafb;"
                    f"border-right:5px solid {badge_color};"
                    f"border-radius:8px;margin-bottom:0.5rem;'>"
                    f"<span style='font-weight:700;color:#374151;'>{idx+1}.</span> "
                    f"<span style='font-size:1.02rem;'>{rule}</span> "
                    f"<span style='background:{badge_color}20;color:{badge_color};"
                    f"padding:2px 10px;border-radius:999px;font-size:0.78rem;"
                    f"font-weight:600;margin-right:0.5rem;'>{badge}</span></div>",
                    unsafe_allow_html=True,
                )
            with rcols[1]:
                if st.button("🗑️", key=f"rule_del_{idx}",
                             help="מחק כלל זה", width="stretch",
                             disabled=not perms.can("edit_rules")):
                    rules_doc.delete_rule(idx)
                    st.toast(f"נמחק: {rule[:40]}")
                    st.rerun()
    else:
        st.info("אין כללים עדיין. הוסף בעורך למעלה ⬆️")

    # ---- (D) what the optimizer enforces + download ----
    st.markdown("---")
    ecols = st.columns([1, 1, 2])
    parsed = parse_institution_rules("\n".join(rules_list))
    after_val = parsed["no_activity_after_minutes"]
    ecols[0].metric(
        "🚫 אסור פעילות אחרי",
        f"{after_val//60:02d}:{after_val%60:02d}" if after_val else "—",
    )
    before_val = parsed["no_activity_before_minutes"]
    ecols[1].metric(
        "🚫 אסור פעילות לפני",
        f"{before_val//60:02d}:{before_val%60:02d}" if before_val else "—",
    )
    with ecols[2]:
        st.caption(
            "⚠️ רק כללי **זמן** (אין פעילות אחרי/לפני HH:MM) נאכפים אוטומטית. "
            "שאר הכללים מוצגים לצוות בבאנר המוסד אצל כל דייר/ת."
        )
        try:
            if rules_doc.RULES_DOC_PATH.exists():
                with open(rules_doc.RULES_DOC_PATH, "rb") as _f:
                    st.download_button(
                        "⬇️ הורד את קובץ הכללים (Word)",
                        _f.read(),
                        file_name="rules_bank.docx",
                        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
        except Exception:
            pass

    # ---- (E) FLAG POLICY — free text, system manager only ----
    st.markdown("---")
    st.markdown("### 🚩 " + t("flag_policy_title", LANG))
    st.caption(t("flag_policy_help", LANG))
    _rc = get_connection()
    _org = _rc.execute(
        "SELECT o.id AS id, o.flag_policy AS flag_policy FROM organizations o "
        "JOIN elders e ON e.organization_id = o.id WHERE e.active = 1 "
        "ORDER BY e.id LIMIT 1").fetchone()
    if _org is None:
        _org = _rc.execute(
            "SELECT id, flag_policy FROM organizations ORDER BY id LIMIT 1").fetchone()
    _can_policy = perms.can("edit_flag_policy")
    _policy = st.text_area(
        t("flag_policy_title", LANG),
        value=(_org["flag_policy"] if _org and _org["flag_policy"] else ""),
        height=200, key="flag_policy_editor", disabled=not _can_policy,
        label_visibility="collapsed", placeholder=t("flag_policy_ph", LANG))
    if not _can_policy:
        st.caption("🔒 " + t("flag_policy_locked", LANG))
    elif st.button("💾 " + t("save", LANG), key="flag_policy_save", type="primary"):
        if _org:
            _rc.execute("UPDATE organizations SET flag_policy = ? WHERE id = ?",
                        (_policy.strip(), _org["id"]))
            _rc.commit()
            st.success(t("flags_saved", LANG))
            st.rerun()
    _rc.close()


# =====================================================================
# CARE PLAN TRACKING VIEW  (📌 מעקב תוכנית הטיפול)
# =====================================================================
# reason value -> translation key. 'refused' feeds the optimizer penalty.
TRACK_REASONS = [
    ("no_desire_refused", "reason_no_desire"),   # → stored as 'refused'
    ("health", "reason_health"),
    ("unavailable", "unavailable"),
    ("weather", "weather"),
    ("other", "other"),
]
# map UI reason value to the stored skipped_reason
_REASON_STORE = {"no_desire_refused": "refused", "health": "health",
                 "unavailable": "unavailable", "weather": "weather",
                 "other": "other"}
_REASON_FROM_STORE = {v: k for k, v in _REASON_STORE.items()}


def view_tracking(LANG: str):
    conn = get_connection()
    _page_header("tracking", t('nav_tracking', LANG), t("ph_tracking", LANG))
    st.caption(t("tracking_help", LANG))

    elders = _list_elders(conn)
    if not elders:
        st.info(t("no_elder_selected", LANG))
        conn.close()
        return

    # resident follows the sidebar switcher (single source of truth)
    elder_id = _current_elder_id(conn)
    _resident_banner(conn, elder_id, LANG)
    rng = st.selectbox(
        t("tracking_range", LANG),
        options=[7, 14, 30],
        format_func=lambda d: {7: t("tracking_last7", LANG),
                               14: t("tracking_last14", LANG),
                               30: t("tracking_last30", LANG)}[d],
        key="track_range",
    )
    cutoff = (dt.date.today() - dt.timedelta(days=rng)).isoformat()
    today_iso = dt.date.today().isoformat()

    items = conn.execute("""
        SELECT pi.*, dp.plan_date AS plan_date,
               COALESCE(ka.name_he, ke.name_he, ep.name,
                 CASE pi.activity_code
                   WHEN 'MEAL_BREAKFAST' THEN 'ארוחת בוקר'
                   WHEN 'MEAL_LUNCH' THEN 'ארוחת צהריים'
                   WHEN 'MEAL_DINNER' THEN 'ארוחת ערב' END) AS name_he,
               CASE
                 WHEN pi.activity_code LIKE 'MEAL_%' THEN 'meal'
                 WHEN ka.code IS NOT NULL THEN ka.category
                 WHEN ke.code IS NOT NULL THEN 'sport'
                 WHEN ep.id IS NOT NULL THEN 'external'
                 WHEN pi.activity_code LIKE 'FAM_%' THEN 'family'
                 WHEN pi.activity_code LIKE 'HOL_%' THEN 'holiday'
                 ELSE 'general' END AS category
        FROM plan_items pi
        JOIN daily_plans dp ON dp.id = pi.plan_id
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
        LEFT JOIN external_programs ep ON ('EXT_' || ep.id) = pi.activity_code
        WHERE dp.elder_id = ? AND dp.plan_date >= ? AND dp.plan_date <= ?
          AND pi.activity_code NOT LIKE 'MEAL_%'
        ORDER BY dp.plan_date DESC,
          CASE pi.time_slot WHEN 'morning' THEN 1 WHEN 'noon' THEN 2
               WHEN 'afternoon' THEN 3 WHEN 'evening' THEN 4 ELSE 5 END,
          pi.start_time
    """, (elder_id, cutoff, today_iso)).fetchall()

    if not items:
        st.info(t("tracking_no_items", LANG))
        conn.close()
        return

    done = sum(1 for i in items if i["executed"])
    skipped = sum(1 for i in items if not i["executed"] and i["skipped_reason"])
    pending = len(items) - done - skipped
    scols = st.columns(4)
    scols[0].metric(t("tracking_summary_done", LANG), done)
    scols[1].metric(t("tracking_summary_skipped", LANG), skipped)
    scols[2].metric(t("tracking_summary_pending", LANG), pending)
    scols[3].metric(t("completion_rate", LANG),
                    f"{(done/len(items)*100) if items else 0:.0f}%")

    # most-refused (30 days) — shows the optimizer weighting input
    refused = conn.execute("""
        SELECT COALESCE(ka.name_he, ke.name_he, ep.name, pi.activity_code) AS nm,
               COUNT(*) AS cnt
        FROM plan_items pi
        JOIN daily_plans dp ON dp.id = pi.plan_id
        LEFT JOIN kb_activities ka ON ka.code = pi.activity_code
        LEFT JOIN kb_exercises  ke ON ke.code = pi.activity_code
        LEFT JOIN external_programs ep ON ('EXT_' || ep.id) = pi.activity_code
        WHERE dp.elder_id = ? AND dp.plan_date >= ?
          AND pi.executed = 0 AND pi.skipped_reason = 'refused'
        GROUP BY nm ORDER BY cnt DESC LIMIT 5
    """, (elder_id, (dt.date.today() - dt.timedelta(days=30)).isoformat())).fetchall()
    if refused:
        with st.expander(f"⚖️ {t('tracking_most_refused', LANG)}", expanded=False):
            for r in refused:
                st.markdown(f"• **{r['nm']}** — {r['cnt']}× → "
                            f"עונש בתכנון: −{r['cnt']*8} נקודות")

    st.markdown("---")

    # group by date
    current_date = None
    for it in items:
        if it["plan_date"] != current_date:
            current_date = it["plan_date"]
            try:
                dobj = dt.date.fromisoformat(current_date)
                dname = t(HEBREW_DAYS[day_index_hebrew(dobj)], LANG)
                st.markdown(f"<div class='day-divider'>{dname} · {hebrew_date(dobj)}</div>",
                            unsafe_allow_html=True)
            except Exception:
                st.markdown(f"<div class='day-divider'>{_esc(current_date)}</div>",
                            unsafe_allow_html=True)

        c = styling.category_color(it["category"] or "general")
        with st.container(border=True):
            cols = st.columns([3, 1, 1])
            with cols[0]:
                _st = ("done" if it["executed"]
                       else ("skip" if it["skipped_reason"] else "pending"))
                _st_label = {"done": t("tracking_done", LANG),
                             "skip": t("tracking_not_done", LANG),
                             "pending": "טרם סומן"}[_st]
                st.markdown(
                    f"<div class='plan-item' style='--cat:{c['border']}'>"
                    f"<span class='pi-time'>{_esc(it['start_time'])}</span>"
                    f"<span class='pi-title'>{_esc(labels.item_name(it['activity_code'], it['name_he']))}</span>"
                    f"<span class='status-pill {_st}'>{_esc(_st_label)}</span></div>",
                    unsafe_allow_html=True,
                )
                if it["executed"]:
                    st.caption(f"✅ {t('tracking_done', LANG)}"
                               + (f" · {it['executed_at'][:16]}"
                                  if it["executed_at"] else ""))
                elif it["skipped_reason"]:
                    stored = it["skipped_reason"]
                    ui_reason = _REASON_FROM_STORE.get(stored, "other")
                    rlabel = t(dict(TRACK_REASONS).get(ui_reason, "other"), LANG)
                    st.warning(f"❌ {t('tracking_not_done', LANG)} · {rlabel}")
                if it["execution_notes"]:
                    st.caption(f"📝 {it['execution_notes']}")
                _ub = it["updated_by"] if "updated_by" in it.keys() else None
                if _ub and (it["executed"] or it["skipped_reason"]):
                    st.caption(f'✍️ נרשם ע"י {_ub}')
            with cols[1]:
                if not it["executed"]:
                    if st.button("✅ " + t("tracking_done", LANG),
                                 key=f"tk_done_{it['id']}", width="stretch"):
                        conn.execute(
                            "UPDATE plan_items SET executed=1, "
                            "executed_at=CURRENT_TIMESTAMP, skipped_reason=NULL, "
                            "updated_by=? WHERE id=?", (_current_user(), it["id"]))
                        conn.commit()
                        st.rerun()
                else:
                    if st.button("↩️ " + t("tracking_reset", LANG),
                                 key=f"tk_reset_{it['id']}", width="stretch"):
                        conn.execute(
                            "UPDATE plan_items SET executed=0, executed_at=NULL "
                            "WHERE id=?", (it["id"],))
                        conn.commit()
                        st.rerun()
            with cols[2]:
                if not it["executed"]:
                    with st.popover("❌ " + t("tracking_not_done", LANG),
                                    width="stretch"):
                        cur_stored = it["skipped_reason"] or "refused"
                        cur_ui = _REASON_FROM_STORE.get(cur_stored, "no_desire_refused")
                        reason = st.selectbox(
                            t("skip_reason", LANG),
                            options=[r[0] for r in TRACK_REASONS],
                            index=[r[0] for r in TRACK_REASONS].index(cur_ui)
                            if cur_ui in [r[0] for r in TRACK_REASONS] else 0,
                            format_func=lambda v: t(dict(TRACK_REASONS)[v], LANG),
                            key=f"tk_reason_{it['id']}",
                        )
                        note = st.text_area(
                            t("execution_notes", LANG),
                            value=it["execution_notes"] or "",
                            key=f"tk_note_{it['id']}", height=80,
                        )
                        if st.button("💾 " + t("save", LANG),
                                     key=f"tk_save_{it['id']}",
                                     type="primary", width="stretch"):
                            conn.execute(
                                "UPDATE plan_items SET executed=0, "
                                "skipped_reason=?, execution_notes=?, updated_by=? "
                                "WHERE id=?",
                                (_REASON_STORE.get(reason, "other"), note,
                                 _current_user(), it["id"]))
                            conn.commit()
                            st.rerun()

            # ---- instructor review of the resident for this activity ----
            cur_rating = it["instructor_rating"]
            rating_badge = (f"⭐{cur_rating}" if cur_rating
                            else t("instructor_rating_none", LANG))
            with st.expander(f"👩‍🏫 {t('instructor_review_title', LANG)} · {rating_badge}"):
                rate_opts = [5, 4, 3, 2, 1]
                default_idx = (rate_opts.index(int(cur_rating))
                               if cur_rating in rate_opts else 2)
                new_rating = st.selectbox(
                    t("instructor_rating_label", LANG),
                    options=rate_opts,
                    index=default_idx,
                    format_func=lambda r: "⭐" * r + f"  {t(f'rate_{r}', LANG)}",
                    key=f"rate_{it['id']}",
                )
                new_review = st.text_area(
                    t("instructor_review_label", LANG),
                    value=it["instructor_review"] or "",
                    key=f"review_{it['id']}", height=80,
                )
                if st.button("💾 " + t("save", LANG),
                             key=f"review_save_{it['id']}",
                             type="primary"):
                    conn.execute(
                        "UPDATE plan_items SET instructor_rating=?, "
                        "instructor_review=?, updated_by=? WHERE id=?",
                        (int(new_rating), new_review, _current_user(), it["id"]))
                    conn.commit()
                    st.success(t("instructor_review_saved", LANG))
                    st.rerun()

    conn.close()


# =====================================================================
# CARE PLAN GOALS VIEW  (🎯 יעדי תוכנית הטיפול)
# =====================================================================
def view_goals(LANG: str):
    from models import goals as goals_mod
    from models.optimizer import load_elder_context

    conn = get_connection()
    _page_header("goals", t('nav_goals', LANG), t("ph_goals", LANG))
    st.caption(t("goals_help", LANG))

    elders = _list_elders(conn)
    if not elders:
        st.info(t("no_elder_selected", LANG))
        conn.close()
        return

    # resident follows the sidebar switcher (single source of truth)
    elder_id = _current_elder_id(conn)
    _resident_banner(conn, elder_id, LANG)

    goals = goals_mod.load_goals(conn, elder_id, active_only=False)

    # --- generate / regenerate buttons ---
    gcols = st.columns([2, 2, 4])
    if not goals:
        if gcols[0].button("✨ " + t("goals_generate", LANG), type="primary",
                           key="goals_gen"):
            try:
                ctx = load_elder_context(conn, elder_id)
                goals_mod.regenerate_goals(conn, elder_id, ctx.needs, ctx.need_weights)
                st.success(t("goals_saved", LANG))
                st.rerun()
            except Exception as e:
                st.error(t("error_generic", LANG) + str(e))
    else:
        if gcols[0].button("🔄 " + t("goals_regenerate", LANG),
                           key="goals_regen"):
            try:
                ctx = load_elder_context(conn, elder_id)
                goals_mod.regenerate_goals(conn, elder_id, ctx.needs, ctx.need_weights)
                st.success(t("goals_saved", LANG))
                st.rerun()
            except Exception as e:
                st.error(t("error_generic", LANG) + str(e))

    st.markdown("---")

    if not goals:
        st.info(t("goals_none", LANG))
    else:
        st.markdown(f"### 📜 {t('goals_existing', LANG)} ({len(goals)})")
        # editable rows (no form, so delete buttons work alongside edits)
        for g in goals:
            gid = g["id"]
            src_label = (t("goal_source_auto", LANG) if g["source"] == "auto"
                         else t("goal_source_manual", LANG))
            src_color = "#2563eb" if g["source"] == "auto" else "#7c3aed"
            with st.container(border=True):
                cols = st.columns([6, 2, 1, 1])
                new_text = cols[0].text_input(
                    t("goal_text", LANG), value=g["goal_text"],
                    key=f"gtext_{gid}", label_visibility="collapsed",
                )
                new_prio = cols[1].selectbox(
                    t("goal_priority", LANG),
                    options=[5, 4, 3, 2, 1],
                    index=[5, 4, 3, 2, 1].index(int(g["priority"]))
                    if int(g["priority"]) in [5, 4, 3, 2, 1] else 2,
                    format_func=lambda p: "⭐" * p,
                    key=f"gprio_{gid}", label_visibility="collapsed",
                )
                new_active = cols[2].checkbox(
                    t("goal_active", LANG), value=bool(g["active"]),
                    key=f"gact_{gid}",
                )
                if cols[3].button("🗑️", key=f"gdel_{gid}", help="מחק",
                                  width="stretch"):
                    conn.execute("DELETE FROM care_goals WHERE id = ?", (gid,))
                    conn.commit()
                    st.rerun()
                # tags + source badge
                _goal_tags = (labels.tags_html(g["target_tags"])
                              or "<span class='why-chip soft'>ללא קישור לסוג פעילות</span>")
                st.markdown(
                    f"<span style='background:{src_color}20;color:{src_color};"
                    f"padding:1px 8px;border-radius:999px;font-size:0.72rem;"
                    f"font-weight:600;'>{src_label}</span> "
                    f"<span class='goal-tags'>{_goal_tags}</span>",
                    unsafe_allow_html=True,
                )

        if st.button("💾 " + t("save", LANG), type="primary", key="goals_save_all"):
            cur = conn.cursor()
            for g in goals:
                gid = g["id"]
                cur.execute(
                    "UPDATE care_goals SET goal_text=?, priority=?, active=?, "
                    "source=CASE WHEN source='auto' AND goal_text<>? "
                    "THEN 'manual' ELSE source END WHERE id=?",
                    (st.session_state.get(f"gtext_{gid}", g["goal_text"]),
                     int(st.session_state.get(f"gprio_{gid}", g["priority"])),
                     int(bool(st.session_state.get(f"gact_{gid}", g["active"]))),
                     st.session_state.get(f"gtext_{gid}", g["goal_text"]),
                     gid),
                )
            conn.commit()
            st.success(t("goals_saved", LANG))
            st.rerun()

    # --- add a new manual goal ---
    st.markdown("---")
    st.markdown(f"### ➕ {t('goal_add', LANG)}")
    with st.form("add_goal_form", clear_on_submit=True):
        acols = st.columns([6, 2, 1])
        add_text = acols[0].text_input(
            t("goal_text", LANG),
            placeholder="לדוגמה: לצאת לחצר לפחות פעם ביום",
            label_visibility="collapsed",
        )
        add_prio = acols[1].selectbox(
            t("goal_priority", LANG), options=[5, 4, 3, 2, 1], index=2,
            format_func=lambda p: "⭐" * p, label_visibility="collapsed",
        )
        if acols[2].form_submit_button("➕", type="primary", width="stretch"):
            if add_text.strip():
                conn.execute(
                    "INSERT INTO care_goals "
                    "(elder_id, goal_text, target_tags, priority, source, active) "
                    "VALUES (?, ?, '', ?, 'manual', 1)",
                    (elder_id, add_text.strip(), int(add_prio)),
                )
                conn.commit()
                st.toast("✓")
                st.rerun()
            else:
                st.warning("יש להזין טקסט")

    conn.close()


# =====================================================================
# DAILY / WEEKLY CARE PLAN — dedicated resident sub-views (moved out of the
# profile tabs; they follow the sidebar resident switcher)
# =====================================================================
def view_daily(LANG: str):
    conn = get_connection()
    _page_header("daily", t('nav_daily_plan', LANG), t("ph_daily", LANG))
    if not _list_elders(conn):
        st.info(t("no_elder_selected", LANG))
        conn.close()
        return
    elder_id = _current_elder_id(conn)
    _resident_banner(conn, elder_id, LANG)
    _render_daily_plan_tab(conn, elder_id, LANG)
    conn.close()


def view_weekly(LANG: str):
    conn = get_connection()
    _page_header("weekly", t('nav_weekly_plan', LANG), t("ph_weekly", LANG))
    if not _list_elders(conn):
        st.info(t("no_elder_selected", LANG))
        conn.close()
        return
    elder_id = _current_elder_id(conn)
    _resident_banner(conn, elder_id, LANG)
    _render_weekly_plan_tab(conn, elder_id, LANG)
    conn.close()


# =====================================================================
# ACCESSIBILITY STATEMENT (♿ הצהרת נגישות) — required by Israeli regulation
# =====================================================================
def view_accessibility(LANG: str):
    today_str = dt.date.today().strftime("%d/%m/%Y")
    _page_header("accessibility", "הצהרת נגישות", t("ph_accessibility", LANG))
    st.markdown(
        "אנו רואים חשיבות רבה במתן שירות שוויוני ונגיש לכלל המשתמשים, "
        "לרבות אנשים עם מוגבלות. מערכת זו נבנתה במטרה לעמוד בהוראות "
        "**תקנות שוויון זכויות לאנשים עם מוגבלות (התאמות נגישות לשירות), "
        "התשע\"ג-2013**, ובתקן הישראלי **ת\"י 5568** לנגישות תכנים באינטרנט, "
        "ברמת התאמה **AA** (המבוסס על הנחיות **WCAG 2.0**)."
    )

    st.markdown("### מה נעשה להנגשת המערכת")
    st.markdown(
        "- **ניגודיות צבעים תקנית** — יחס של 4.5:1 לפחות בין טקסט לרקע בכל הממשק.\n"
        "- **גופן ברור וקריא** (Assistant), גודל טקסט מוגדל וריווח שורות נדיב.\n"
        "- **ניווט מלא במקלדת** עם סימון מיקוד (focus) בולט וברור.\n"
        "- **קישור \"דלג לתוכן הראשי\"** בתחילת כל עמוד (מופיע בעת ניווט במקלדת).\n"
        "- **תמיכה מלאה בעברית מימין לשמאל** (RTL).\n"
        "- **התאמה למכשירים ניידים** וטלפונים.\n"
        "- **כיבוד העדפת המשתמש להפחתת אנימציות** (Reduce Motion) של מערכת ההפעלה.\n"
        "- **תוויות טקסט (aria-label)** לרכיבים אינטראקטיביים עבור קוראי מסך."
    )

    st.markdown("### מגבלות ידועות")
    st.markdown(
        "המערכת מבוססת על תשתית קוד־פתוח (Streamlit) הכוללת רכיבים של צד שלישי, "
        "ולכן ייתכן שחלק מהרכיבים אינם נגישים באופן מלא. אנו פועלים לשיפור מתמיד. "
        "⚠️ **חשוב:** אישור נגישות פורמלי מחייב בדיקה של מורשה נגישות מוסמך. מסמך "
        "זה מתאר את מאמצי ההנגשה שבוצעו ואינו מהווה אישור מורשה נגישות."
    )

    st.markdown("### פנייה בנושא נגישות")
    st.info(
        "נתקלתם בקושי בשימוש או שיש לכם הצעה לשיפור הנגישות? נשמח לשמוע ולסייע:\n\n"
        "📧 **דוא\"ל רכז/ת הנגישות:** eyal.shevet.achim@gmail.com\n\n"
        "☎️ **טלפון:** _(יש להשלים את מספר הטלפון של רכז/ת הנגישות בארגון)_\n\n"
        "נטפל בפנייתכם בהקדם האפשרי."
    )
    st.caption(f"תאריך עדכון ההצהרה: {today_str}")


# =====================================================================
# STAFF & PERMISSIONS (בעלי תפקידים והרשאות) — moved here from the sidebar
# =====================================================================
def view_staff(LANG: str):
    conn = get_connection()
    _page_header("staff", t("nav_staff", LANG), t("ph_staff", LANG))
    staff = conn.execute(
        "SELECT id, organization_id, role_key, role_label, name, phone, email, notes "
        "FROM org_staff WHERE active = 1 ORDER BY sort_order, id"
    ).fetchall()
    org_id = staff[0]["organization_id"] if staff else (
        (conn.execute("SELECT id FROM organizations LIMIT 1").fetchone() or [None])[0]
    )
    can_edit = perms.can("manage_staff")
    if not can_edit:
        st.info("צפייה בלבד. ניהול בעלי תפקידים זמין להנהלת המוסד.")

    # ---- the role-holders, as cards ----
    cols = st.columns(3)
    for i, srow in enumerate(staff):
        prof = perms.PROFILES[perms.profile_of(srow["role_key"])]
        me = srow["id"] == st.session_state.get("current_user_id")
        me_tag = ' <span class="me-tag">מחובר/ת</span>' if me else ''
        with cols[i % 3]:
            st.markdown(
                f"<div class='staff-card{' me' if me else ''}'>"
                f"<div class='staff-card-role'>{_esc(srow['role_label'])}</div>"
                f"<div class='staff-card-name'>{_esc(srow['name'])}{me_tag}</div>"
                + (f"<div class='staff-card-row'>📞 <span class='ltr-text'>{_esc(srow['phone'])}</span></div>"
                   if srow["phone"] else "")
                + (f"<div class='staff-card-row'>✉️ <span class='ltr-text'>{_esc(srow['email'])}</span></div>"
                   if srow["email"] else "")
                + f"<span class='perm-chip'>🔐 {_esc(prof['label'])}</span></div>",
                unsafe_allow_html=True,
            )

    # ---- manage role-holders (add / edit / remove) — same fields as before,
    #      plus the permission level ----
    st.markdown("#### ⚙️ ניהול בעלי תפקידים")
    opts = [s["id"] for s in staff] + ["new"]
    _nxt = st.session_state.pop("_staff_pick_next", None)   # set by add / delete
    if _nxt is not None:
        st.session_state.staff_pick = _nxt if _nxt in opts else opts[0]
    elif st.session_state.get("staff_pick") not in opts:
        st.session_state.pop("staff_pick", None)
    pick = st.selectbox(
        "בעל/ת תפקיד לעריכה",
        options=opts,
        format_func=lambda i: "➕ בעל/ת תפקיד חדש/ה" if i == "new" else next(
            (f"{s['name']} · {s['role_label']}" for s in staff if s["id"] == i), "-"),
        key="staff_pick",
    )
    person = next((s for s in staff if s["id"] == pick), None)
    role_keys = [k for k, _ in perms.ROLE_OPTIONS]
    role_names = dict(perms.ROLE_OPTIONS)
    cur_key = (person["role_key"] if person else "instructor")
    with st.form(f"staff_form_{pick}"):
        fc = st.columns(2)
        f_role = fc[0].text_input("תפקיד", value=(person["role_label"] if person else ""))
        f_name = fc[1].text_input("שם", value=((person["name"] if person else "") or ""))
        f_phone = fc[0].text_input("טלפון", value=((person["phone"] if person else "") or ""))
        f_email = fc[1].text_input("אימייל", value=((person["email"] if person else "") or ""))
        f_key = st.selectbox(
            "הרשאה",
            options=role_keys,
            index=role_keys.index(cur_key) if cur_key in role_keys else 2,
            format_func=lambda k: f"{role_names[k]} · {perms.PROFILES[perms.profile_of(k)]['label']}",
        )
        bc = st.columns(3)
        do_save = bc[0].form_submit_button("💾 שמור", type="primary",
                                           disabled=not can_edit or person is None)
        do_add = bc[1].form_submit_button("➕ חדש", disabled=not can_edit)
        do_del = bc[2].form_submit_button("🗑️ מחק", disabled=not can_edit or person is None)
    if do_save and person:
        conn.execute(
            "UPDATE org_staff SET role_label=?, name=?, phone=?, email=?, role_key=? WHERE id=?",
            (f_role, f_name, f_phone, f_email, f_key, person["id"]))
        conn.commit()
        st.toast("נשמר", icon="✅")
        conn.close()
        st.rerun()
    if do_add:
        c2 = conn.cursor()
        c2.execute(
            "INSERT INTO org_staff (organization_id, role_key, role_label, name, "
            "phone, email, notes, sort_order, active) VALUES (?,?,?,?,?,?,?,?,1)",
            (org_id, f_key, f_role or "תפקיד", f_name, f_phone, f_email, "",
             len(staff)))
        conn.commit()
        st.session_state._staff_pick_next = c2.lastrowid
        conn.close()
        st.rerun()
    if do_del and person:
        conn.execute("DELETE FROM org_staff WHERE id=?", (person["id"],))
        conn.commit()
        if st.session_state.get("current_user_id") == person["id"]:
            st.session_state.pop("current_user_id", None)
        st.session_state._staff_pick_next = "reset"
        conn.close()
        st.rerun()

    # ---- what each permission level allows ----
    st.markdown("#### 🔐 מה כל הרשאה מאפשרת")
    order = ["director", "activity_manager", "clinical", "instructor"]
    rows = []
    for action, label in perms.ACTION_LABELS:
        row = {"פעולה": label}
        for pk in order:
            row[perms.PROFILES[pk]["label"]] = "✓" if pk in perms.ACTIONS[action] else "—"
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption("תפקידים וההרשאה שלהם: " + " · ".join(
        f"{name} ← {perms.PROFILES[perms.profile_of(k)]['label']}"
        for k, name in perms.ROLE_OPTIONS))
    conn.close()


# =====================================================================
# CONDITION-MONITORING FLAGS
# =====================================================================
_FLAG_CLS = {"green": "g", "yellow": "y", "red": "r", "black": "k"}
_THRESH_LABEL = {
    "percent_min": "סף אחוז", "rating_max": "ציון מרבי", "percent_drop": "% ירידה",
    "mood_min": "מצב רוח מרבי", "steps": "מס׳ צעדים", "percent_gain": "% שיפור",
}


def _flag_org_id(conn) -> int | None:
    """The organisation whose rules we edit — the one the residents belong to."""
    row = conn.execute(
        "SELECT organization_id FROM elders WHERE active = 1 "
        "AND organization_id IS NOT NULL ORDER BY id LIMIT 1"
    ).fetchone()
    if row:
        return row["organization_id"]
    row = conn.execute("SELECT id FROM organizations ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else None


def _upsert_flag_rule(conn, org_id, elder_id, key, color, threshold, enabled, desc):
    who = _current_user() or "מנהל/ת"
    row = conn.execute(
        "SELECT id FROM flag_rules WHERE organization_id IS ? AND elder_id IS ? "
        "AND signal_key = ?", (org_id, elder_id, key),
    ).fetchone()
    if row:
        if desc is None:
            conn.execute(
                "UPDATE flag_rules SET flag_color=?, threshold=?, enabled=?, "
                "updated_by=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (color, threshold, int(enabled), who, row["id"]))
        else:
            conn.execute(
                "UPDATE flag_rules SET flag_color=?, threshold=?, enabled=?, "
                "description_he=?, updated_by=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (color, threshold, int(enabled), desc, who, row["id"]))
    else:
        conn.execute(
            "INSERT INTO flag_rules (organization_id, elder_id, signal_key, "
            "flag_color, threshold, enabled, description_he, updated_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (org_id, elder_id, key, color, threshold, int(enabled), desc, who))
    conn.commit()


def _flag_rows_html(conn, frs) -> str:
    """Reason + evidence + routing for a list of a resident's flag rows, plus the
    manager's free-text definition for that flag colour (resident note if set,
    otherwise the facility note)."""
    out = ""
    for r in frs:
        route = _flags.TARGET_HE.get(r["target_role"], "")
        org = _flags._org_of(conn, r["elder_id"])
        note = _flags.get_flag_note(conn, org, r["elder_id"], r["flag_color"])
        note_html = (f"<div class='fc-note'>📝 הגדרה: {_esc(note)}</div>"
                     if note else "")
        out += (f"<div class='fc-reason'>{styling.flag_html(r['flag_color'])} "
                f"{_esc(r['reason_he'])}</div>"
                f"<div class='fc-detail'>{_esc(r['detail_he'] or '')}"
                f"<br><span class='fc-route'>↪ מופנה אל: {_esc(route)}</span></div>"
                f"{note_html}")
    return out


def _row_source(r):
    try:
        return r["source_key"]
    except (KeyError, IndexError):
        return None


def _render_flag_evidence(conn, elder_id, r, LANG):
    """Show the raw data behind a flag — the 'reason' the flag links to — and,
    where a dedicated screen exists, a button that jumps to it."""
    src = _row_source(r)
    step = r["time_step"]

    # escalation (black) points at the red it stems from: use that red's source
    if src == "escalation":
        red = conn.execute(
            "SELECT source_key FROM flag_events WHERE elder_id = ? AND time_step = ? "
            "AND flag_color = 'red' AND source_key IS NOT NULL "
            "AND source_key NOT IN ('escalation') ORDER BY severity DESC LIMIT 1",
            (elder_id, step)).fetchone()
        src = red["source_key"] if red else None

    if src == "participation":
        det = _flags.participation_detail(conn, elder_id, step)
        if det:
            done = sum(1 for d in det if d["done"])
            st.caption(f"בוצעו {done} מתוך {len(det)} פעילויות בשבוע האחרון:")
            for d in det[:14]:
                st.markdown(("✅ " if d["done"] else "⬜ ")
                            + f"{d['date']} · {_esc(d['name'])}")
        else:
            st.caption("אין נתוני פעילות בשבוע האחרון.")
        if perms.can("track") and st.button(
                "↩ " + t("flags_open_tracking", LANG), key=f"ev_tr_{r['id']}"):
            st.session_state.elder_id = elder_id
            st.session_state.view = "tracking"
            st.rerun()

    elif src == "instructor":
        det = _flags.instructor_detail(conn, elder_id, step)
        if det:
            for d in det:
                st.markdown(f"⭐ **{int(d['rating'])}/5** · {d['date']} · "
                            f"{_esc(d['name'])}")
                if d["review"]:
                    st.markdown(f"> {_esc(d['review'])}")
        else:
            st.caption("אין חוות דעת מדריך/ה בשבוע האחרון.")
        if perms.can("track") and st.button(
                "↩ " + t("flags_open_tracking", LANG), key=f"ev_tr_{r['id']}"):
            st.session_state.elder_id = elder_id
            st.session_state.view = "tracking"
            st.rerun()

    elif src and (src in _flags.TEST_META or src in ("MOOD", "PHQ2")):
        hist = _flags.measurement_history(conn, elder_id, src, step)
        st.caption(f"מדד «{_flags.test_label(src)}» — מדידות אחרונות:")
        for i, m in enumerate(hist):
            unit = f" / {m['max']:g}" if m["max"] is not None else ""
            arrow = ""
            if i + 1 < len(hist):
                prev = hist[i + 1]["score"]
                if m["score"] > prev:
                    arrow = " 🔺"
                elif m["score"] < prev:
                    arrow = " 🔻"
            st.markdown(f"📈 {m['date']} · **{m['score']:g}**{unit}{arrow}")
    else:
        # unknown / older flag: show the detail text we stored
        st.caption(_esc(r["detail_he"] or "אין נתונים נוספים."))


def render_elder_flags_banner(conn, elder_id, LANG):
    """A resident's own active flags, shown on their profile so staff see what
    raised each flag and can open the data behind it (the reason)."""
    profile = st.session_state.get("current_user_profile", "director")
    vis = _flags.visible_colors(profile)
    rows = [r for r in _flags.flags_for_elder(conn, elder_id)
            if r["flag_color"] in vis]
    if not rows:
        return
    top = max(rows, key=lambda r: r["severity"])
    st.markdown(
        f"<div class='flag-banner-head {_FLAG_CLS.get(top['flag_color'], 'g')}'>"
        f"{styling.flag_html(top['flag_color'])}"
        f"<span class='fc-name'>דגלי מעקב פעילים</span>"
        f"<span class='fc-room'>· צעד זמן {_esc(rows[0]['time_step'])}</span></div>",
        unsafe_allow_html=True)
    for r in rows:
        cls = _FLAG_CLS.get(r["flag_color"], "g")
        st.markdown(f"<div class='flag-card {cls}'>{_flag_rows_html(conn, [r])}</div>",
                    unsafe_allow_html=True)
        with st.expander("🔎 " + t("flags_show_evidence", LANG)):
            _render_flag_evidence(conn, elder_id, r, LANG)


def _render_flags_summary(conn, LANG):
    """Compact active-flags overview for the management screen: counts by colour,
    the most severe flagged residents, and a jump to the full board."""
    profile = st.session_state.get("current_user_profile", "director")
    vis = _flags.visible_colors(profile)
    step = _flags.latest_step(conn)
    rows = [r for r in _flags.active_flags(conn, step) if r["flag_color"] in vis] \
        if step else []

    st.markdown("---")
    st.markdown("#### 🚩 " + t("flags_summary_title", LANG)
                + (f"  ·  {_esc(step)}" if step else ""))

    counts = {"black": 0, "red": 0, "yellow": 0, "green": 0}
    residents: dict = {}
    for r in rows:
        counts[r["flag_color"]] = counts.get(r["flag_color"], 0) + 1
        residents.setdefault(r["elder_id"], []).append(r)
    labels = {"black": "שחור · מנהל/ת", "red": "אדום · מיידי",
              "yellow": "צהוב · תשומת לב", "green": "ירוק · שיפור"}
    tiles = ""
    for col in ("black", "red", "yellow", "green"):
        if col not in vis:
            continue
        active = " active-" + _FLAG_CLS[col] if counts[col] else ""
        tiles += (f"<div class='flag-tile{active}'>{styling.flag_html(col, big=True)}"
                  f"<div><div class='ft-n'>{counts[col]}</div>"
                  f"<div class='ft-l'>{labels[col]}</div></div></div>")
    st.markdown(f"<div class='flag-tiles'>{tiles}</div>", unsafe_allow_html=True)

    if residents:
        order = sorted(residents.items(),
                       key=lambda kv: -max(r["severity"] for r in kv[1]))[:8]
        lines = ""
        for eid, frs in order:
            top = max(frs, key=lambda r: r["severity"])
            lines += (f"<div class='flag-sumrow'>{styling.flag_html(top['flag_color'])}"
                      f"<b>{_esc(top['full_name'])}</b> "
                      f"<span class='fc-room'>חדר {_esc(top['room_number'] or '-')}</span>"
                      f" — {_esc(top['reason_he'])}</div>")
        st.markdown(f"<div class='flag-sumlist'>{lines}</div>", unsafe_allow_html=True)
    else:
        st.caption("אין דגלים פעילים.")

    if st.button("➜ " + t("flags_open_board", LANG), key="mgr_open_flags"):
        st.session_state.view = "flags"
        st.rerun()


def _render_flag_rules_editor(conn, org_id, LANG):
    """Manager-only: define what each flag means — facility-wide and per resident."""
    with st.expander("⚙️ " + t("flags_define", LANG), expanded=False):
        st.caption(t("flags_define_help", LANG))
        tabs = st.tabs([t("flags_tab_facility", LANG), t("flags_tab_resident", LANG)])

        # ---- facility-wide defaults ----
        with tabs[0]:
            with st.form("flag_rules_facility"):
                vals = {}
                for key, sig in _flags.SIGNALS.items():
                    rule = _flags.resolve_rule(conn, org_id, None, key)
                    st.markdown(
                        f"{styling.flag_html(sig['color'])} <b>{_esc(sig['label'])}</b>",
                        unsafe_allow_html=True)
                    c = st.columns([1.1, 1.1, 3])
                    en = c[0].toggle(t("flags_enabled", LANG), value=rule["enabled"],
                                     key=f"ffen_{key}")
                    th = c[1].number_input(
                        _THRESH_LABEL.get(sig["kind"], "סף"),
                        value=float(rule["threshold"]), step=1.0, key=f"ffth_{key}")
                    desc = c[2].text_input(t("flags_meaning", LANG),
                                           value=rule["description"], key=f"ffd_{key}")
                    vals[key] = (en, th, desc, sig["color"])
                st.markdown("---")
                st.markdown("##### 📝 " + t("flags_free_text", LANG))
                st.caption(t("flags_free_text_help", LANG))
                fnotes = {}
                for color in ("green", "yellow", "red", "black"):
                    st.markdown(
                        f"{styling.flag_html(color)} <b>דגל {_flags.COLOR_HE[color]}</b>",
                        unsafe_allow_html=True)
                    fnotes[color] = st.text_area(
                        t("flags_free_text", LANG),
                        value=_flags.read_flag_note(conn, org_id, None, color),
                        key=f"ffnote_{color}", height=70,
                        placeholder=t("flags_free_text_ph", LANG),
                        label_visibility="collapsed")
                if st.form_submit_button("💾 " + t("save", LANG), type="primary"):
                    for key, (en, th, desc, color) in vals.items():
                        _upsert_flag_rule(conn, org_id, None, key, color, th, en, desc)
                    for color, txt in fnotes.items():
                        _flags.set_flag_note(conn, org_id, None, color, txt,
                                             _current_user() or "מנהל/ת")
                    st.success(t("flags_saved", LANG))
                    st.rerun()

        # ---- per-resident override ----
        with tabs[1]:
            elders = conn.execute(
                "SELECT id, full_name FROM elders WHERE active = 1 ORDER BY full_name"
            ).fetchall()
            if not elders:
                st.info(t("no_elder_selected", LANG))
                return
            eid = st.selectbox(
                t("current_resident", LANG), options=[e["id"] for e in elders],
                format_func=lambda i: next(
                    (e["full_name"] for e in elders if e["id"] == i), "-"),
                key="flag_rule_elder")
            st.caption(t("flags_resident_help", LANG))
            with st.form("flag_rules_resident"):
                vals = {}
                for key, sig in _flags.SIGNALS.items():
                    eff = _flags.resolve_rule(conn, org_id, eid, key)
                    has_ov = conn.execute(
                        "SELECT 1 FROM flag_rules WHERE elder_id = ? AND signal_key = ?",
                        (eid, key)).fetchone() is not None
                    st.markdown(
                        f"{styling.flag_html(sig['color'])} <b>{_esc(sig['label'])}</b>",
                        unsafe_allow_html=True)
                    c = st.columns([1.3, 1.1, 1.1])
                    use_ov = c[0].toggle(t("flags_override", LANG), value=has_ov,
                                         key=f"fro_{key}_{eid}")
                    en = c[1].toggle(t("flags_enabled", LANG), value=eff["enabled"],
                                     key=f"frenb_{key}_{eid}")
                    th = c[2].number_input(
                        _THRESH_LABEL.get(sig["kind"], "סף"),
                        value=float(eff["threshold"]), step=1.0, key=f"frth_{key}_{eid}")
                    vals[key] = (use_ov, en, th, sig["color"])
                st.markdown("---")
                st.markdown("##### 📝 " + t("flags_free_text", LANG))
                st.caption(t("flags_free_text_resident_help", LANG))
                rnotes = {}
                for color in ("green", "yellow", "red", "black"):
                    fac = _flags.read_flag_note(conn, org_id, None, color)
                    hint = (t("flags_free_text_ph", LANG) if not fac
                            else "המסגרת: " + fac)
                    st.markdown(
                        f"{styling.flag_html(color)} <b>דגל {_flags.COLOR_HE[color]}</b>",
                        unsafe_allow_html=True)
                    rnotes[color] = st.text_area(
                        t("flags_free_text", LANG),
                        value=_flags.read_flag_note(conn, org_id, eid, color),
                        key=f"frnote_{color}_{eid}", height=70,
                        placeholder=hint, label_visibility="collapsed")
                if st.form_submit_button("💾 " + t("save", LANG), type="primary"):
                    for key, (use_ov, en, th, color) in vals.items():
                        if use_ov:
                            _upsert_flag_rule(conn, org_id, eid, key, color, th, en, None)
                        else:
                            conn.execute(
                                "DELETE FROM flag_rules WHERE elder_id = ? "
                                "AND signal_key = ?", (eid, key))
                    for color, txt in rnotes.items():
                        _flags.set_flag_note(conn, org_id, eid, color, txt,
                                             _current_user() or "מנהל/ת")
                    conn.commit()
                    st.success(t("flags_saved", LANG))
                    st.rerun()


def view_flags(LANG: str):
    _page_header("flags", t("nav_flags", LANG), t("ph_flags", LANG))
    profile = st.session_state.get("current_user_profile", "director")
    vis = _flags.visible_colors(profile)
    conn = get_connection()

    # toolbar: re-evaluate the current time step
    tcol = st.columns([3, 1.2])
    with tcol[1]:
        if perms.can("evaluate_flags"):
            if st.button("🔄 " + t("flags_recheck", LANG), width="stretch",
                         help=t("flags_recheck_help", LANG)):
                _flags.evaluate_all_flags(conn, dt.date.today().isoformat())
                st.success(t("flags_rechecked", LANG))

    step = _flags.latest_step(conn)
    if not step:
        st.info(t("flags_none_yet", LANG))
        conn.close()
        return
    tcol[0].markdown(
        f"<div class='flag-badge'>📅 {t('flags_step', LANG)}: {_esc(step)}</div>",
        unsafe_allow_html=True)

    rows = [r for r in _flags.active_flags(conn, step) if r["flag_color"] in vis]

    # ---- summary tiles (severity order) ----
    counts = {"black": 0, "red": 0, "yellow": 0, "green": 0}
    residents: dict = {}
    for r in rows:
        counts[r["flag_color"]] = counts.get(r["flag_color"], 0) + 1
        residents.setdefault(r["elder_id"], []).append(r)
    labels = {"black": "שחור · מנהל/ת המסגרת", "red": "אדום · טיפול מיידי",
              "yellow": "צהוב · לתשומת לב", "green": "ירוק · שיפור"}
    tiles = ""
    for col in ("black", "red", "yellow", "green"):
        if col not in vis:
            continue
        active = " active-" + _FLAG_CLS[col] if counts[col] else ""
        tiles += (f"<div class='flag-tile{active}'>{styling.flag_html(col, big=True)}"
                  f"<div><div class='ft-n'>{counts[col]}</div>"
                  f"<div class='ft-l'>{labels[col]}</div></div></div>")
    st.markdown(f"<div class='flag-tiles'>{tiles}</div>", unsafe_allow_html=True)

    # ---- manager: define what each flag means ----
    if perms.can("edit_flag_rules"):
        _render_flag_rules_editor(conn, _flag_org_id(conn), LANG)

    # ---- resident cards (most severe first) ----
    if not residents:
        st.success("✅ " + t("flags_all_clear", LANG))
        conn.close()
        return
    st.markdown("### " + t("flags_residents", LANG))
    order = sorted(residents.items(),
                   key=lambda kv: -max(r["severity"] for r in kv[1]))
    for eid, frs in order:
        frs = sorted(frs, key=lambda r: -r["severity"])
        top = frs[0]
        cls = _FLAG_CLS.get(top["flag_color"], "g")
        room = frs[0]["room_number"] or "-"
        st.markdown(
            f"<div class='flag-card {cls}'>"
            f"<div class='fc-head'>{styling.flag_html(top['flag_color'])}"
            f"<span class='fc-name'>{_esc(frs[0]['full_name'])}</span>"
            f"<span class='fc-room'>· חדר {_esc(room)}</span></div>"
            f"{_flag_rows_html(conn, frs)}</div>",
            unsafe_allow_html=True)
        if st.button(t("flags_open_resident", LANG), key=f"flag_open_{eid}",
                     icon=":material/arrow_back:"):
            st.session_state.elder_id = eid
            st.session_state.view = "caregiver"
            st.rerun()

    conn.close()


# =====================================================================
# DISPATCH
# =====================================================================
LANG = st.session_state.lang

# track the previous view so the Back button can return to it
_last_view = st.session_state.get("_last_view")
if _last_view is not None and _last_view != st.session_state.view:
    st.session_state.prev_view = _last_view
st.session_state._last_view = st.session_state.view

# --- top action toolbar: Back + Print (both hidden on the printout) ---
_tb = st.columns([6.2, 1, 1])
_prev = st.session_state.get("prev_view")
if _prev and not perms.can_view(_prev):
    _prev = None
if _tb[1].button(t("back", LANG), key="tb_back", width="stretch",
                 icon=":material/arrow_forward:",
                 disabled=not _prev, help=t("back_help", LANG)):
    st.session_state.view, st.session_state.prev_view = \
        st.session_state.prev_view, st.session_state._last_view
    st.rerun()
if _tb[2].button(t("print", LANG), key="tb_print", width="stretch",
                 icon=":material/print:", help=t("print_help", LANG)):
    import streamlit.components.v1 as _components
    _components.html("<script>window.parent.print();</script>", height=0)

if st.session_state.view == "flags":
    view_flags(LANG)
elif st.session_state.view == "caregiver":
    view_caregiver(LANG)
elif st.session_state.view == "manager":
    view_manager(LANG)
elif st.session_state.view == "rules":
    view_rules(LANG)
elif st.session_state.view == "goals":
    view_goals(LANG)
elif st.session_state.view == "daily":
    view_daily(LANG)
elif st.session_state.view == "weekly":
    view_weekly(LANG)
elif st.session_state.view == "tracking":
    view_tracking(LANG)
elif st.session_state.view == "accessibility":
    view_accessibility(LANG)
elif st.session_state.view == "staff":
    view_staff(LANG)
elif st.session_state.view == "resources":
    view_resources(LANG)
else:
    view_knowledge(LANG)
