"""Track 03 Signature Invention: Future-Self Monte Carlo Time Machine & Regret Simulator."""

from __future__ import annotations

import os
import random
import re
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sarvamai import SarvamAI

router = APIRouter(prefix="/api/invention", tags=["invention"])


class TimeMachineRequest(BaseModel):
    item: str = Field(default="New Flagship Phone", max_length=160)
    price_inr: float = Field(default=65000, gt=0)
    monthly_income_inr: float = Field(default=95000, gt=0)
    years: int = Field(default=10, ge=1, le=25)
    expected_return_pct: float = Field(default=12.0, ge=2, le=22)


@router.post("/time-machine")
def time_machine(payload: TimeMachineRequest) -> dict[str, Any]:
    """Run 1,000 Monte Carlo compounding paths to simulate the true future cost of a purchase."""
    rng = random.Random(int(payload.price_inr) + payload.years * 31)
    trials = 1000
    mu = payload.expected_return_pct / 100.0
    sigma = 0.14  # realistic equity/SIP annual volatility

    yearly_p10, yearly_p50, yearly_p90 = [], [], []
    paths = [payload.price_inr for _ in range(trials)]

    yearly_p10.append(round(payload.price_inr))
    yearly_p50.append(round(payload.price_inr))
    yearly_p90.append(round(payload.price_inr))

    for _yr in range(1, payload.years + 1):
        for i in range(trials):
            r = max(-0.35, min(0.45, rng.gauss(mu, sigma)))
            paths[i] *= (1.0 + r)
        s = sorted(paths)
        yearly_p10.append(round(s[int(trials * 0.10)]))
        yearly_p50.append(round(s[int(trials * 0.50)]))
        yearly_p90.append(round(s[int(trials * 0.90)]))

    hourly_wage = max(50.0, payload.monthly_income_inr / 160.0)
    life_hours = round(payload.price_inr / hourly_wage, 1)
    freedom_days = round(payload.price_inr / max(100.0, (payload.monthly_income_inr * 0.65) / 30.0), 1)

    return {
        "invention": "Future-Self Monte Carlo Time Machine",
        "trials": trials,
        "item": payload.item,
        "price_inr": payload.price_inr,
        "years": payload.years,
        "life_energy_hours": life_hours,
        "freedom_days_delayed": freedom_days,
        "p10_inr": yearly_p10[-1],
        "p50_inr": yearly_p50[-1],
        "p90_inr": yearly_p90[-1],
        "bands": [
            {"year": y, "p10": yearly_p10[y], "p50": yearly_p50[y], "p90": yearly_p90[y]}
            for y in range(0, payload.years + 1)
        ],
    }


@router.post("/future-letter")
def future_letter(payload: TimeMachineRequest) -> dict[str, Any]:
    sim = time_machine(payload)
    key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not key:
        return {**sim, "letter": "Configure SARVAM_API_KEY to receive a live letter from your future self."}
    try:
        client = SarvamAI(api_subscription_key=key)
        resp = client.chat.completions(
            model="sarvam-105b-conversations",
            messages=[
                {"role": "system", "content": "You are the user's wiser self writing from the future. Write a witty, warm, 4-sentence letter reacting to their urge to spend ₹ on an item, referencing the exact Monte Carlo median future value and life-energy work hours. Plain text only."},
                {"role": "user", "content": f"Item: {payload.item}, Price: ₹{payload.price_inr:,.0f}, Horizon: {payload.years} years, Median future value: ₹{sim['p50_inr']:,.0f}, Work hours: {sim['life_energy_hours']} hrs."},
            ],
            temperature=0.65,
            max_tokens=300,
        )
        letter = re.sub(r"<think>[\s\S]*?</think>", "", str(resp.choices[0].message.content or ""), flags=re.I).strip()
        return {**sim, "letter": letter}
    except Exception as exc:
        return {**sim, "letter": f"Median future value is ₹{sim['p50_inr']:,.0f} ({sim['life_energy_hours']} work hrs).", "error": str(exc)[:140]}
