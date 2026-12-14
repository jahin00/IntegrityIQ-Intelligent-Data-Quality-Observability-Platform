"""
IntegrityIQ v8.0.0 — local-first data-quality gate
=========================================================================
Eight workflow screens in the sidebar (Home · Intake & Profile · Rules &
Contract · Gate & Issues · Fix · Certify & Publish · Monitor · Reports &
Settings); only the selected screen renders (styled radio navigation, not
st.tabs, so hidden screens do no work). Light theme by default, dark toggle
persisted in app_settings. Analysis is @st.cache_data-cached; downloads are
built only when clicked.

Run:  pip install -r requirements.txt  &&  streamlit run app.py
"""

import hashlib
import io
import os
import zipfile
from datetime import datetime

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

from dq_engine import (
    profile_dataframe, scorecard, detect_issues, final_gate,
    missing_by_column, missing_by_row, apply_fixes,
    mysql_create_and_checks, mysql_fix_suggestions, NULL_LIKE,
    standardise_series, build_insights, trusted_total, compare_with_baseline,
    build_deep_analysis, detect_kpis, build_powerbi_dax,
)
from ai_story import (
    PROVIDERS as AI_PROVIDERS, STYLES as AI_STYLES,
    build_insight_pack, generate_ai_story, AIServiceError,
    deterministic_narrative, payload_preview,
)
# v8.0 Phase 5: hardened intake + formula-safe exports
from intake import IntakeError, normalise_frame, read_table_bytes
from exports import safe_csv_bytes, safe_frame_for_excel
from dq_engine import quote_ident as _quote_ident

try:
    from retail_intel import (analyse_retail, build_warehouse_pack,
                              build_star_schema, retail_dax,
                              warehouse_reconciliation,
                              source_to_target_mapping)
    RETAIL_OK = True
except Exception:
    RETAIL_OK = False

from quality_ops import (
    evaluate_rules, rules_summary, record_run, load_runs, run_comparison,
    default_history_path, quarantine_split, build_audit_replay,
    metric_dictionary, drift_advisory, RULE_CATALOGUE, DEFAULT_MAX_AGE_DAYS,
)

# v8.0 Phase 1: persistent store + data contracts (same SQLite file)
import store as iq_store
# v8.0 Phase 2: workflow organisation (nav map, scorecard, next action)
from workflow import (SCREENS, NAV_MAP, PRODUCT_ONE_LINER, SCORE_VS_GATE,
                      records_affected, next_best_action, dimension_scorecard,
                      DIMENSION_FORMULA)
from contract import (build_contract, contract_to_json, contract_to_yaml,
                      parse_contract, validate_contract, schema_diff)
# v8.0 Phase 3: governance (issue register, decision log, certification,
# HTML report, gate states)
import governance as gov
# v8.0 Phase 4: multi-table relational checks
import relational as rel

_ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "integrityiq.png")
st.set_page_config(page_title="IntegrityIQ", layout="wide",
                   page_icon=_ICON_PATH if os.path.exists(_ICON_PATH) else "🛡️")

# Legacy view names are kept internally; workflow.NAV_MAP places each one
# in exactly one of the eight Phase 2 screens (see README nav map).
SEV_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
SEV_COLORS = {"Critical": "#e5534b", "High": "#db6d28", "Medium": "#d29922", "Low": "#8b949e"}
EDIT_CAP = 2000  # rows shown in editable grids (full data is in the Excel export)

# ------------------------------------------------------------------ dark polish CSS
st.markdown("""
<style>
  .block-container { padding-top: 1.4rem; max-width: 98%; }
  /* software mode: hide Streamlit's own chrome (Deploy button, hamburger menu, footer) */
  [data-testid="stAppDeployButton"] { display: none !important; }
  #MainMenu { visibility: hidden !important; }
  footer { visibility: hidden !important; }
  [data-testid="stStatusWidget"] { visibility: hidden !important; }
  html, body, [class*="css"] { font-family: "Segoe UI", system-ui, -apple-system, sans-serif; }
  /* metric cards: dark, theme-aware translucent (never force light colours) */
  [data-testid="stMetric"] { background: rgba(127,127,127,0.09); border: 1px solid rgba(127,127,127,0.30);
      border-radius: 12px; padding: 0.7rem 0.9rem; }
  [data-testid="stMetricLabel"], [data-testid="stMetricValue"] { white-space: normal !important;
      overflow: visible !important; text-overflow: unset !important; }
  [data-testid="stMetricValue"] { font-size: 1.35rem; }
  [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { white-space: normal !important;
      overflow: visible !important; text-overflow: unset !important; }
  .stMarkdown p { line-height: 1.55; }
  .stButton button, .stDownloadButton button { border-radius: 9px; font-weight: 600; }
  [data-testid="stExpander"] { border: 1px solid rgba(127,127,127,0.30); border-radius: 12px; }
  /* ---- sub-view bar (main area only): a radio styled as plain tabs ---- */
  [data-testid="stMain"] div[role="radiogroup"] { display: flex; flex-wrap: wrap; gap: 1.2rem;
      border-bottom: 1px solid rgba(127,127,127,0.30); padding-bottom: 0.15rem; }
  [data-testid="stMain"] div[role="radiogroup"] label { background: transparent !important; border: none !important;
      box-shadow: none !important; padding: 0.3rem 0.05rem !important; cursor: pointer; }
  [data-testid="stMain"] div[role="radiogroup"] label:has(input:checked) { border-bottom: 2px solid #2563eb !important;
      color: #2563eb !important; font-weight: 700; }
  [data-testid="stMain"] div[role="radiogroup"] label > div:first-child { display: none !important; }
  /* ---- sidebar workflow navigation: vertical, one screen per row ---- */
  section[data-testid="stSidebar"] div[role="radiogroup"] { display: flex; flex-direction: column; gap: 0.15rem; }
  section[data-testid="stSidebar"] div[role="radiogroup"] label { padding: 0.38rem 0.6rem !important;
      border-radius: 8px; cursor: pointer; border: 1px solid transparent !important; }
  section[data-testid="stSidebar"] div[role="radiogroup"] label > div:first-child { display: none !important; }
  /* ---- animations: GPU-friendly transforms/opacity only, so they never slow the app ---- */
  @keyframes iqFadeUp { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
  @keyframes iqPulse { 0%, 100% { box-shadow: 0 0 0 0 rgba(76,141,255,0.35); } 50% { box-shadow: 0 0 0 6px rgba(76,141,255,0); } }
  @keyframes iqShimmer { from { background-position: -400px 0; } to { background-position: 400px 0; } }
  .block-container > div { animation: iqFadeUp 0.45s ease both; }
  [data-testid="stMetric"]:hover { border-color: rgba(37,99,235,0.55); }
  .iq-progress { height: 8px; border-radius: 999px; background: rgba(127,127,127,0.22); overflow: hidden; }
  .iq-progress > div { height: 100%; border-radius: 999px; background: #2563eb; }
  .iq-live-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; background: #16a34a;
      vertical-align: middle; margin-right: 6px; }
  /* ---- plain BI panels (de-glassed: solid surface, hairline border) ---- */
  .iq-panel { border: 1px solid rgba(127,127,127,0.30); border-radius: 12px; padding: 14px 16px;
      margin-bottom: 0.6rem; }
  .iq-panel h4 { margin: 0 0 2px 0; font-size: 1.02rem; }
  .iq-panel .sub { opacity: 0.72; font-size: 0.82rem; margin-bottom: 10px; }
  .iq-status-strip { border: 1px solid rgba(127,127,127,0.35); border-radius: 12px;
      padding: 10px 14px; margin-bottom: 0.4rem; line-height: 1.5; }
  .iq-badge { padding: 2px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700;
      letter-spacing: 0.04em; white-space: nowrap; }
  .iq-attn { display: flex; gap: 10px; align-items: flex-start; padding: 9px 0; border-top: 1px solid rgba(255,255,255,0.08); }
  .iq-attn:first-of-type { border-top: none; }
  .iq-dot { width: 10px; height: 10px; border-radius: 50%; margin-top: 5px; flex: 0 0 auto; }
  .iq-chip { margin-left: auto; padding: 2px 10px; border-radius: 999px; font-size: 0.72rem; font-weight: 700;
      letter-spacing: 0.04em; white-space: nowrap; }
  .iq-bar { height: 8px; border-radius: 999px; background: rgba(127,127,127,0.18); overflow: hidden; }
  .iq-bar > div { height: 100%; border-radius: 999px; background: #2563eb; }
  @keyframes iqGrow { from { width: 0; } }
  .iq-catrow { display: grid; grid-template-columns: 130px 1fr 52px; gap: 10px; align-items: center; padding: 5px 0; font-size: 0.88rem; }
  @media (prefers-reduced-motion: reduce) { * { animation: none !important; transition: none !important; } }
</style>
""", unsafe_allow_html=True)

# ------------------------------------------------------------------ state + helpers
for k, default in [("audit_events", []), ("working_df", None), ("source_name", None),
                   ("fixes_applied", False), ("pack_bytes", None), ("ai_story_result", None),
                   ("workbook_bytes", None), ("baseline_df", None), ("baseline_name", None),
                   ("show_preview", False)]:
    if k not in st.session_state:
        st.session_state[k] = default

# ------------------------------------------------------------------ appearance: light default + dark toggle
# Phase 2 de-glassing: one light high-contrast BI palette by default, one
# dark palette behind a toggle persisted in app_settings ("theme_mode").
# Streamlit cannot re-theme its built-in widgets at runtime, so the palettes
# work through CSS variables re-skinning the shell, panels, metrics, nav
# and charts; data grids keep the light config.toml styling and stay
# readable in both modes.
def _load_theme_mode() -> str:
    try:
        mode = iq_store.get_setting("theme_mode", "Light",
                                    db_path=default_history_path())
    except Exception:
        mode = "Light"
    return mode if mode in ("Light", "Dark") else "Light"

if "iq_mode" not in st.session_state:
    st.session_state["iq_mode"] = _load_theme_mode()

def _persist_theme_mode():
    try:
        iq_store.set_setting("theme_mode", st.session_state.get("iq_mode", "Light"),
                             db_path=default_history_path())
    except Exception:
        pass  # read-only folder: theme still applies for this session

IQ_PALETTES = {
    "Light": dict(base="#F8FAFC", panel="#FFFFFF", text="#0F172A",
                  muted="#475569", border="#CBD5E1", brand="#2563EB",
                  sidebar="#FFFFFF", dark=False),
    "Dark": dict(base="#0F172A", panel="#1E293B", text="#E2E8F0",
                 muted="#94A3B8", border="#334155", brand="#60A5FA",
                 sidebar="#111C30", dark=True),
}

def theme_tokens():
    """The active palette as concrete values, for blocks that build their
    own HTML (iframe components cannot inherit the page CSS)."""
    mode = st.session_state.get("iq_mode", "Light")
    t = dict(IQ_PALETTES.get(mode, IQ_PALETTES["Light"]))
    t["accent"] = t["brand"]
    t["mode"] = mode
    return t

def theme_css():
    t = theme_tokens()
    css = f"""
<style>
  :root {{ --iq-text: {t["text"]}; --iq-muted: {t["muted"]}; --iq-brand: {t["brand"]}; --iq-border: {t["border"]}; }}
  .stApp {{ background: {t["base"]}; color: {t["text"]}; }}
  section[data-testid="stSidebar"] {{ background: {t["sidebar"]};
      border-right: 1px solid {t["border"]}; }}
  section[data-testid="stSidebar"] * {{ color: {t["text"]}; }}
  section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) {{
      background: {t["brand"]} !important; font-weight: 700; }}
  section[data-testid="stSidebar"] div[role="radiogroup"] label:has(input:checked) * {{
      color: #FFFFFF !important; }}
  [data-testid="stMetric"], [data-testid="stExpander"], .iq-panel, .iq-status-strip {{
      background: {t["panel"]} !important; border: 1px solid {t["border"]} !important;
      box-shadow: none; }}
  [data-testid="stMetric"]:hover {{ border-color: {t["brand"]} !important; }}
  [data-testid="stMarkdownContainer"], [data-testid="stMarkdownContainer"] p,
  h1, h2, h3, h4, h5 {{ color: {t["text"]}; }}
  [data-testid="stMain"] div[role="radiogroup"] label:has(input:checked) {{
      border-bottom: 2px solid {t["brand"]} !important; color: {t["brand"]} !important; }}
  [data-testid="stMain"] div[role="radiogroup"] label:hover {{ color: {t["brand"]}; }}
  .iq-progress > div, .iq-bar > div {{ background: {t["brand"]} !important; }}
  .stButton button:hover, .stDownloadButton button:hover {{ border-color: {t["brand"]} !important; }}
  .iq-panel h4, .iq-panel .sub, .iq-catrow, .iq-attn, .iq-status-strip {{ color: var(--iq-text); }}
  .iq-attn {{ border-top: 1px solid var(--iq-border); }}
  .iq-chip {{ background: rgba(127,127,127,0.14); }}
  [data-testid="stWidgetLabel"] p, [data-testid="stCaptionContainer"] p,
  [data-testid="stExpander"] summary p, [data-testid="stExpander"] summary span {{ color: var(--iq-text); }}
  [data-testid="stCaptionContainer"] p {{ color: var(--iq-muted); }}
  hr {{ border-color: var(--iq-border) !important; }}
  [data-testid="stAlert"] {{ background: {t["panel"]}; border: 1px solid {t["border"]}; color: {t["text"]}; }}
  [data-testid="stAlert"] p, [data-testid="stAlert"] span {{ color: {t["text"]}; }}
  .stButton button, .stDownloadButton button {{ color: {t["text"]}; background: {t["panel"]};
      border: 1px solid {t["border"]}; }}
  [data-baseweb="select"] > div, [data-baseweb="input"] > div, [data-baseweb="textarea"] > div {{
      background: {t["panel"]} !important; border-color: {t["border"]} !important; color: {t["text"]} !important; }}
  [data-baseweb="select"] span, [data-baseweb="input"] input, textarea, input[type="text"] {{ color: {t["text"]} !important; }}
  [data-testid="stFileUploader"] section {{ background: {t["panel"]} !important;
      border-color: {t["border"]} !important; color: {t["text"]} !important; }}
  [data-testid="stFileUploader"] section * {{ color: {t["text"]}; }}
  [data-testid="stFileUploader"] button, [data-testid="stBaseButton-secondary"] {{
      background: {t["panel"]} !important; color: {t["text"]} !important;
      border: 1px solid {t["border"]} !important; }}
  code {{ color: {t["text"]} !important; background: rgba(127,127,127,0.16) !important; }}
  [data-testid="stDataFrame"], [data-testid="stDataEditor"] {{ border: 1px solid {t["border"]}; border-radius: 12px; }}
  [data-baseweb="menu"], [data-baseweb="popover"] ul {{ background: {t["panel"]} !important; }}
  [data-baseweb="menu"] li, [data-baseweb="menu"] li * {{ color: {t["text"]} !important; }}
  [data-testid="stCodeBlock"] {{ background: {t["panel"]} !important; border: 1px solid {t["border"]}; }}
  [data-testid="stCodeBlock"] code {{ background: transparent !important; }}
  [data-testid="stMetricValue"], [data-testid="stMetricLabel"] {{ color: {t["text"]} !important; }}
  [data-baseweb="tag"] {{ background: {t["brand"]} !important; }}
  [data-baseweb="tag"] span {{ color: #ffffff !important; }}
  .stSlider label, .stCheckbox label, .stRadio label, .stSelectbox label, .stMultiSelect label,
  .stTextInput label, .stNumberInput label, .stFileUploader label {{ color: {t["text"]} !important; }}
</style>
"""
    return css

st.markdown(theme_css(), unsafe_allow_html=True)

def log_event(text):
    st.session_state.audit_events.append(f"{datetime.now().strftime('%H:%M:%S')} — {text}")

def to_csv_bytes(df: pd.DataFrame) -> bytes:
    # Formula-injection safe: text cells starting = + - @ are apostrophe-
    # prefixed so opening the CSV can never execute uploaded content.
    return safe_csv_bytes(df)

def normalise(df: pd.DataFrame) -> pd.DataFrame:
    return normalise_frame(df)

def read_any(raw: bytes, filename: str) -> pd.DataFrame:
    """Hardened intake (Phase 5): BOM/cp1252, duplicate headers, Bangla
    numerals, currency amounts; empty/header-only raise IntakeError with a
    plain-English message. Notes land in session state for display."""
    df, notes = read_table_bytes(raw, filename)
    st.session_state.intake_notes = notes
    return df

def grade_of(score: float) -> str:
    return "A" if score >= 90 else ("B" if score >= 80 else ("C" if score >= 70 else ("D" if score >= 60 else "F")))

def dark_fig(fig):
    """Theme every chart explicitly. Streamlit applies its own (dark-config)
    Plotly template on top of figures, and template fonts override a plain
    layout font colour — so the title, axis titles, tick labels, legend and
    3D scene fonts are all set directly on the layout, where they win."""
    light = st.session_state.get("iq_mode", "Light") != "Dark"
    font = "#0F172A" if light else "#E2E8F0"
    grid = "rgba(15,23,42,0.14)" if light else "rgba(255,255,255,0.08)"
    fig.update_layout(template="plotly_white" if light else "plotly_dark",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      font=dict(color=font), title=dict(font=dict(color=font)),
                      legend=dict(font=dict(color=font)),
                      margin=dict(l=10, r=10, t=40, b=10),
                      transition=dict(duration=550, easing="cubic-in-out"))
    fig.update_xaxes(gridcolor=grid, linecolor=grid,
                     title_font=dict(color=font), tickfont=dict(color=font))
    fig.update_yaxes(gridcolor=grid, linecolor=grid,
                     title_font=dict(color=font), tickfont=dict(color=font))
    if "scene" in fig.layout:  # 3D figures: style the scene axes the same way
        axis = dict(gridcolor=grid, backgroundcolor="rgba(0,0,0,0)", showbackground=True,
                    title_font=dict(color=font), tickfont=dict(color=font))
        fig.update_layout(scene=dict(xaxis=axis, yaxis=axis, zaxis=axis))
    return fig

def score_hero(score: float, grade: str, gate: str, clean_pct_val: float,
               crit_high_count: int, affected_pct: float = None):
    """Static score summary (Phase 2: no count-up animation). Numbers come
    from the verified scorecard; this only lays them out."""
    gate_word = gate.split("—")[0].strip()
    gate_color = "#16a34a" if gate.startswith("PASS") else (
        "#d97706" if gate.startswith("WARNING") else "#dc2626")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Data-quality score", f"{score:.2f} / 100", help=f"Grade {grade}")
    with c2:
        st.markdown("**Quality gate**")
        st.markdown(f'<span class="iq-badge" style="color:#ffffff;background:{gate_color};">'
                    f'{gate_word}</span>', unsafe_allow_html=True)
        st.caption(gate)
    c3.metric("Clean records", f"{clean_pct_val:.1f}%",
              help="Records carrying no scored issue.")
    if affected_pct is not None:
        c4.metric("Records affected", f"{affected_pct:.1f}%",
                  help=f"{crit_high_count} Critical + High issue(s) in the queue.")
    else:
        c4.metric("Critical + High issues", f"{crit_high_count:,}")
    st.caption(SCORE_VS_GATE)

