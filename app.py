"""ArthaPrism v2 — Personal Finance & Spend-Guard OS powered by Sarvam AI."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sarvamai import SarvamAI

import database as db

# ---------------------------------------------------------------------------
# Environment & Sarvam Client Setup (stdlib .env loader — never logs key)
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and value:
                os.environ.setdefault(key, value)
    except OSError:
        pass


_load_env_file(BASE_DIR / ".env")
_load_env_file(BASE_DIR.parent / ".env")
db.init_db()

PRISM_MODEL = "sarvam-prism"
CHAT_MODEL = "sarvam-105b-conversations"
MAYURA_MODEL = "mayura:v1"
FALLBACK_TRANSLATE_MODEL = "sarvam-translate:v1"
TTS_MODEL = "bulbul:v3"

ACTION_KEYS = ["buy_now", "wait_30_days", "buy_cheaper_alt", "skip_completely"]
SUB_ACTION_KEYS = ["keep", "downgrade", "pause", "cancel"]
REGRET_LEVELS = ["low", "moderate", "high", "very_high"]
VALUE_RISK_LEVELS = ["low_waste", "moderate_waste", "high_waste", "pure_leak"]

ALLOWED_LANGUAGES = {
    "hi-IN": "Hindi",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "bn-IN": "Bengali",
    "mr-IN": "Marathi",
    "kn-IN": "Kannada",
    "gu-IN": "Gujarati",
    "ml-IN": "Malayalam",
    "pa-IN": "Punjabi",
    "od-IN": "Odia",
}
ALLOWED_TTS_LANGUAGES = {"en-IN", *ALLOWED_LANGUAGES.keys()}
ALLOWED_SPEAKERS = {
    "shubh", "ritu", "priya", "rohan", "simran",
    "rahul", "kavya", "amit", "ishita", "shreya", "anand", "roopa",
}


def _get_api_key() -> Optional[str]:
    key = os.environ.get("SARVAM_API_KEY", "").strip()
    return key or None


def _get_client() -> SarvamAI:
    api_key = _get_api_key()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="SARVAM_API_KEY is not configured in environment or .env.",
        )
    return SarvamAI(api_subscription_key=api_key)


def _redact_secret(text: str) -> str:
    cleaned = str(text or "")
    key = _get_api_key()
    if key and key in cleaned:
        cleaned = cleaned.replace(key, "[REDACTED]")
    cleaned = re.sub(r"sk_[A-Za-z0-9_]{8,}", "[REDACTED]", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:320]


def _to_plain(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(v) for v in obj]
    return obj


def _extract_chat_text(resp: Any) -> str:
    try:
        choices = getattr(resp, "choices", None) or []
        if not choices:
            return ""
        content = getattr(choices[0].message, "content", "") or ""
        text = str(content).strip()
        text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
        return text
    except Exception:
        return ""


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
    if not text:
        raise ValueError("Empty model response")
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Could not parse JSON object from model response")


def _normalize_probs(raw_map: Dict[str, Any], ordered_keys: List[str]) -> Dict[str, float]:
    vals: Dict[str, float] = {}
    for k in ordered_keys:
        try:
            vals[k] = max(0.0, float(raw_map.get(k, 0.0)))
        except (TypeError, ValueError):
            vals[k] = 0.0
    total = sum(vals.values())
    if total <= 0:
        eq = round(1.0 / len(ordered_keys), 4)
        return {k: eq for k in ordered_keys}
    return {k: round(v / total, 4) for k, v in vals.items()}


def _clamp01(value: Any, default: float = 0.5) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(0.0, min(1.0, v)), 4)


def _synthesize_with_cache(text: str, lang: str, speaker: str) -> Dict[str, Any]:
    lang_code = lang.strip() if lang and lang.strip() in ALLOWED_TTS_LANGUAGES else "en-IN"
    spk = speaker.strip().lower() if speaker and speaker.strip().lower() in ALLOWED_SPEAKERS else "priya"
    clipped = text.strip()
    if len(clipped) > 1400:
        clipped = clipped[:1397].rsplit(" ", 1)[0] + "..."

    cached = db.get_cached_audio(clipped, lang_code, spk)
    if cached:
        return {
            "audio_base64": cached,
            "format": "wav",
            "speaker": spk,
            "language_code": lang_code,
            "model": TTS_MODEL,
            "cache_hit": True,
        }

    client = _get_client()
    response = client.text_to_speech.convert(
        text=clipped,
        language_code=lang_code,
        speaker=spk,
        model=TTS_MODEL,
        output_audio_codec="wav",
    )
    audios = getattr(response, "audios", None)
    if audios is None and isinstance(response, dict):
        audios = response.get("audios")
    if not audios or not audios[0]:
        raise RuntimeError("Bulbul TTS returned no audio data.")

    db.put_cached_audio(clipped, lang_code, spk, audios[0])
    return {
        "audio_base64": audios[0],
        "format": "wav",
        "speaker": spk,
        "language_code": lang_code,
        "model": TTS_MODEL,
        "cache_hit": False,
    }


def _translate_text(client: SarvamAI, text: str, target: str) -> Dict[str, Any]:
    clipped = text.strip()[:950]
    tgt = target.strip()
    if tgt == "en-IN":
        return {"translated_text": clipped, "target_language_code": tgt, "model": "passthrough"}

    model_to_use = MAYURA_MODEL if tgt in ALLOWED_LANGUAGES else FALLBACK_TRANSLATE_MODEL
    try:
        resp = client.text.translate(
            input=clipped,
            source_language_code="en-IN",
            target_language_code=tgt,
            model=model_to_use,
            mode="modern-colloquial",
        )
        translated = str(getattr(resp, "translated_text", "") or "").strip()
        if not translated:
            raise RuntimeError("Empty translation returned")
        return {
            "translated_text": translated,
            "target_language_code": tgt,
            "target_language_name": ALLOWED_LANGUAGES.get(tgt, tgt),
            "model": model_to_use,
        }
    except Exception:
        resp = client.text.translate(
            input=clipped,
            source_language_code="en-IN",
            target_language_code=tgt,
            model=FALLBACK_TRANSLATE_MODEL,
        )
        translated = str(getattr(resp, "translated_text", "") or "").strip()
        return {
            "translated_text": translated,
            "target_language_code": tgt,
            "target_language_name": ALLOWED_LANGUAGES.get(tgt, tgt),
            "model": FALLBACK_TRANSLATE_MODEL,
        }


# ---------------------------------------------------------------------------
# Financial Calculations (INR)
# ---------------------------------------------------------------------------

def _compute_opportunity_cost(
    price_inr: float,
    monthly_income_inr: float,
    current_savings_inr: float,
) -> Dict[str, Any]:
    annual_rate = 0.12
    monthly_rate = annual_rate / 12.0
    fv_12m = price_inr * ((1.0 + monthly_rate) ** 12)
    fv_5y = price_inr * ((1.0 + annual_rate) ** 5)
    fv_10y = price_inr * ((1.0 + annual_rate) ** 10)
    monthly_install = price_inr / 12.0
    sip_12m_spread = monthly_install * (
        (((1.0 + monthly_rate) ** 12) - 1.0) / monthly_rate
    ) * (1.0 + monthly_rate)
    hourly_wage = monthly_income_inr / 176.0 if monthly_income_inr > 0 else 0.0
    work_hours = round(price_inr / hourly_wage, 1) if hourly_wage > 0 else 0.0
    income_pct = round((price_inr / monthly_income_inr) * 100.0, 1) if monthly_income_inr > 0 else 0.0
    savings_pct = round((price_inr / current_savings_inr) * 100.0, 1) if current_savings_inr > 0 else 100.0
    return {
        "price_inr": round(price_inr),
        "fv_12m_inr": round(fv_12m),
        "gain_12m_inr": round(fv_12m - price_inr),
        "sip_12m_spread_inr": round(sip_12m_spread),
        "fv_5y_inr": round(fv_5y),
        "gain_5y_inr": round(fv_5y - price_inr),
        "fv_10y_inr": round(fv_10y),
        "emi_6m_inr": round(price_inr / 6.0),
        "work_hours": work_hours,
        "income_pct": income_pct,
        "savings_pct": savings_pct,
        "assumed_annual_return_pct": 12.0,
    }


def _compute_wealth_simulation(
    price_inr: float,
    emi_months: int,
    emi_interest_pct: float,
    sip_return_pct: float,
    horizon_years: int,
) -> Dict[str, Any]:
    r_emi = (emi_interest_pct / 100.0) / 12.0
    r_sip = (sip_return_pct / 100.0) / 12.0
    total_months = horizon_years * 12

    if r_emi > 0:
        emi_monthly = price_inr * r_emi * ((1 + r_emi) ** emi_months) / (((1 + r_emi) ** emi_months) - 1)
    else:
        emi_monthly = price_inr / emi_months
    emi_total_paid = emi_monthly * emi_months
    emi_interest_paid = max(0.0, emi_total_paid - price_inr)

    # Scenario A: Pay cash today (opportunity cost lost)
    # Scenario B: Invest principal in SIP while paying EMI out of cashflow
    # Scenario C: Skip purchase, invest lump-sum + monthly equivalent
    series = []
    bal_lump = price_inr
    bal_emi_inv = price_inr
    for m in range(total_months + 1):
        if m > 0:
            bal_lump *= (1 + r_sip)
            bal_emi_inv *= (1 + r_sip)
            if m <= emi_months:
                bal_emi_inv -= emi_monthly
        if m % 6 == 0 or m == total_months:
            series.append({
                "month": m,
                "year_label": f"Y{m/12:.1f}".replace(".0", ""),
                "skip_and_sip_inr": round(max(0.0, bal_lump)),
                "emi_minus_sip_inr": round(max(0.0, bal_emi_inv)),
                "cash_net_inr": round(-price_inr),
            })

    return {
        "price_inr": round(price_inr),
        "emi_months": emi_months,
        "emi_interest_pct": emi_interest_pct,
        "sip_return_pct": sip_return_pct,
        "horizon_years": horizon_years,
        "emi_monthly_inr": round(emi_monthly),
        "emi_total_paid_inr": round(emi_total_paid),
        "emi_interest_paid_inr": round(emi_interest_paid),
        "cash_fv_opportunity_cost_inr": round(price_inr * ((1 + r_sip) ** total_months)),
        "emi_net_arbitrage_inr": round(max(0.0, bal_emi_inv)),
        "skip_wealth_created_inr": round(price_inr * ((1 + r_sip) ** total_months)),
        "series": series,
    }


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class EvaluateRequest(BaseModel):
    item: str = Field(..., min_length=1, max_length=160)
    price_inr: float = Field(..., gt=0)
    category: str = Field(default="Electronics", max_length=60)
    merchant: str = Field(default="", max_length=80)
    monthly_income_inr: float = Field(..., gt=0)
    current_savings_inr: float = Field(default=0, ge=0)
    reason: str = Field(default="", max_length=800)
    urgency: Literal["low", "medium", "high"] = "low"


class ExpenseCreateRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    amount_inr: float = Field(..., gt=0)
    category: str = Field(default="Other", max_length=60)
    merchant: str = Field(default="", max_length=80)
    necessity: Literal["need", "want", "invest"] = "want"
    expense_date: Optional[str] = None
    note: str = Field(default="", max_length=300)


class ExpenseUpdateRequest(BaseModel):
    label: Optional[str] = None
    amount_inr: Optional[float] = Field(default=None, gt=0)
    category: Optional[str] = None
    merchant: Optional[str] = None
    necessity: Optional[Literal["need", "want", "invest"]] = None
    expense_date: Optional[str] = None
    note: Optional[str] = None


class IncomeCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    amount_inr: float = Field(..., gt=0)
    frequency: Literal["monthly", "quarterly", "yearly", "weekly"] = "monthly"
    stream_type: str = Field(default="salary", max_length=40)
    note: str = Field(default="", max_length=200)


class GoalCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    target_inr: float = Field(..., gt=0)
    saved_inr: float = Field(default=0, ge=0)
    target_date: str = Field(default="", max_length=20)
    priority: Literal["critical", "high", "medium", "low"] = "high"
    color: str = Field(default="#1D4ED8", max_length=20)


class GoalUpdateRequest(BaseModel):
    name: Optional[str] = None
    target_inr: Optional[float] = Field(default=None, gt=0)
    saved_inr: Optional[float] = Field(default=None, ge=0)
    target_date: Optional[str] = None
    priority: Optional[Literal["critical", "high", "medium", "low"]] = None
    color: Optional[str] = None


class BudgetUpdateRequest(BaseModel):
    limit_inr: float = Field(..., ge=0)


class SubscriptionCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    amount_inr: float = Field(..., gt=0)
    cycle: Literal["monthly", "quarterly", "yearly"] = "monthly"
    category: str = Field(default="Subscriptions", max_length=60)
    next_bill_date: str = Field(default="", max_length=20)
    value_score: int = Field(default=3, ge=1, le=5)
    note: str = Field(default="", max_length=240)


class SubscriptionUpdateRequest(BaseModel):
    name: Optional[str] = None
    amount_inr: Optional[float] = Field(default=None, gt=0)
    cycle: Optional[Literal["monthly", "quarterly", "yearly"]] = None
    category: Optional[str] = None
    next_bill_date: Optional[str] = None
    value_score: Optional[int] = Field(default=None, ge=1, le=5)
    status: Optional[Literal["active", "paused", "cancelled"]] = None
    note: Optional[str] = None


class DecisionOutcomeRequest(BaseModel):
    outcome: Literal["pending", "saved", "deferred", "bought"]
    log_expense: bool = False


class SettingsUpdateRequest(BaseModel):
    theme: Optional[Literal["porcelain", "slate"]] = None
    monthly_savings_goal: Optional[float] = Field(default=None, ge=0)
    liquid_savings_inr: Optional[float] = Field(default=None, ge=0)


class OptimizeExpenseItem(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    amount_inr: float = Field(..., gt=0)
    category: str = Field(default="Other", max_length=60)


class OptimizeRequest(BaseModel):
    monthly_income_inr: Optional[float] = Field(default=None, gt=0)
    savings_goal_inr: Optional[float] = Field(default=None, ge=0)
    expenses: Optional[List[OptimizeExpenseItem]] = None


class AskArthaRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=600)


class SimulateExplainRequest(BaseModel):
    price_inr: float = Field(..., gt=0)
    emi_months: int = Field(default=12, ge=3, le=60)
    emi_interest_pct: float = Field(default=0.0, ge=0, le=36)
    sip_return_pct: float = Field(default=12.0, ge=1, le=30)
    horizon_years: int = Field(default=5, ge=1, le=15)
    item_name: str = Field(default="Planned Purchase", max_length=100)


class TranslateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    target_language_code: str = Field(..., min_length=2, max_length=12)


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    language_code: str = Field(default="en-IN", max_length=12)
    speaker: str = Field(default="priya", max_length=32)


class FamilyReportRequest(BaseModel):
    target_language_code: str = Field(default="hi-IN", max_length=12)
    speaker: str = Field(default="priya", max_length=32)
    include_audio: bool = True


# ---------------------------------------------------------------------------
# Sarvam Prism Normalizers & Fallbacks
# ---------------------------------------------------------------------------

def _normalize_scored_prism(
    raw_response: Dict[str, Any],
    noul_key: str,
    choice_key: str,
    choice_keys: List[str],
    score_key: str,
    score_levels: List[str],
) -> Dict[str, Any]:
    answers = raw_response.get("answers", {}) or {}

    raw_noul = answers.get(noul_key, {}) or {}
    p_yes = _clamp01(raw_noul.get("noul", raw_noul.get("probability", 0.5)))
    noul_out = {"type": "noul", "yes": p_yes, "no": round(1.0 - p_yes, 4)}

    raw_choice = answers.get(choice_key, {}) or {}
    choice_probs = _normalize_probs(raw_choice.get("probabilities", {}) or {}, choice_keys)
    top_choice = raw_choice.get("choice", raw_choice.get("answer"))
    if top_choice not in choice_keys:
        top_choice = max(choice_probs, key=choice_probs.get)
    choice_conf = _clamp01(raw_choice.get("confidence", choice_probs.get(top_choice, 0.5)))
    choice_out = {
        "type": "choice",
        "choice": top_choice,
        "confidence": choice_conf,
        "probabilities": choice_probs,
    }

    raw_score = answers.get(score_key, {}) or {}
    raw_legend = raw_score.get("legend", {}) or {}
    raw_s_probs = raw_score.get("probabilities", {}) or {}
    mapped_s: Dict[str, float] = {}
    for idx, label in enumerate(score_levels):
        if label in raw_s_probs:
            mapped_s[label] = float(raw_s_probs[label])
        elif str(idx) in raw_s_probs:
            mapped_s[label] = float(raw_s_probs[str(idx)])
        else:
            found = 0.0
            for lk, lv in raw_legend.items():
                if str(lv).lower() == label and str(lk) in raw_s_probs:
                    found = float(raw_s_probs[str(lk)])
                    break
            mapped_s[label] = found

    score_probs = _normalize_probs(mapped_s, score_levels)
    expected_score = raw_score.get("score")
    if not isinstance(expected_score, (int, float)):
        expected_score = sum(i * score_probs[lbl] for i, lbl in enumerate(score_levels))
    top_label = max(score_probs, key=score_probs.get)
    score_out = {
        "type": "score",
        "score": round(float(expected_score), 2),
        "max_score": len(score_levels) - 1,
        "top_label": top_label,
        "confidence": _clamp01(raw_score.get("confidence", score_probs.get(top_label, 0.5))),
        "legend": {str(i): lbl for i, lbl in enumerate(score_levels)},
        "probabilities": score_probs,
    }

    return {noul_key: noul_out, choice_key: choice_out, score_key: score_out}


def _fallback_purchase_prism_105b(client: SarvamAI, req: EvaluateRequest, opp: Dict[str, Any]) -> Dict[str, Any]:
    prompt = f"""Estimate calibrated probabilities for an impulse-purchase evaluation in India.
