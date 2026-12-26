"""SQLite WAL / Supabase Postgres persistence layer + FTS search + CSV parser for ArthaPrism v2."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import random
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from dotenv import load_dotenv

load_dotenv()

DB_PATH = Path(__file__).resolve().parent / "arthaprism.db"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))

if USE_POSTGRES:
    import psycopg2
    import psycopg2.extras

CATEGORIES = [
    "Housing",
    "Food & Groceries",
    "Dining & Delivery",
    "Transport",
    "Utilities",
    "Investments & SIP",
    "Subscriptions",
    "Shopping",
    "Electronics",
    "Health & Fitness",
    "Travel & Leisure",
    "Other",
]

DEFAULT_BUDGETS: Dict[str, float] = {
    "Housing": 22000,
    "Food & Groceries": 9000,
    "Dining & Delivery": 4500,
    "Transport": 4500,
    "Utilities": 3500,
    "Investments & SIP": 20000,
    "Subscriptions": 2000,
    "Shopping": 4000,
    "Electronics": 3000,
    "Health & Fitness": 3000,
    "Travel & Leisure": 3500,
    "Other": 2000,
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_str() -> str:
    return date.today().isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def audio_cache_key(text: str, language_code: str, speaker: str) -> str:
    raw = f"{language_code.strip()}|{speaker.strip().lower()}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class _PgConnWrapper:
    """Thin wrapper around psycopg2 connection to match sqlite3.Connection.execute()."""

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def execute(self, sql: str, params: Any = ()) -> Any:
        pg_sql = sql.replace("?", "%s")
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(pg_sql, params if params is not None else ())
        return cur

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def get_conn() -> Iterator[Any]:
    if USE_POSTGRES:
        raw = psycopg2.connect(DATABASE_URL)
        conn = _PgConnWrapper(raw)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    if USE_POSTGRES:
        with get_conn() as conn:
            defaults = {
                "theme": "porcelain",
                "currency": "INR",
                "monthly_savings_goal": "30000",
                "liquid_savings_inr": "245000",
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
            now = utc_now_iso()
            for cat, lim in DEFAULT_BUDGETS.items():
                conn.execute(
                    "INSERT INTO budgets (category, limit_inr, updated_at) VALUES (?, ?, ?) ON CONFLICT (category) DO NOTHING",
                    (cat, lim, now),
                )
            exp_count = conn.execute("SELECT COUNT(*) AS cnt FROM expenses").fetchone()["cnt"]
            if exp_count == 0:
                _seed_data(conn)
                _rebuild_fts(conn)
        return

    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS expenses (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                amount_inr REAL NOT NULL CHECK(amount_inr > 0),
                category TEXT NOT NULL DEFAULT 'Other',
                merchant TEXT DEFAULT '',
                necessity TEXT NOT NULL DEFAULT 'want' CHECK(necessity IN ('need', 'want', 'invest')),
                expense_date TEXT NOT NULL,
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date DESC);
            CREATE INDEX IF NOT EXISTS idx_expenses_cat ON expenses(category);

            CREATE TABLE IF NOT EXISTS income_streams (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                amount_inr REAL NOT NULL CHECK(amount_inr >= 0),
                frequency TEXT NOT NULL DEFAULT 'monthly',
                stream_type TEXT NOT NULL DEFAULT 'salary',
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS savings_goals (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                target_inr REAL NOT NULL CHECK(target_inr > 0),
                saved_inr REAL NOT NULL DEFAULT 0 CHECK(saved_inr >= 0),
                target_date TEXT DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'high' CHECK(priority IN ('critical', 'high', 'medium', 'low')),
                color TEXT DEFAULT '#1D4ED8',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS prism_decisions (
                id TEXT PRIMARY KEY,
                item TEXT NOT NULL,
                price_inr REAL NOT NULL CHECK(price_inr > 0),
                category TEXT NOT NULL DEFAULT 'Electronics',
                merchant TEXT DEFAULT '',
                verdict_action TEXT NOT NULL,
                worth_it_prob REAL NOT NULL DEFAULT 0.5,
                regret_level TEXT NOT NULL DEFAULT 'moderate',
                regret_score REAL NOT NULL DEFAULT 1.5,
                raw_prism_json TEXT DEFAULT '{}',
                advice_json TEXT DEFAULT '{}',
                outcome TEXT NOT NULL DEFAULT 'pending' CHECK(outcome IN ('pending', 'saved', 'deferred', 'bought')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_decisions_created ON prism_decisions(created_at DESC);

            CREATE TABLE IF NOT EXISTS subscriptions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                amount_inr REAL NOT NULL CHECK(amount_inr > 0),
                cycle TEXT NOT NULL DEFAULT 'monthly' CHECK(cycle IN ('monthly', 'quarterly', 'yearly')),
                category TEXT NOT NULL DEFAULT 'Subscriptions',
                next_bill_date TEXT DEFAULT '',
                value_score INTEGER NOT NULL DEFAULT 3 CHECK(value_score BETWEEN 1 AND 5),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'paused', 'cancelled')),
                note TEXT DEFAULT '',
                last_audit_json TEXT DEFAULT '{}',
                last_audited_at TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS budgets (
                category TEXT PRIMARY KEY,
                limit_inr REAL NOT NULL CHECK(limit_inr >= 0),
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audio_cache (
                id TEXT PRIMARY KEY,
                cache_key TEXT UNIQUE NOT NULL,
                language_code TEXT NOT NULL,
                speaker TEXT NOT NULL,
                audio_base64 TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS money_fts USING fts5(
                entity_type UNINDEXED,
                entity_id UNINDEXED,
                title,
                subtitle,
                content,
                meta UNINDEXED,
                tokenize='porter unicode61'
            );
            """
        )

        # Ensure default settings
        defaults = {
            "theme": "porcelain",
            "currency": "INR",
            "monthly_savings_goal": "30000",
            "liquid_savings_inr": "245000",
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        # Seed default budgets
        now = utc_now_iso()
        for cat, lim in DEFAULT_BUDGETS.items():
            conn.execute(
                "INSERT OR IGNORE INTO budgets (category, limit_inr, updated_at) VALUES (?, ?, ?)",
                (cat, lim, now),
            )

        # Seed sample dataset only on first run
        exp_count = conn.execute("SELECT COUNT(*) AS cnt FROM expenses").fetchone()["cnt"]
        if exp_count == 0:
            _seed_data(conn)
            _rebuild_fts(conn)


def _upsert_fts(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: str,
    title: str,
    subtitle: str,
    content: str,
    meta: str = "",
) -> None:
    conn.execute(
        "DELETE FROM money_fts WHERE entity_type = ? AND entity_id = ?",
        (entity_type, entity_id),
    )
    conn.execute(
        "INSERT INTO money_fts (entity_type, entity_id, title, subtitle, content, meta) VALUES (?, ?, ?, ?, ?, ?)",
        (entity_type, entity_id, title, subtitle, content, meta),
    )


def _delete_fts(conn: sqlite3.Connection, entity_type: str, entity_id: str) -> None:
    conn.execute(
        "DELETE FROM money_fts WHERE entity_type = ? AND entity_id = ?",
        (entity_type, entity_id),
    )


def _rebuild_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM money_fts")

    for r in conn.execute("SELECT * FROM expenses"):
        _upsert_fts(
            conn,
            "expense",
            r["id"],
            r["label"],
            f"{r['category']} · {r['merchant'] or 'UPI'} · {r['expense_date']}",
            f"{r['label']} {r['category']} {r['merchant']} {r['necessity']} {r['note']} ₹{round(r['amount_inr'])}",
            json.dumps({"amount_inr": round(r["amount_inr"]), "date": r["expense_date"], "category": r["category"]}),
        )

    for r in conn.execute("SELECT * FROM prism_decisions"):
        advice = {}
        try:
            advice = json.loads(r["advice_json"] or "{}")
        except json.JSONDecodeError:
            pass
        _upsert_fts(
            conn,
            "decision",
            r["id"],
            r["item"],
            f"Prism Verdict: {r['verdict_action']} · Outcome: {r['outcome']}",
            f"{r['item']} {r['category']} {r['merchant']} {r['verdict_action']} {r['outcome']} {r['regret_level']} {advice.get('summary', '')} ₹{round(r['price_inr'])}",
            json.dumps({"price_inr": round(r["price_inr"]), "verdict": r["verdict_action"], "outcome": r["outcome"]}),
        )

    for r in conn.execute("SELECT * FROM subscriptions"):
        _upsert_fts(
            conn,
            "subscription",
            r["id"],
            r["name"],
            f"{r['cycle']} · ₹{round(r['amount_inr'])} · {r['status']}",
            f"{r['name']} {r['category']} {r['cycle']} {r['status']} {r['note']} subscription recurring bill value {r['value_score']}/5",
            json.dumps({"amount_inr": round(r["amount_inr"]), "cycle": r["cycle"], "status": r["status"]}),
        )

    for r in conn.execute("SELECT * FROM savings_goals"):
        _upsert_fts(
            conn,
            "goal",
            r["id"],
            r["name"],
            f"₹{round(r['saved_inr']):,} / ₹{round(r['target_inr']):,} · {r['priority']}",
            f"{r['name']} savings goal target {round(r['target_inr'])} saved {round(r['saved_inr'])} priority {r['priority']} due {r['target_date']}",
            json.dumps({"saved_inr": round(r["saved_inr"]), "target_inr": round(r["target_inr"]), "priority": r["priority"]}),
        )


def _seed_data(conn: sqlite3.Connection) -> None:
    rng = random.Random(202603)
    today = date.today()
    now = utc_now_iso()

    # 1. Income streams
    incomes = [
        ("inc_salary", "Primary Salary (Tech)", 85000, "monthly", "salary", "In-hand credit on 1st of every month"),
        ("inc_side", "Freelance & Dividends", 10000, "monthly", "side", "Quarterly index dividends + weekend advisory avg"),
    ]
    for iid, name, amt, freq, stype, note in incomes:
        conn.execute(
            "INSERT INTO income_streams (id, name, amount_inr, frequency, stream_type, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (iid, name, amt, freq, stype, note, now),
        )

    # 2. Savings goals (4 iconic Indian goals)
    goals = [
        ("goal_emerg", "Emergency Fund (6 mo)", 300000, 185000, (today + timedelta(days=210)).isoformat(), "critical", "#059669"),
        ("goal_japan", "Japan Trip (Tokyo–Kyoto)", 160000, 58000, (today + timedelta(days=340)).isoformat(), "medium", "#1D4ED8"),
        ("goal_macbook", "MacBook Upgrade Fund", 135000, 42000, (today + timedelta(days=260)).isoformat(), "medium", "#7C3AED"),
        ("goal_parents", "Parents Health Buffer", 200000, 112000, (today + timedelta(days=180)).isoformat(), "critical", "#D97706"),
    ]
    for gid, name, tgt, saved, tdate, prio, color in goals:
        conn.execute(
            "INSERT INTO savings_goals (id, name, target_inr, saved_inr, target_date, priority, color, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, name, tgt, saved, tdate, prio, color, now, now),
        )

    # 3. Active subscriptions (6 realistic Indian recurring bills)
    subs = [
        ("sub_netflix", "Netflix Standard", 499, "monthly", "Subscriptions", (today + timedelta(days=9)).isoformat(), 4, "active", "Shared with family; HD streaming"),
        ("sub_spotify", "Spotify Duo", 149, "monthly", "Subscriptions", (today + timedelta(days=14)).isoformat(), 5, "active", "Daily metro commute music"),
        ("sub_prime", "Amazon Prime", 1499, "yearly", "Subscriptions", (today + timedelta(days=112)).isoformat(), 4, "active", "Free delivery + Prime Video"),
        ("sub_icloud", "iCloud+ 200GB", 219, "monthly", "Subscriptions", (today + timedelta(days=4)).isoformat(), 3, "active", "Mostly old photos backup"),
        ("sub_swiggyone", "Swiggy One Lite", 299, "quarterly", "Subscriptions", (today + timedelta(days=22)).isoformat(), 2, "active", "Encourages extra late-night orders"),
        ("sub_cultfit", "Cult.fit Elite Pass", 1199, "monthly", "Health & Fitness", (today + timedelta(days=18)).isoformat(), 2, "active", "Used only 3 times last month"),
    ]
    for sid, name, amt, cycle, cat, nbill, vscore, status, note in subs:
        conn.execute(
            """
            INSERT INTO subscriptions (id, name, amount_inr, cycle, category, next_bill_date, value_score, status, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, name, amt, cycle, cat, nbill, vscore, status, note, now),
        )

    # 4. Past Prism impulse verdicts (5 realistic Indian decisions)
    decisions = [
        (
            "dec_xm5", "Sony WH-1000XM5 Headphones", 24990, "Electronics", "Amazon India",
            "wait_30_days", 0.34, "high", 2.04,
            json.dumps({
                "model": "sarvam-prism",
                "answers": {
                    "buy_worth_it": {"type": "noul", "yes": 0.34, "no": 0.66},
                    "best_action": {"type": "choice", "choice": "wait_30_days", "confidence": 0.56,
                                    "probabilities": {"buy_now": 0.14, "wait_30_days": 0.56, "buy_cheaper_alt": 0.21, "skip_completely": 0.09}},
                    "regret_risk": {"type": "score", "score": 2.04, "top_label": "high", "confidence": 0.51,
                                    "probabilities": {"low": 0.08, "moderate": 0.22, "high": 0.51, "very_high": 0.19}},
                },
            }),
            json.dumps({"summary": "High ticket discretionary audio upgrade. Wait 30 days or compare Sony WH-CH720N at ₹8,990."}),
            "saved",
            (today - timedelta(days=19)).isoformat() + "T10:15:00+00:00",
        ),
        (
            "dec_ssd", "1TB NVMe SSD (Work Laptop)", 6499, "Electronics", "MDComputers",
            "buy_now", 0.86, "low", 0.42,
            json.dumps({
                "model": "sarvam-prism",
                "answers": {
                    "buy_worth_it": {"type": "noul", "yes": 0.86, "no": 0.14},
                    "best_action": {"type": "choice", "choice": "buy_now", "confidence": 0.78,
                                    "probabilities": {"buy_now": 0.78, "wait_30_days": 0.09, "buy_cheaper_alt": 0.11, "skip_completely": 0.02}},
                    "regret_risk": {"type": "score", "score": 0.42, "top_label": "low", "confidence": 0.71,
                                    "probabilities": {"low": 0.71, "moderate": 0.21, "high": 0.06, "very_high": 0.02}},
                },
            }),
            json.dumps({"summary": "Direct productivity bottleneck fix with strong utility-per-rupee and low budget strain."}),
            "bought",
            (today - timedelta(days=14)).isoformat() + "T16:40:00+00:00",
        ),
        (
            "dec_sneakers", "Limited Edition White Sneakers", 11999, "Shopping", "VegNonVeg",
            "skip_completely", 0.19, "very_high", 2.55,
            json.dumps({
                "model": "sarvam-prism",
                "answers": {
                    "buy_worth_it": {"type": "noul", "yes": 0.19, "no": 0.81},
                    "best_action": {"type": "choice", "choice": "skip_completely", "confidence": 0.62,
                                    "probabilities": {"buy_now": 0.05, "wait_30_days": 0.18, "buy_cheaper_alt": 0.15, "skip_completely": 0.62}},
                    "regret_risk": {"type": "score", "score": 2.55, "top_label": "very_high", "confidence": 0.59,
                                    "probabilities": {"low": 0.04, "moderate": 0.11, "high": 0.26, "very_high": 0.59}},
                },
            }),
            json.dumps({"summary": "Flash-drop FOMO spend when you already own two everyday pairs. Invest ₹12,000 into Nifty 50 SIP instead."}),
            "deferred",
            (today - timedelta(days=9)).isoformat() + "T19:05:00+00:00",
        ),
        (
            "dec_airfryer", "Philips 4.2L Digital Air Fryer", 7899, "Shopping", "Croma",
            "buy_cheaper_alt", 0.58, "moderate", 1.18,
            json.dumps({
                "model": "sarvam-prism",
                "answers": {
                    "buy_worth_it": {"type": "noul", "yes": 0.58, "no": 0.42},
                    "best_action": {"type": "choice", "choice": "buy_cheaper_alt", "confidence": 0.49,
                                    "probabilities": {"buy_now": 0.21, "wait_30_days": 0.22, "buy_cheaper_alt": 0.49, "skip_completely": 0.08}},
                    "regret_risk": {"type": "score", "score": 1.18, "top_label": "moderate", "confidence": 0.47,
                                    "probabilities": {"low": 0.24, "moderate": 0.47, "high": 0.21, "very_high": 0.08}},
                },
            }),
            json.dumps({"summary": "Saves Swiggy spend over time — consider Agaro/Inalsa 4.5L around ₹3,999 to halve payback period."}),
            "saved",
            (today - timedelta(days=5)).isoformat() + "T12:20:00+00:00",
        ),
        (
            "dec_dining", "Weekend Tasting Menu (4 friends)", 3800, "Dining & Delivery", "Indiranagar Bistro",
            "wait_30_days", 0.41, "moderate", 1.48,
            json.dumps({
                "model": "sarvam-prism",
                "answers": {
                    "buy_worth_it": {"type": "noul", "yes": 0.41, "no": 0.59},
                    "best_action": {"type": "choice", "choice": "wait_30_days", "confidence": 0.45,
                                    "probabilities": {"buy_now": 0.23, "wait_30_days": 0.45, "buy_cheaper_alt": 0.24, "skip_completely": 0.08}},
                    "regret_risk": {"type": "score", "score": 1.48, "top_label": "moderate", "confidence": 0.43,
                                    "probabilities": {"low": 0.16, "moderate": 0.43, "high": 0.30, "very_high": 0.11}},
                },
            }),
            json.dumps({"summary": "Dining budget already stretched this week. Pick a split-bill casual spot under ₹1,200."}),
            "bought",
            (today - timedelta(days=2)).isoformat() + "T18:10:00+00:00",
        ),
    ]
    for did, item, price, cat, merch, act, wp, rlvl, rscore, raw_j, adv_j, out, cat_ts in decisions:
        conn.execute(
            """
            INSERT INTO prism_decisions
            (id, item, price_inr, category, merchant, verdict_action, worth_it_prob, regret_level, regret_score, raw_prism_json, advice_json, outcome, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (did, item, price, cat, merch, act, wp, rlvl, rscore, raw_j, adv_j, out, cat_ts, cat_ts),
        )

    # 5. 90 days of realistic Indian expenses (~100 entries)
    expense_rows: List[Tuple[str, str, float, str, str, str, str, str]] = []

    def add_exp(day_offset: int, label: str, amt: float, cat: str, merch: str, nec: str, note: str = "") -> None:
        d = (today - timedelta(days=day_offset)).isoformat()
        expense_rows.append((new_id("exp"), label, round(amt), cat, merch, nec, d, note))

    # Monthly recurring items for current month + previous 2 months
    month_offsets = [0, 1, 2]
    for m in month_offsets:
        # Target date near start of each month (clamp >= 0)
        first_of_m = (today.replace(day=1) - timedelta(days=m * 30)).replace(day=1)
        def day_off(target_day: int) -> Optional[int]:
            try:
                cand = first_of_m.replace(day=min(target_day, 28))
            except ValueError:
                return None
            diff = (today - cand).days
            if 0 <= diff <= 89:
                return diff
            return None

        if (o := day_off(2)) is not None:
            add_exp(o, "House Rent (2BHK Share)", 21000, "Housing", "UPI · Landlord", "need", "Monthly rent transfer")
        if (o := day_off(5)) is not None:
            add_exp(o, "Nifty 50 Index SIP", 12000, "Investments & SIP", "Zerodha Coin", "invest", "Auto-debit SIP")
            add_exp(o, "Parag Parikh Flexi Cap SIP", 6000, "Investments & SIP", "Zerodha Coin", "invest", "Long-term equity SIP")
        if (o := day_off(6)) is not None:
            add_exp(o, "JioFiber Broadband (150 Mbps)", 1179, "Utilities", "JioFiber", "need", "Monthly internet bill")
        if (o := day_off(8)) is not None:
            add_exp(o, "Electricity Bill (BESCOM)", 1420 + rng.randint(-180, 290), "Utilities", "Bharat BillPay", "need", "Home electricity")
        if (o := day_off(9)) is not None:
            add_exp(o, "Airtel Postpaid + Jio Mobile", 599, "Utilities", "Airtel Thanks", "need", "Phone recharge")
        if (o := day_off(11)) is not None:
            add_exp(o, "Metro Monthly Smart Card", 1600, "Transport", "Namma Metro", "need", "Office commute pass")
        if (o := day_off(12)) is not None:
            add_exp(o, "Cult.fit Elite Membership", 1199, "Health & Fitness", "Cult.fit", "need", "Monthly gym pass")
        if (o := day_off(14)) is not None:
            add_exp(o, "Netflix Standard Plan", 499, "Subscriptions", "Netflix India", "want", "Recurring OTT")
            add_exp(o, "Spotify Duo & iCloud+", 368, "Subscriptions", "Apple / Spotify", "want", "Music + cloud backup")

    # Scatter 90 days of variable UPI / food / fuel / shopping spends
    grocery_templates = [
        ("UPI Groceries & Veggies", "Blinkit", (680, 1450)),
        ("Fresh Fruits & Dairy", "BigBasket Daily", (420, 980)),
        ("Weekly Kirana Restock", "Zepto", (790, 1650)),
        ("Supermarket Essentials", "DMart Ready", (1100, 2100)),
    ]
    dining_templates = [
        ("Swiggy Dinner Bowl", "Swiggy", (320, 680)),
        ("Zomato Weekend Biryani", "Zomato", (480, 920)),
        ("Filter Coffee & Cold Brew", "Third Wave Coffee", (290, 560)),
        ("Team Lunch (South Indian)", "MTR / Udupi", (380, 740)),
        ("Late-night Pizza Delivery", "Zomato", (590, 1150)),
    ]
    transport_templates = [
        ("Petrol Refill", "IndianOil", (750, 1350)),
        ("Uber Auto / Cab", "Uber India", (180, 490)),
        ("Rapido Airport / Office", "Rapido", (140, 380)),
    ]
    misc_templates = [
        ("Pharmacy & Vitamins", "Apollo Pharmacy", "Health & Fitness", "need", (340, 950)),
        ("Myntra Workwear Tee", "Myntra", "Shopping", "want", (899, 2150)),
        ("Amazon Home Organizer", "Amazon India", "Shopping", "want", (649, 1490)),
        ("Weekend Movie Tickets", "BookMyShow", "Travel & Leisure", "want", (520, 980)),
        ("Outstation Bus / Fuel Split", "RedBus", "Travel & Leisure", "want", (1100, 2400)),
        ("USB-C Hub & Cable", "Amazon India", "Electronics", "need", (899, 1650)),
    ]

    for d in range(0, 90):
        # Groceries every ~4-5 days
        if d % 5 == 1:
            lbl, merch, (lo, hi) = rng.choice(grocery_templates)
            add_exp(d, lbl, rng.randint(lo, hi), "Food & Groceries", merch, "need", "UPI grocery order")
        # Dining ~2-3x per week
        if d % 4 == 0 or (d % 7 == 6 and rng.random() < 0.7):
            lbl, merch, (lo, hi) = rng.choice(dining_templates)
            add_exp(d, lbl, rng.randint(lo, hi), "Dining & Delivery", merch, "want", "Card / UPI food order")
        # Transport every ~6 days
        if d % 6 == 2:
            lbl, merch, (lo, hi) = rng.choice(transport_templates)
            add_exp(d, lbl, rng.randint(lo, hi), "Transport", merch, "need", "Commute expense")
        # Misc shopping / health / leisure every ~9 days
        if d % 9 == 3:
            lbl, merch, cat, nec, (lo, hi) = rng.choice(misc_templates)
            add_exp(d, lbl, rng.randint(lo, hi), cat, merch, nec, "Discretionary spend")

    # Add a clear current-month high-ticket dining spike so budget alerts show immediately
    add_exp(2, "Weekend Tasting Menu", 3800, "Dining & Delivery", "Indiranagar Bistro", "want", "Logged from Prism decision")
    add_exp(14, "1TB NVMe SSD Upgrade", 6499, "Electronics", "MDComputers", "need", "Logged from Prism decision")

    for eid, lbl, amt, cat, merch, nec, edate, note in expense_rows:
        conn.execute(
            """
            INSERT INTO expenses (id, label, amount_inr, category, merchant, necessity, expense_date, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, lbl, amt, cat, merch, nec, edate, note, now),
        )


# ---------------------------------------------------------------------------
# Settings Helpers
# ---------------------------------------------------------------------------

def get_settings() -> Dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def update_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            if v is None:
                continue
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(k), str(v)),
            )
    return get_settings()


# ---------------------------------------------------------------------------
# Expenses CRUD
# ---------------------------------------------------------------------------

def list_expenses(
    category: Optional[str] = None,
    necessity: Optional[str] = None,
    month: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 300,
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if category and category != "all":
        clauses.append("category = ?")
        params.append(category)
    if necessity and necessity != "all":
        clauses.append("necessity = ?")
        params.append(necessity)
    if month and re.match(r"^\d{4}-\d{2}$", month):
        clauses.append("expense_date LIKE ?")
        params.append(f"{month}-%")
    if search:
        like = f"%{search.strip()}%"
        op = "ILIKE" if USE_POSTGRES else "LIKE"
        clauses.append(f"(label {op} ? OR merchant {op} ? OR note {op} ? OR category {op} ?)")
        params.extend([like, like, like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM expenses {where} ORDER BY expense_date DESC, created_at DESC LIMIT ?"
    params.append(min(max(limit, 1), 1000))
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def create_expense(
    label: str,
    amount_inr: float,
    category: str = "Other",
    merchant: str = "",
    necessity: str = "want",
    expense_date: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    eid = new_id("exp")
    nec = necessity if necessity in ("need", "want", "invest") else "want"
    edate = expense_date if (expense_date and re.match(r"^\d{4}-\d{2}-\d{2}$", expense_date)) else today_str()
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO expenses (id, label, amount_inr, category, merchant, necessity, expense_date, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, label.strip(), round(float(amount_inr), 2), category.strip() or "Other", merchant.strip(), nec, edate, note.strip(), now),
        )
        _upsert_fts(
            conn,
            "expense",
            eid,
            label.strip(),
            f"{category} · {merchant or 'UPI'} · {edate}",
            f"{label} {category} {merchant} {nec} {note} ₹{round(amount_inr)}",
            json.dumps({"amount_inr": round(amount_inr), "date": edate, "category": category}),
        )
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (eid,)).fetchone()
    return dict(row)


def update_expense(eid: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"label", "amount_inr", "category", "merchant", "necessity", "expense_date", "note"}
    sets = []
    params: List[Any] = []
    for k, v in patch.items():
        if k not in allowed or v is None:
            continue
        if k == "necessity" and v not in ("need", "want", "invest"):
            continue
        sets.append(f"{k} = ?")
        params.append(v)
    if not sets:
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id = ?", (eid,)).fetchone()
            return dict(row) if row else None
    params.append(eid)
    with get_conn() as conn:
        conn.execute(f"UPDATE expenses SET {', '.join(sets)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (eid,)).fetchone()
        if not row:
            return None
        _upsert_fts(
            conn,
            "expense",
            eid,
            row["label"],
            f"{row['category']} · {row['merchant'] or 'UPI'} · {row['expense_date']}",
            f"{row['label']} {row['category']} {row['merchant']} {row['necessity']} {row['note']} ₹{round(row['amount_inr'])}",
            json.dumps({"amount_inr": round(row["amount_inr"]), "date": row["expense_date"], "category": row["category"]}),
        )
    return dict(row)


def delete_expense(eid: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM expenses WHERE id = ?", (eid,))
        _delete_fts(conn, "expense", eid)
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Income Streams CRUD
# ---------------------------------------------------------------------------

def list_income_streams() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM income_streams ORDER BY amount_inr DESC").fetchall()]


def create_income_stream(name: str, amount_inr: float, frequency: str = "monthly", stream_type: str = "salary", note: str = "") -> Dict[str, Any]:
    iid = new_id("inc")
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO income_streams (id, name, amount_inr, frequency, stream_type, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (iid, name.strip(), round(float(amount_inr), 2), frequency, stream_type, note.strip(), now),
        )
        return dict(conn.execute("SELECT * FROM income_streams WHERE id = ?", (iid,)).fetchone())


def delete_income_stream(iid: str) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM income_streams WHERE id = ?", (iid,)).rowcount > 0


def get_monthly_income(conn: Optional[sqlite3.Connection] = None) -> float:
    def _calc(c: sqlite3.Connection) -> float:
        total = 0.0
        for r in c.execute("SELECT amount_inr, frequency FROM income_streams"):
            amt = float(r["amount_inr"])
            freq = r["frequency"]
            if freq == "yearly":
                total += amt / 12.0
            elif freq == "quarterly":
                total += amt / 3.0
            elif freq == "weekly":
                total += amt * 4.33
            else:
                total += amt
        return round(total, 2)

    if conn is not None:
        return _calc(conn)
    with get_conn() as c:
        return _calc(c)


# ---------------------------------------------------------------------------
# Savings Goals CRUD
# ---------------------------------------------------------------------------

def list_goals() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM savings_goals ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, target_date ASC").fetchall()]


def create_goal(
    name: str,
    target_inr: float,
    saved_inr: float = 0,
    target_date: str = "",
    priority: str = "high",
    color: str = "#1D4ED8",
) -> Dict[str, Any]:
    gid = new_id("goal")
    prio = priority if priority in ("critical", "high", "medium", "low") else "high"
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO savings_goals (id, name, target_inr, saved_inr, target_date, priority, color, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, name.strip(), round(float(target_inr), 2), round(max(0.0, float(saved_inr)), 2), target_date, prio, color, now, now),
        )
        row = conn.execute("SELECT * FROM savings_goals WHERE id = ?", (gid,)).fetchone()
        _upsert_fts(
            conn, "goal", gid, row["name"],
            f"₹{round(row['saved_inr']):,} / ₹{round(row['target_inr']):,} · {prio}",
            f"{row['name']} savings goal target {round(row['target_inr'])} saved {round(row['saved_inr'])} priority {prio} due {target_date}",
            json.dumps({"saved_inr": round(row["saved_inr"]), "target_inr": round(row["target_inr"]), "priority": prio}),
        )
        return dict(row)


def update_goal(gid: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"name", "target_inr", "saved_inr", "target_date", "priority", "color"}
    sets = ["updated_at = ?"]
    params: List[Any] = [utc_now_iso()]
    for k, v in patch.items():
        if k not in allowed or v is None:
            continue
        if k == "priority" and v not in ("critical", "high", "medium", "low"):
            continue
        sets.append(f"{k} = ?")
        params.append(v)
    params.append(gid)
    with get_conn() as conn:
        conn.execute(f"UPDATE savings_goals SET {', '.join(sets)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM savings_goals WHERE id = ?", (gid,)).fetchone()
        if not row:
            return None
        _upsert_fts(
            conn, "goal", gid, row["name"],
            f"₹{round(row['saved_inr']):,} / ₹{round(row['target_inr']):,} · {row['priority']}",
            f"{row['name']} savings goal target {round(row['target_inr'])} saved {round(row['saved_inr'])} priority {row['priority']} due {row['target_date']}",
            json.dumps({"saved_inr": round(row["saved_inr"]), "target_inr": round(row["target_inr"]), "priority": row["priority"]}),
        )
        return dict(row)


def delete_goal(gid: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM savings_goals WHERE id = ?", (gid,))
        _delete_fts(conn, "goal", gid)
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Budgets CRUD
# ---------------------------------------------------------------------------

def list_budgets() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM budgets ORDER BY limit_inr DESC").fetchall()]


def upsert_budget(category: str, limit_inr: float) -> Dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO budgets (category, limit_inr, updated_at) VALUES (?, ?, ?) ON CONFLICT(category) DO UPDATE SET limit_inr = excluded.limit_inr, updated_at = excluded.updated_at",
            (category.strip(), round(max(0.0, float(limit_inr)), 2), now),
        )
        row = conn.execute("SELECT * FROM budgets WHERE category = ?", (category.strip(),)).fetchone()
        return dict(row)


# ---------------------------------------------------------------------------
# Subscriptions CRUD
# ---------------------------------------------------------------------------

def _monthly_equiv(amount: float, cycle: str) -> float:
    if cycle == "yearly":
        return amount / 12.0
    if cycle == "quarterly":
        return amount / 3.0
    return amount


def _serialize_sub(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["monthly_equiv_inr"] = round(_monthly_equiv(float(d["amount_inr"]), d["cycle"]))
    d["annual_cost_inr"] = round(d["monthly_equiv_inr"] * 12)
    try:
        d["last_audit"] = json.loads(d.get("last_audit_json") or "{}")
    except json.JSONDecodeError:
        d["last_audit"] = {}
    return d


def list_subscriptions() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM subscriptions ORDER BY status ASC, amount_inr DESC").fetchall()
    return [_serialize_sub(r) for r in rows]


def get_subscription(sid: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sid,)).fetchone()
    return _serialize_sub(row) if row else None


def create_subscription(
    name: str,
    amount_inr: float,
    cycle: str = "monthly",
    category: str = "Subscriptions",
    next_bill_date: str = "",
    value_score: int = 3,
    note: str = "",
) -> Dict[str, Any]:
    sid = new_id("sub")
    cyc = cycle if cycle in ("monthly", "quarterly", "yearly") else "monthly"
    vs = max(1, min(5, int(value_score)))
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO subscriptions (id, name, amount_inr, cycle, category, next_bill_date, value_score, status, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (sid, name.strip(), round(float(amount_inr), 2), cyc, category.strip() or "Subscriptions", next_bill_date, vs, note.strip(), now),
        )
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sid,)).fetchone()
        _upsert_fts(
            conn, "subscription", sid, row["name"],
            f"{cyc} · ₹{round(row['amount_inr'])} · active",
            f"{row['name']} {category} {cyc} active {note} subscription recurring bill value {vs}/5",
            json.dumps({"amount_inr": round(row["amount_inr"]), "cycle": cyc, "status": "active"}),
        )
        return _serialize_sub(row)


def update_subscription(sid: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"name", "amount_inr", "cycle", "category", "next_bill_date", "value_score", "status", "note", "last_audit_json", "last_audited_at"}
    sets = []
    params: List[Any] = []
    for k, v in patch.items():
        if k not in allowed or v is None:
            continue
        if k == "cycle" and v not in ("monthly", "quarterly", "yearly"):
            continue
        if k == "status" and v not in ("active", "paused", "cancelled"):
            continue
        if k == "value_score":
            v = max(1, min(5, int(v)))
        sets.append(f"{k} = ?")
        params.append(v)
    if not sets:
        return get_subscription(sid)
    params.append(sid)
    with get_conn() as conn:
        conn.execute(f"UPDATE subscriptions SET {', '.join(sets)} WHERE id = ?", params)
        row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sid,)).fetchone()
        if not row:
            return None
        _upsert_fts(
            conn, "subscription", sid, row["name"],
            f"{row['cycle']} · ₹{round(row['amount_inr'])} · {row['status']}",
            f"{row['name']} {row['category']} {row['cycle']} {row['status']} {row['note']} subscription recurring bill value {row['value_score']}/5",
            json.dumps({"amount_inr": round(row["amount_inr"]), "cycle": row["cycle"], "status": row["status"]}),
        )
        return _serialize_sub(row)


def delete_subscription(sid: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM subscriptions WHERE id = ?", (sid,))
        _delete_fts(conn, "subscription", sid)
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Prism Decisions CRUD
# ---------------------------------------------------------------------------

def _serialize_decision(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["raw_prism"] = json.loads(d.get("raw_prism_json") or "{}")
    except json.JSONDecodeError:
        d["raw_prism"] = {}
    try:
        d["advice"] = json.loads(d.get("advice_json") or "{}")
    except json.JSONDecodeError:
        d["advice"] = {}
    return d


def list_decisions(limit: int = 50) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM prism_decisions ORDER BY created_at DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        ).fetchall()
    return [_serialize_decision(r) for r in rows]


def create_decision(
    item: str,
    price_inr: float,
    category: str,
    merchant: str,
    verdict_action: str,
    worth_it_prob: float,
    regret_level: str,
    regret_score: float,
    raw_prism: Dict[str, Any],
    advice: Dict[str, Any],
    outcome: str = "pending",
) -> Dict[str, Any]:
    did = new_id("dec")
    now = utc_now_iso()
    out = outcome if outcome in ("pending", "saved", "deferred", "bought") else "pending"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO prism_decisions
            (id, item, price_inr, category, merchant, verdict_action, worth_it_prob, regret_level, regret_score, raw_prism_json, advice_json, outcome, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                did, item.strip(), round(float(price_inr), 2), category.strip() or "Other",
                merchant.strip(), verdict_action, round(float(worth_it_prob), 4),
                regret_level, round(float(regret_score), 2),
                json.dumps(raw_prism), json.dumps(advice), out, now, now,
            ),
        )
        _upsert_fts(
            conn, "decision", did, item.strip(),
            f"Prism Verdict: {verdict_action} · Outcome: {out}",
            f"{item} {category} {merchant} {verdict_action} {out} {regret_level} {advice.get('summary', '')} ₹{round(price_inr)}",
            json.dumps({"price_inr": round(price_inr), "verdict": verdict_action, "outcome": out}),
        )
        row = conn.execute("SELECT * FROM prism_decisions WHERE id = ?", (did,)).fetchone()
    return _serialize_decision(row)


def update_decision_outcome(did: str, outcome: str, log_expense_if_bought: bool = False) -> Optional[Dict[str, Any]]:
    if outcome not in ("pending", "saved", "deferred", "bought"):
        return None
    now = utc_now_iso()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM prism_decisions WHERE id = ?", (did,)).fetchone()
        if not row:
            return None
        prev_outcome = row["outcome"]
        conn.execute(
            "UPDATE prism_decisions SET outcome = ?, updated_at = ? WHERE id = ?",
            (outcome, now, did),
        )
        updated = conn.execute("SELECT * FROM prism_decisions WHERE id = ?", (did,)).fetchone()
        advice = {}
        try:
            advice = json.loads(updated["advice_json"] or "{}")
        except json.JSONDecodeError:
            pass
        _upsert_fts(
            conn, "decision", did, updated["item"],
            f"Prism Verdict: {updated['verdict_action']} · Outcome: {outcome}",
            f"{updated['item']} {updated['category']} {updated['merchant']} {updated['verdict_action']} {outcome} {updated['regret_level']} {advice.get('summary', '')} ₹{round(updated['price_inr'])}",
            json.dumps({"price_inr": round(updated["price_inr"]), "verdict": updated["verdict_action"], "outcome": outcome}),
        )
        result = _serialize_decision(updated)

    if log_expense_if_bought and outcome == "bought" and prev_outcome != "bought":
        create_expense(
            label=result["item"],
            amount_inr=result["price_inr"],
            category=result["category"],
            merchant=result.get("merchant") or "Prism Decision",
            necessity="want",
            note="Committed from ArthaPrism Impulse Engine",
        )
    return result


def delete_decision(did: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM prism_decisions WHERE id = ?", (did,))
        _delete_fts(conn, "decision", did)
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Audio Cache (Bulbul TTS)
# ---------------------------------------------------------------------------

def get_cached_audio(text: str, language_code: str, speaker: str) -> Optional[str]:
    key = audio_cache_key(text, language_code, speaker)
    with get_conn() as conn:
        row = conn.execute("SELECT audio_base64 FROM audio_cache WHERE cache_key = ?", (key,)).fetchone()
    return row["audio_base64"] if row else None


def put_cached_audio(text: str, language_code: str, speaker: str, audio_base64: str) -> None:
    key = audio_cache_key(text, language_code, speaker)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO audio_cache (id, cache_key, language_code, speaker, audio_base64, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET audio_base64 = excluded.audio_base64
            """,
            (new_id("aud"), key, language_code, speaker.lower(), audio_base64, utc_now_iso()),
        )


# ---------------------------------------------------------------------------
# FTS5 Search (Command Palette + Ask Artha RAG)
# ---------------------------------------------------------------------------

def _fts_sanitize_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9\u0900-\u0D7F]+", raw or "")
    cleaned = [f'"{t}"*' for t in tokens[:8] if len(t) >= 2]
    return " OR ".join(cleaned)


def search_money(query: str, limit: int = 16) -> List[Dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    results: List[Dict[str, Any]] = []
    lim = min(max(limit, 1), 40)
    with get_conn() as conn:
        if USE_POSTGRES:
            try:
                rows = conn.execute(
                    """
                    SELECT entity_type, entity_id, title, subtitle,
                           ts_headline('english', content, websearch_to_tsquery('english', ?),
                                       'StartSel=<mark>, StopSel=</mark>, MaxWords=18, MinWords=5') AS snippet,
                           content, meta,
                           ts_rank(search_tsv, websearch_to_tsquery('english', ?)) AS rank
                    FROM money_fts
                    WHERE search_tsv @@ websearch_to_tsquery('english', ?)
                    ORDER BY rank DESC
                    LIMIT ?
                    """,
                    (q, q, q, lim),
                ).fetchall()
                for r in rows:
                    try:
                        meta = json.loads(r["meta"] or "{}")
                    except json.JSONDecodeError:
                        meta = {}
                    results.append({
                        "entity_type": r["entity_type"],
                        "entity_id": r["entity_id"],
                        "title": r["title"],
                        "subtitle": r["subtitle"],
                        "snippet": r["snippet"],
                        "content": r["content"],
                        "meta": meta,
                    })
            except Exception:
                pass
        else:
            match_expr = _fts_sanitize_query(q)
            if match_expr:
                try:
                    rows = conn.execute(
                        """
                        SELECT entity_type, entity_id, title, subtitle,
                               snippet(money_fts, 4, '<mark>', '</mark>', '…', 18) AS snippet,
                               content, meta, bm25(money_fts) AS rank
                        FROM money_fts
                        WHERE money_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (match_expr, lim),
                    ).fetchall()
                    for r in rows:
                        try:
                            meta = json.loads(r["meta"] or "{}")
                        except json.JSONDecodeError:
                            meta = {}
                        results.append({
                            "entity_type": r["entity_type"],
                            "entity_id": r["entity_id"],
                            "title": r["title"],
                            "subtitle": r["subtitle"],
                            "snippet": r["snippet"],
                            "content": r["content"],
                            "meta": meta,
                        })
                except sqlite3.OperationalError:
                    pass

        if not results:
            like = f"%{q}%"
            op = "ILIKE" if USE_POSTGRES else "LIKE"
            rows = conn.execute(
                f"""
                SELECT entity_type, entity_id, title, subtitle, content, meta
                FROM money_fts
                WHERE title {op} ? OR subtitle {op} ? OR content {op} ?
                LIMIT ?
                """,
                (like, like, like, lim),
            ).fetchall()
            for r in rows:
                try:
                    meta = json.loads(r["meta"] or "{}")
                except json.JSONDecodeError:
                    meta = {}
                results.append({
                    "entity_type": r["entity_type"],
                    "entity_id": r["entity_id"],
                    "title": r["title"],
                    "subtitle": r["subtitle"],
                    "snippet": r["content"][:160],
                    "content": r["content"],
                    "meta": meta,
                })
    return results


# ---------------------------------------------------------------------------
# Overview & Analytics
# ---------------------------------------------------------------------------

def get_overview() -> Dict[str, Any]:
    cur_month = date.today().strftime("%Y-%m")
    with get_conn() as conn:
        settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
        monthly_income = get_monthly_income(conn)
        incomes = [dict(r) for r in conn.execute("SELECT * FROM income_streams ORDER BY amount_inr DESC")]
        goals = [dict(r) for r in conn.execute("SELECT * FROM savings_goals ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, target_date ASC")]
        budgets_rows = [dict(r) for r in conn.execute("SELECT * FROM budgets ORDER BY limit_inr DESC")]
        subs_rows = [_serialize_sub(r) for r in conn.execute("SELECT * FROM subscriptions ORDER BY status ASC, amount_inr DESC")]
        decisions_rows = [_serialize_decision(r) for r in conn.execute("SELECT * FROM prism_decisions ORDER BY created_at DESC LIMIT 30")]
        month_expenses = [dict(r) for r in conn.execute("SELECT * FROM expenses WHERE expense_date LIKE ? ORDER BY expense_date DESC, created_at DESC", (f"{cur_month}-%",))]
        all_expense_count = conn.execute("SELECT COUNT(*) AS cnt FROM expenses").fetchone()["cnt"]
        all_months = [r["ym"] for r in conn.execute("SELECT DISTINCT substr(expense_date, 1, 7) AS ym FROM expenses ORDER BY ym DESC").fetchall()]

        # Spend by category (current month)
        cat_totals: Dict[str, float] = {}
        nec_totals: Dict[str, float] = {"need": 0.0, "want": 0.0, "invest": 0.0}
        for e in month_expenses:
            amt = float(e["amount_inr"])
            cat_totals[e["category"]] = cat_totals.get(e["category"], 0.0) + amt
            nec_totals[e["necessity"]] = nec_totals.get(e["necessity"], 0.0) + amt

        # True outflow (excludes Investments & SIP so SIP counts toward savings)
        total_outflow = sum(v for k, v in nec_totals.items() if k != "invest")
        total_invested = nec_totals["invest"]
        total_all_logged = total_outflow + total_invested
        surplus = monthly_income - total_outflow
        savings_rate = (surplus / monthly_income * 100.0) if monthly_income > 0 else 0.0

        # Active subscriptions burn
        active_subs = [s for s in subs_rows if s["status"] == "active"]
        sub_monthly_burn = sum(s["monthly_equiv_inr"] for s in active_subs)
        sub_annual_leak = sum(s["annual_cost_inr"] for s in active_subs)

        # Impulse saved (saved + deferred decisions)
        impulse_saved_rows = conn.execute("SELECT price_inr FROM prism_decisions WHERE outcome IN ('saved', 'deferred')").fetchall()
        impulse_saved_inr = sum(float(r["price_inr"]) for r in impulse_saved_rows)
        impulse_saved_count = len(impulse_saved_rows)

        # Budget progress
        budgets_progress = []
        for b in budgets_rows:
            cat = b["category"]
            lim = float(b["limit_inr"])
            spent = round(cat_totals.get(cat, 0.0))
            pct = round((spent / lim * 100.0), 1) if lim > 0 else 0.0
            status = "ok"
            if cat != "Investments & SIP":
                if pct > 100:
                    status = "over"
                elif pct >= 80:
                    status = "warn"
            else:
                status = "ok" if pct >= 80 else "warn"
            budgets_progress.append({
                "category": cat,
                "limit_inr": round(lim),
                "spent_inr": spent,
                "remaining_inr": round(lim - spent),
                "pct": pct,
                "status": status,
            })

        total_goal_saved = sum(float(g["saved_inr"]) for g in goals)
        total_goal_target = sum(float(g["target_inr"]) for g in goals)

    return {
        "current_month": cur_month,
        "available_months": all_months,
        "settings": settings,
        "kpis": {
            "monthly_income_inr": round(monthly_income),
            "monthly_spend_inr": round(total_outflow),
            "monthly_invested_inr": round(total_invested),
            "monthly_total_logged_inr": round(total_all_logged),
            "monthly_surplus_inr": round(surplus),
            "savings_rate_pct": round(savings_rate, 1),
            "liquid_savings_inr": round(float(settings.get("liquid_savings_inr", 245000))),
            "monthly_savings_goal_inr": round(float(settings.get("monthly_savings_goal", 30000))),
            "impulse_saved_inr": round(impulse_saved_inr),
            "impulse_saved_count": impulse_saved_count,
            "sub_monthly_burn_inr": round(sub_monthly_burn),
            "sub_annual_leak_inr": round(sub_annual_leak),
            "active_sub_count": len(active_subs),
            "total_expenses_count": all_expense_count,
            "goals_saved_inr": round(total_goal_saved),
            "goals_target_inr": round(total_goal_target),
            "goals_pct": round((total_goal_saved / total_goal_target * 100.0), 1) if total_goal_target > 0 else 0.0,
        },
        "necessity_split": {k: round(v) for k, v in nec_totals.items()},
        "category_totals": [{"category": k, "amount_inr": round(v)} for k, v in sorted(cat_totals.items(), key=lambda x: x[1], reverse=True)],
        "income_streams": incomes,
        "goals": goals,
        "budgets": budgets_progress,
        "subscriptions": subs_rows,
        "decisions": decisions_rows,
        "recent_expenses": month_expenses[:40],
        "categories": CATEGORIES,
    }


def get_analytics() -> Dict[str, Any]:
    today = date.today()
    with get_conn() as conn:
        monthly_income = get_monthly_income(conn)
        rows = [dict(r) for r in conn.execute("SELECT amount_inr, category, necessity, expense_date FROM expenses ORDER BY expense_date ASC")]
        decisions = [dict(r) for r in conn.execute("SELECT price_inr, verdict_action, outcome, regret_level FROM prism_decisions")]

    # Monthly income vs spend (last 4 months present, at least 3)
    by_month: Dict[str, Dict[str, float]] = {}
    for r in rows:
        ym = r["expense_date"][:7]
        bucket = by_month.setdefault(ym, {"spend": 0.0, "invest": 0.0})
        if r["necessity"] == "invest":
            bucket["invest"] += float(r["amount_inr"])
        else:
            bucket["spend"] += float(r["amount_inr"])

    monthly_series = []
    for ym in sorted(by_month.keys())[-6:]:
        dt = datetime.strptime(ym + "-01", "%Y-%m-%d")
        spend = round(by_month[ym]["spend"])
        invest = round(by_month[ym]["invest"])
        monthly_series.append({
            "month": ym,
            "label": dt.strftime("%b %y"),
            "income_inr": round(monthly_income),
            "spend_inr": spend,
            "invest_inr": invest,
            "surplus_inr": round(monthly_income - spend),
        })

    # Category totals across all 90 days
    cat_map: Dict[str, float] = {}
    for r in rows:
        if r["necessity"] != "invest":
            cat_map[r["category"]] = cat_map.get(r["category"], 0.0) + float(r["amount_inr"])
    category_breakdown = [{"category": k, "amount_inr": round(v)} for k, v in sorted(cat_map.items(), key=lambda x: x[1], reverse=True)]

    # 16-week daily spend discipline heatmap (112 days ending today)
    daily_want: Dict[str, float] = {}
    daily_total: Dict[str, float] = {}
    for r in rows:
        d = r["expense_date"]
        if r["necessity"] != "invest":
            daily_total[d] = daily_total.get(d, 0.0) + float(r["amount_inr"])
        if r["necessity"] == "want":
            daily_want[d] = daily_want.get(d, 0.0) + float(r["amount_inr"])

    start_heat = today - timedelta(days=111)
    heatmap = []
    no_spend_days = 0
    for i in range(112):
        cur = (start_heat + timedelta(days=i)).isoformat()
        want_amt = round(daily_want.get(cur, 0.0))
        tot_amt = round(daily_total.get(cur, 0.0))
        if want_amt == 0:
            level = 0  # disciplined zero-want day
            if cur >= (today - timedelta(days=89)).isoformat():
                no_spend_days += 1
        elif want_amt < 600:
            level = 1
        elif want_amt < 1500:
            level = 2
        elif want_amt < 3000:
            level = 3
        else:
            level = 4
        heatmap.append({
            "date": cur,
            "total_inr": tot_amt,
            "want_inr": want_amt,
            "level": level,
        })

    # Prism outcomes breakdown
    outcome_summary = {"saved": 0, "deferred": 0, "bought": 0, "pending": 0}
    outcome_inr = {"saved": 0.0, "deferred": 0.0, "bought": 0.0, "pending": 0.0}
    for d in decisions:
        o = d["outcome"]
        if o in outcome_summary:
            outcome_summary[o] += 1
            outcome_inr[o] += float(d["price_inr"])

    return {
        "monthly_series": monthly_series,
        "category_breakdown": category_breakdown,
        "heatmap": heatmap,
        "no_want_days_90d": no_spend_days,
        "decision_outcomes": {
            "counts": outcome_summary,
            "inr": {k: round(v) for k, v in outcome_inr.items()},
            "total_saved_inr": round(outcome_inr["saved"] + outcome_inr["deferred"]),
        },
        "total_transactions": len(rows),
    }


# ---------------------------------------------------------------------------
# CSV / Bank Statement Parser
# ---------------------------------------------------------------------------

def _guess_category_and_necessity(desc: str) -> Tuple[str, str]:
    low = desc.lower()
    rules = [
        (("swiggy", "zomato", "starbucks", "coffee", "cafe", "bistro", "restaurant", "dominos", "kfc", "pizza"), "Dining & Delivery", "want"),
        (("blinkit", "zepto", "bigbasket", "instamart", "dmart", "kirana", "grocery", "groceries", "supermarket", "milk", "dairy"), "Food & Groceries", "need"),
        (("zerodha", "groww", "kuvera", "sip", "mutual fund", "nifty", "ppf", "nps", "elss", "etf"), "Investments & SIP", "invest"),
        (("rent", "landlord", "nobroker", "society", "maintenance", "pg "), "Housing", "need"),
        (("netflix", "spotify", "prime", "hotstar", "icloud", "youtube", "chatgpt", "openai", "subscription", "notion"), "Subscriptions", "want"),
        (("bescom", "electricity", "jiofiber", "airtel", "broadband", "billpay", "water bill", "gas bill", "recharge"), "Utilities", "need"),
        (("uber", "ola", "rapido", "metro", "petrol", "fuel", "indianoil", "hpcl", "bpcl", "fastag"), "Transport", "need"),
        (("cult.fit", "gym", "pharmacy", "apollo", "1mg", "medplus", "doctor", "hospital", "health"), "Health & Fitness", "need"),
        (("amazon", "flipkart", "myntra", "ajio", "zudio", "nykaa", "croma", "reliance digital"), "Shopping", "want"),
        (("makemytrip", "indigo", "irctc", "redbus", "bookmyshow", "hotel", "flight"), "Travel & Leisure", "want"),
    ]
    for keywords, cat, nec in rules:
        if any(kw in low for kw in keywords):
            return cat, nec
    return "Other", "want"


def parse_statement_csv(text: str) -> List[Dict[str, Any]]:
    cleaned = (text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return []

    sample_lines = cleaned.splitlines()[:10]
    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        return []

    fields_low = {f.strip().lower(): f for f in reader.fieldnames if f}

    def pick_col(*candidates: str) -> Optional[str]:
        for cand in candidates:
            for fl, orig in fields_low.items():
                if cand in fl:
                    return orig
        return None

    date_col = pick_col("date", "txn date", "value dt")
    desc_col = pick_col("description", "narration", "merchant", "particular", "label", "item", "name", "details")
    amt_col = pick_col("amount", "debit", "withdrawal", "inr", "spent")
    cat_col = pick_col("category", "type")

    parsed: List[Dict[str, Any]] = []
    for row in reader:
        if len(parsed) >= 120:
            break
        raw_desc = str(row.get(desc_col, "") if desc_col else "").strip()
        if not raw_desc:
            raw_desc = " ".join(str(v).strip() for v in row.values() if v)[:60]
        raw_amt = str(row.get(amt_col, "") if amt_col else "").strip()
        # Clean currency symbols & commas
        amt_str = re.sub(r"[₹,INR\s]", "", raw_amt, flags=re.IGNORECASE)
        amt_str = amt_str.replace("(", "-").replace(")", "")
        if amt_str.lower().endswith("dr"):
            amt_str = amt_str[:-2]
        elif amt_str.lower().endswith("cr"):
            continue  # skip credits
        try:
            amt_val = abs(float(amt_str))
        except ValueError:
            continue
        if amt_val <= 0:
            continue

        # Date normalization
        raw_date = str(row.get(date_col, "") if date_col else "").strip()
        iso_date = today_str()
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d %b %Y"):
            try:
                iso_date = datetime.strptime(raw_date[:10] if fmt != "%d %b %Y" else raw_date, fmt).strftime("%Y-%m-%d")
                break
            except ValueError:
                pass

        guessed_cat, guessed_nec = _guess_category_and_necessity(raw_desc)
        explicit_cat = str(row.get(cat_col, "") if cat_col else "").strip()
        final_cat = explicit_cat if explicit_cat in CATEGORIES else guessed_cat
        parsed.append({
            "label": raw_desc[:90],
            "amount_inr": round(amt_val, 2),
            "category": final_cat,
            "merchant": raw_desc.split("-")[0].strip()[:40],
            "necessity": guessed_nec,
            "expense_date": iso_date,
        })
    return parsed


# ---------------------------------------------------------------------------
# Exports (CSV Ledger & Markdown Wealth Report)
# ---------------------------------------------------------------------------

def export_expenses_csv() -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "date", "label", "merchant", "category", "necessity", "amount_inr", "note"])
    with get_conn() as conn:
        for r in conn.execute("SELECT * FROM expenses ORDER BY expense_date DESC, created_at DESC"):
            writer.writerow([
                r["id"], r["expense_date"], r["label"], r["merchant"],
                r["category"], r["necessity"], round(r["amount_inr"], 2), r["note"],
            ])
    return buf.getvalue()


def export_wealth_markdown() -> str:
    ov = get_overview()
    an = get_analytics()
    k = ov["kpis"]
    lines = [
        "---",
        "title: ArthaPrism Monthly Wealth Report",
        f"month: {ov['current_month']}",
        f"generated_at: {utc_now_iso()}",
        "currency: INR",
        "---",
        "",
        f"# ArthaPrism Wealth Report — {ov['current_month']}",
        "",
        "## Executive KPI Snapshot",
        f"- **Monthly Income:** ₹{k['monthly_income_inr']:,}",
        f"- **Living Expenses (excl. SIP):** ₹{k['monthly_spend_inr']:,}",
        f"- **Invested / SIP:** ₹{k['monthly_invested_inr']:,}",
        f"- **Net Monthly Surplus:** ₹{k['monthly_surplus_inr']:,} ({k['savings_rate_pct']}% savings rate)",
        f"- **Liquid Savings Buffer:** ₹{k['liquid_savings_inr']:,}",
        f"- **Impulse Spend Avoided (Prism):** ₹{k['impulse_saved_inr']:,} across {k['impulse_saved_count']} decisions",
        f"- **Active Subscriptions Burn:** ₹{k['sub_monthly_burn_inr']:,}/mo (₹{k['sub_annual_leak_inr']:,}/yr)",
        f"- **90-Day Zero-Want Days:** {an['no_want_days_90d']} days",
        "",
        "## Budget Health",
        "| Category | Spent (₹) | Limit (₹) | Usage | Status |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for b in ov["budgets"]:
        if b["spent_inr"] == 0 and b["limit_inr"] == 0:
            continue
        lines.append(f"| {b['category']} | ₹{b['spent_inr']:,} | ₹{b['limit_inr']:,} | {b['pct']}% | {b['status'].upper()} |")

    lines.extend(["", "## Active Savings Goals", "| Goal | Saved (₹) | Target (₹) | Progress | Priority |", "| --- | ---: | ---: | ---: | --- |"])
    for g in ov["goals"]:
        pct = round((g["saved_inr"] / g["target_inr"] * 100.0), 1) if g["target_inr"] > 0 else 0.0
        lines.append(f"| {g['name']} | ₹{round(g['saved_inr']):,} | ₹{round(g['target_inr']):,} | {pct}% | {g['priority']} |")

    lines.extend(["", "## Recurring Subscriptions", "| Name | Amount | Cycle | Monthly Eq. | Value Score | Status |", "| --- | ---: | --- | ---: | :---: | --- |"])
    for s in ov["subscriptions"]:
        lines.append(f"| {s['name']} | ₹{round(s['amount_inr']):,} | {s['cycle']} | ₹{s['monthly_equiv_inr']:,} | {s['value_score']}/5 | {s['status']} |")

    lines.extend(["", "## Recent Sarvam Prism Verdicts", "| Item | Price (₹) | Verdict | Worth-It Prob | Regret | Outcome |", "| --- | ---: | --- | ---: | --- | --- |"])
    for d in ov["decisions"][:10]:
        lines.append(f"| {d['item']} | ₹{round(d['price_inr']):,} | `{d['verdict_action']}` | {round(d['worth_it_prob'] * 100)}% | {d['regret_level']} | {d['outcome']} |")

    return "\n".join(lines) + "\n"
