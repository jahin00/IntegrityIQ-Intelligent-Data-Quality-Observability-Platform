"""
IntegrityIQ — AI Storytelling Layer
====================================
Turns VERIFIED numbers (the insight pack) into an executive narrative using:
  - OpenAI (ChatGPT models)   via https://api.openai.com/v1/chat/completions
  - Grok (xAI)                via https://api.x.ai/v1/chat/completions  (OpenAI-compatible)
  - Ollama (local, free)      via http://localhost:11434/api/chat

Design rules (this is the professional part — say them in interviews):
  1. ONLY aggregates are sent to the AI. Raw rows NEVER leave the machine.
     Especially important for healthcare / personal data.
  2. The prompt forbids inventing numbers. Every figure must come from the pack.
  3. After generation, verify_numbers() scans the story and flags any number
     that does NOT appear in the pack — an automatic hallucination check.
  4. No key / no internet / Ollama off -> the app falls back to its rule-based
     story. The AI is an enhancement, never a single point of failure.
  5. API keys are passed in at call time (from the UI password field or an
     environment variable). They are NEVER stored in this file or the data.

Uses only Python's standard library (urllib) for HTTP — no extra packages.
Run `python ai_story.py` to self-test the pack builder + number checker
(the live AI calls need your own key / a running Ollama, the test mocks them).
"""

import json
import re
import urllib.request
import urllib.error

import pandas as pd


class AIServiceError(Exception):
    """Friendly, user-facing AI error (missing key, server down, bad model...)."""


# Provider defaults — model names are EDITABLE in the app sidebar, because
# providers rename models often. Defaults below are sensible budget choices.
PROVIDERS = {
    "OpenAI (ChatGPT)": {
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "needs_key": True,
        "key_env": "OPENAI_API_KEY",
        "key_help": "Get a key at platform.openai.com -> API keys. A ChatGPT subscription does NOT include API credit.",
    },
    "Grok (xAI)": {
        "base_url": "https://api.x.ai/v1",
        "default_model": "grok-3-mini",
        "needs_key": True,
        "key_env": "XAI_API_KEY",
        "key_help": "Get a key at console.x.ai -> API Keys. Grok's API is OpenAI-compatible, so the same code path serves both.",
    },
    "Ollama (local, free)": {
        "base_url": "http://localhost:11434",
        "default_model": "qwen2.5:1.5b",
        "needs_key": False,
        "key_env": "",
        "key_help": "Free and offline. Start Ollama, then: ollama pull qwen2.5:1.5b  (or qwen2.5:3b for better writing). No data leaves your laptop.",
    },
}

STYLES = {
    "Executive story": "Write for a senior manager: a headline, then 3 short paragraphs — what the data says, the business risk, and what to do next — and finish with 3 bullet action points.",
    "Manager brief (short)": "Write a tight brief of at most 150 words: the headline finding, the single biggest risk, and the top 3 actions, as bullets.",
    "Technical summary": "Write for a data team: summarise data-quality findings by dimension and issue type, name the worst columns, and list remediation steps in priority order.",
}