Return ONLY strict JSON (no markdown fences):
{{
  "buy_worth_it": {{"type": "noul", "noul": 0.30}},
  "best_action": {{
    "type": "choice",
    "choice": "wait_30_days",
    "confidence": 0.52,
    "probabilities": {{"buy_now": 0.12, "wait_30_days": 0.52, "buy_cheaper_alt": 0.24, "skip_completely": 0.12}}
  }},
  "regret_risk": {{
    "type": "score",
    "score": 1.85,
    "confidence": 0.48,
    "legend": {{"0": "low", "1": "moderate", "2": "high", "3": "very_high"}},
    "probabilities": {{"low": 0.10, "moderate": 0.28, "high": 0.42, "very_high": 0.20}}
  }}
}}
Context: Item={req.item}, Price=₹{round(req.price_inr):,} ({opp['income_pct']}% of income, {opp['savings_pct']}% of savings), Category={req.category}, Urgency={req.urgency}, Reason={req.reason or 'None'}."""
    resp = client.chat.completions(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": "Calibrated Indian personal-finance decision engine. Strict JSON only."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
        max_tokens=500,
    )
    return {
        "model": CHAT_MODEL,
        "answers": _extract_json_object(_extract_chat_text(resp)),
        "usage": _to_plain(getattr(resp, "usage", {}) or {}),
    }


def _generate_105b_purchase_advice(
    client: SarvamAI,
    req: EvaluateRequest,
    opp: Dict[str, Any],
    normalized: Dict[str, Any],
) -> Dict[str, Any]:
    verdict = normalized["best_action"]["choice"]
    yes_pct = round(normalized["buy_worth_it"]["yes"] * 100, 1)
    regret_label = normalized["regret_risk"]["top_label"]
    regret_score = normalized["regret_risk"]["score"]
    prompt = f"""You are ArthaPrism, a razor-sharp Indian personal-finance advisor.