def kpi_card(col, label, value, target_text, state="on"):
    """KPI card + target pill, like the reference: on (green) / watch (amber) / off (red)."""
    colors = {"on": ("#3fb950", "rgba(63,185,80,0.13)", "● on target"),
              "watch": ("#d29922", "rgba(210,153,34,0.15)", "▲ watch"),
              "off": ("#f85149", "rgba(248,81,73,0.13)", "● off target")}
    color, bg, word = colors[state]
    with col:
        st.metric(label, value)
        st.markdown(f'<span style="background:{bg};color:{color};padding:2px 10px;border-radius:999px;'
                    f'font-size:0.78rem;">{word} · {target_text}</span>', unsafe_allow_html=True)

def executive_kpi_cards(kpis: pd.DataFrame, score: float, grade: str, gate: str,
                        clean_pct_val: float, clean_rows_n: int, total_rows: int,
                        crit_high_count: int, primary_measure: str = None):
    """Plain KPI cards for the Executive Overview. Values come from the
    verified scorecard and the auto-detected KPI table — display only."""
    cards = [{"label": "Data-quality score", "value": f"{score:.1f} / 100",
              "sub": f"Grade {grade} · Gate: {gate.split('—')[0].strip()}"}]
    if kpis is not None and len(kpis):
        totals = kpis[kpis["category"] == "Measure"]
        _want = totals[totals["kpi"] == f"Total {primary_measure}"] if primary_measure else totals.iloc[0:0]
        pick = _want.iloc[0] if len(_want) else (totals.iloc[0] if len(totals) else kpis.iloc[1] if len(kpis) > 1 else kpis.iloc[0])
        cards.append({"label": str(pick["kpi"]),
                      "value": f"{float(pick['value']):,.1f}%" if pick["unit"] == "%" else f"{float(pick['value']):,.2f}",
                      "sub": f"{pick['formula']} · {pick['confidence']} confidence"})
        rates = kpis[kpis["unit"] == "%"]
        rates = rates[~rates["kpi"].str.contains("Latest month", na=False)]
        if len(rates):
            r = rates.iloc[0]
            if str(r["kpi"]) != str(pick["kpi"]):
                cards.append({"label": str(r["kpi"]), "value": f"{float(r['value']):,.1f}%",
                              "sub": f"based on {r['based_on']} · {r['category']}"})
    cards.append({"label": "Clean records", "value": f"{clean_pct_val:.1f}%",
                  "sub": f"{clean_rows_n:,} of {total_rows:,} records issue-free · "
                         f"{crit_high_count} Critical + High"})
    cards = cards[:4]
    for col, card in zip(st.columns(len(cards)), cards):
        with col:
            st.metric(card["label"], card["value"])
            st.caption(card["sub"])


@st.cache_data(show_spinner="Analysing your data…")
def run_analysis(df: pd.DataFrame, dayfirst: bool = False) -> dict:
    prof = profile_dataframe(df, dayfirst=dayfirst)
    sc = scorecard(df, prof["typed"], prof["types"])
    issues = detect_issues(df, prof["typed"], prof["types"])
    mc = missing_by_column(df)
    return {"types": prof["types"], "typed": prof["typed"], "column_stats": prof["column_stats"],
            "sc": sc, "issues": issues, "gate": final_gate(sc, issues),
            "mc": mc, "mr": missing_by_row(df),
            "deep": build_deep_analysis(df, prof["types"], prof["typed"], issues, mc),
            "kpis": detect_kpis(df, prof["types"], prof["typed"], issues),
            "insights": build_insights(df, prof["types"], prof["typed"], sc, issues, mc)}


@st.cache_data(show_spinner="Building Aislewise…")
def run_retail(df: pd.DataFrame) -> dict:
    return analyse_retail(df)

@st.cache_data(show_spinner=False)
def cached_quarantine(df, typed, issues, measure):
    return quarantine_split(df, typed, issues, measure=measure)

@st.cache_data(show_spinner=False)
def cached_replay(df, typed, types, issues, score, gate, measure):
    return build_audit_replay(df, typed, types, issues, score, gate, measure=measure)

def _persisted_rule_config():
    try:
        return iq_store.load_rule_config(default_history_path())
    except Exception:
        return {}

def _report_ctx(certificate=None):
    """One context dict feeding the HTML report, run summary and evidence
    manifest — so every artefact carries exactly the numbers on screen."""
    _quar = cached_quarantine(work, typed, issues, viz_measure)
    _rep = cached_replay(work, typed, types, issues, sc["overall"], GATE,
                         viz_measure)
    try:
        _reg = gov.load_issue_register(default_history_path())
    except Exception:
        _reg = pd.DataFrame()
    return {
        "dataset_name": st.session_state.source_name,
        "dataset_version": st.session_state.get("_dataset_version"),
        "rows": len(work), "cols": len(work.columns),
        "score": sc["overall"], "gate": GATE_INFO,
        "dimensions": dimension_scorecard(work, types, issues),
        "issues": issues, "rules": RULES_GLOBAL,
        "quarantine": _quar["summary"],
        "remediation": {"auto_fixed_changes": _rep["auto_fixed_changes"],
                        "duplicate_rows_removed": _rep["duplicate_rows_removed"],
                        "verify_first_remaining": _rep["verify_first_remaining"],
                        "score_after": _rep["score_after"]},
        "register": _reg, "certificate": certificate,
    }

# ------------------------------------------------------------------ fragments (AI + SQL rerun alone)
@st.fragment
def ai_panel(pack: dict):
    provider = st.session_state.get("ai_provider", list(AI_PROVIDERS.keys())[0])
    cfg = AI_PROVIDERS[provider]
    model = st.session_state.get(f"ai_model_{provider}", cfg["default_model"])
    key = st.session_state.get(f"ai_key_{provider}", "") if cfg["needs_key"] else ""
    style = st.session_state.get("ai_style", list(AI_STYLES.keys())[0])
    _b1, _b2 = st.columns(2)
    if _b1.button("📴 Offline summary (no AI, no key)", use_container_width=True):
        st.session_state.ai_story_result = deterministic_narrative(pack)
        log_event("Offline deterministic summary generated")
    if _b2.button("🤖 Generate AI Story", use_container_width=True):
        with st.spinner(f"Asking {provider} ({model})…"):
            try:
                st.session_state.ai_story_result = generate_ai_story(provider, pack, style=style, api_key=key, model=model)
                log_event(f"AI story generated via {provider} / {model}")
            except AIServiceError as e:
                st.session_state.ai_story_result = None
                st.error(str(e))
                st.caption("The offline deterministic summary above still works — AI is an enhancement, not a dependency.")
    result = st.session_state.get("ai_story_result")
    if result:
        st.markdown(f"**Story by {result['provider']} · model `{result['model']}`**")
        st.markdown(result["story"])
        if result["suspicious_numbers"]:
            st.warning("⚠️ Number check: these figures could NOT be traced to the verified pack — verify before sharing: "
                       + ", ".join(result["suspicious_numbers"]))
        else:
            st.success("✅ Number check passed: every figure traces back to the verified insight pack.")
        st.download_button("⬇ Download AI story (.md)", result["story"].encode(), "ai_executive_story.md", "text/markdown")

@st.fragment
def sql_panel(df_for_sql: pd.DataFrame, first_col: str, group_col, measure_col):
    examples = {
        "Missing count (MySQL)": f"SELECT COUNT(*) AS total_rows, SUM(CASE WHEN {_quote_ident(first_col)} IS NULL THEN 1 ELSE 0 END) AS missing_first_col FROM uploaded_data",
        "Group-by KPI (MySQL)": (f"SELECT {_quote_ident(group_col)}, SUM({_quote_ident(measure_col)}) AS total FROM uploaded_data GROUP BY {_quote_ident(group_col)} ORDER BY total DESC LIMIT 10") if (group_col and measure_col) else "SELECT * FROM uploaded_data LIMIT 10",
        "Preview (MySQL)": "SELECT * FROM uploaded_data LIMIT 20",
    }
    choice = st.selectbox("Load an example (MySQL)", list(examples.keys()), key="sql_example")
    query = st.text_area("MySQL query", examples[choice], height=110, key="sql_query")
    if st.button("Run query"):
        try:
            import sqlite3
            con = sqlite3.connect(":memory:")
            df_for_sql.to_sql("uploaded_data", con, index=False, if_exists="replace")
            result = pd.read_sql_query(query, con)
            con.close()
            st.dataframe(result, use_container_width=True)
            st.success(f"Returned {len(result)} rows. (Demo executor — validate final SQL in MySQL Workbench before production.)")
        except Exception as e:
            st.error(f"Query error: {e}")

# ================================================================== NAVIGATION + SIDEBAR
# Phase 2: eight workflow screens in the sidebar, in pipeline order. Only the
# selected screen renders (styled radio, not st.tabs). Legacy view blocks
# below are dispatched by `tab` + section flags; workflow.NAV_MAP documents
# where every legacy view now lives.
def _go(screen_name):
    st.session_state["screen"] = screen_name

def _load_source(mode):
    st.session_state["source_mode"] = mode
    st.session_state["screen"] = "Home"

def _next_action_cb(action, screen_name):
    if action == "load_sample":
        _load_source("Sample data")
    else:
        _go(screen_name)

with st.sidebar:
    st.markdown("### IntegrityIQ")
    st.caption("Local-first data-quality gate.")
    st.radio("Theme", ["Light", "Dark"], horizontal=True, key="iq_mode",
             on_change=_persist_theme_mode,
             help="Light is the default. Your choice is saved and restored "
                  "on the next launch.")
    st.divider()
    st.markdown("**Workflow**")
    screen = st.radio("Workflow screens", SCREENS, label_visibility="collapsed",
                      key="screen")
    st.divider()
    st.markdown("**Data source**")
    source_mode = st.radio("Data source", ["Sample data", "Retail sample", "Upload files"], index=2, label_visibility="collapsed", key="source_mode")
    uploaded = None
    if source_mode == "Upload files":
        uploaded = st.file_uploader("CSV, Excel, TSV — content decides the type", type=["csv", "tsv", "xlsx", "xls"], label_visibility="collapsed")
        st.caption("Analysis runs automatically when the file changes.")
    st.checkbox("Dates are day-first (DD/MM/YYYY)", key="dayfirst_dates",
                help="Ambiguous dates like 03/04/2026 read as 3 April instead "
                     "of March 4. Off by default; turn on for Bangladesh/UK "
                     "exports that use DD/MM/YYYY.")

if uploaded is not None:
    raw = uploaded.getvalue()
    digest = hashlib.md5(raw).hexdigest()
    if st.session_state.get("_upload_digest") != digest:
        try:
            st.session_state.working_df = normalise(read_any(raw, uploaded.name))
            st.session_state.source_name = uploaded.name
            st.session_state._upload_digest = digest
            st.session_state.fixes_applied = False
            st.session_state.pack_bytes = None
            st.session_state.workbook_bytes = None
            st.session_state.ai_story_result = None
            log_event(f"Intake: {uploaded.name} — {len(st.session_state.working_df)} rows")
        except IntakeError as e:
            st.session_state.working_df = None
            st.session_state._upload_digest = digest
            st.error(str(e))
        except Exception as e:
            st.session_state.working_df = None
            st.session_state._upload_digest = digest
            st.error(f"Could not read that file: {e}")
elif source_mode == "Sample data" and st.session_state.get("_upload_digest") != "sample":
    try:
        sample_df = pd.read_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sample_messy_orders.csv"), dtype=str, keep_default_na=False)
        st.session_state.working_df = normalise(sample_df)
        st.session_state.source_name = "sample_messy_orders.csv (built-in)"
        st.session_state._upload_digest = "sample"
        st.session_state.fixes_applied = False
        st.session_state.pack_bytes = None
        st.session_state.workbook_bytes = None
        log_event("Intake: built-in messy sample loaded")
    except FileNotFoundError:
        st.error("sample_messy_orders.csv not found — run: python generate_sample.py")
elif source_mode == "Retail sample" and st.session_state.get("_upload_digest") != "retail":
    try:
        retail_df = pd.read_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "retail_sample_orders.csv"), dtype=str, keep_default_na=False)
        st.session_state.working_df = normalise(retail_df)
        st.session_state.source_name = "retail_sample_orders.csv (built-in)"
        st.session_state._upload_digest = "retail"
        st.session_state.fixes_applied = False
        st.session_state.pack_bytes = None
        st.session_state.workbook_bytes = None
        log_event("Intake: built-in retail sample loaded")
    except FileNotFoundError:
        st.error("retail_sample_orders.csv not found — run: python generate_retail_sample.py")

work = st.session_state.working_df

# ------------------------------------------------------------------ shared chrome
def render_status_strip(has_dataset, score=None, gate="", critical=0,
                        issues_total=0, affected_pct=None):
    """Persistent strip on every screen: dataset, shape, score, gate,
    records affected, and the next-best-action button."""
    nxt = next_best_action(has_dataset, gate, critical, issues_total)
    if has_dataset:
        version = st.session_state.get("_dataset_version")
        ver_text = f" · v{version}" if version else ""
        gate_word = gate.split("—")[0].strip() if gate else "—"
        gate_color = ("#16a34a" if gate == "PASS" else
                      "#d97706" if gate.startswith("PASS WITH WARNINGS") else
                      "#7c3aed" if gate.startswith("INCOMPLETE") else "#dc2626")
        left, right = st.columns([3, 1])
        with left:
            st.markdown(
                f'<div class="iq-status-strip"><span class="iq-live-dot"></span>'
                f'<b>{st.session_state.source_name}</b>{ver_text} · '
                f'{len(work):,} rows × {len(work.columns)} columns · '
                f'Score <b>{score:.2f} / 100</b> · '
                f'<span class="iq-badge" style="color:#ffffff;background:{gate_color};">'
                f'GATE {gate_word}</span> · '
                f'{critical} Critical blocking · '
                f'{affected_pct:.1f}% of records affected<br>'
                f'<span style="opacity:.75;">{SCORE_VS_GATE}</span></div>',
                unsafe_allow_html=True)
        with right:
            st.button(nxt["label"], key="next_action_btn", use_container_width=True,
                      on_click=_next_action_cb, args=(nxt["action"], nxt["screen"]))
    else:
        left, right = st.columns([3, 1])
        with left:
            st.markdown(
                '<div class="iq-status-strip"><b>No dataset loaded yet.</b> '
                'Load a sample or upload a file to start the quality gate.<br>'
                f'<span style="opacity:.75;">{SCORE_VS_GATE}</span></div>',
                unsafe_allow_html=True)
        with right:
            st.button(nxt["label"], key="next_action_btn", use_container_width=True,
                      on_click=_next_action_cb, args=(nxt["action"], nxt["screen"]))

def render_empty_state(screen_name):
    st.markdown(f"### {screen_name}")
    st.info("No dataset is loaded yet, so there is nothing to show here. "
            "Load the built-in messy sample, or upload your own CSV / Excel "
            "file from the sidebar — analysis runs automatically.")
    c1, c2 = st.columns(2)
    c1.button("▶ Load the messy sample", key=f"empty_load_{screen_name}",
              on_click=_load_source, args=("Sample data",))
    c2.button("⌂ Go to Home", key=f"empty_home_{screen_name}",
              on_click=_go, args=("Home",))

def render_home_center(has_dataset, score=None, gate="", issues_total=0,
                       critical=0, verify_first=None, quarantined=None):
    """Home / Run Center: what this is, start here, last run, open actions."""
    st.title("IntegrityIQ — Run Center")
    st.markdown(PRODUCT_ONE_LINER)
    st.markdown("**Start with data**")
    b1, b2, b3 = st.columns(3)
    b1.button("▶ Messy orders sample (203 rows)", key="home_load_sample",
              use_container_width=True, on_click=_load_source, args=("Sample data",))
    b2.button("▶ Retail sample (4,589 orders)", key="home_load_retail",
              use_container_width=True, on_click=_load_source, args=("Retail sample",))
    b3.button("⬆ Upload my own file (sidebar)", key="home_upload",
              use_container_width=True, on_click=_load_source, args=("Upload files",))
    c1, c2, c3 = st.columns(3)
    c1.markdown("**1. Point it at data**\n\nUpload any CSV / Excel file, or start "
                "with a bundled sample. Types are detected for you.")
    c2.markdown("**2. Get a verdict**\n\nScore, gate, rules and issue-level "
                "evidence with severity, owner and SLA.")
    c3.markdown("**3. Fix safely, then certify**\n\nSafe fixes auto-apply with "
                "an audit log; uncertain values stay verify-first. Publish the "
                "certified set, quarantine the rest.")
    st.markdown("**Last run**")
    try:
        _runs_home = load_runs(default_history_path())
    except Exception:
        _runs_home = pd.DataFrame()
    if len(_runs_home):
        _last = _runs_home.iloc[-1]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Dataset", str(_last["dataset_name"]))
        m2.metric("Score", f"{float(_last['score']):.2f} / 100")
        m3.metric("Gate", str(_last["gate"]).split("—")[0].strip())
        m4.metric("Issues", f"{int(_last['issues_total']):,}")
        st.caption(f"Run #{int(_last['run_id'])} · {_last['run_at']} (UTC) · "
                   f"{int(_last['n_rows']):,} rows × {int(_last['n_cols'])} columns · "
                   f"{int(_last['critical'])} Critical. Full history in **Monitor**.")
    else:
        st.info("No runs stored yet — load a dataset and the first run is "
                "recorded automatically.")
    st.markdown("**Open actions**")
    if has_dataset:
        a1, a2, a3 = st.columns(3)
        a1.metric("Critical issues blocking", f"{critical:,}")
        a2.metric("Verify-first remaining (after safe fixes)",
                  f"{verify_first:,}" if verify_first is not None else "—",
                  help="Issues a human must confirm against the source; the "
                       "system never invents a name, email or date.")
        a3.metric("Quarantined rows", f"{quarantined:,}" if quarantined is not None else "—",
                  help="Rows carrying Critical issues, held from the certified set.")
        st.caption(f"Current dataset: **{st.session_state.source_name}** · "
                   f"score {score:.2f} / 100 · gate {gate} · {issues_total:,} issues. "
                   "Work the queue in **Gate & Issues**, fix in **Fix**, "
                   "publish from **Certify & Publish**.")
    else:
        st.info("Load a dataset to see what needs attention.")
    st.markdown("**Recent datasets**")
    try:
        _datasets_home = iq_store.list_datasets(default_history_path())
    except Exception:
        _datasets_home = pd.DataFrame()
    if len(_datasets_home):
        st.dataframe(_datasets_home.head(5), use_container_width=True, hide_index=True)
    else:
        st.caption("No datasets registered yet. Registration stores metadata "
                   "and hashes only — never your rows.")
    if len(_runs_home):
        st.markdown("**Recent runs**")
        st.dataframe(_runs_home.tail(5).iloc[::-1], use_container_width=True,
                     hide_index=True)