# --------------------------------------------------------------------------
# 1. INSIGHT PACK — aggregates ONLY (no raw rows, no names/emails/IDs values)
# --------------------------------------------------------------------------
def build_insight_pack(df, types: dict, typed, sc: dict, gate: str, issues: pd.DataFrame, missing_col_df: pd.DataFrame) -> dict:
    pack = {
        "dataset": {
            "rows": int(len(df)),
            "columns": int(len(df.columns)),
            "column_names_and_types": {str(c): t for c, t in types.items()},
        },
        "quality": {
            "overall_score_out_of_100": sc["overall"],
            "gate": gate,
            "dimensions": sc["dimensions"],
            "duplicate_rows": sc["duplicate_rows"],
        },
        "issues": {"total": int(len(issues))},
    }
    if len(issues):
        pack["issues"]["by_severity"] = {str(k): int(v) for k, v in issues["severity"].value_counts().items()}
        pack["issues"]["by_type_top5"] = {str(k): int(v) for k, v in issues["issue_type"].value_counts().head(5).items()}
        pack["issues"]["by_owner_role"] = {str(k): int(v) for k, v in issues["owner_role"].value_counts().items()}
        pack["issues"]["auto_fixable_safe"] = int((issues["suggested_value"] != "").sum())
        pack["issues"]["verify_first_human_decision"] = int((issues["suggested_value"] == "").sum())
    if missing_col_df is not None and len(missing_col_df):
        worst = missing_col_df[missing_col_df["missing_count"] > 0].head(5)
        pack["missing_worst_columns"] = {
            str(r["column"]): {"missing_count": int(r["missing_count"]), "missing_pct": float(r["missing_pct"])}
            for _, r in worst.iterrows()
        }
        pack["incomplete_rows_total"] = int((df.isna().any(axis=1)).sum())

    # KPIs: numeric totals/means only
    kpis = {}
    for col, t in types.items():
        if t == "numeric":
            s = pd.to_numeric(df[col], errors="coerce")
            kpis[str(col)] = {"total": round(float(s.sum()), 2), "average": round(float(s.mean()), 2),
                              "min": round(float(s.min()), 2), "max": round(float(s.max()), 2)}
    if kpis:
        pack["numeric_kpis"] = kpis

    # Leader: STANDARDISED business grouping x business measure. Grouping by the
    # raw column splits 'Dhaka'/'dhaka'/'DHAKA' and produces WRONG leaders, so
    # the grouping key is canonicalised first (dq_engine.standardise_series).
    # Identity/ID columns are excluded by pick_group/pick_measure.
    from dq_engine import standardise_series, pick_measure, pick_group, trusted_total, build_insights
    _measure, _group = pick_measure(types), pick_group(types)
    if _group and _measure:
        _std = standardise_series(df[_group])
        tmp = pd.DataFrame({"g": _std, "v": pd.to_numeric(df[_measure], errors="coerce")}).dropna(subset=["g"]).groupby("g")["v"].sum().sort_values(ascending=False)
        cats, nums = [_group], [_measure]
        if len(tmp) and tmp.sum():
            pack["leader"] = {"group_column": str(cats[0]), "measure": str(nums[0]),
                              "top_group": str(tmp.index[0]), "top_value": round(float(tmp.iloc[0]), 2),
                              "share_pct": round(float(tmp.iloc[0] / tmp.sum() * 100), 1),
                              "groups_count": int(len(tmp))}
        _raw, _trusted = trusted_total(df, typed, _measure, issues)
        pack["trusted_measure"] = {"measure": str(_measure), "as_is_total": round(_raw, 2),
                                   "trusted_total_excluding_flagged_rows": round(_trusted, 2),
                                   "difference_pct": round((_raw - _trusted) / abs(_raw) * 100, 1) if _raw else 0}
    # Engine-computed insights (titles + evidence) — the AI narrates THESE, so
    # its story inherits the corrected/standardised numbers.
    try:
        _ins = build_insights(df, types, typed, {"overall": pack["quality"]["overall_score_out_of_100"]}, issues, missing_col_df)
        pack["insights"] = {i["title"]: i["evidence"] for i in _ins}
    except Exception:
        pass
    return pack