Prism evaluated:
- Item: {req.item} ({req.category}) at ₹{round(req.price_inr):,}
- Impact: {opp['income_pct']}% of ₹{round(req.monthly_income_inr):,}/mo income, {opp['savings_pct']}% of ₹{round(req.current_savings_inr):,} savings
- Work hours: {opp['work_hours']} hrs | 12-mo SIP @12%: ₹{opp['fv_12m_inr']:,} | 5-yr FV: ₹{opp['fv_5y_inr']:,}
- Urgency: {req.urgency} | Reason: {req.reason or 'Not stated'}
- Prism Verdict: {verdict} | Worth-it prob: {yes_pct}% | Regret: {regret_label} ({regret_score}/3.0)

Return ONLY strict JSON (no markdown fences):
{{
  "summary": "2 concise, concrete sentences tailored to this INR budget and Prism verdict.",
  "alternatives": [
    {{"name": "Indian-market alternative", "price_range_inr": "₹X – ₹Y", "reason": "Why it preserves core utility"}}
  ],
  "tips": ["Actionable tip 1", "Actionable tip 2", "Actionable tip 3"],
  "family_summary": "Clear 2-3 sentence summary suitable for Hindi/regional translation for family."
}}"""
    resp = client.chat.completions(
        model=CHAT_MODEL,
        messages=[
            {"role": "system", "content": "Respond with strict valid JSON only. Concrete Indian INR math."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.35,
        max_tokens=700,
    )
    parsed = _extract_json_object(_extract_chat_text(resp))
    return {
        "summary": str(parsed.get("summary", "")).strip(),
        "alternatives": list(parsed.get("alternatives", []))[:3],
        "tips": [str(t) for t in list(parsed.get("tips", []))[:4]],
        "family_summary": str(parsed.get("family_summary", parsed.get("summary", ""))).strip(),
        "model": CHAT_MODEL,
    }


# ---------------------------------------------------------------------------
# FastAPI App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="ArthaPrism v2 API",
    description="Personal Finance & Spend-Guard OS powered by Sarvam Prism, Sarvam 105B, Document AI, Mayura Translate & Bulbul TTS.",
    version="2.0.0",
)


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "app": "ArthaPrism",
        "version": "2.0.0",
        "port": 8003,
        "sarvam_key_configured": _get_api_key() is not None,
        "db_path": db.DB_PATH.name,
        "models": {
            "decisions": PRISM_MODEL,
            "advisor": CHAT_MODEL,
            "translate": MAYURA_MODEL,
            "tts": TTS_MODEL,
            "doc_ai": "doc_ai",
        },
    }


@app.get("/api/overview")
def overview() -> Dict[str, Any]:
    return db.get_overview()


@app.get("/api/analytics")
def analytics() -> Dict[str, Any]:
    return db.get_analytics()


@app.get("/api/search")
def search(q: str = "", limit: int = 16) -> Dict[str, Any]:
    return {"query": q, "results": db.search_money(q, limit=limit)}


@app.put("/api/settings")
def put_settings(req: SettingsUpdateRequest) -> Dict[str, Any]:
    updates = {}
    if req.theme is not None:
        updates["theme"] = req.theme
    if req.monthly_savings_goal is not None:
        updates["monthly_savings_goal"] = str(round(req.monthly_savings_goal))
    if req.liquid_savings_inr is not None:
        updates["liquid_savings_inr"] = str(round(req.liquid_savings_inr))
    return {"settings": db.update_settings(updates)}


# ── Expenses CRUD ────────────────────────────────────────────────────────────

@app.get("/api/expenses")
def get_expenses(
    category: Optional[str] = None,
    necessity: Optional[str] = None,
    month: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 300,
) -> Dict[str, Any]:
    return {"expenses": db.list_expenses(category=category, necessity=necessity, month=month, search=search, limit=limit)}


@app.post("/api/expenses")
def post_expense(req: ExpenseCreateRequest) -> Dict[str, Any]:
    return db.create_expense(
        label=req.label,
        amount_inr=req.amount_inr,
        category=req.category,
        merchant=req.merchant,
        necessity=req.necessity,
        expense_date=req.expense_date,
        note=req.note,
    )


@app.patch("/api/expenses/{expense_id}")
def patch_expense(expense_id: str, req: ExpenseUpdateRequest) -> Dict[str, Any]:
    updated = db.update_expense(expense_id, req.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Expense not found")
    return updated


@app.delete("/api/expenses/{expense_id}")
def remove_expense(expense_id: str) -> Dict[str, Any]:
    if not db.delete_expense(expense_id):
        raise HTTPException(status_code=404, detail="Expense not found")
    return {"deleted": True, "id": expense_id}


# ── Income CRUD ──────────────────────────────────────────────────────────────

@app.get("/api/income")
def get_income() -> Dict[str, Any]:
    return {"income_streams": db.list_income_streams(), "monthly_total_inr": round(db.get_monthly_income())}


@app.post("/api/income")
def post_income(req: IncomeCreateRequest) -> Dict[str, Any]:
    return db.create_income_stream(req.name, req.amount_inr, req.frequency, req.stream_type, req.note)


@app.delete("/api/income/{income_id}")
def remove_income(income_id: str) -> Dict[str, Any]:
    if not db.delete_income_stream(income_id):
        raise HTTPException(status_code=404, detail="Income stream not found")
    return {"deleted": True, "id": income_id}


# ── Goals CRUD ───────────────────────────────────────────────────────────────

@app.get("/api/goals")
def get_goals() -> Dict[str, Any]:
    return {"goals": db.list_goals()}


@app.post("/api/goals")
def post_goal(req: GoalCreateRequest) -> Dict[str, Any]:
    return db.create_goal(req.name, req.target_inr, req.saved_inr, req.target_date, req.priority, req.color)


@app.patch("/api/goals/{goal_id}")
def patch_goal(goal_id: str, req: GoalUpdateRequest) -> Dict[str, Any]:
    updated = db.update_goal(goal_id, req.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Goal not found")
    return updated


@app.delete("/api/goals/{goal_id}")
def remove_goal(goal_id: str) -> Dict[str, Any]:
    if not db.delete_goal(goal_id):
        raise HTTPException(status_code=404, detail="Goal not found")
    return {"deleted": True, "id": goal_id}


# ── Budgets CRUD ─────────────────────────────────────────────────────────────

@app.get("/api/budgets")
def get_budgets() -> Dict[str, Any]:
    return {"budgets": db.list_budgets()}


@app.put("/api/budgets/{category}")
def put_budget(category: str, req: BudgetUpdateRequest) -> Dict[str, Any]:
    return db.upsert_budget(category, req.limit_inr)


# ── Subscriptions CRUD + Sarvam Prism Subscription Audit ─────────────────────

@app.get("/api/subscriptions")
def get_subscriptions() -> Dict[str, Any]:
    return {"subscriptions": db.list_subscriptions()}


@app.post("/api/subscriptions")
def post_subscription(req: SubscriptionCreateRequest) -> Dict[str, Any]:
    return db.create_subscription(
        name=req.name,
        amount_inr=req.amount_inr,
        cycle=req.cycle,
        category=req.category,
        next_bill_date=req.next_bill_date,
        value_score=req.value_score,
        note=req.note,
    )


@app.patch("/api/subscriptions/{sub_id}")
def patch_subscription(sub_id: str, req: SubscriptionUpdateRequest) -> Dict[str, Any]:
    updated = db.update_subscription(sub_id, req.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Subscription not found")
    return updated


@app.delete("/api/subscriptions/{sub_id}")
def remove_subscription(sub_id: str) -> Dict[str, Any]:
    if not db.delete_subscription(sub_id):
        raise HTTPException(status_code=404, detail="Subscription not found")
    return {"deleted": True, "id": sub_id}


@app.post("/api/subscriptions/{sub_id}/audit")
def audit_subscription(sub_id: str) -> Dict[str, Any]:
    sub = db.get_subscription(sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Subscription not found")

    client = _get_client()
    monthly_income = db.get_monthly_income()
    state = {
        "currency": "INR",
        "subscription_name": sub["name"],
        "billed_amount_inr": round(sub["amount_inr"]),
        "billing_cycle": sub["cycle"],
        "monthly_equivalent_inr": sub["monthly_equiv_inr"],
        "annual_cost_inr": sub["annual_cost_inr"],
        "monthly_income_inr": round(monthly_income),
        "user_value_score_1_to_5": sub["value_score"],
        "usage_note": sub.get("note") or "No usage notes logged.",
    }
    questions = {
        "keep_worth_it": {
            "type": "noul",
            "instructions": "Is this recurring Indian subscription worth keeping at its current price given usage note and value score?",
            "criteria": {
                "true": "High usage/utility relative to monthly cost; clear everyday value.",
                "false": "Underused, encourages extra spending, redundant, or low value-per-rupee.",
            },
        },
        "action": {
            "type": "choice",
            "instructions": "Recommend the smartest action for this recurring subscription.",
            "criteria": {
                "keep": "Value strongly justifies the cost; keep active.",
                "downgrade": "Switch to a cheaper tier or annual/family plan.",
                "pause": "Temporarily pause for 60 days and see if missed.",
                "cancel": "Cancel immediately and redirect the ₹ into SIP/emergency fund.",
            },
        },
        "value_risk": {
            "type": "score",
            "instructions": "Rate the degree of subscription leakage / wasted spend.",
            "criteria": VALUE_RISK_LEVELS,
        },
    }

    prism_fallback = False
    prism_error = None
    model_used = PRISM_MODEL
    try:
        resp = client.decisions.create(model=PRISM_MODEL, state=state, questions=questions)
        raw = _to_plain(resp)
        model_used = str(raw.get("model", PRISM_MODEL))
    except Exception as exc:
        prism_fallback = True
        prism_error = _redact_secret(str(exc))
        fb_prompt = f"""Estimate calibrated probabilities for a subscription audit in India. Strict JSON only:
{{
  "keep_worth_it": {{"type": "noul", "noul": 0.35}},
  "action": {{"type": "choice", "choice": "pause", "confidence": 0.5, "probabilities": {{"keep": 0.15, "downgrade": 0.25, "pause": 0.4, "cancel": 0.2}}}},
  "value_risk": {{"type": "score", "score": 1.6, "confidence": 0.5, "legend": {{"0":"low_waste","1":"moderate_waste","2":"high_waste","3":"pure_leak"}}, "probabilities": {{"low_waste": 0.15, "moderate_waste": 0.3, "high_waste": 0.35, "pure_leak": 0.2}}}}
}}
Subscription: {sub['name']} (₹{round(sub['amount_inr'])} {sub['cycle']}, annual ₹{sub['annual_cost_inr']}), Value score: {sub['value_score']}/5, Note: {sub.get('note') or 'None'}."""
        c_resp = client.chat.completions(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": "Calibrated Indian finance subscription auditor. Strict JSON only."},
                {"role": "user", "content": fb_prompt},
            ],
            temperature=0.2,
            max_tokens=450,
        )
        raw = {"model": CHAT_MODEL, "answers": _extract_json_object(_extract_chat_text(c_resp))}
        model_used = CHAT_MODEL

    normalized = _normalize_scored_prism(
        raw, "keep_worth_it", "action", SUB_ACTION_KEYS, "value_risk", VALUE_RISK_LEVELS
    )
    annual_saving_hint = sub["annual_cost_inr"] if normalized["action"]["choice"] in ("cancel", "pause") else round(sub["annual_cost_inr"] * 0.4)
    rationale = (
        f"Prism recommends '{normalized['action']['choice']}' "
        f"(keep probability {round(normalized['keep_worth_it']['yes']*100)}%). "
        f"Acting saves ~₹{annual_saving_hint:,}/yr."
    )
    audit_payload = {
        "model": model_used,
        "prism_fallback": prism_fallback,
        "prism_error": prism_error,
        "decisions": normalized,
        "annual_saving_estimate_inr": annual_saving_hint,
        "rationale": rationale,
        "raw_prism": {"model": raw.get("model"), "answers": raw.get("answers")},
    }
    updated = db.update_subscription(
        sub_id,
        {"last_audit_json": json.dumps(audit_payload), "last_audited_at": db.utc_now_iso()},
    )
    return {"subscription": updated, "audit": audit_payload}


# ── Decisions CRUD + Sarvam Prism Impulse Purchase Engine ───────────────────

@app.get("/api/decisions")
def get_decisions(limit: int = 50) -> Dict[str, Any]:
    return {"decisions": db.list_decisions(limit=limit)}


@app.patch("/api/decisions/{decision_id}")
def patch_decision(decision_id: str, req: DecisionOutcomeRequest) -> Dict[str, Any]:
    updated = db.update_decision_outcome(decision_id, req.outcome, log_expense_if_bought=req.log_expense)
    if not updated:
        raise HTTPException(status_code=404, detail="Decision not found")
    return updated


@app.delete("/api/decisions/{decision_id}")
def remove_decision(decision_id: str) -> Dict[str, Any]:
    if not db.delete_decision(decision_id):
        raise HTTPException(status_code=404, detail="Decision not found")
    return {"deleted": True, "id": decision_id}


@app.post("/api/evaluate")
def evaluate_purchase(req: EvaluateRequest) -> Dict[str, Any]:
    client = _get_client()
    opp = _compute_opportunity_cost(req.price_inr, req.monthly_income_inr, req.current_savings_inr)
    state = {
        "currency": "INR",
        "item": req.item.strip(),
        "price_inr": round(req.price_inr),
        "category": req.category,
        "monthly_income_inr": round(req.monthly_income_inr),
        "current_liquid_savings_inr": round(req.current_savings_inr),
        "price_as_pct_of_monthly_income": opp["income_pct"],
        "price_as_pct_of_liquid_savings": opp["savings_pct"],
        "equivalent_work_hours": opp["work_hours"],
        "fv_if_invested_12m_at_12pct_inr": opp["fv_12m_inr"],
        "stated_urgency": req.urgency,
        "stated_reason": req.reason.strip() or "No extra context provided.",
        "personal_finance_context": (
            "Indian salaried professional prudence benchmark: 6-month liquid emergency fund, "
            "50/30/20 budgeting, avoid impulse spending driven by festive discounts or FOMO."
        ),
    }
    questions = {
        "buy_worth_it": {
            "type": "noul",
            "instructions": "Is this purchase genuinely worth buying right now given income, savings, urgency, and reason?",
            "criteria": {
                "true": "Essential, well within budget, high utility-per-rupee, low impact on emergency buffer.",
                "false": "Discretionary impulse, sale/FOMO driven, disproportionately expensive, or better deferred.",
            },
        },
        "best_action": {
            "type": "choice",
            "instructions": "Select the single smartest financial action for this buyer.",
            "criteria": {
                "buy_now": "Affordable, genuinely needed now, low regret risk.",
                "wait_30_days": "Not urgent; apply a 30-day cooling-off period.",
                "buy_cheaper_alt": "Need is real, but a mid-range Indian alternative saves significant money.",
                "skip_completely": "Pure impulse or high financial strain; invest cash instead.",
            },
        },
        "regret_risk": {
            "type": "score",
            "instructions": "Rate expected 90-day buyer's remorse / financial regret if purchased today.",
            "criteria": REGRET_LEVELS,
        },
    }

    prism_fallback = False
    prism_error: Optional[str] = None
    prism_model_used = PRISM_MODEL

    try:
        prism_resp = client.decisions.create(model=PRISM_MODEL, state=state, questions=questions)
        raw_prism = _to_plain(prism_resp)
        prism_model_used = str(raw_prism.get("model", PRISM_MODEL))
    except Exception as exc:
        prism_fallback = True
        prism_error = _redact_secret(f"{type(exc).__name__}: {exc}")
        try:
            raw_prism = _fallback_purchase_prism_105b(client, req, opp)
            prism_model_used = CHAT_MODEL
        except Exception as fb_exc:
            raise HTTPException(
                status_code=502,
                detail=f"Both Sarvam Prism and 105B fallback failed. Prism: {prism_error}; Fallback: {_redact_secret(str(fb_exc))}",
            )

    normalized = _normalize_scored_prism(
        raw_prism, "buy_worth_it", "best_action", ACTION_KEYS, "regret_risk", REGRET_LEVELS
    )

    try:
        advice = _generate_105b_purchase_advice(client, req, opp, normalized)
    except Exception as exc:
        verdict = normalized["best_action"]["choice"]
        advice = {
            "summary": f"Decision engine recommends '{verdict.replace('_', ' ')}' for {req.item} (₹{round(req.price_inr):,}, {opp['income_pct']}% of income).",
            "alternatives": [],
            "tips": [
                f"Investing ₹{round(req.price_inr):,} at 12% p.a. grows to ₹{opp['fv_12m_inr']:,} in 12 months.",
                f"This purchase equals {opp['work_hours']} hours of work.",
            ],
            "family_summary": f"Evaluated {req.item} at ₹{round(req.price_inr):,}. Recommended: {verdict.replace('_', ' ')}.",
            "model": CHAT_MODEL,
            "note": _redact_secret(str(exc)),
        }

    saved_decision = db.create_decision(
        item=req.item,
        price_inr=req.price_inr,
        category=req.category,
        merchant=req.merchant,
        verdict_action=normalized["best_action"]["choice"],
        worth_it_prob=normalized["buy_worth_it"]["yes"],
        regret_level=normalized["regret_risk"]["top_label"],
        regret_score=normalized["regret_risk"]["score"],
        raw_prism={"model": raw_prism.get("model"), "answers": normalized},
        advice=advice,
        outcome="pending",
    )

    return {
        "decision_id": saved_decision["id"],
        "item": req.item,
        "category": req.category,
        "urgency": req.urgency,
        "prism_model": prism_model_used,
        "prism_fallback": prism_fallback,
        "prism_error": prism_error,
        "decisions": normalized,
        "opportunity_cost": opp,
        "advice": advice,
        "raw_prism": {
            "model": raw_prism.get("model"),
            "answers": raw_prism.get("answers"),
            "usage": raw_prism.get("usage"),
        },
    }


# ── Smart Cut Optimizer (Sarvam 105B) ────────────────────────────────────────

@app.post("/api/optimize")
def optimize_budget(req: OptimizeRequest) -> Dict[str, Any]:
    client = _get_client()
    ov = db.get_overview()
    income = req.monthly_income_inr or ov["kpis"]["monthly_income_inr"] or 85000
    goal = req.savings_goal_inr if req.savings_goal_inr is not None else ov["kpis"]["monthly_savings_goal_inr"]

    if req.expenses:
        ledger_items = [{"label": e.label, "category": e.category, "amount_inr": e.amount_inr} for e in req.expenses]
    else:
        ledger_items = [
            {"label": c["category"], "category": c["category"], "amount_inr": c["amount_inr"]}
            for c in ov["category_totals"]
            if c["category"] != "Investments & SIP"
        ]

    total_expenses = sum(float(e["amount_inr"]) for e in ledger_items)
    current_surplus = income - total_expenses
    current_rate = (current_surplus / income * 100.0) if income > 0 else 0.0
    gap = max(0.0, goal - current_surplus)
    ledger_lines = "\n".join(f"- {e['label']} ({e['category']}): ₹{round(e['amount_inr']):,}" for e in ledger_items)

    prompt = f"""Analyze this Indian monthly budget and suggest the highest-leverage realistic spending cuts.