def render_settings():
    st.markdown("### Settings")
    st.markdown("**Appearance**")
    st.caption(f"Theme: **{st.session_state.get('iq_mode', 'Light')}** — switch "
               "Light / Dark with the Theme toggle at the top of the sidebar. "
               "The choice is saved in the local store and restored on launch. "
               "Light is the default high-contrast BI palette; data grids stay "
               "readable in both modes.")
    st.divider()
    st.markdown("**AI Story settings**")
    st.caption("Used by **Story & AI** in this screen. Only the aggregate "
               "insight pack is sent to a provider — raw rows never leave "
               "your machine. Keys are never saved in code or the store.")
    st.selectbox("AI provider", list(AI_PROVIDERS.keys()), key="ai_provider")
    _provider = st.session_state.get("ai_provider", list(AI_PROVIDERS.keys())[0])
    _cfg = AI_PROVIDERS[_provider]
    st.text_input("Model (editable)", value=_cfg["default_model"], key=f"ai_model_{_provider}")
    if _cfg["needs_key"]:
        st.text_input(f"{_provider} API key", type="password",
                      value=os.environ.get(_cfg["key_env"], ""),
                      key=f"ai_key_{_provider}",
                      help=_cfg["key_help"] + " Never saved in code.")
    else:
        st.caption("🆓 " + _cfg["key_help"])
    st.selectbox("Story style", list(AI_STYLES.keys()), key="ai_style")
    st.divider()
    st.markdown("**Local store**")
    st.caption("Run history, dataset registry, rule settings, master lists and "
               "this theme choice live in `integrityiq_history.db` beside the "
               "app. Metadata and hashes only — no raw rows are stored.")

def render_multitable(current_df):
    """Phase 4: multi-table relational checks (bundle of up to 5 tables)."""
    st.markdown("### 🔗 Multi-Table Checks — relationships between tables")
    st.caption("Primary-key uniqueness, foreign-key orphans (LEFT JOIN "
               "semantics; composite keys supported), dimension fan-out "
               "(duplicate parent keys multiplying joined rows) and "
               "header-vs-lines reconciliation. A NULL foreign key is "
               "counted separately — it is not an orphan. Every check "
               "carries a MySQL 8.0 twin query you can run in the database.")
    c1, c2, c3 = st.columns(3)
    if c1.button("▶ Load demo bundle (planted defects)", key="mt_load_demo",
                 use_container_width=True):
        _demo = rel.demo_bundle()
        st.session_state.mt_tables = _demo["tables"]
        st.session_state.mt_relationships = [
            {"child_table": r.child_table, "child_columns": list(r.child_columns),
             "parent_table": r.parent_table,
             "parent_columns": list(r.parent_columns), "name": r.name}
            for r in _demo["relationships"]]
        st.session_state.mt_pk_specs = {k: list(v) for k, v in
                                        _demo["pk_specs"].items()}
        st.session_state.mt_recon = dict(_demo["reconciliation"])
        st.session_state.mt_bundle_name = "demo bundle (synthetic, planted defects)"
        st.session_state.mt_results = None
        log_event("Multi-table demo bundle loaded")
    if c2.button("Clear bundle", key="mt_clear", use_container_width=True):
        for _k in ("mt_tables", "mt_relationships", "mt_pk_specs", "mt_recon",
                   "mt_results", "mt_bundle_name"):
            st.session_state.pop(_k, None)
    _include_current = c3.checkbox(
        "Include current dataset as a table", key="mt_include_current",
        help="Adds the loaded dataset as `current_dataset` so uploaded "
             "master/lookup tables can be checked against it.")
    _uploads = st.file_uploader(
        "Upload secondary tables (CSV / Excel, up to 5 tables in the bundle)",
        type=["csv", "xlsx", "xls", "tsv"], accept_multiple_files=True,
        key="mt_uploads",
        help="Table name comes from the file name (orders.csv -> orders).")
    if _uploads:
        _tables, _errors = {}, []
        for _f in _uploads:
            _name = os.path.splitext(os.path.basename(_f.name))[0]
            _name = "".join(ch if ch.isalnum() or ch == "_" else "_"
                            for ch in _name).strip("_") or "table"
            _base, _i = _name, 2
            while _name in _tables:
                _name = f"{_base}_{_i}"
                _i += 1
            try:
                _tables[_name] = normalise(read_any(_f.getvalue(), _f.name))
            except Exception as _exc:
                _errors.append(f"{_f.name}: {_exc}")
        for _e in _errors:
            st.error(f"Could not read {_e}")
        if _tables and st.session_state.get("mt_upload_sig") != tuple(
                sorted(_tables)):
            st.session_state.mt_tables = _tables
            st.session_state.mt_relationships = []
            st.session_state.mt_pk_specs = {}
            st.session_state.mt_recon = None
            st.session_state.mt_results = None
            st.session_state.mt_bundle_name = "uploaded bundle"
            st.session_state.mt_upload_sig = tuple(sorted(_tables))
    tables = dict(st.session_state.get("mt_tables") or {})
    if _include_current and current_df is not None:
        tables.setdefault("current_dataset", current_df)
    if len(tables) < 2:
        st.info("No bundle yet — load the demo bundle, or upload at least two "
                "tables (a child table and the parent/master it references). "
                "Nothing is checked until you run the checks.")
        return
    if len(tables) > rel.MAX_TABLES:
        st.error(f"Bundle holds {len(tables)} tables; the limit is "
                 f"{rel.MAX_TABLES}. Remove a table or split the bundle.")
        return
    st.markdown(f"**Bundle: {st.session_state.get('mt_bundle_name', 'bundle')}**")
    st.dataframe(pd.DataFrame([
        {"table": n, "rows": len(f), "columns": ", ".join(map(str, f.columns))}
        for n, f in tables.items()]), use_container_width=True, hide_index=True)

    # ---- primary keys ----
    st.markdown("#### Primary keys")
    _pk_saved = st.session_state.get("mt_pk_specs") or {}
    pk_specs = {}
    for _tname, _frame in tables.items():
        _cols = list(_frame.columns)
        _default = [c for c in _pk_saved.get(_tname, []) if c in _cols]
        if not _default:
            _guess = rel.guess_pk_column(_tname, _frame)
            _default = [_guess] if _guess else []
        pk_specs[_tname] = st.multiselect(
            f"Primary key — {_tname}", _cols, default=_default,
            key=f"mt_pk_{_tname}",
            help="Composite keys: pick more than one column. Clear the "
                 "selection to skip the PK check for this table.")

    # ---- relationships ----
    st.markdown("#### Relationships (child foreign key → parent key)")
    _rels = st.session_state.get("mt_relationships") or []
    if _rels:
        for _i, _r in enumerate(_rels):
            st.markdown(f"{_i + 1}. `{_r['child_table']}.({', '.join(_r['child_columns'])})`"
                        f" → `{_r['parent_table']}.({', '.join(_r['parent_columns'])})`")
        _rm = st.selectbox("Remove relationship",
                           ["(keep all)"] + [str(i + 1) for i in range(len(_rels))],
                           key="mt_remove_rel")
        if _rm != "(keep all)" and st.button("Remove selected relationship",
                                              key="mt_remove_btn"):
            _rels.pop(int(_rm) - 1)
            st.session_state.mt_relationships = _rels
            st.session_state.mt_results = None
            st.rerun()
    else:
        st.caption("No relationships declared yet — add one below "
                   "(composite keys: pick the same number of columns on "
                   "both sides, in matching order).")
    _names = list(tables)
    _b1, _b2 = st.columns(2)
    _child = _b1.selectbox("Child table", _names, key="mt_child_table")
    _parent = _b2.selectbox("Parent (master) table", _names,
                            index=min(1, len(_names) - 1), key="mt_parent_table")
    _child_cols = _b1.multiselect("Child key column(s)",
                                  list(tables[_child].columns),
                                  key="mt_child_cols")
    _parent_cols = _b2.multiselect("Parent key column(s)",
                                   list(tables[_parent].columns),
                                   key="mt_parent_cols")
    if st.button("➕ Add relationship", key="mt_add_rel"):
        if not _child_cols or len(_child_cols) != len(_parent_cols):
            st.error("Pick the same number of key columns on both sides "
                     "(at least one).")
        else:
            _rels.append({"child_table": _child, "child_columns": _child_cols,
                          "parent_table": _parent,
                          "parent_columns": _parent_cols, "name": ""})
            st.session_state.mt_relationships = _rels
            st.session_state.mt_results = None
            st.rerun()

    # ---- header vs lines reconciliation (optional) ----
    st.markdown("#### Header vs lines reconciliation (optional)")
    _recon_saved = st.session_state.get("mt_recon") or {}
    _use_recon = st.checkbox("Check header total = sum of line totals",
                             value=bool(_recon_saved), key="mt_use_recon")
    recon = None
    if _use_recon:
        _r1, _r2 = st.columns(2)
        _ht = _r1.selectbox("Header table", _names,
                            index=_names.index(_recon_saved["header_table"])
                            if _recon_saved.get("header_table") in _names else 0,
                            key="mt_recon_header")
        _lt = _r2.selectbox("Line table", _names,
                            index=_names.index(_recon_saved["line_table"])
                            if _recon_saved.get("line_table") in _names
                            else min(1, len(_names) - 1),
                            key="mt_recon_line")
        def _pick(col_widget, label, table, saved_key, key):
            _opts = list(tables[table].columns)
            _idx = _opts.index(_recon_saved[saved_key]) \
                if _recon_saved.get(saved_key) in _opts else 0
            return col_widget.selectbox(label, _opts, index=_idx, key=key)
        _hk = _pick(_r1, "Header key", _ht, "header_key", "mt_recon_hk")
        _htot = _pick(_r1, "Header total column", _ht, "header_total",
                      "mt_recon_htot")
        _lfk = _pick(_r2, "Line foreign key", _lt, "line_fk", "mt_recon_lfk")
        _ltot = _pick(_r2, "Line total column", _lt, "line_total",
                      "mt_recon_ltot")
        _tol = st.number_input("Tolerance", min_value=0.0, step=0.01,
                               value=float(_recon_saved.get("tolerance", 0.01)),
                               key="mt_recon_tol")
        recon = {"header_table": _ht, "header_key": _hk,
                 "header_total": _htot, "line_table": _lt, "line_fk": _lfk,
                 "line_total": _ltot, "tolerance": float(_tol)}

    if st.button("▶ Run multi-table checks", key="mt_run", type="primary"):
        try:
            _relationships = [
                rel.Relationship(r["child_table"], tuple(r["child_columns"]),
                                 r["parent_table"], tuple(r["parent_columns"]),
                                 name=r.get("name", ""))
                for r in _rels
                if r["child_table"] in tables and r["parent_table"] in tables]
            _pk = {t: tuple(c) for t, c in pk_specs.items() if c}
            st.session_state.mt_results = rel.run_bundle_checks(
                tables, _relationships, _pk, recon)
            log_event(f"Multi-table checks run on "
                      f"{st.session_state.get('mt_bundle_name', 'bundle')}")
        except Exception as _exc:
            st.session_state.mt_results = None
            st.error(f"Checks could not run: {_exc}")
    _results = st.session_state.get("mt_results")
    if _results:
        _frame = rel.results_frame(_results)
        _bad = int((_frame["status"] == "fail").sum())
        _warn = int((_frame["status"] == "warning").sum())
        st.markdown(f"**{len(_results)} checks · {_bad} failed · "
                    f"{_warn} warning(s) · "
                    f"{int((_frame['status'] == 'pass').sum())} passed**")
        st.dataframe(_frame[["check_id", "name", "status", "failed_count",
                             "checked_count", "rate_pct", "null_fk_count"]],
                     use_container_width=True, hide_index=True)
        for _r in _results:
            with st.expander(f"[{_r['check_id']}] {_r['name']} — "
                             f"{_r['status'].upper()}"):
                st.markdown(_r["detail"])
                if _r["examples"]:
                    st.markdown("Examples: " + " · ".join(
                        f"`{e}`" for e in _r["examples"]))
                st.code(_r["sql"], language="sql")
        _d1, _d2 = st.columns(2)
        _d1.download_button(
            "⬇ MySQL twin queries (.sql)",
            rel.build_sql_pack(_results,
                               st.session_state.get("mt_bundle_name", "bundle")
                               ).encode("utf-8"),
            "integrityiq_multitable_checks.sql", "text/plain",
            use_container_width=True)
        _d2.download_button("⬇ Results (CSV)", to_csv_bytes(_frame),
                            "multitable_check_results.csv", "text/csv",
                            use_container_width=True)


# ================================================================== EMPTY STATE (no dataset)
if work is None:
    render_status_strip(False)
    if screen == "Home":
        render_home_center(False)
    elif screen == "Reports & Settings":
        _rep_view = st.radio("Reports view", ["Story & AI", "Settings"],
                             horizontal=True, key="reports_view")
        if _rep_view == "Settings":
            render_settings()
        else:
            render_empty_state(screen)
    else:
        render_empty_state(screen)
    st.stop()

if len(work) == 0:
    render_status_strip(False)
    st.error("This dataset has columns but zero data rows, so no quality "
             "verdict is claimed. Add rows or load a sample to continue.")
    st.stop()
for _note in st.session_state.get("intake_notes", []) or []:
    st.info(f"Intake note: {_note}")
if len(work) > 100_000:
    st.warning(f"Large dataset ({len(work):,} rows): full analysis measured "
               "~33s at 100k rows on the build VM and grows linearly. "
               "Consider sample mode — analyse a representative slice first, "
               "then run the full file headlessly with cli.py.")
elif len(work) > 50_000:
    st.warning(f"Large dataset ({len(work):,} rows): analysis may take "
               "tens of seconds (measured ~17s at 50k rows on the build VM).")
res = run_analysis(work, dayfirst=bool(st.session_state.get('dayfirst_dates', False)))
types, typed, sc, issues, mc, mr = res["types"], res["typed"], res["sc"], res["issues"], res["mc"], res["mr"]
# Phase 3 gate states: rules are evaluated (isolated per rule) so a rule
# ERROR makes the gate INCOMPLETE — never a silent PASS. Headline sample
# is unchanged: FAIL — blocked by Critical issue(s).
RULE_CONFIG_GLOBAL = _persisted_rule_config()
RULES_GLOBAL = evaluate_rules(work, types, issues, config=RULE_CONFIG_GLOBAL)
GATE_INFO = gov.gate_state(issues, RULES_GLOBAL, base_gate=res["gate"])
GATE = GATE_INFO["label"]
INSIGHTS = res["insights"]
GRADE = grade_of(sc["overall"])

# Historical monitoring: record each distinct analysis state once per
# session (new dataset, or score/issues changed after fixes) in SQLite.
# A read-only folder must never break the app — failure is noted, not fatal.
_run_key = (st.session_state.get("_upload_digest"), len(work), sc["overall"], len(issues))
if st.session_state.get("_recorded_run_key") != _run_key:
    try:
        iq_store.init_store(default_history_path())
        _ds_id, _ds_ver, _ds_new = iq_store.register_dataset(
            st.session_state.source_name or "dataset", work,
            source_file=st.session_state.source_name, types=types,
            db_path=default_history_path())
        st.session_state._dataset_version = _ds_ver
        st.session_state._dataset_hash = iq_store.canonical_hash(work)
        _run_id = record_run(default_history_path(), st.session_state.source_name or "dataset",
                             len(work), len(work.columns), sc["overall"], GATE, issues)
        st.session_state._run_id = _run_id
        gov.sync_issue_register(default_history_path(), _run_id, issues,
                                dataset_name=st.session_state.source_name)
        st.session_state._recorded_run_key = _run_key
        st.session_state._history_error = None
    except Exception as _hist_exc:
        st.session_state._recorded_run_key = _run_key
        st.session_state._history_error = str(_hist_exc)

num_cols = [c for c, t in types.items() if t == "numeric"]
cat_cols = [c for c, t in types.items() if t == "categorical"]
date_cols = [c for c, t in types.items() if t == "date"]
viz_num = [c for c in num_cols if not c.lower().endswith("_id") and c.lower() != "id"] or num_cols
viz_cat = [c for c in cat_cols if not any(h in c.lower() for h in ("name", "email", "phone"))] or cat_cols
_MEASURE_PRIORITY = ("total", "revenue", "amount", "sales", "price", "cost")
def _measure_rank(c):
    for _r, _h in enumerate(_MEASURE_PRIORITY):
        if _h in c.lower():
            return _r
    return 99
viz_measure = sorted(viz_num, key=_measure_rank)[0] if viz_num else None

_affected = records_affected(issues, len(work))
clean_rows = _affected["clean_records"]
clean_pct = _affected["clean_pct"]
crit_high = int(issues["severity"].isin(["Critical", "High"]).sum()) if len(issues) else 0
crit_count = int((issues["severity"] == "Critical").sum()) if len(issues) else 0

# ---- sidebar, part 2: filters (appended under the source controls)
with st.sidebar:
    st.divider()
    st.markdown("**Dashboard filter**")
    dash_filter_values = []
    if viz_cat:
        _opts = sorted(standardise_series(work[viz_cat[0]]).dropna().astype(str).unique().tolist())
        if "dash_filter" in st.session_state:
            st.session_state["dash_filter"] = [v for v in st.session_state["dash_filter"] if v in _opts]
        dash_filter_values = st.multiselect(f"Filter by {viz_cat[0]} (standardised)", _opts, key="dash_filter")
    st.markdown("**Issue filters**")
    sev_options = sorted(issues["severity"].unique().tolist(), key=lambda s: SEV_ORDER.get(s, 9)) if len(issues) else []
    owner_options = sorted(issues["owner_role"].unique().tolist()) if len(issues) else []
    for _k, _o in [("q_sev", sev_options), ("q_owner", owner_options)]:
        if _k in st.session_state:
            st.session_state[_k] = [v for v in st.session_state[_k] if v in _o]
    st.multiselect("Severity", sev_options, default=sev_options, key="q_sev")
    st.multiselect("Owner role", owner_options, default=owner_options, key="q_owner")
    st.caption("Analysis is cached — filters and screen switches are instant.")

chart_df = work
if viz_cat and dash_filter_values:
    chart_df = work[standardise_series(work[viz_cat[0]]).astype(str).isin(dash_filter_values)]

render_status_strip(True, sc["overall"], GATE, crit_count, len(issues),
                    _affected["affected_pct"])