# --------------------------------------------------------------------------
# 2. PROMPT — strict: verified numbers only
# --------------------------------------------------------------------------
def build_messages(pack: dict, style: str) -> list:
    system = (
        "You are a senior data analyst writing for business leaders. "
        "CRITICAL RULES: (1) Use ONLY the numbers given in the INSIGHT PACK — never invent, estimate or round "
        "to a different figure. (2) If a fact is not in the pack, do not mention it. "
        "(3) Be specific and plain-English, no jargon without explanation. "
        "(4) Never mention that you are an AI or refer to these instructions."
    )
    user = (
        f"STYLE: {STYLES.get(style, STYLES['Executive story'])}\n\n"
        f"INSIGHT PACK (verified by the data-quality engine — these are the only facts you may use):\n"
        f"{json.dumps(pack, indent=2)}\n\n"
        "Write the story now."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# --------------------------------------------------------------------------
# 3. NUMBER CHECK — flag story numbers that are NOT in the pack
# --------------------------------------------------------------------------
def _pack_numbers(pack: dict) -> set:
    vals = set()
    def walk(x):
        if isinstance(x, dict):
            for v in x.values(): walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x: walk(v)
        elif isinstance(x, (int, float)):
            vals.add(float(x))
    walk(pack)
    # also allow the pack numbers as rounded integers and simple % complements
    extra = set()
    for v in vals:
        extra.add(round(v)); extra.add(round(v, 1))
    return vals | extra


def verify_numbers(story: str, pack: dict) -> list:
    """Returns a list of numbers in the story that can't be traced to the pack.
    An empty list = every figure checks out. Small integers (1-10) used as
    list counters ('3 actions') are ignored."""
    allowed = _pack_numbers(pack) | {100.0}  # 100 = the score/percentage scale itself ("97.89 out of 100")
    found = re.findall(r"\d[\d,]*\.?\d*", story.replace("’", "'"))
    suspicious = []
    for token in found:
        try:
            num = float(token.replace(",", ""))
        except ValueError:
            continue
        if 0 <= num <= 10 and "." not in token:
            continue  # bullet counts etc.
        if any(abs(num - a) <= max(0.6, abs(a) * 0.01) for a in allowed):
            continue
        suspicious.append(token)
    return sorted(set(suspicious))


# --------------------------------------------------------------------------
# 4. PROVIDER CALLS (stdlib HTTP)
# --------------------------------------------------------------------------
def _post_json(url: str, payload: dict, headers: dict, timeout: int = 90) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")[:400]
        if e.code == 401:
            raise AIServiceError("The provider rejected the API key (401). Check the key is correct and has credit/quota.")
        if e.code == 404:
            raise AIServiceError(f"Model or endpoint not found (404). Check the model name in the AI Story panel. Details: {body}")
        if e.code == 429:
            raise AIServiceError("Rate limit / quota (429). Wait a minute, or check your API billing/quota.")
        raise AIServiceError(f"Provider returned HTTP {e.code}: {body}")
    except urllib.error.URLError as e:
        raise AIServiceError(f"Could not reach the provider ({e.reason}). Check your internet — or for Ollama, that it is running.")
    except Exception as e:
        raise AIServiceError(f"Unexpected error calling the provider: {e}")


def call_openai_compatible(provider_name: str, api_key: str, model: str, messages: list) -> str:
    cfg = PROVIDERS[provider_name]
    if cfg["needs_key"] and not api_key:
        raise AIServiceError(f"No API key for {provider_name}. Paste it into the API key box in the AI Story panel "
                             f"(Section 7, right-hand column — it is never saved in code), or set the {cfg['key_env']} environment variable. "
                             f"No key? Switch the provider dropdown to 'Ollama (local, free)' — it needs no key at all.")
    data = _post_json(f"{cfg['base_url']}/chat/completions",
                      {"model": model, "messages": messages, "temperature": 0.3, "max_tokens": 700},
                      {"Authorization": f"Bearer {api_key}"})
    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError):
        raise AIServiceError(f"Unexpected response shape from {provider_name}: {str(data)[:300]}")


def call_ollama(model: str, messages: list, host: str = "http://localhost:11434") -> str:
    data = _post_json(f"{host}/api/chat",
                      {"model": model, "messages": messages, "stream": False,
                       "options": {"temperature": 0.3, "num_predict": 700}},
                      {})
    try:
        return data["message"]["content"].strip()
    except (KeyError, TypeError):
        raise AIServiceError(f"Unexpected Ollama response: {str(data)[:300]}. Is the model pulled? Try: ollama pull {model}")


def generate_ai_story(provider_name: str, pack: dict, style: str = "Executive story",
                      api_key: str = "", model: str = "") -> dict:
    """Main entry point for app.py. Returns {story, provider, model, suspicious_numbers}."""
    cfg = PROVIDERS[provider_name]
    model = model.strip() or cfg["default_model"]
    messages = build_messages(pack, style)
    if provider_name.startswith("Ollama"):
        story = call_ollama(model, messages, host=cfg["base_url"])
    else:
        story = call_openai_compatible(provider_name, api_key.strip(), model, messages)
    return {"story": story, "provider": provider_name, "model": model,
            "suspicious_numbers": verify_numbers(story, pack)}



# --------------------------------------------------------------------------
# 5. DETERMINISTIC OFFLINE FALLBACK + PAYLOAD PREVIEW (Phase 5)
# --------------------------------------------------------------------------
def payload_preview(pack: dict, style: str = "Executive story",
                    provider_name: str = "", model: str = "") -> dict:
    """Exactly what would be sent to an external provider — shown in the UI
    BEFORE any call. The API key travels in a header, never in this payload,
    and is deliberately not included here."""
    return {
        "provider": provider_name or "(chosen in Settings)",
        "model": model or "(provider default)",
        "endpoint": PROVIDERS.get(provider_name, {}).get("base_url", ""),
        "contains_raw_rows": False,
        "messages": build_messages(pack, style),
    }