Income: ₹{round(income):,}/mo | Living Expenses: ₹{round(total_expenses):,}/mo | Surplus: ₹{round(current_surplus):,}/mo ({current_rate:.1f}%) | Goal: ₹{round(goal):,}/mo (gap: ₹{round(gap):,}/mo)
Category Spend:
{ledger_lines}

Return ONLY strict JSON (no markdown fences):
{{
  "headline": "1-2 crisp sentences summarizing how to hit or beat the savings goal.",
  "total_monthly_saving_inr": 6500,
  "cuts": [{{"label": "Category or item", "category": "Category", "current_inr": 6500, "target_inr": 3500, "saving_inr": 3000, "effort": "easy", "tip": "Specific Indian-context tip"}}],
  "summary_for_translation": "Plain 2-3 sentence family-friendly summary with key INR savings."
}}"""
    try:
        resp = client.chat.completions(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": "Precision Indian personal-finance optimizer. Strict JSON only."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=850,
        )
        parsed = _extract_json_object(_extract_chat_text(resp))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Budget optimization failed: {_redact_secret(str(exc))}")

    cleaned_cuts = []
    for c in list(parsed.get("cuts", []))[:6]:
        if not isinstance(c, dict):
            continue
        curr = float(c.get("current_inr", 0) or 0)
        tgt = float(c.get("target_inr", curr) or 0)
        saving = float(c.get("saving_inr", max(0.0, curr - tgt)) or 0)
        effort = str(c.get("effort", "medium")).lower()
        if effort not in ("easy", "medium", "hard"):
            effort = "medium"
        cleaned_cuts.append({
            "label": str(c.get("label", "Expense")),
            "category": str(c.get("category", "Other")),
            "current_inr": round(curr),
            "target_inr": round(tgt),
            "saving_inr": round(max(0.0, saving)),
            "effort": effort,
            "tip": str(c.get("tip", "")),
        })

    total_saving = sum(c["saving_inr"] for c in cleaned_cuts) or round(float(parsed.get("total_monthly_saving_inr", 0) or 0))
    new_surplus = current_surplus + total_saving
    new_rate = (new_surplus / income * 100.0) if income > 0 else 0.0
    return {
        "headline": str(parsed.get("headline", "")).strip(),
        "current_surplus_inr": round(current_surplus),
        "current_savings_rate_pct": round(current_rate, 1),
        "total_monthly_saving_inr": round(total_saving),
        "new_surplus_inr": round(new_surplus),
        "new_savings_rate_pct": round(new_rate, 1),
        "annual_saving_inr": round(total_saving * 12),
        "cuts": cleaned_cuts,
        "summary_for_translation": str(parsed.get("summary_for_translation", parsed.get("headline", ""))).strip(),
        "model": CHAT_MODEL,
    }


# ── Ask Artha (Financial Vault RAG via SQLite FTS5 + Sarvam 105B) ───────────

@app.post("/api/ask-artha")
def ask_artha(req: AskArthaRequest) -> Dict[str, Any]:
    client = _get_client()
    ov = db.get_overview()
    k = ov["kpis"]
    hits = db.search_money(req.question, limit=10)

    context_blocks: List[str] = [
        f"[0] Live Snapshot ({ov['current_month']}): Monthly Income ₹{k['monthly_income_inr']:,} | Living Spend ₹{k['monthly_spend_inr']:,} | Invested SIP ₹{k['monthly_invested_inr']:,} | Surplus ₹{k['monthly_surplus_inr']:,} ({k['savings_rate_pct']}%) | Active Subs Burn ₹{k['sub_monthly_burn_inr']:,}/mo (₹{k['sub_annual_leak_inr']:,}/yr) | Impulse Saved ₹{k['impulse_saved_inr']:,} | Liquid Savings ₹{k['liquid_savings_inr']:,}."
    ]
    citations: List[Dict[str, Any]] = []
    seen = set()
    for h in hits:
        if h["entity_id"] in seen:
            continue
        seen.add(h["entity_id"])
        idx = len(citations) + 1
        context_blocks.append(f"[{idx}] ({h['entity_type'].upper()}) {h['title']} — {h['subtitle']} | {h['content'][:280]}")
        citations.append({
            "index": idx,
            "entity_type": h["entity_type"],
            "entity_id": h["entity_id"],
            "title": h["title"],
            "subtitle": h["subtitle"],
            "snippet": re.sub(r"<[^>]+>", "", str(h.get("snippet") or h["content"][:140])),
        })
        if len(citations) >= 7:
            break

    # Include top category totals for quantitative questions
    cat_line = ", ".join(f"{c['category']}: ₹{c['amount_inr']:,}" for c in ov["category_totals"][:8])
    context_blocks.append(f"Current month categories: {cat_line}.")

    system_prompt = (
        "You are Artha, a sharp Indian personal-finance copilot grounded strictly in the user's SQLite ledger below. "
        "Cite specific matching records inline as [1], [2], etc. Use exact ₹ amounts from the context. "
        "Be concise, structured, and end with one concrete action step."
    )
    user_prompt = f"Question: {req.question}\n\nFinancial Vault Context:\n" + "\n".join(context_blocks)
    try:
        resp = client.chat.completions(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.25,
            max_tokens=900,
        )
        answer = _extract_chat_text(resp)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ask Artha failed: {_redact_secret(str(exc))}")

    return {
        "answer": answer,
        "citations": citations,
        "retrieval": "sqlite_fts5_bm25",
        "model": CHAT_MODEL,
    }


# ── EMI vs Cash vs SIP Simulator (Deterministic + Sarvam 105B Explanation) ──

@app.post("/api/simulate/explain")
def simulate_explain(req: SimulateExplainRequest) -> Dict[str, Any]:
    sim = _compute_wealth_simulation(
        req.price_inr, req.emi_months, req.emi_interest_pct, req.sip_return_pct, req.horizon_years
    )
    client = _get_client()
    prompt = (
        f"Compare buying '{req.item_name}' for ₹{sim['price_inr']:,} using Cash vs {sim['emi_months']}-mo EMI "
        f"({sim['emi_interest_pct']}% p.a., ₹{sim['emi_monthly_inr']:,}/mo, total interest ₹{sim['emi_interest_paid_inr']:,}) "
        f"vs Skipping & Investing in a {sim['sip_return_pct']}% p.a. SIP over {sim['horizon_years']} years.\n"
        f"- Cash opportunity cost ({sim['horizon_years']}y): ₹{sim['cash_fv_opportunity_cost_inr']:,}\n"
        f"- EMI + invest remaining principal net corpus after {sim['horizon_years']}y: ₹{sim['emi_net_arbitrage_inr']:,}\n"
        f"- Skip & SIP corpus after {sim['horizon_years']}y: ₹{sim['skip_wealth_created_inr']:,}\n"
        "In 3 razor-sharp sentences (no markdown fluff), explain which option wins mathematically and one Indian credit-card/EMI trap to watch out for."
    )
    try:
        resp = client.chat.completions(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": "Concise Indian quantitative wealth advisor. Mention exact ₹ math."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
            max_tokens=360,
        )
        explanation = _extract_chat_text(resp)
    except Exception as exc:
        explanation = (
            f"At {sim['sip_return_pct']}% expected return, paying cash locks up ₹{sim['cash_fv_opportunity_cost_inr']:,} in {sim['horizon_years']}-year value. "
            f"EMI carries ₹{sim['emi_interest_paid_inr']:,} in interest — note: even 'no-cost EMI' in India often adds GST on interest + processing fees. "
            f"({ _redact_secret(str(exc)) })"
        )
    return {"simulation": sim, "explanation": explanation, "model": CHAT_MODEL}


# ── Bank / UPI CSV & Document AI Receipt Importer ────────────────────────────

@app.post("/api/import/statement")
async def import_statement(
    file: UploadFile = File(...),
    commit: bool = Form(True),
) -> Dict[str, Any]:
    raw = await file.read()
    filename = (file.filename or "statement.csv").strip()
    lower = filename.lower()
    if len(raw) > 12 * 1024 * 1024:
        return JSONResponse(status_code=413, content={"error": "File exceeds 12 MB limit."})

    if lower.endswith((".csv", ".txt")):
        text = raw.decode("utf-8", errors="replace")
        rows = db.parse_statement_csv(text)
        imported = []
        if commit and rows:
            for r in rows[:60]:
                created = db.create_expense(
                    label=r["label"],
                    amount_inr=r["amount_inr"],
                    category=r["category"],
                    merchant=r["merchant"],
                    necessity=r["necessity"],
                    expense_date=r["expense_date"],
                    note=f"Imported from {filename}",
                )
                imported.append(created)
        return {
            "kind": "csv_statement",
            "filename": filename,
            "parsed_count": len(rows),
            "imported_count": len(imported),
            "preview": rows[:15],
        }

    # PDF / receipt image -> Document AI hook
    try:
        client = _get_client()
        caps = client.doc_ai.get_capabilities()
        return {
            "kind": "doc_ai_ready",
            "filename": filename,
            "size_bytes": len(raw),
            "message": "Sarvam Document AI (Vision) connected and ready. For instant bulk ledger ingestion, upload a CSV bank/UPI export (HDFC, ICICI, SBI, or generic date/description/amount CSV).",
            "capabilities": _to_plain(caps) if caps else {},
        }
    except Exception as exc:
        return {
            "kind": "doc_ai_fallback",
            "filename": filename,
            "message": f"Document AI unavailable on this tier ({_redact_secret(str(exc))}). Upload a .csv/.txt bank or UPI export instead.",
        }


# ── Mayura Translate + Bulbul TTS (SQLite Cached) ────────────────────────────

@app.post("/api/translate-summary")
def translate_summary(req: TranslateRequest) -> Dict[str, Any]:
    client = _get_client()
    try:
        return _translate_text(client, req.text, req.target_language_code)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Translation failed: {_redact_secret(str(exc))}")


@app.post("/api/tts")
def tts(req: TTSRequest) -> Dict[str, Any]:
    try:
        return _synthesize_with_cache(req.text, req.language_code, req.speaker)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Bulbul TTS failed: {_redact_secret(str(exc))}")


@app.post("/api/report/family-summary")
def family_report(req: FamilyReportRequest) -> Dict[str, Any]:
    client = _get_client()
    ov = db.get_overview()
    k = ov["kpis"]
    over_cats = [b["category"] for b in ov["budgets"] if b["status"] == "over"]
    alert_text = f"Watch {', '.join(over_cats[:2])} which crossed budget." if over_cats else "All major budget categories are on track."
    english = (
        f"Namaste! Here is your {ov['current_month']} ArthaPrism family budget update. "
        f"Total monthly income is ₹{k['monthly_income_inr']:,}, living expenses are ₹{k['monthly_spend_inr']:,}, "
        f"and ₹{k['monthly_invested_inr']:,} went into SIP investments. "
        f"Net surplus is ₹{k['monthly_surplus_inr']:,} ({k['savings_rate_pct']}% savings rate). "
        f"By avoiding impulse buys, we saved ₹{k['impulse_saved_inr']:,}. {alert_text}"
    )
    translated = _translate_text(client, english, req.target_language_code)
    audio = None
    if req.include_audio:
        try:
            audio = _synthesize_with_cache(translated["translated_text"], req.target_language_code, req.speaker)
        except Exception as exc:
            audio = {"error": _redact_secret(str(exc))}

    return {
        "english_summary": english,
        "translation": translated,
        "audio": audio,
    }


# ── Exports (CSV Ledger & Markdown Wealth Report) ────────────────────────────

@app.get("/api/export/csv")
def export_csv() -> PlainTextResponse:
    return PlainTextResponse(
        content=db.export_expenses_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="arthaprism-ledger.csv"'},
    )


@app.get("/api/export/markdown")
def export_markdown() -> PlainTextResponse:
    return PlainTextResponse(
        content=db.export_wealth_markdown(),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="arthaprism-wealth-report.md"'},
    )


# ── Static Frontend Mount (serves /, /styles.css, /app.js, /studio.js) ──────

from invention import router as invention_router
app.include_router(invention_router)

if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8003, reload=False)