if len(chart_df) != len(work):
    st.caption(f"Dashboard filtered to {len(chart_df):,} of {len(work):,} rows "
               "(sidebar filter).")

# ================================================================== SCREEN DISPATCH
# Maps each Phase 2 screen + sub-view onto the legacy view blocks below.
tab = None
_issues_modes = ["📋 Queue table", "✏️ Edit & apply", "📖 Reading (full text)"]
_col_modes = ["📐 Profile", "📊 Missing by column", "📋 Missing by row", "✏️ Edit incomplete rows"]
_qo_section = None
_kpi_section = None

if screen == "Home":
    _home_view = st.radio("Home view", ["Run Center", "Executive Overview"],
                          horizontal=True, key="home_view")
    if _home_view == "Run Center":
        _quar_home = cached_quarantine(work, typed, issues, viz_measure)
        _rep_home = cached_replay(work, typed, types, issues, sc["overall"],
                                  GATE, viz_measure)
        render_home_center(True, sc["overall"], GATE, len(issues), crit_count,
                           verify_first=_rep_home["verify_first_remaining"],
                           quarantined=_quar_home["summary"]["quarantined_rows"])
    else:
        tab = "Overview"
elif screen == "Intake & Profile":
    _intake_view = st.radio("Intake view", ["Profile", "Deep Analytics"],
                            horizontal=True, key="intake_view")
    if _intake_view == "Profile":
        tab, _col_modes = "Columns", ["📐 Profile"]
    else:
        tab = "Analytics"
elif screen == "Rules & Contract":
    _rules_view = st.radio("Rules view", ["Rules & Contract", "Multi-Table Checks"],
                           horizontal=True, key="rules_view")
    if _rules_view == "Multi-Table Checks":
        tab = "Multi-Table"
    else:
        tab, _qo_section = "Quality Ops", "rules"
elif screen == "Gate & Issues":
    st.markdown("### Gate & Issues — the verdict and the queue behind it")
    st.markdown(f"**Gate: {GATE}** · Score {sc['overall']:.2f} / 100 (grade {GRADE}) · "
                f"{_affected['affected_records']:,} of {_affected['total_records']:,} "
                f"records affected ({_affected['affected_pct']:.1f}%).")
    st.caption(SCORE_VS_GATE)
    _dim = dimension_scorecard(work, types, issues)
    st.markdown("**Dimension scorecard (advisory)**")
    st.dataframe(_dim[["dimension", "score", "issues", "checked_units"]],
                 use_container_width=True, hide_index=True)
    st.caption(DIMENSION_FORMULA + f" Dimension issues sum to "
               f"{int(_dim['issues'].sum()):,} = the headline issue count.")
    # ---- Phase 3: issue register (durable lifecycle across runs) ----
    st.markdown("**Issue register — managed across runs**")
    st.caption("One record per fault signature (column + issue type). "
               "Statuses persist: open → acknowledged → in progress → "
               "resolved / accepted risk. A fault absent from a later run "
               "resolves automatically and reopens if it returns — records "
               "are never deleted. Accepted risk requires a note.")
    try:
        _reg_all = gov.load_issue_register(default_history_path())
    except Exception as _reg_exc:
        _reg_all = pd.DataFrame()
        st.warning(f"Issue register could not be read ({_reg_exc}).")
    if len(_reg_all):
        _rf1, _rf2, _rf3 = st.columns(3)
        _reg_sev = _rf1.multiselect(
            "Register severity", ["Critical", "High", "Medium", "Low"],
            default=["Critical", "High", "Medium", "Low"], key="reg_sev")
        _reg_owners = sorted(_reg_all["owner"].dropna().unique().tolist())
        _reg_owner = _rf2.multiselect("Register owner", _reg_owners,
                                      default=_reg_owners, key="reg_owner")
        _reg_status = _rf3.multiselect(
            "Register status", gov.ISSUE_STATUSES,
            default=gov.ISSUE_STATUSES, key="reg_status")
        _reg = gov.load_issue_register(
            default_history_path(), severity=_reg_sev or None,
            owner=_reg_owner or None, status=_reg_status or None)
        _reg_show = _reg[["rule_id", "issue_type", "column_name", "severity",
                          "owner", "status", "latest_affected", "trend",
                          "due_at", "overdue", "note"]].copy()
        _reg_show["overdue"] = _reg_show["overdue"].map(
            {True: "⚠ OVERDUE", False: ""})
        st.dataframe(_reg_show, use_container_width=True, hide_index=True,
                     height=320)
        st.caption(f"{len(_reg):,} register item(s) shown · "
                   f"{int(_reg_all['overdue'].sum())} past SLA due date · "
                   "trend = affected count per recorded run.")
        with st.expander("Update an issue status"):
            _sig_options = {
                f"{r.rule_id or 'DQ-???'} · {r.issue_type} in {r.column_name}"
                f" [{r.severity}, {r.status}]": r.signature
                for r in _reg_all.itertuples()}
            _pick = st.selectbox("Register issue", list(_sig_options.keys()),
                                 key="reg_pick")
            _new_status = st.selectbox("New status", gov.ISSUE_STATUSES,
                                       key="reg_new_status")
            _note = st.text_input(
                "Note (required for accepted risk)", key="reg_note",
                help="Why is this risk acceptable, and who accepted it?")
            if st.button("💾 Save issue status"):
                try:
                    gov.update_issue_status(
                        default_history_path(), _sig_options[_pick],
                        _new_status, note=_note or None)
                    st.success("Issue status saved to the register.")
                    log_event(f"Issue register: {_pick} -> {_new_status}")
                    st.rerun()
                except Exception as _upd_exc:
                    st.error(str(_upd_exc))
    else:
        st.info("The register fills automatically as runs are recorded.")
    tab = "Issues"
    _issues_modes = ["📋 Queue table", "📖 Reading (full text)"]
elif screen == "Fix":
    _fix_view = st.radio("Fix view", ["Remediation", "Missing Data", "Audit Replay"],
                         horizontal=True, key="fix_view")
    if _fix_view == "Remediation":
        tab, _issues_modes = "Issues", ["✏️ Edit & apply"]
    elif _fix_view == "Missing Data":
        tab = "Columns"
        _col_modes = ["📊 Missing by column", "📋 Missing by row", "✏️ Edit incomplete rows"]
    else:
        tab, _qo_section = "Quality Ops", "replay"
elif screen == "Certify & Publish":
    _cert_view = st.radio("Certify view",
                          ["Quarantine & Certification", "Aislewise",
                           "KPIs & BI", "SQL & Warehouse Pack",
                           "Downloads & Evidence Pack"],
                          horizontal=True, key="certify_view")
    if _cert_view == "Quarantine & Certification":
        tab, _qo_section = "Quality Ops", "quarantine"
    elif _cert_view == "Aislewise":
        tab = "Aislewise"
    elif _cert_view == "KPIs & BI":
        tab, _kpi_section = "KPIs & story", "kpi"
    elif _cert_view == "SQL & Warehouse Pack":
        tab = "History & SQL"
    else:
        tab = "Export"
elif screen == "Monitor":
    _mon_view = st.radio("Monitor view", ["Run History", "Data Drift"],
                         horizontal=True, key="monitor_view")
    if _mon_view == "Run History":
        tab, _qo_section = "Quality Ops", "history"
    else:
        tab = "Drift"
elif screen == "Reports & Settings":
    _rep_view = st.radio("Reports view", ["Story & AI", "Settings"],
                         horizontal=True, key="reports_view")
    if _rep_view == "Settings":
        render_settings()
    else:
        tab, _kpi_section = "KPIs & story", "story"


# ================================================================== OVERVIEW
if tab == "Overview":
    st.markdown("### Executive Overview")
    score_hero(sc["overall"], GRADE, GATE, clean_pct, crit_high,
               affected_pct=_affected["affected_pct"])
    executive_kpi_cards(res["kpis"], sc["overall"], GRADE, GATE, clean_pct, clean_rows, len(work), crit_high,
                    primary_measure=viz_measure)
    verdict = ("ready for decision-making" if GATE == "PASS"
               else "publishable with warnings — non-critical findings remain"
               if GATE.startswith("PASS WITH WARNINGS")
               else "not fully checked — a rule could not be evaluated"
               if GATE.startswith("INCOMPLETE")
               else "needs remediation before decision-making")
    dims_sorted = sorted(sc["dimensions"].items(), key=lambda kv: kv[1])
    st.markdown(f"**Data-quality score {sc['overall']}/100 ({GRADE}): {verdict}**  \n"
                f"{st.session_state.source_name} has {len(work):,} records and {len(work.columns)} columns. "
                f"{len(work) - clean_rows:,} records ({100 - clean_pct:.1f}%) carry at least one scored issue; "
                f"{crit_high} critical/high findings need attention before the data supports decisions. "
                f"{dims_sorted[-1][0]} is the strongest dimension ({dims_sorted[-1][1]}); {dims_sorted[0][0]} is the weakest ({dims_sorted[0][1]}).")
    # ---- command-centre row: gradient trend + attention rail (the reference dashboards' layout) ----
    if viz_measure and date_cols:
        main_col, rail_col = st.columns([2, 1])
        with main_col:
            _ts = pd.DataFrame({"d": typed.loc[chart_df.index, date_cols[0]],
                                "v": pd.to_numeric(typed.loc[chart_df.index, viz_measure], errors="coerce")}).dropna()
            if len(_ts):
                if (_ts["d"].max() - _ts["d"].min()).days > 120:
                    _ts["d"] = _ts["d"].dt.to_period("M").dt.to_timestamp()
                _ts = _ts.groupby("d")["v"].sum().reset_index()
                _fig = px.area(_ts, x="d", y="v", title=f"{viz_measure} over time")
                _fig.update_traces(line=dict(color="#ff5a3c", width=3, shape="spline"),
                                   fillcolor="rgba(255,90,60,0.20)", hovertemplate="%{x}<br>%{y:,.2f}<extra></extra>")
                st.plotly_chart(dark_fig(_fig), use_container_width=True)
            if viz_cat:
                _std = standardise_series(chart_df[viz_cat[0]])
                _agg = pd.DataFrame({"g": _std, "v": pd.to_numeric(typed.loc[chart_df.index, viz_measure], errors="coerce")}).dropna(subset=["g"]).groupby("g")["v"].sum().sort_values(ascending=False)
                if len(_agg) and _agg.sum():
                    _top = _agg.head(5)
                    _rows_html = "".join(
                        f'<div class="iq-catrow"><span>{g}</span><div class="iq-bar"><div style="width:{v / _agg.sum() * 100:.1f}%"></div></div><span style="text-align:right;">{v / _agg.sum() * 100:.1f}%</span></div>'
                        for g, v in _top.items())
                    st.markdown(f'<div class="iq-panel"><h4>Where it concentrates</h4><div class="sub">Share of {viz_measure} by {viz_cat[0]} (standardised groups)</div>{_rows_html}</div>',
                                unsafe_allow_html=True)
        with rail_col:
            if len(issues):
                _attn = (issues.assign(_r=issues["severity"].map(SEV_ORDER))
                         .groupby(["issue_type", "severity", "owner_role", "sla_hours"], as_index=False)
                         .size().rename(columns={"size": "n"})
                         .sort_values(["severity", "n"], key=lambda s: s.map(SEV_ORDER) if s.name == "severity" else s,
                                      ascending=[True, False]).head(5))
                _items = "".join(
                    f'<div class="iq-attn"><span class="iq-dot" style="background:{SEV_COLORS.get(r["severity"], "#888")}"></span>'
                    f'<div><b>{int(r["n"]):,} records</b> — {r["issue_type"]}<br>'
                    f'<span style="opacity:.65;font-size:.8rem;">{r["owner_role"]} · SLA {int(r["sla_hours"])}h</span></div>'
                    f'<span class="iq-chip" style="color:{SEV_COLORS.get(r["severity"], "#888")};background:rgba(127,127,127,0.12);">{str(r["severity"]).upper()}</span></div>'
                    for _, r in _attn.iterrows())
                st.markdown(f'<div class="iq-panel"><h4>Needs attention today</h4><div class="sub">{len(_attn)} priority item(s) from the issue queue</div>{_items}</div>',
                            unsafe_allow_html=True)
                _sev = issues["severity"].value_counts().reset_index(); _sev.columns = ["Severity", "Count"]
                _donut = px.pie(_sev, names="Severity", values="Count", hole=0.62, title="Findings mix")
                _donut.update_traces(marker=dict(colors=[SEV_COLORS.get(s, "#888") for s in _sev["Severity"]]),
                                     textinfo="percent", hovertemplate="%{label}: %{value:,} (%{percent})<extra></extra>")
                _donut.update_layout(showlegend=True, legend=dict(orientation="h", y=-0.08))
                st.plotly_chart(dark_fig(_donut), use_container_width=True)
            else:
                st.success("Nothing needs attention — no issues in the queue.")
    left, right = st.columns(2)
    sdf = pd.DataFrame({"Dimension": list(sc["dimensions"].keys()), "Score": list(sc["dimensions"].values())}).sort_values("Score")
    left.markdown("**Scorecard by dimension**")
    left.plotly_chart(dark_fig(px.bar(sdf, x="Score", y="Dimension", orientation="h", text="Score", range_x=[0, 100])), use_container_width=True)
    right.markdown("**Findings by severity**")
    if len(issues):
        sev = issues["severity"].value_counts().reset_index(); sev.columns = ["Severity", "Count"]
        sev["color"] = sev["Severity"].map(SEV_COLORS)
        sev = sev.sort_values("Severity", key=lambda s: s.map(SEV_ORDER))
        fig = px.bar(sev, x="Count", y="Severity", orientation="h", text="Count")
        fig.update_traces(marker_color=sev["color"].tolist())
        right.plotly_chart(dark_fig(fig), use_container_width=True)
        right.caption("Severity colours are paired with the label; they never carry meaning alone.")
    else:
        right.success("No findings.")
    st.markdown("**What to fix first**")
    if len(issues):
        grouped = (issues.assign(_sev_rank=issues["severity"].map(SEV_ORDER))
                   .groupby("issue_type")
                   .agg(count=("issue_type", "size"), worst=("_sev_rank", "min"),
                        top_column=("column", lambda s: s.value_counts().idxmax()),
                        example=("row_index", "first")).reset_index()
                   .sort_values(["worst", "count"], ascending=[True, False]).head(5))
        sev_by_rank = {v: k for k, v in SEV_ORDER.items()}
        for _, g in grouped.iterrows():
            ex = issues[(issues["issue_type"] == g["issue_type"])].iloc[0]
            with st.expander(f"[{sev_by_rank[g['worst']].upper()}] {int(g['count'])} records — {g['issue_type']} (mainly in '{g['top_column']}')"):
                st.markdown(f"**Why it matters:** {ex['reason']}")
                st.markdown(f"**Example:** row {ex['row_index']}, column `{ex['column']}` — current `{ex['current_value'] if ex['current_value'] != '' else '(empty)'}`"
                            + (f" → suggested `{ex['suggested_value']}`" if ex["suggested_value"] != "" else " → no safe automatic suggestion (human decision)")
                            + f" · Owner: {ex['owner_role']} · SLA {ex['sla_hours']}h")
                st.markdown("Open **Fix → Remediation** to edit suggestions and apply fixes.")
    else:
        st.success("Nothing to fix — this dataset is clean.")
    st.markdown("**Meaningful outcomes**")
    for _ins in INSIGHTS:
        with st.container(border=True):
            st.markdown(f"{_ins['icon']} **{_ins['title']}**")
            st.markdown(_ins["evidence"])
            st.markdown(f"*Why it matters:* {_ins['meaning']}")
            st.markdown(f"**Recommended action:** {_ins['action']}")
    if st.session_state.get("show_preview"):
        st.markdown("**Data preview (first 100 rows)**")
        st.dataframe(work.head(100), use_container_width=True)