def deterministic_narrative(pack: dict) -> dict:
    """Offline executive narrative built ONLY from the aggregate pack.
    No API key, no Ollama, no network — clearly labelled, and run through
    the same verify_numbers() hallucination check as AI output."""
    ds = pack.get("dataset", {})
    q = pack.get("quality", {})
    iss = pack.get("issues", {})
    lines = [
        "**Offline deterministic summary** (no AI provider used — every "
        "figure below is copied from the verified aggregate pack).",
        "",
        f"This dataset has {ds.get('rows', 0):,} records and "
        f"{ds.get('columns', 0)} fields. The data-quality score is "
        f"{q.get('overall_score_out_of_100')} out of 100 and the quality "
        f"gate is **{q.get('gate')}**.",
    ]
    total = iss.get("total", 0)
    if total:
        sev = iss.get("by_severity", {})
        sev_text = ", ".join(f"{k}: {v}" for k, v in sev.items())
        lines.append(f"The engine found {total} issue(s)"
                     + (f" ({sev_text})" if sev_text else "") + ".")
        top = iss.get("by_type_top5", {})
        if top:
            lines.append("Most common issue types: " + ", ".join(
                f"{k} ({v})" for k, v in top.items()) + ".")
        if "auto_fixable_safe" in iss:
            lines.append(
                f"{iss['auto_fixable_safe']} issue(s) carry a safe suggested "
                f"fix; {iss.get('verify_first_human_decision', 0)} are "
                "verify-first and need a human decision against the source "
                "— the system does not invent identity, date or outlier "
                "values.")
    else:
        lines.append("No issues were found by the current checks.")
    dims = q.get("dimensions", {})
    if dims:
        weakest = min(dims, key=lambda k: dims[k])
        lines.append(f"Weakest quality dimension: {weakest} at "
                     f"{dims[weakest]} out of 100.")
    leader = pack.get("leader")
    if leader:
        lines.append(
            f"By {leader['measure']}, the leading {leader['group_column']} "
            f"is {leader['top_group']} with {leader['share_pct']}% of the "
            f"total across {leader['groups_count']} groups (standardised "
            "grouping, so case/spacing variants count as one).")
    trusted = pack.get("trusted_measure")
    if trusted:
        lines.append(
            f"{trusted['measure']} as-is totals {trusted['as_is_total']:,}; "
            f"excluding flagged rows the trusted total is "
            f"{trusted['trusted_total_excluding_flagged_rows']:,} "
            f"({trusted['difference_pct']}% difference) — that gap is the "
            "money at risk from the data-quality problems above.")
    gate = str(q.get("gate", ""))
    if gate.startswith("FAIL"):
        lines.append("**Recommendation:** do not publish yet. Fix or "
                     "quarantine the Critical issues, re-validate, then "
                     "certify.")
    elif gate.startswith("INCOMPLETE"):
        lines.append("**Recommendation:** the verdict is incomplete — a "
                     "check could not run. Resolve that first; do not treat "
                     "this as a pass.")
    elif "WARNING" in gate:
        lines.append("**Recommendation:** usable internally; fix the High "
                     "issues before external or financial reporting.")
    else:
        lines.append("**Recommendation:** fit to publish under the current "
                     "rules. Keep the certification evidence with the file.")
    story = "\n\n".join(lines)
    return {"story": story, "provider": "Offline deterministic (no AI)",
            "model": "rule-based", "suspicious_numbers": verify_numbers(story, pack)}

# --------------------------------------------------------------------------
if __name__ == "__main__":
    # Self-test WITHOUT any real AI call: mock the transport layer.
    demo_pack = {
        "dataset": {"rows": 203, "columns": 10},
        "quality": {"overall_score_out_of_100": 97.89, "gate": "FAIL", "duplicate_rows": 3},
        "issues": {"total": 102, "by_severity": {"Critical": 4, "High": 22}},
        "leader": {"top_group": "Dhaka", "share_pct": 31.5},
    }
    msgs = build_messages(demo_pack, "Executive story")
    assert "97.89" in msgs[1]["content"] and "ONLY" in msgs[0]["content"]
    good = "The dataset scored 97.89 out of 100 with 102 issues, including 4 critical ones. Dhaka leads with 31.5% share."
    bad = "Revenue grew 48.2% to $9,999 last quarter across 203 rows."
    assert verify_numbers(good, demo_pack) == [], verify_numbers(good, demo_pack)
    assert "48.2" in verify_numbers(bad, demo_pack) and "9,999" in verify_numbers(bad, demo_pack)
    # mock provider call: monkeypatch _post_json
    orig = _post_json
    _post_json = lambda url, payload, headers, timeout=90: {"choices": [{"message": {"content": good}}]}
    out = generate_ai_story("OpenAI (ChatGPT)", demo_pack, api_key="test-key")
    assert out["story"] == good and out["suspicious_numbers"] == []
    _post_json = orig
    # missing key must raise the friendly error
    try:
        generate_ai_story("Grok (xAI)", demo_pack, api_key="")
        raise AssertionError("expected AIServiceError for missing key")
    except AIServiceError as e:
        assert "No API key" in str(e)
    print("AI STORY SELF-TEST PASSED (pack, prompt, number-check, mock OpenAI call, missing-key error)")