# ================================================================== ISSUES (separate tab, EDITABLE)
elif tab == "Issues":
    if _issues_modes == ["✏️ Edit & apply"]:
        st.markdown("### Remediation — edit suggestions, apply safe fixes")
    else:
        st.markdown("#### Issue queue — every finding with an owner, severity and SLA")
    st.caption("Critical 4h · High 24h · Medium 72h · Low 1 week. Use **Edit & apply** to change suggested values or mark issues Fixed — applied edits update the dataset and everything re-scores.")
    if not len(issues):
        st.success("No issues found — this dataset passes triage clean.")
    else:
        f_sev = st.session_state.get("q_sev", sev_options)
        f_owner = st.session_state.get("q_owner", owner_options)
        view_all = issues[issues["severity"].isin(f_sev) & issues["owner_role"].isin(f_owner)].reset_index(drop=True)
        if len(_issues_modes) > 1:
            # keep the widget state inside the modes this screen offers
            if st.session_state.get("issues_mode") not in _issues_modes:
                st.session_state["issues_mode"] = _issues_modes[0]
            mode = st.radio("Issues view", _issues_modes, horizontal=True, key="issues_mode")
        else:
            mode = _issues_modes[0]
        cols_show = ["row_index", "column", "issue_type", "severity", "current_value", "suggested_value", "reason", "owner_role", "sla_hours", "status"]
        if mode.startswith("📋"):
            st.dataframe(view_all[cols_show], use_container_width=True, height=380, column_config={
                "reason": st.column_config.TextColumn("Reason (complete text in Reading view)", width="large"),
                "suggested_value": st.column_config.TextColumn("Suggested value", width="medium"),
                "current_value": st.column_config.TextColumn("Current value", width="medium")})
            st.caption(f"{len(view_all):,} issues shown (filters in the sidebar). Grid cells abbreviate very long text — Reading view shows every sentence in full.")
        elif mode.startswith("✏️"):
            base = view_all[cols_show].head(EDIT_CAP).copy()
            st.caption(f"Editing the first {len(base):,} of {len(view_all):,} filtered issues. Change **Suggested value** or set **Status = Fixed**, then apply. "
                       "For the full list, use the editable Excel workbook in Certify & Publish → Downloads & Evidence Pack.")
            edited = st.data_editor(base, use_container_width=True, height=380, num_rows="fixed", key="issue_editor",
                                    disabled=["row_index", "column", "issue_type", "severity", "current_value", "reason", "owner_role", "sla_hours"],
                                    column_config={
                                        "suggested_value": st.column_config.TextColumn("Suggested value (editable)"),
                                        "status": st.column_config.SelectboxColumn("Status", options=["Open", "In Review", "Fixed", "Verified"])})
            if st.button("✅ Apply edited fixes to the dataset"):
                applied, audit_rows = 0, []
                orig_sugg = base["suggested_value"].fillna("").to_numpy()
                orig_status = base["status"].fillna("").to_numpy()
                new_sugg = edited["suggested_value"].fillna("").to_numpy()
                new_status = edited["status"].fillna("").to_numpy()
                for pos in range(len(base)):
                    changed_value = new_sugg[pos] != orig_sugg[pos] and new_sugg[pos] != ""
                    confirmed = new_status[pos] == "Fixed" and orig_status[pos] != "Fixed" and new_sugg[pos] != ""
                    if not (changed_value or confirmed):
                        continue
                    r = base.iloc[pos]
                    col = r["column"]
                    if col == "(entire row)" or col not in work.columns:
                        continue
                    idx = int(r["row_index"])
                    if idx not in work.index:
                        continue
                    old_val = work.loc[idx, col]
                    val = new_sugg[pos]
                    if types.get(col) == "numeric":
                        try: val = float(val)
                        except Exception: pass
                    if pd.api.types.is_string_dtype(st.session_state.working_df[col]):
                        st.session_state.working_df[col] = \
                            st.session_state.working_df[col].astype(object)
                    st.session_state.working_df.loc[idx, col] = val
                    audit_rows.append({"row_index": idx, "column": col, "issue_type": r["issue_type"],
                                       "old_value": old_val, "new_value": val, "reason": "Manual edit in Remediation"})
                    try:
                        gov.record_decision(
                            default_history_path(), idx, col, old_val, val,
                            kind="manual" if changed_value else "verify",
                            status="applied",
                            reason=(f"{r['issue_type']}: value supplied/confirmed "
                                    "by the user in Remediation (never invented)."),
                            dataset_name=st.session_state.source_name,
                            dataset_version=st.session_state.get("_dataset_version"))
                    except Exception:
                        pass  # decision log must never block the fix itself
                    applied += 1
                if applied:
                    st.session_state.last_audit = pd.DataFrame(audit_rows)
                    st.session_state.pack_bytes = None
                    st.session_state.workbook_bytes = None
                    log_event(f"Remediation: {applied} edited fixes applied manually")
                    st.success(f"Applied {applied} edited fix(es) — re-scoring…")
                    st.rerun()
                else:
                    st.info("Nothing to apply yet — edit a Suggested value, or set Status to Fixed on a row that has a suggestion.")
            st.divider()
            st.markdown("**Or apply every safe automatic fix at once** (median/mode fills, trims, case standardisation, duplicate removal — never names, emails, dates, negatives or outliers):")
            if st.button("⚡ Apply ALL safe fixes automatically"):
                cleaned, audit = apply_fixes(work, typed, types, issues, only_safe=True)
                try:
                    gov.record_safe_fix_decisions(
                        default_history_path(), work, audit,
                        dataset_name=st.session_state.source_name,
                        dataset_version=st.session_state.get("_dataset_version"))
                except Exception:
                    pass
                st.session_state.working_df = cleaned
                st.session_state.fixes_applied = True
                st.session_state.last_audit = audit
                st.session_state.pack_bytes = None
                st.session_state.workbook_bytes = None
                log_event(f"Auto-fix applied: {len(audit)} changes logged")
                st.success(f"Applied {len(audit)} safe fixes — re-scoring…")
                st.rerun()
            if "last_audit" in st.session_state:
                st.write("Last fix audit trail:")
                st.dataframe(st.session_state.last_audit, use_container_width=True)
            # ---- Phase 3: verify-first approval (user supplies the value) ----
            st.divider()
            st.markdown("**Verify-first approval — you supply the true value**")
            st.caption("Identity, date, outlier and business-rule values are "
                       "never invented. Pick an issue, type the value you "
                       "confirmed against the source, and approve — or "
                       "reject it and nothing changes. Both are recorded "
                       "in the decision log.")
            _verify = issues[issues["suggested_value"] == ""].head(200)
            if len(_verify):
                _v_options = {
                    f"Row {int(r.row_index)} · {r.column} — {r.issue_type} "
                    f"[{r.severity}] current: {r.current_value or '(empty)'}": r
                    for r in _verify.itertuples()}
                _v_pick = st.selectbox("Verify-first issue",
                                       list(_v_options.keys()), key="verify_pick")
                _v_row = _v_options[_v_pick]
                _v_value = st.text_input(
                    "Confirmed value (from the source system)",
                    key="verify_value")
                _vc1, _vc2 = st.columns(2)
                if _vc1.button("✅ Approve & apply confirmed value"):
                    if not _v_value.strip():
                        st.error("Type the confirmed value first — the system "
                                 "will not invent one.")
                    elif _v_row.column not in work.columns or \
                            int(_v_row.row_index) not in work.index:
                        st.error("That row/column is no longer in the dataset.")
                    else:
                        _idx, _col = int(_v_row.row_index), _v_row.column
                        _old = work.loc[_idx, _col]
                        _val = _v_value.strip()
                        if types.get(_col) == "numeric":
                            try:
                                _val = float(_val)
                            except Exception:
                                pass
                        _did = gov.record_decision(
                            default_history_path(), _idx, _col, _old, _val,
                            kind="verify", status="proposed",
                            reason=f"{_v_row.issue_type}: verify-first value "
                                   "supplied by the user.",
                            dataset_name=st.session_state.source_name,
                            dataset_version=st.session_state.get("_dataset_version"))
                        gov.set_decision_status(default_history_path(), _did,
                                                "approved", "Approved by user.")
                        if pd.api.types.is_string_dtype(
                                st.session_state.working_df[_col]):
                            st.session_state.working_df[_col] = \
                                st.session_state.working_df[_col].astype(object)
                        st.session_state.working_df.loc[_idx, _col] = _val
                        gov.set_decision_status(default_history_path(), _did,
                                                "applied", "Applied to dataset.")
                        st.session_state.pack_bytes = None
                        st.session_state.workbook_bytes = None
                        log_event(f"Verify-first approved: row {_idx} {_col}")
                        st.success("Confirmed value applied — re-scoring…")
                        st.rerun()
                if _vc2.button("🚫 Reject (keep current value)"):
                    _did = gov.record_decision(
                        default_history_path(), int(_v_row.row_index),
                        _v_row.column,
                        work.loc[int(_v_row.row_index), _v_row.column]
                        if _v_row.column in work.columns
                        and int(_v_row.row_index) in work.index else "",
                        _v_value.strip() or "(no value supplied)",
                        kind="verify", status="proposed",
                        reason=f"{_v_row.issue_type}: reviewed by the user.",
                        dataset_name=st.session_state.source_name,
                        dataset_version=st.session_state.get("_dataset_version"))
                    gov.set_decision_status(default_history_path(), _did,
                                            "rejected",
                                            "Rejected by user; data unchanged.")
                    st.info("Rejected and recorded — the dataset is unchanged.")
            else:
                st.success("No verify-first issues without a suggestion remain.")
            # ---- Phase 3: decision log + undo ----
            st.divider()
            st.markdown("**Decision log — every change, reversible**")
            try:
                _decisions = gov.load_decisions(
                    default_history_path(),
                    dataset_name=st.session_state.source_name)
            except Exception:
                _decisions = pd.DataFrame()
            if len(_decisions):
                st.dataframe(
                    _decisions[["id", "ts", "row_ref", "column_name",
                                "old_display", "new_display", "kind",
                                "status", "reason"]],
                    use_container_width=True, hide_index=True, height=260)
                _applied_n = int((_decisions["status"] == "applied").sum())
                st.caption(f"{len(_decisions)} decision(s) for this dataset · "
                           f"{_applied_n} applied and undoable. Undo restores "
                           "the original values exactly; the log keeps the "
                           "full history.")
                _uc1, _uc2 = st.columns(2)
                if _uc1.button("↩ Undo last applied decision",
                               disabled=_applied_n == 0):
                    try:
                        _restored, _undone = gov.undo_decisions(
                            default_history_path(),
                            st.session_state.working_df,
                            dataset_name=st.session_state.source_name,
                            last_only=True)
                        st.session_state.working_df = _restored
                        st.session_state.pack_bytes = None
                        st.session_state.workbook_bytes = None
                        log_event(f"Decision undone: {_undone}")
                        st.success("Original value restored — re-scoring…")
                        st.rerun()
                    except Exception as _undo_exc:
                        st.error(f"Undo failed: {_undo_exc}")
                if _uc2.button("↩↩ Undo ALL applied decisions",
                               disabled=_applied_n == 0):
                    try:
                        _restored, _undone = gov.undo_decisions(
                            default_history_path(),
                            st.session_state.working_df,
                            dataset_name=st.session_state.source_name)
                        st.session_state.working_df = _restored
                        st.session_state.fixes_applied = False
                        st.session_state.pack_bytes = None
                        st.session_state.workbook_bytes = None
                        log_event(f"All decisions undone: {len(_undone)}")
                        st.success(f"{len(_undone)} decision(s) undone — "
                                   "original values restored, re-scoring…")
                        st.rerun()
                    except Exception as _undo_exc:
                        st.error(f"Undo failed: {_undo_exc}")
            else:
                st.info("No decisions recorded yet for this dataset — apply "
                        "fixes above and they will be logged here.")
        else:
            st.caption(f"Showing the first 100 of {len(view_all):,} filtered issues as full reading cards — complete, unwrapped text.")
            for _n, (_, _iss) in enumerate(view_all.head(100).iterrows()):
                with st.container(border=True):
                    st.markdown(f"**#{_n + 1} · Row {_iss['row_index']} · `{_iss['column']}` — {_iss['issue_type']}** &nbsp;·&nbsp; Severity: **{_iss['severity']}** &nbsp;·&nbsp; Owner: {_iss['owner_role']} (SLA {_iss['sla_hours']}h) &nbsp;·&nbsp; Status: {_iss['status']}")
                    st.markdown(f"Current value: `{_iss['current_value'] if _iss['current_value'] != '' else '(empty)'}` &nbsp;→&nbsp; Suggested value: `{_iss['suggested_value'] if _iss['suggested_value'] != '' else '(needs human decision — no safe suggestion)'}`")
                    st.markdown(f"**Why:** {_iss['reason']}")

# ================================================================== COLUMNS (+ missing, editable)
elif tab == "Columns":
    if _col_modes == ["📐 Profile"]:
        st.markdown("### Profile — detected types and column statistics")
    else:
        st.markdown("### Missing Data — missing values and the editable incomplete rows")
    if len(_col_modes) > 1:
        if st.session_state.get("col_mode") not in _col_modes:
            st.session_state["col_mode"] = _col_modes[0]
        cmode = st.radio("Columns view", _col_modes, horizontal=True, key="col_mode")
    else:
        cmode = _col_modes[0]
    if cmode.startswith("📐"):
        stats = res["column_stats"].copy()
        stats["detected_type"] = stats["column"].map(types)
        st.dataframe(stats[["column", "detected_type", "missing_count", "missing_pct", "unique_values"]], use_container_width=True, height=380)
        st.checkbox("Show data preview (Executive Overview)", key="show_preview")
        if st.session_state.get("show_preview"):
            st.dataframe(work.head(100), use_container_width=True)
        with st.expander("📐 Numeric profile (count / mean / median / min / max)"):
            if viz_num:
                _prof = pd.DataFrame({c: pd.to_numeric(work[c], errors="coerce") for c in viz_num})
                st.dataframe(_prof.describe().T[["count", "mean", "50%", "min", "max"]].rename(columns={"50%": "median"}).round(2), use_container_width=True)
    elif cmode.startswith("📊"):
        st.dataframe(mc, use_container_width=True)
        st.plotly_chart(dark_fig(px.bar(mc, x="column", y="missing_pct", title="Missing % by column")), use_container_width=True)
        _cols_missing = mc[mc["missing_count"] > 0]["column"].tolist()
        if _cols_missing:
            pick = st.selectbox("Download missing rows for ONE column (generated on demand)", _cols_missing, key="dl_col_pick")
            _cnt = int(mc.loc[mc["column"] == pick, "missing_count"].iloc[0])
            st.download_button(f"⬇ {pick} — {_cnt} missing rows (CSV)", to_csv_bytes(work[work[pick].isna()]), f"missing_in_{pick}.csv", "text/csv")
    elif cmode.startswith("📋"):
        if len(mr):
            st.dataframe(mr, use_container_width=True, height=380)
            st.download_button("⬇ Download ALL incomplete rows (CSV, row-wise)", to_csv_bytes(work[work.isna().any(axis=1)]), "incomplete_rows_all.csv", "text/csv")
        else:
            st.success("No row has a missing value.")
    else:
        incomplete = work[work.isna().any(axis=1)].head(5000).copy()
        if len(incomplete):
            st.caption(f"Editing {len(incomplete):,} incomplete rows (grid capped at 5,000 — the full editable set is in the Downloads workbook). Fill a blank, then save. Gate & Issues tells you what value SHOULD go in each blank.")
            edited = st.data_editor(incomplete, use_container_width=True, num_rows="fixed", key="missing_editor")
            if st.button("💾 Save edits to working dataset"):
                for c in edited.columns:
                    if pd.api.types.is_string_dtype(st.session_state.working_df[c]):
                        st.session_state.working_df[c] = \
                            st.session_state.working_df[c].astype(object)
                for idx in edited.index:
                    for c in edited.columns:
                        st.session_state.working_df.loc[idx, c] = edited.loc[idx, c]
                st.session_state.pack_bytes = None
                st.session_state.workbook_bytes = None
                log_event(f"Manual edits saved on {len(edited)} incomplete rows")
                st.success("Saved — re-scoring…")
                st.rerun()
        else:
            st.success("Nothing to edit — no incomplete rows.")

# ================================================================== ANALYTICS (deep parameters)
elif tab == "Analytics":
    deep = res["deep"]
    ds = deep["summary"]
    st.markdown("### Deep Analytics — the parameters behind the score")
    st.caption("Descriptive parameters, all computed from the file itself. They do not change the quality score — they show *how* the data behaves, so investigation starts in the right place.")
    st.markdown("#### 🧊 Issue landscape — 3D")
    if len(issues):
        _agg3d = (issues.groupby(["column", "issue_type"])
                  .agg(findings=("severity", "size"),
                       worst=("severity", lambda s: sorted(s, key=lambda v: SEV_ORDER.get(v, 9))[0]))
                  .reset_index())
        _fig3d = px.scatter_3d(_agg3d, x="column", y="issue_type", z="findings", size="findings",
                               color="worst", color_discrete_map=SEV_COLORS,
                               title="Findings by column × issue type — height and bubble size are the count, colour is the worst severity")
        _fig3d.update_layout(height=520)
        st.plotly_chart(dark_fig(_fig3d), use_container_width=True)
        st.caption("Drag to rotate, scroll to zoom. One bubble per column × issue-type group — the tall, red bubbles are where fixing effort pays back fastest.")
    else:
        st.caption("No issues in the current data — nothing to plot.")
    a1, a2, a3, a4 = st.columns(4)
    a1.metric("Rows × Columns", f"{ds['rows']:,} × {ds['columns']}")
    a2.metric("Memory footprint", f"{ds['memory_mb']} MB")
    a3.metric("Missing-cell rate", f"{ds['missing_cell_pct']}%")
    a4.metric("Complete-row rate", f"{ds['complete_row_pct']}%")
    b1, b2, b3, b4 = st.columns(4)
    b1.metric("Issue density", f"{ds['issue_density_per_1000_rows']} / 1,000 rows")
    b2.metric("Affected rows", f"{ds['affected_row_pct']}%")
    b3.metric("Affected cells", f"{ds['affected_cell_pct']}%")
    b4.metric("Duplicate-row rate", f"{ds['duplicate_row_pct']}%")
    st.markdown("**Key parameters at a glance**")
    st.dataframe(deep["parameters"], use_container_width=True)
    aview = st.radio("Analytics view", ["🔢 Numeric distributions", "🏷️ Categories & text", "🗓️ Dates & timeliness",
                                        "🕳️ Missing patterns", "🔗 Relationships & concentration"],
                     horizontal=True, key="analytics_view")
    if aview.startswith("🔢"):
        if len(deep["numeric_profile"]):
            st.dataframe(deep["numeric_profile"], use_container_width=True, height=360)
            st.caption("CV = coefficient of variation (spread relative to the mean). Skewness near 0 is symmetric; beyond ±2 the mean is a poor 'typical' value. IQR and MAD outliers are two independent lenses — agreement between them is a stronger signal.")
            _np = deep["numeric_profile"].copy()
            st.plotly_chart(dark_fig(px.bar(_np, x="column", y="iqr_outlier_pct", title="Outlier rate by numeric field (IQR method, %)")), use_container_width=True)
            st.plotly_chart(dark_fig(px.bar(_np, x="column", y="coefficient_of_variation_pct", title="Variability by numeric field (coefficient of variation, %)")), use_container_width=True)
        else:
            st.info("No numeric columns in this file.")
    elif aview.startswith("🏷️"):
        if len(deep["text_profile"]):
            st.dataframe(deep["text_profile"], use_container_width=True, height=360)
            st.caption("Entropy (bits) measures diversity: 0 = a single value, higher = spread across many values. A top-value share near 100% means the field is almost constant and carries little information.")
            st.plotly_chart(dark_fig(px.bar(deep["text_profile"], x="column", y="top_value_share_pct", title="Dominance of the most common value per field (%)")), use_container_width=True)
        else:
            st.info("No category / text / email columns in this file.")
    elif aview.startswith("🗓️"):
        if len(deep["date_profile"]):
            st.dataframe(deep["date_profile"], use_container_width=True, height=300)
            st.caption("Monthly volume CV shows how uneven the record flow is across months. A large maximum gap beside a small median gap is the signature of a missing extract or outage.")
        else:
            st.info("No date columns in this file.")
    elif aview.startswith("🕳️"):
        left, right = st.columns(2)
        with left:
            st.markdown("**How many fields are missing per row**")
            st.dataframe(deep["missing_distribution"], use_container_width=True)
            if len(deep["missing_distribution"]):
                st.plotly_chart(dark_fig(px.bar(deep["missing_distribution"], x="missing_fields_per_row", y="rows", title="Rows by number of missing fields")), use_container_width=True)
        with right:
            st.markdown("**Fields that go missing together**")
            if len(deep["co_missing"]):
                st.dataframe(deep["co_missing"], use_container_width=True)
                st.caption("If two fields are usually missing in the same rows, the cause is probably one upstream step — fix it once, not twice.")
            else:
                st.info("No pair of fields shares a missing row (or fewer than two fields have missing values).")
    else:
        if len(deep["correlations"]):
            st.markdown("**Strongest numeric relationships**")
            st.dataframe(deep["correlations"], use_container_width=True)
            _cr = deep["correlations"].copy()
            _cr["pair"] = _cr["field_a"] + " ↔ " + _cr["field_b"]
            st.plotly_chart(dark_fig(px.bar(_cr.sort_values("abs_correlation"), x="abs_correlation", y="pair", orientation="h", title="|Correlation| — strongest pairs")), use_container_width=True)
        else:
            st.info("No numeric pair reaches |correlation| ≥ 0.10 in this file.")
        conc = deep.get("concentration") or {}
        if conc:
            st.markdown(f"**Category concentration — {conc['measure_column']} by {conc['group_column']} (standardised)**")
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Groups", f"{conc['groups']}")
            c2.metric("Top-1 share", f"{conc['top_1_share_pct']}%")
            c3.metric("Top-3 share", f"{conc['top_3_share_pct']}%")
            c4.metric("HHI (0–10,000)", f"{conc['hhi_0_to_10000']}")
            st.caption("HHI above 2,500 is conventionally 'highly concentrated' — the headline number then depends on very few groups.")
            st.dataframe(conc["table"], use_container_width=True)
            st.plotly_chart(dark_fig(px.bar(conc["table"], x="group", y="share_pct", title="Share of measure by group (%)")), use_container_width=True)
    st.divider()
    st.markdown("**Download the deep-analysis tables (CSV)**")
    dl1, dl2, dl3 = st.columns(3)
    dl1.download_button("⬇ Numeric parameters", to_csv_bytes(deep["numeric_profile"]), "analytics_numeric.csv", "text/csv")
    dl2.download_button("⬇ Category / text parameters", to_csv_bytes(deep["text_profile"]), "analytics_text.csv", "text/csv")
    dl3.download_button("⬇ Date parameters", to_csv_bytes(deep["date_profile"]), "analytics_dates.csv", "text/csv")

# ================================================================== AISLEWISE (retail module)
elif tab == "Aislewise":
    st.markdown("### 🛍️ Aislewise — Retail & E-commerce Business Intelligence Platform")
    st.caption("Aislewise is the retail module of IntegrityIQ. The end-to-end BI workflow on this file: column mapping → ETL validation → star schema → the six business questions → evidence-backed recommendations. Every number is computed from the data above; a question whose columns are missing says so instead of guessing.")
    if not RETAIL_OK:
        st.error("retail_intel.py is missing from the app folder — re-extract the full IntegrityIQ ZIP.")
    else:
        ret = run_retail(chart_df)
        with st.expander("🔎 Column mapping — how this file was read"):
            st.dataframe(pd.DataFrame([{"role": k, "column in your file": v} for k, v in ret["coverage"].items()]),
                         use_container_width=True, hide_index=True)
        if not ret["available"]:
            st.info(ret["reason"])
        else:
            etl = ret["etl"]
            st.markdown(f"**ETL validation:** {etl['rows_in']:,} rows in → {etl['rows_used']:,} sales rows used "
                        f"({etl['rows_cancelled_excluded']:,} cancelled/returned excluded, "
                        f"{etl['rows_dropped_no_date_or_revenue']:,} dropped: unparseable date/revenue) · "
                        f"{etl['date_min']:%d %b %Y} – {etl['date_max']:%d %b %Y}")
            rview = st.radio("Aislewise view", ["🏢 Executive", "📈 Sales", "👥 Customer", "📦 Inventory & Warehouse"],
                             horizontal=True, key="retail_view")
            k = ret["kpis"]
            if rview == "🏢 Executive":
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Total revenue", f"{k['total_revenue']:,.0f}")
                m2.metric("Orders", f"{k['orders']:,}")
                m3.metric("Avg order value", f"{k['avg_order_value']:,.0f}")
                if k["customers"] is not None:
                    m4.metric("Customers", f"{k['customers']:,}")
                elif k["gross_margin_pct"] is not None:
                    m4.metric("Gross margin", f"{k['gross_margin_pct']}%")
                else:
                    m4.metric("Avg monthly revenue", f"{k['avg_monthly_revenue']:,.0f}")
                mo = ret["monthly"]
                fig = px.area(mo, x="month_label", y="revenue", title="Revenue by month")
                fig.update_traces(line_color="#f2994a", fillcolor="rgba(242,153,74,0.25)")
                st.plotly_chart(dark_fig(fig), use_container_width=True)
                if ret["trend_last_vs_prev_pct"] is not None:
                    st.caption(f"Latest month vs previous month: **{ret['trend_last_vs_prev_pct']:+.1f}%** · Cancelled/returned share of all rows: {k['cancelled_share_pct']}%")
                st.markdown("**💡 Business recommendations — evidence-backed**")
                for rec in ret["recommendations"]:
                    with st.container(border=True):
                        st.markdown(f"**{rec['finding']}**")
                        st.markdown(f"*Evidence:* {rec['evidence']}")
                        st.markdown(f"**Action:** {rec['action']}")
            elif rview == "📈 Sales":
                c1, c2 = st.columns(2)
                if "top_products" in ret:
                    with c1:
                        tp = ret["top_products"].head(10).iloc[::-1]
                        fig = px.bar(tp, x="revenue", y="product", orientation="h", text="share_pct",
                                     title="Top 10 products by revenue (label = % share)")
                        fig.update_traces(marker_color="#4c8dff")
                        st.plotly_chart(dark_fig(fig), use_container_width=True)
                if "categories" in ret:
                    with c2:
                        cg = ret["categories"].iloc[::-1]
                        fig = px.bar(cg, x="revenue", y="category", orientation="h", text="share_pct",
                                     title="Revenue by category (label = % share)")
                        fig.update_traces(marker_color="#3fb950")
                        st.plotly_chart(dark_fig(fig), use_container_width=True)
                if "regions" in ret:
                    st.markdown(f"**Regions — growth, last 3 months vs prior 3 ({ret.get('region_window', '')})**")
                    st.dataframe(ret["regions"], use_container_width=True, hide_index=True)
                    worst = ret["regions"].iloc[0]
                    if pd.notna(worst["growth_pct"]) and worst["growth_pct"] < 0:
                        st.warning(f"📉 **{worst['region']}** is the fastest-declining region at {worst['growth_pct']:.1f}%. See the Executive recommendations.")
                st.markdown("**Seasonality — revenue by calendar month (index: average month = 100)**")
                se = ret["seasonality"]
                fig = px.bar(se, x="month_name", y="revenue", text="index_vs_avg", title="Seasonal pattern")
                fig.update_traces(marker_color="#a371f7")
                st.plotly_chart(dark_fig(fig), use_container_width=True)
                if "channels" in ret:
                    st.markdown("**Marketing channels** — ROI appears when the file carries ad spend; otherwise revenue share and AOV are shown and ROI is honestly marked unavailable.")
                    st.dataframe(ret["channels"], use_container_width=True, hide_index=True)
            elif rview == "👥 Customer":
                if "churn" in ret:
                    th = ret["churn_thresholds"]
                    st.caption(f"Risk tiers by days since last purchase (dataset-relative): High = over {th['high_days']} days inactive, Medium = over {th['medium_days']} days. Monetary = that customer's total past revenue.")
                    q1, q2, q3 = st.columns(3)
                    q1.metric("Customers analysed", f"{len(ret['churn']):,}")
                    q2.metric("🔴 High churn risk", f"{ret['customers_at_risk']:,}")
                    q3.metric("Revenue at risk", f"{ret['revenue_at_risk']:,.0f}")
                    counts = ret["churn"]["risk"].value_counts().reindex(["High", "Medium", "Low"]).fillna(0).astype(int)
                    st.markdown(" ".join(f"**{lvl}:** {n:,}" for lvl, n in counts.items()))
                    atrisk = ret["churn"][ret["churn"]["risk"].isin(["High", "Medium"])].sort_values("monetary", ascending=False)
                    st.markdown("**Win-back list — highest-value inactive customers first**")
                    st.dataframe(atrisk.head(100), use_container_width=True, hide_index=True)
                    st.download_button("⬇ Download full customer risk table (CSV)", to_csv_bytes(ret["churn"]),
                                       "customer_churn_risk.csv", "text/csv")
                else:
                    st.info("Churn analysis needs a customer identifier column (customer_id / client_id / buyer_id). This file does not carry one, so customer questions are honestly skipped.")
            else:
                st.markdown("**⭐ Star schema built from this file** — the analytical warehouse layer (fact + conformed dimensions):")
                dims = build_star_schema(ret)
                st.dataframe(pd.DataFrame([{"table": n, "rows": len(f), "columns": ", ".join(map(str, f.columns))}
                                           for n, f in dims.items()]), use_container_width=True, hide_index=True)
                _recon_wh = warehouse_reconciliation(ret)
                st.caption(_recon_wh["grain"]["statement"] +
                           " Dimensions filter the fact one-way; surrogate keys (*_sk, -1 = Unknown) "
                           "sit beside natural keys (*_key) so NULL/unmatched foreign keys never drop fact rows.")
                st.markdown("**Source-to-warehouse reconciliation** — every source row and every "
                            "parseable revenue unit is accounted for (fact + cancelled + invalid); "
                            "the unexplained difference must be 0.")
                st.dataframe(_recon_wh["summary"], use_container_width=True, hide_index=True)
                st.markdown("**Star-schema referential-integrity tests** (orphans must be 0; "
                            "unknown-member rows are fact rows whose key was NULL/unmatched)")
                st.dataframe(_recon_wh["ri_tests"], use_container_width=True, hide_index=True)
                with st.expander("Source-to-target mapping"):
                    st.dataframe(source_to_target_mapping(ret),
                                 use_container_width=True, hide_index=True)
                if "inventory" in ret:
                    inv = ret["inventory"]
                    if "flag" in inv.columns:
                        st.markdown("**📦 Inventory cover — how long current stock lasts at the current sales rate**")
                        st.dataframe(inv, use_container_width=True, hide_index=True)
                        red = inv[inv["flag"].str.startswith("🔴")]
                        if len(red):
                            st.warning(f"🔴 **{len(red)} products will stock out within a month** — suggested reorder quantities are in the table (target: 2 months of cover).")
                    else:
                        st.markdown("**Demand by product** (no stock column found, so cover and reorder points cannot be computed):")
                        st.dataframe(inv, use_container_width=True, hide_index=True)
                if st.button("🛠️ Prepare warehouse pack (.zip)"):
                    st.session_state.warehouse_bytes = build_warehouse_pack(ret)
                if st.session_state.get("warehouse_bytes"):
                    st.download_button("⭐ Download warehouse pack — fact/dims + DAX + mapping + reconciliation",
                                       st.session_state.warehouse_bytes, "integrityiq_warehouse_pack.zip", "application/zip")

elif tab == "Multi-Table":
    render_multitable(work)

# ================================================================== QUALITY OPS (v7.1)
elif tab == "Quality Ops":
    _qo_titles = {"rules": "Rules & Contract — formal rules, master lists, data contract",
                  "quarantine": "Quarantine & Certification — publish the certified set",
                  "replay": "Audit Replay — what the safe fixes would change",
                  "history": "Run History — monitoring across analyses"}
    st.markdown(f"### {_qo_titles.get(_qo_section, 'Quality Ops')}")
    st.caption("The governance layer over the engine. Nothing here changes the headline "
               "score, issue count or gate — disabling a rule removes it from the rule pass-rate, never from the evidence.")

    if _qo_section == "rules":
        # ---- 1. Rules engine ----
        st.markdown("#### 📏 Data Quality Rules Engine")
        if st.session_state.get("_dataset_version"):
            st.caption(f"Dataset **{st.session_state.source_name}** · registered version "
                       f"**v{st.session_state._dataset_version}** · SHA-256 "
                       f"`{str(st.session_state.get('_dataset_hash', ''))[:16]}…` "
                       "(identical re-uploads keep the same version; changed data creates a new one. "
                       "Only metadata and hashes are stored, never your rows.)")
        try:
            _persisted_config = iq_store.load_rule_config(default_history_path())
        except Exception:
            _persisted_config = {}
        _fk_checks = None
        _fk_source = None
        with st.expander("Referential integrity (DQ-015) — optional master list"):
            _fk_col = st.selectbox("Foreign-key column", ["(none)"] + list(work.columns), key="fk_col")
            _fk_file = st.file_uploader("…or upload a master list file (CSV / TXT)", type=["csv", "txt"],
                                        key="fk_file",
                                        help="CSV: pick the column holding the valid values. TXT: one value per line.")
            _fk_text = st.text_area("Valid master values (one per line, or comma-separated)", key="fk_values",
                                    help="Example: the product IDs that exist in your product master. Rows pointing outside this list fail DQ-015.")
            if _fk_col != "(none)":
                _vals = []
                if _fk_file is not None:
                    try:
                        if _fk_file.name.lower().endswith(".csv"):
                            _master_df = pd.read_csv(io.BytesIO(_fk_file.getvalue()), dtype=str,
                                                     keep_default_na=False)
                            _master_col = st.selectbox("Master-list column", list(_master_df.columns),
                                                       key="fk_file_col")
                            _vals = [str(v).strip() for v in _master_df[_master_col].tolist() if str(v).strip()]
                        else:
                            _vals = [v.strip() for v in _fk_file.getvalue().decode("utf-8", "replace").splitlines()
                                     if v.strip()]
                        _fk_source = f"file:{_fk_file.name}"
                    except Exception as _fk_exc:
                        st.error(f"Could not read that master-list file: {_fk_exc}")
                if not _vals and _fk_text.strip():
                    _vals = [v.strip() for v in _fk_text.replace(",", "\n").splitlines() if v.strip()]
                    _fk_source = "pasted"
                if not _vals:
                    try:
                        _saved_vals = iq_store.load_reference_list(_fk_col, default_history_path())
                    except Exception:
                        _saved_vals = None
                    if _saved_vals:
                        _vals, _fk_source = _saved_vals, "saved master list"
                if _vals:
                    _fk_checks = {_fk_col: _vals}
                    st.caption(f"DQ-015 checking **{_fk_col}** against {len(set(_vals)):,} master values "
                               f"({_fk_source}).")
        _max_age = st.number_input(
            "DQ-016 freshness — maximum data age (days)",
            min_value=1, max_value=3650, step=1,
            value=int((_persisted_config.get("DQ-016") or {}).get("max_age_days", DEFAULT_MAX_AGE_DAYS)),
            key="fresh_max_age",
            help="Newest record in the primary date column must be within this many days of today. "
                 "A future-dated newest record counts as fresh here (DQ-007 flags future dates).")
        _base_config = {rid: dict(cfg) for rid, cfg in _persisted_config.items()}
        _base_config.setdefault("DQ-016", {"enabled": True, "threshold": 0})
        _base_config["DQ-016"]["max_age_days"] = int(_max_age)
        _base_rules = evaluate_rules(work, types, issues, config=_base_config, fk_checks=_fk_checks)
        st.caption("Edit **Enabled** / **Threshold** (max failed rows tolerated) and the evaluation updates. "
                   "Saved settings load automatically; defaults are every rule enabled, threshold 0 — "
                   "any failure fails the rule. Use **Save rule settings** below to persist changes.")
        _editor = _base_rules[["rule_id", "rule", "severity", "enabled", "threshold_max_failures"]].copy()
        _edited = st.data_editor(
            _editor, use_container_width=True, hide_index=True, key="rules_editor",
            column_config={
                "rule_id": st.column_config.TextColumn("Rule", disabled=True),
                "rule": st.column_config.TextColumn("Name", disabled=True),
                "severity": st.column_config.TextColumn("Severity", disabled=True),
                "enabled": st.column_config.CheckboxColumn("Enabled"),
                "threshold_max_failures": st.column_config.NumberColumn("Threshold (max failed rows)", min_value=0, step=1),
            })
        _rule_config = {r.rule_id: {"enabled": bool(r.enabled), "threshold": int(r.threshold_max_failures)}
                        for r in _edited.itertuples()}
        _rule_config.setdefault("DQ-016", {"enabled": True, "threshold": 0})
        _rule_config["DQ-016"]["max_age_days"] = int(_max_age)
        _rules = evaluate_rules(work, types, issues, config=_rule_config, fk_checks=_fk_checks)
        if st.button("💾 Save rule settings + master list (persist across restarts)"):
            try:
                _defaults = {r["rule_id"]: {"enabled": True, "threshold": 0,
                                            "severity": r["severity"], "owner": r["owner"],
                                            "sla_hours": r["sla_hours"]} for r in RULE_CATALOGUE}
                _n_audit = iq_store.save_rule_config(_rule_config, defaults=_defaults,
                                                     db_path=default_history_path())
                _saved_msg = (f"Rule settings saved to integrityiq_history.db "
                              f"({_n_audit} change(s) written to the rule-change audit).")
                if _fk_checks:
                    for _col_name, _col_vals in _fk_checks.items():
                        _n_vals = iq_store.save_reference_list(
                            _col_name, _col_vals, source=_fk_source, db_path=default_history_path())
                        _saved_msg += f" Master list for {_col_name} saved ({_n_vals:,} values)."
                st.success(_saved_msg)
                log_event("Rule settings persisted from Rules & Contract")
            except Exception as _save_exc:
                st.error(f"Could not save settings ({_save_exc}) — check the app folder is writable. "
                         "Your current evaluation is unaffected.")
        _rs = rules_summary(_rules)
        _rc = st.columns(4)
        _rc[0].metric("Rules passed", f"{_rs['rules_passed']} / {_rs['rules_evaluated']}")
        _rc[1].metric("Rule pass rate", f"{_rs['pass_rate_pct']}%" if _rs["pass_rate_pct"] is not None else "—")
        _rc[2].metric("Rules failed", _rs["rules_failed"])
        _rc[3].metric("Disabled / not evaluated", f"{_rs['rules_disabled']} / {_rs['rules_not_evaluated']}")
        st.dataframe(_rules[["rule_id", "rule", "target", "severity", "owner", "sla_hours", "fix_policy",
                             "enabled", "threshold_max_failures", "failed_count", "failure_rate_pct", "status", "note"]],
                     use_container_width=True, height=420)
        with st.expander("Rule definitions (the contract behind each DQ rule)"):
            st.dataframe(_rules[["rule_id", "rule", "definition"]], use_container_width=True, hide_index=True)
        st.download_button("⬇ Rules evaluation (CSV)", to_csv_bytes(_rules), "dq_rules_evaluation.csv", "text/csv")

        # ---- 1b. Data contract (v8.0 Phase 1) ----
        st.markdown("#### 📜 Data contract — what this dataset promises")
        st.caption("Download a contract drafted from the current dataset (required columns, types, "
                   "nullability, numeric ranges, gate), review it, then upload it against future files: "
                   "a missing/renamed column or type change is caught at intake, by name. "
                   "Contracts are data only — nothing in them is executed.")
        _contract_name = os.path.splitext(str(st.session_state.source_name or "dataset"))[0]
        _draft_contract = build_contract(work, types, _contract_name)
        _cd1, _cd2 = st.columns(2)
        _cd1.download_button("⬇ Contract for this dataset (JSON)",
                             contract_to_json(_draft_contract).encode("utf-8"),
                             f"{_contract_name}.contract.json", "application/json")
        try:
            _cd2.download_button("⬇ Contract for this dataset (YAML)",
                                 contract_to_yaml(_draft_contract).encode("utf-8"),
                                 f"{_contract_name}.contract.yaml", "text/yaml")
        except ValueError as _yaml_exc:
            _cd2.caption(str(_yaml_exc))
        _contract_file = st.file_uploader("Validate current dataset against a contract (JSON / YAML)",
                                          type=["json", "yaml", "yml"], key="contract_upload")
        if _contract_file is not None:
            try:
                _fmt = os.path.splitext(_contract_file.name)[1].lower().lstrip(".")
                _contract = parse_contract(_contract_file.getvalue().decode("utf-8", "replace"),
                                           fmt=_fmt if _fmt in ("json", "yaml", "yml") else None)
                _violations = validate_contract(work, _contract)
                _diff = schema_diff(work, _contract, types)
                if len(_violations):
                    st.error(f"Contract '{_contract.get('contract', '(unnamed)')}' — "
                             f"{len(_violations)} violation(s). The dataset does not keep its promise.")
                    st.dataframe(_violations, use_container_width=True, hide_index=True)
                else:
                    st.success(f"Contract '{_contract.get('contract', '(unnamed)')}' holds — "
                               "no violations on the current dataset.")
                st.caption(f"Schema diff vs contract — added columns: {_diff['added'] or 'none'} · "
                           f"missing columns: {_diff['missing'] or 'none'} · "
                           f"type changes: {[t['column'] for t in _diff['type_changed']] or 'none'}.")
            except ValueError as _contract_exc:
                st.error(str(_contract_exc))
            except Exception as _contract_exc:
                st.error(f"Could not validate against that contract: {_contract_exc}")

    if _qo_section == "quarantine":
        # ---- 2. Quarantine flow ----
        st.divider()
        st.markdown("#### 🚧 Quarantine — publish the certified set, hold the Critical rows")
        st.caption("The gate is unchanged: any Critical issue blocks publishing the **full** dataset. Quarantine is the "
                   "operational path — rows carrying Critical issues are held with reasons for owner review; the certified "
                   "set (no Critical issues; it may still carry High/Medium/Low issues, shown in Issues) can move forward.")
        _quar = quarantine_split(work, typed, issues, measure=viz_measure)
        _qs = _quar["summary"]
        _qc = st.columns(4)
        _qc[0].metric("Certified rows", f"{_qs['certified_rows']:,}")
        _qc[1].metric("Quarantined rows", f"{_qs['quarantined_rows']:,}", delta=f"{_qs['quarantined_pct']}% of file")
        _qc[2].metric("Critical issues", _qs["critical_issues"])
        if viz_measure and "measure_quarantined" in _qs:
            _qc[3].metric(f"{viz_measure} quarantined", f"{_qs['measure_quarantined']:,.2f}",
                          delta=f"{_qs['measure_quarantined_pct']}% of as-is total {_qs['measure_total_as_is']:,.2f}",
                          help=f"Certified {viz_measure}: {_qs['measure_certified']:,.2f}")
        else:
            _qc[3].metric("Measure impact", "—", help="No numeric measure column detected.")
        if len(_quar["reason_breakdown"]):
            st.dataframe(_quar["reason_breakdown"], use_container_width=True, hide_index=True)
        _recon = _qs.get("reconciliation") or {}
        st.caption(f"Reconciliation (asserted in code): {_recon.get('rows_equation', '')}"
                   + (f" · {_recon['value_equation']}" if _recon.get("value_equation") else "")
                   + ". Duplicates sit in the certified set with their value "
                     "until the DQ-013 fix is applied — value reconciliation "
                     "is against the as-is total.")
        if len(_quar["quarantined"]) and "_quarantine_reason_codes" in _quar["quarantined"]:
            st.markdown("**Quarantined rows with reason codes**")
            st.dataframe(_quar["quarantined"][["_quarantine_reason_codes",
                                                "_critical_issue_count"]],
                         use_container_width=True)
            st.caption("Fix these rows in **Fix**, re-validate, and rows no "
                       "longer Critical are released to the certified set "
                       "automatically on the next split.")
        _qd1, _qd2 = st.columns(2)
        _qd1.download_button("⬇ Certified rows — no Critical issues (CSV)", to_csv_bytes(_quar["certified"]),
                             "certified_rows.csv", "text/csv")
        _qd2.download_button("⬇ Quarantined rows + reason codes (CSV)", to_csv_bytes(_quar["quarantined"]),
                             "quarantined_rows.csv", "text/csv")

        # ---- Phase 3: certification record + HTML report ----
        st.divider()
        st.markdown("#### 🏅 Certification — a formal, expiring record")
        st.caption("CERTIFIED when clean · CONDITIONALLY CERTIFIED only when "
                   "you explicitly accept the listed non-critical exceptions "
                   "· REJECTED while Critical issues remain (acceptance can "
                   "never bypass a Critical). Certificates carry the dataset "
                   "hash, ruleset hash and an evidence manifest, expire in "
                   "30 days, and show SUPERSEDED / INVALIDATED if the data "
                   "or rules change afterwards.")
        _non_crit = issues[issues["severity"] != "Critical"] if len(issues) else issues
        _exceptions = ([f"{t} × {int(n)}" for t, n in
                        _non_crit["issue_type"].value_counts().items()]
                       if len(_non_crit) else [])
        if crit_count:
            st.warning(f"{crit_count} Critical issue(s) remain — issuing now "
                       "records a REJECTED certificate. That is the honest "
                       "evidence trail; fix or quarantine first to certify.")
        elif _exceptions:
            st.markdown("**Non-critical exceptions that would be accepted:** "
                        + "; ".join(_exceptions))
        _accept = st.checkbox(
            "I explicitly accept the listed non-critical exceptions",
            key="cert_accept", disabled=bool(crit_count) or not _exceptions)
        if st.button("🏅 Issue certificate for this run"):
            try:
                _evidence = {
                    "certified_rows.csv": to_csv_bytes(_quar["certified"]),
                    "quarantined_rows.csv": to_csv_bytes(_quar["quarantined"]),
                    "issue_queue.csv": to_csv_bytes(issues),
                    "dq_rules_evaluation.csv": to_csv_bytes(RULES_GLOBAL),
                }
                _cert = gov.issue_certificate(
                    default_history_path(), st.session_state.source_name,
                    st.session_state.get("_dataset_version"),
                    st.session_state.get("_dataset_hash"),
                    st.session_state.get("_run_id"), sc["overall"], GATE,
                    issues, _qs, config=RULE_CONFIG_GLOBAL,
                    evidence_files=_evidence, accept_exceptions=bool(_accept))
                st.session_state._certificate = _cert
                _evidence["certification_report.html"] = gov.build_html_report(
                    _report_ctx(_cert)).encode("utf-8")
                st.session_state._cert_evidence = _evidence
                log_event(f"Certificate issued: {_cert['state']} {_cert['cert_id'][:8]}")
                st.success(f"Certificate **{_cert['state']}** issued — "
                           f"ID `{_cert['cert_id']}`, expires "
                           f"{_cert['expires_at'][:10]}.")
            except Exception as _cert_exc:
                st.error(str(_cert_exc))
        _cert_now = st.session_state.get("_certificate")
        _ctx_now = _report_ctx(_cert_now)
        st.download_button(
            "⬇ Certification report (standalone HTML)",
            gov.build_html_report(_ctx_now).encode("utf-8"),
            "certification_report.html", "text/html",
            help="One self-contained file — gate decision, scorecard, rules, "
                 "quarantine reconciliation, certificate. Numbers match "
                 "this screen exactly.")
        try:
            _certs = gov.list_certifications(
                default_history_path(),
                dataset_name=st.session_state.source_name,
                current_dataset_hash=st.session_state.get("_dataset_hash"),
                current_ruleset_hash=gov.ruleset_hash(RULE_CONFIG_GLOBAL))
        except Exception:
            _certs = pd.DataFrame()
        if len(_certs):
            st.markdown("**Certificate history**")
            st.dataframe(
                _certs[["cert_id", "state", "validity", "score", "gate",
                        "clean_rows", "quarantined_rows", "issued_at",
                        "expires_at", "validity_reason"]],
                use_container_width=True, hide_index=True)

    if _qo_section == "replay":
        # ---- 3. Diff & Audit Replay ----
        st.divider()
        st.markdown("#### 🔁 Diff & Audit Replay — what the safe fixes would change")
        st.caption("Simulated on the current dataset; your data is not modified here (apply fixes in Fix → Remediation). "
                   "Safe fixes only — identity, date, outlier and business-rule values stay verify-first.")
        if st.button("▶ Run audit replay (simulate safe fixes)"):
            st.session_state.replay = build_audit_replay(work, typed, types, issues, sc["overall"], GATE, measure=viz_measure)
            log_event("Audit replay simulated from Fix → Audit Replay")
        _rep = st.session_state.get("replay")
        if _rep:
            _ac = st.columns(4)
            _ac[0].metric("Auto-fixed cell changes", _rep["auto_fixed_changes"])
            _ac[1].metric("Duplicate rows removed", _rep["duplicate_rows_removed"])
            _ac[2].metric("Verify-first issues remaining", _rep["verify_first_remaining"])
            _ac[3].metric("Score after safe fixes", f"{_rep['score_after']} / 100", delta=f"gate: {_rep['gate_after']}")
            st.dataframe(_rep["summary"], use_container_width=True, hide_index=True)
            if len(_rep["changes"]):
                with st.expander(f"Change log ({len(_rep['changes'])} entries — every change with its reason)"):
                    st.dataframe(_rep["changes"], use_container_width=True)
            _ad1, _ad2 = st.columns(2)
            _ad1.download_button("⬇ Audit replay — summary + changes (CSV)", to_csv_bytes(_rep["replay_table"]),
                                 "audit_replay.csv", "text/csv")
            _ad2.download_button("⬇ Change log only (CSV)", to_csv_bytes(_rep["changes"]),
                                 "audit_change_log.csv", "text/csv")

    if _qo_section == "history":
        # ---- 4. Historical run monitoring ----
        st.divider()
        st.markdown("#### 🗂️ Run history — monitoring across analyses (SQLite)")
        if st.session_state.get("_history_error"):
            st.warning(f"History store could not be written ({st.session_state._history_error}) — "
                       "analysis is unaffected; check the app folder is writable.")
        _runs = load_runs(default_history_path())
        if not len(_runs):
            st.info("No stored runs yet — the current analysis is recorded automatically; history builds from here.")
        else:
            st.caption(f"{len(_runs)} stored run(s) in integrityiq_history.db beside the app. "
                       "A run is recorded for each new dataset and each changed score/issue state (e.g. after fixes).")
            if len(_runs) >= 2:
                _fig = px.line(_runs, x="run_id", y="score", markers=True,
                               title="Data-quality score by run", labels={"run_id": "Run", "score": "Score /100"})
                st.plotly_chart(dark_fig(_fig), use_container_width=True)
            st.dataframe(_runs, use_container_width=True, hide_index=True)
            _cmp = run_comparison(default_history_path())
            if _cmp:
                st.markdown(f"**Latest vs previous run** (#{_cmp['current_run_id']} vs #{_cmp['previous_run_id']}): "
                            f"score {_cmp['score_previous']} → {_cmp['score_current']} ({_cmp['score_change']:+.2f}), "
                            f"issues {_cmp['issues_previous']} → {_cmp['issues_current']}.")
                _hc = st.columns(3)
                _hc[0].metric("New issue signatures", _cmp["new_issues"])
                _hc[1].metric("Recurring issue signatures", _cmp["recurring_issues"])
                _hc[2].metric("Resolved since previous run", _cmp["resolved_issues"])
                st.caption("Signatures identify an issue by column + type + offending value, so recurring means the same "
                           "fault is still present, not merely the same row position.")
                st.markdown("**Open issues vs SLA (latest run)**")
                st.dataframe(pd.DataFrame(_cmp["sla_summary"]), use_container_width=True, hide_index=True)
            st.download_button("⬇ Run history (CSV)", to_csv_bytes(_runs), "dq_run_history.csv", "text/csv")
        st.divider()
        st.markdown("#### Session events")
        if st.session_state.audit_events:
            for ev in st.session_state.audit_events:
                st.markdown(f"- {ev}")
        else:
            st.info("No events yet this session.")
        st.markdown(f"**Current run:** {st.session_state.source_name} · {len(work):,} rows · "
                    f"score {sc['overall']}/100 · gate {GATE} · {len(issues)} issues")

# ================================================================== DRIFT
elif tab == "Drift":
    st.markdown("### Data Drift — distribution shift inside this file (PSI advisory)")
    _drift = drift_advisory(work, typed, types)
    if _drift["available"]:
        st.caption(f"Population Stability Index between the first and second half of the file (split at the {_drift['split_basis']}). "
                   f"{_drift['note']} PSI bands: <0.10 stable · 0.10–0.25 moderate · ≥0.25 significant.")
        if _drift["significant_columns"]:
            st.warning(f"{_drift['significant_columns']} column(s) shifted significantly between the halves — "
                       "investigate whether the business changed or the data did before trusting trends across the split.")
        else:
            st.success("No column shifted significantly between the two halves.")
        if len(_drift["table"]):
            st.dataframe(_drift["table"], use_container_width=True, hide_index=True)
            st.download_button("⬇ Data drift advisory (CSV)", to_csv_bytes(_drift["table"]),
                               "data_drift_advisory_psi.csv", "text/csv")
    else:
        st.info(_drift["reason"])
    st.divider()
    st.markdown("### Data Drift — compare this file against a baseline snapshot")
    st.caption("Upload last month's (or last release's) version of the same dataset. The comparison is computed, not estimated: schema changes, score change, and per-column distribution shift.")
    base_file = st.file_uploader("Baseline snapshot (CSV / Excel)", type=["csv", "tsv", "xlsx", "xls"], key="baseline_upload")
    if base_file is not None:
        braw = base_file.getvalue()
        bdigest = hashlib.md5(braw).hexdigest()
        if st.session_state.get("_baseline_digest") != bdigest:
            try:
                st.session_state.baseline_df = normalise(read_any(braw, base_file.name))
                st.session_state.baseline_name = base_file.name
                st.session_state._baseline_digest = bdigest
                log_event(f"Baseline loaded: {base_file.name}")
            except Exception as e:
                st.error(f"Could not read the baseline: {e}")
    if st.session_state.baseline_df is None:
        st.info("No baseline yet — upload one above to see data drift. Tip: use the bundled sample as the current file and re-upload it after applying fixes to see a before/after drift report.")
    else:
        base_res = run_analysis(st.session_state.baseline_df, dayfirst=bool(st.session_state.get('dayfirst_dates', False)))
        drift = compare_with_baseline(st.session_state.baseline_df, base_res, work, res)
        s = drift["summary"]
        d1, d2, d3, d4 = st.columns(4)
        d1.metric("Rows: baseline → current", f"{s['baseline_rows']:,} → {s['current_rows']:,}", delta=f"{s['row_change']:+,}")
        d2.metric("DQ score change", f"{s['current_score']} / 100", delta=f"{s['score_change']:+.2f} vs baseline {s['baseline_score']}")
        d3.metric("Issues: baseline → current", f"{s['baseline_issues']:,} → {s['current_issues']:,}")
        d4.metric("Baseline source", st.session_state.baseline_name or "—")
        st.markdown("**Schema changes**")
        if len(drift["schema_changes"]):
            st.dataframe(drift["schema_changes"], use_container_width=True)
        else:
            st.success("No schema changes — same columns, same detected types.")
        st.markdown("**Distribution shift (numeric columns)**")
        if len(drift["distribution_shift"]):
            shift = drift["distribution_shift"].copy()
            shift["flag"] = np.where(shift["mean_change_pct"].abs() >= 20, "⚠️ mean moved ≥20%", "")
            st.dataframe(shift, use_container_width=True)
            st.caption("A large mean move is a signal to investigate, not proof of an error — confirm whether the business changed or the data did.")
        else:
            st.info("No common numeric columns to compare.")

# ================================================================== KPIs & STORY
elif tab == "KPIs & story":
    if _kpi_section == "kpi":
        st.markdown("### KPIs & BI — data-quality KPIs and business impact")
        n = max(len(work), 1)
        no_missing_pct = float(work.notna().all(axis=1).mean() * 100)
        cols_over5 = int((mc["missing_pct"] > 5).sum())
        dup_rate = sc["duplicate_rows"] / n * 100
        r1 = st.columns(4)
        kpi_card(r1[0], "Overall data-quality score", f"{sc['overall']} /100", "target ≥ 90", "on" if sc["overall"] >= 90 else ("watch" if sc["overall"] >= 75 else "off"))
        kpi_card(r1[1], "Cell completeness", f"{sc['dimensions']['Completeness']:.1f} %", "target ≥ 98", "on" if sc["dimensions"]["Completeness"] >= 98 else "off")
        kpi_card(r1[2], "Records with no missing field", f"{no_missing_pct:.1f} %", "target ≥ 90", "on" if no_missing_pct >= 90 else "off")
        kpi_card(r1[3], "Columns with > 5% missing", f"{cols_over5} cols", "target 0", "on" if cols_over5 == 0 else "off")
        r2 = st.columns(4)
        kpi_card(r2[0], "Duplicate record rate", f"{dup_rate:.1f} %", "target ≤ 1", "on" if dup_rate <= 1 else "off")
        kpi_card(r2[1], "Validity score", f"{sc['dimensions']['Validity']:.1f} /100", "target ≥ 90", "on" if sc["dimensions"]["Validity"] >= 90 else "off")
        kpi_card(r2[2], "Consistency score", f"{sc['dimensions']['Consistency']:.1f} /100", "target ≥ 90", "on" if sc["dimensions"]["Consistency"] >= 90 else "off")
        kpi_card(r2[3], "Uniqueness score", f"{sc['dimensions']['Uniqueness']:.1f} /100", "target ≥ 98", "on" if sc["dimensions"]["Uniqueness"] >= 98 else "off")
        r3 = st.columns(4)
        kpi_card(r3[0], "Clean-record rate", f"{clean_pct:.1f} %", "target ≥ 95", "on" if clean_pct >= 95 else "off")
        kpi_card(r3[1], "Critical + high issues", f"{crit_high} issues", "target 0", "on" if crit_high == 0 else ("watch" if crit_high <= 5 else "off"))
        kpi_card(r3[2], "Timeliness score", f"{sc['dimensions']['Timeliness']:.1f} /100", "target ≥ 85", "on" if sc["dimensions"]["Timeliness"] >= 85 else "off")
        if date_cols:
            newest = typed[date_cols[0]].max()
            age_days = (pd.Timestamp.now().normalize() - newest.normalize()).days if pd.notna(newest) else None
            kpi_card(r3[3], "Newest record age", f"{age_days} days" if age_days is not None else "—", "target ≤ 7",
                     "on" if (age_days is not None and age_days <= 7) else "off")
        else:
            kpi_card(r3[3], "Newest record age", "—", "no date column found", "watch")
        st.markdown("### What the issues do to your business KPIs")
        if viz_measure:
            _vals = pd.to_numeric(chart_df[viz_measure], errors="coerce")
            _raw_sum = float(_vals.sum())
            _bad_rows = set(issues.loc[(issues["column"] == viz_measure) & (issues["issue_type"].isin(
                ["Invalid value (negative)", "Invalid value (zero quantity)", "Outlier",
                 "Cross-field mismatch (total ≠ price × qty)", "Unsupported / invalid format"])), "row_index"].tolist())
            _trusted_sum = float(_vals[[idx not in _bad_rows for idx in chart_df.index]].sum())
            b1, b2, b3 = st.columns(3)
            b1.metric("Records (filtered view)", f"{len(chart_df):,}")
            b2.metric(f"{viz_measure} (as-is)", f"{_raw_sum:,.0f}")
            b3.metric(f"{viz_measure} (trusted)", f"{_trusted_sum:,.0f}",
                      delta=f"-{(_raw_sum - _trusted_sum) / abs(_raw_sum) * 100:.1f}% vs as-is" if _raw_sum else None,
                      help="Trusted excludes rows where this measure is invalid, an outlier, or fails the price × quantity rule.")
            if viz_cat:
                _std = standardise_series(chart_df[viz_cat[0]])
                agg = pd.DataFrame({"g": _std, "v": _vals}).dropna(subset=["g"]).groupby("g")["v"].sum().sort_values(ascending=False)
                if len(agg) and agg.sum():
                    st.write(f"**Leader (standardised):** {agg.index[0]} leads **{viz_cat[0]}** with {agg.iloc[0]:,.2f} of {viz_measure} ({agg.iloc[0]/agg.sum()*100:.1f}% share) — grouped by cleaned category values, so case variants don't split a group.")
                fig_df = pd.DataFrame({"g": _std, "v": _vals}).dropna(subset=["g"]).groupby("g")["v"].sum().reset_index().sort_values("v", ascending=False).head(10)
                st.plotly_chart(dark_fig(px.bar(fig_df, x="g", y="v", title=f"Top {viz_cat[0]} by {viz_measure} (standardised)")), use_container_width=True)
            if date_cols:
                ts = pd.DataFrame({"d": typed[date_cols[0]], "v": pd.to_numeric(typed[viz_measure], errors="coerce")}).dropna().groupby("d")["v"].sum().reset_index()
                st.plotly_chart(dark_fig(px.line(ts, x="d", y="v", title=f"{viz_measure} over time ({date_cols[0]})")), use_container_width=True)
        else:
            st.info("No numeric measure columns were identified, so no business KPI impact can be computed for this file.")
        st.markdown("### Auto-detected business KPIs — from this file's own fields")
        st.caption("Detected from column meanings, value patterns (status vocabularies, yes/no fields), date pairs (created → closed) and the main measure — not from a fixed template. Every KPI shows its formula; **Medium** confidence means the system inferred the meaning, so confirm it before publishing.")
        kpis = res["kpis"]
        if len(kpis):
            top = kpis.head(8)
            for r_start in range(0, len(top), 4):
                row_kpis = top.iloc[r_start:r_start + 4]
                cols = st.columns(4)
                for col_ui, (_, k) in zip(cols, row_kpis.iterrows()):
                    with col_ui:
                        st.metric(str(k["kpi"])[:60], k["display_value"], help=f"{k['formula']} · based on {k['based_on']} · confidence {k['confidence']}")
                        st.caption(f"{k['category']} · {k['confidence']} confidence")
            st.dataframe(kpis[["kpi", "category", "display_value", "formula", "based_on", "confidence", "interpretation"]],
                         use_container_width=True, height=380)
            st.download_button("⬇ KPI definitions (CSV)", to_csv_bytes(kpis.drop(columns=["priority", "dax"], errors="ignore")),
                               "kpi_definitions.csv", "text/csv")
            st.markdown("#### 📖 Metric dictionary — the contract behind every KPI")
            st.caption("Definition, formula, source fields, grain and caveats for each auto-detected KPI — "
                       "what a BI consumer needs before trusting the number. Medium-confidence metrics were "
                       "inferred from field meanings and must be confirmed with the business.")
            _mdict = metric_dictionary(kpis)
            st.dataframe(_mdict, use_container_width=True, height=380)
            st.download_button("⬇ Metric dictionary (CSV)", to_csv_bytes(_mdict),
                               "metric_dictionary.csv", "text/csv")
        else:
            st.info("No business KPIs could be detected in this file.")
        with st.expander("📊 Power BI — how it connects to this app"):
            st.markdown(
                "- **Inside this app:** the dashboards above are already Power BI-*style* (KPI cards, slicers in the sidebar, drill-down charts) and run fully offline — but the real Power BI engine cannot run inside a Streamlit app.\n"
                "- **Real Power BI:** use the **Power BI starter pack** in **Certify & Publish → Downloads & Evidence Pack** — it generates the cleaned data, these KPI definitions, ready-to-paste **DAX measures**, a data dictionary and a step-by-step guide, so the same KPIs and story open in Power BI Desktop in minutes.\n"
                "- **Embedding a finished Power BI report back into a web page** is possible only with a published report and Microsoft's embed service (work account / licence) — it is not part of this offline build, and a public 'publish to web' link would expose the data, so it is not offered here."
            )
    else:
        st.markdown("### Story & AI — the findings in plain language")
        for _ins in INSIGHTS:
            st.markdown(f"- {_ins['icon']} **{_ins['title']}** — {_ins['evidence']} *Why it matters:* {_ins['meaning']} **Action:** {_ins['action']}")
        story_lines = [
            f"This dataset contains **{len(work):,} records** and **{len(work.columns)} fields**, with an overall data-quality score of **{sc['overall']}/100 (grade {GRADE})** — gate: **{GATE}**.",
            f"{len(issues)} issues were found; {crit_high} of them are Critical/High. Only {clean_pct:.1f}% of records are completely issue-free.",
        ]
        if GATE.startswith("FAIL"):
            story_lines.append("⚠️ **Recommendation:** do NOT publish to management dashboards yet. Remediate Critical/High issues, re-validate, then certify.")
        elif GATE.startswith("WARNING"):
            story_lines.append("⚠️ **Recommendation:** usable internally, but fix High issues before external / financial reporting.")
        else:
            story_lines.append("✅ **Recommendation:** certified for reporting. Keep the audit log with the file.")
        for line in story_lines:
            st.markdown(f"- {line}")
        st.divider()
        st.markdown("### 🤖 AI Story — written from verified numbers only")
        st.caption("Provider, model, key and style are set in **Reports & Settings → Settings**. Only the aggregate insight pack is sent — raw rows never leave your machine.")
        pack = build_insight_pack(work, types, typed, sc, GATE, issues, mc)
        with st.expander("🔍 Exact payload that would be sent to the AI (no raw data)"):
            st.caption("This is the complete request body — aggregate pack "
                       "only, no raw rows. The API key travels in a header "
                       "and is never part of this payload or saved anywhere.")
            _prov = st.session_state.get("ai_provider", list(AI_PROVIDERS.keys())[0])
            st.json(payload_preview(
                pack, style=st.session_state.get("ai_style", list(AI_STYLES.keys())[0]),
                provider_name=_prov,
                model=st.session_state.get(f"ai_model_{_prov}", "")))
        ai_panel(pack)

# ================================================================== SQL & WAREHOUSE PACK
elif tab == "History & SQL":
    st.markdown("### SQL & Warehouse Pack — MySQL 8.0 generated from your file")
    st.caption("The playground tests SELECT logic locally (demo executor); the generated .sql pack runs in MySQL Workbench / production.")
    sql_view = st.radio("MySQL view", ["📚 Code Library", "▶ Live Playground"], horizontal=True, key="sql_view")
    mysql_sql = mysql_create_and_checks("uploaded_data", types)
    fix_sql = mysql_fix_suggestions(issues, "uploaded_data")
    if sql_view.startswith("📚"):
        st.code(mysql_sql, language="sql")
        st.download_button("⬇ MySQL checks (.sql)", mysql_sql.encode(), "mysql_checks.sql", "text/sql")
        st.code(fix_sql, language="sql")
        st.download_button("⬇ MySQL fixes (.sql)", fix_sql.encode(), "mysql_fixes.sql", "text/sql")
    else:
        st.markdown("Table name is **`uploaded_data`**.")
        sql_panel(work, work.columns[0], viz_cat[0] if viz_cat else None, viz_measure)

# ================================================================== DOWNLOADS & EVIDENCE PACK
elif tab == "Export":
    st.markdown("### Downloads & Evidence Pack — files that describe the problems, in formats your team can edit")
    st.caption("Every file is generated only when you click its button. CSVs open anywhere; the Excel workbook is the editable working file — fix values in it, or edit directly in Fix → Remediation / Missing Data.")
    e1, e2 = st.columns(2)
    with e1:
        st.markdown("**Issue reports (CSV)**")
        st.download_button("⬇ Full issue queue (CSV)", to_csv_bytes(issues), "issue_queue.csv", "text/csv")
        _inv = issues[issues["issue_type"].str.contains("Unsupported|Invalid", na=False)] if len(issues) else issues
        _inv_rows = work.iloc[[i for i in _inv["row_index"].unique() if i < len(work)]] if len(_inv) else work.head(0)
        st.download_button("⬇ Unsupported / invalid rows only (CSV)", to_csv_bytes(_inv_rows), "unsupported_invalid_rows.csv", "text/csv")
        st.download_button("⬇ Missing by column (CSV)", to_csv_bytes(mc), "missing_by_column.csv", "text/csv")
        st.download_button("⬇ Missing by row (CSV)", to_csv_bytes(mr), "missing_by_row.csv", "text/csv")
        st.download_button("⬇ Incomplete rows — full records (CSV)", to_csv_bytes(work[work.isna().any(axis=1)]), "incomplete_rows.csv", "text/csv")
    with e2:
        st.markdown("**Editable Excel workbook (.xlsx)**")
        st.caption("Sheets: How_to_edit · Issues (edit Suggested_value / Status) · Missing_by_column · Missing_by_row · Incomplete_rows (fill the blanks) · Unsupported_rows · Column_profile")
        if st.button("🛠️ Build editable workbook"):
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                pd.DataFrame({"How to use this workbook": [
                    "1) Issues sheet: correct values in the Suggested_value column, or set Status to Fixed when done.",
                    "2) Incomplete_rows sheet: fill the blank cells with the true values from the source system.",
                    "3) Unsupported_rows sheet: replace the invalid values with valid ones (see the Issues sheet for the reason).",
                    "4) Save and share back — or apply the same edits inside the app (Fix → Remediation / Missing Data) to re-score instantly.",
                    "Never invent a name, email or date: if the true value is unknown, leave it blank and flag it to the Data Owner.",
                ]}).to_excel(writer, sheet_name="How_to_edit", index=False)
                safe_frame_for_excel(issues).to_excel(writer, sheet_name="Issues", index=False)
                safe_frame_for_excel(mc).to_excel(writer, sheet_name="Missing_by_column", index=False)
                safe_frame_for_excel(mr).to_excel(writer, sheet_name="Missing_by_row", index=False)
                safe_frame_for_excel(work[work.isna().any(axis=1)].head(50000)).to_excel(writer, sheet_name="Incomplete_rows", index=False)
                safe_frame_for_excel(_inv_rows.head(50000)).to_excel(writer, sheet_name="Unsupported_rows", index=False)
                safe_frame_for_excel(res["column_stats"]).to_excel(writer, sheet_name="Column_profile", index=False)
            st.session_state.workbook_bytes = buf.getvalue()
            log_event("Editable Excel workbook built")
        if st.session_state.get("workbook_bytes"):
            st.download_button("📗 Download editable workbook (.xlsx)", st.session_state.workbook_bytes,
                               "integrityiq_editable_workbook.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        st.divider()
        st.markdown("**Clean data + Certification Evidence Pack**")
        st.download_button("⬇ Clean / working dataset (CSV)", to_csv_bytes(work), "clean_dataset.csv", "text/csv")
        if st.button("🛠️ Prepare Certification Evidence Pack (.zip)"):
            _pack_files = {
                "01_clean_working_dataset.csv": to_csv_bytes(work),
                "02_issue_queue.csv": to_csv_bytes(issues),
                "03_missing_by_column.csv": to_csv_bytes(mc),
                "04_missing_by_row.csv": to_csv_bytes(mr),
                "05_incomplete_rows.csv": to_csv_bytes(work[work.isna().any(axis=1)]),
                "06_mysql_pack.sql": (mysql_create_and_checks("uploaded_data", types)
                                      + "\n\n" + mysql_fix_suggestions(issues, "uploaded_data")).encode("utf-8"),
                "07_audit_log.txt": ("\n".join(st.session_state.audit_events)
                                     or "No events yet.").encode("utf-8"),
                "10_dq_rules_evaluation.csv": to_csv_bytes(RULES_GLOBAL),
            }
            if len(issues):
                for itype, g in issues.groupby("issue_type"):
                    rows = work.iloc[[i for i in g["row_index"].unique() if i < len(work)]]
                    _pack_files[f"issues_by_type/{itype.replace('/', '-')}.csv"] = to_csv_bytes(rows)
                for colname, g in issues.groupby("column"):
                    if colname != "(entire row)":
                        rows = work.iloc[[i for i in g["row_index"].unique() if i < len(work)]]
                        _pack_files[f"issues_by_column/{colname}.csv"] = to_csv_bytes(rows)
            _pack_quar = quarantine_split(work, typed, issues, measure=viz_measure)
            _pack_files["11_certified_rows.csv"] = to_csv_bytes(_pack_quar["certified"])
            _pack_files["12_quarantined_rows.csv"] = to_csv_bytes(_pack_quar["quarantined"])
            _pack_replay = build_audit_replay(work, typed, types, issues, sc["overall"], GATE, measure=viz_measure)
            _pack_files["13_audit_replay.csv"] = to_csv_bytes(_pack_replay["replay_table"])
            _pack_files["14_metric_dictionary.csv"] = to_csv_bytes(metric_dictionary(res["kpis"]))
            _pack_ctx = _report_ctx(st.session_state.get("_certificate"))
            _pack_files["certification_report.html"] = gov.build_html_report(
                _pack_ctx).encode("utf-8")
            _ai = st.session_state.get("ai_story_result")
            if _ai:
                _pack_files["08_ai_story.md"] = f"# AI Executive Story ({_ai['provider']} / {_ai['model']})\n\n{_ai['story']}".encode("utf-8")
            if st.session_state.get("workbook_bytes"):
                _pack_files["09_editable_workbook.xlsx"] = st.session_state.workbook_bytes
            # manifest.json (SHA-256 per file) + run_summary.md added here
            st.session_state.pack_bytes, _pack_manifest = gov.build_evidence_pack(
                _pack_files, _pack_ctx)
            log_event("Certification Evidence Pack prepared "
                      f"({len(_pack_manifest['files'])} files + manifest)")
            st.success(f"Evidence pack ready: {len(_pack_manifest['files'])} "
                       "files plus manifest.json (SHA-256 per file) and "
                       "run_summary.md.")
        if st.session_state.get("pack_bytes"):
            st.download_button("📦 Download Certification Evidence Pack (.zip)", st.session_state.pack_bytes,
                               "integrityiq_certification_evidence_pack.zip", "application/zip")
        st.divider()
        st.markdown("**📊 Power BI starter pack**")
        st.caption("Real Power BI cannot run inside this app — this pack is the supported bridge: the same data, auto-detected KPIs and story, packaged for Power BI Desktop.")
        if st.button("🛠️ Prepare Power BI Starter Pack (.zip)"):
            _kpis = res["kpis"]
            _dict = res["column_stats"].copy()  # already carries detected_type from the profiler
            _readme = (
                "# IntegrityIQ -> Power BI starter pack\n\n"
                "1. Open **Power BI Desktop** (free from Microsoft).\n"
                "2. Get Data -> Text/CSV -> load **powerbi_data.csv**. In Power Query, use first row as headers if prompted, then Close & Apply.\n"
                "3. Rename the table to **Data** (the DAX measures assume that name).\n"
                "4. Model view: if you split the data into fact/dimension tables later, keep the measure names — they reference the 'Data' table.\n"
                "5. Home -> New measure: paste each measure from **DAX_measures.dax** (one measure per block). Measures flagged [check] use outcome vocabulary detected in your file — confirm the business definition first.\n"
                "6. Build the report: KPI cards from the measures, a bar chart of the main measure by the main category, a line chart over the date field, and slicers for the category fields — mirroring the KPIs & BI view.\n"
                "7. **kpi_definitions.csv** is the contract: every KPI, its formula, its source fields and its confidence. **data_dictionary.csv** documents every column.\n\n"
                "Detected value in IntegrityIQ is computed on the current working dataset (after any fixes you applied). "
                "If you re-import a different extract, the Power BI numbers will follow that extract — that is expected.\n"
            )
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("powerbi_data.csv", to_csv_bytes(work))
                z.writestr("kpi_definitions.csv", to_csv_bytes(_kpis.drop(columns=["priority"], errors="ignore")))
                z.writestr("metric_dictionary.csv", to_csv_bytes(metric_dictionary(_kpis)))
                z.writestr("DAX_measures.dax", build_powerbi_dax(_kpis))
                if RETAIL_OK:
                    try:
                        _ret = analyse_retail(work)
                        if _ret.get("available"):
                            z.writestr("retail_measures.dax", retail_dax())
                    except Exception:
                        pass
                z.writestr("data_dictionary.csv", to_csv_bytes(_dict))
                z.writestr("README_PowerBI.md", _readme)
            st.session_state.powerbi_bytes = buf.getvalue()
            log_event("Power BI starter pack prepared")
        if st.session_state.get("powerbi_bytes"):
            st.download_button("📊 Download Power BI Starter Pack (.zip)", st.session_state.powerbi_bytes,
                               "integrityiq_powerbi_pack.zip", "application/zip")

st.markdown("---")
st.caption("IntegrityIQ v8.0.0 · Multi-table & warehouse: relational checks (PK/FK orphans, fan-out, header-vs-lines) with MySQL twins · surrogate keys + Unknown member · source-to-warehouse reconciliation · Governance: issue register · decision log with approval/undo · certification record + HTML report · gate PASS / PASS WITH WARNINGS / FAIL / INCOMPLETE · Workflow: Home → Intake & Profile → Rules & Contract → Gate & Issues → Fix → Certify & Publish → Monitor → Reports & Settings · Light theme default, dark toggle saved · DQ rules engine (DQ-001…016, persisted settings + rule-change audit) · Data contracts · Dataset registry/versioning · Quarantine · Audit replay · SQLite run history · PSI data-drift advisory · Metric dictionary · Headless CLI (cli.py) · Executive Overview · Deep Analytics · Auto-detected KPIs · Power BI starter + warehouse packs · Python / Pandas / Statistics / Streamlit / Plotly / MySQL 8.0 / OpenAI · Grok · Ollama · Cached analysis · Only the selected screen renders")
