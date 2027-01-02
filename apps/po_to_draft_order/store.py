"""SQLite persistence for Jomerx PO (shops, billing plans, SKU alias memory, conversion history)."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent

PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "key": "free",
        "name": "Free",
        "price_usd": 0.0,
        "monthly_limit": 15,
        "trial_days": 0,
    },
    "starter": {
        "key": "starter",
        "name": "Starter",
        "price_usd": 29.0,
        "monthly_limit": 150,
        "trial_days": 7,
    },
    "growth": {
        "key": "growth",
        "name": "Growth",
        "price_usd": 69.0,
        "monthly_limit": 600,
        "trial_days": 7,
    },
}


def get_db_path() -> Path:
    override = os.getenv("JOMERX_PO_DB_PATH")
    if override:
        p = Path(override)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    data_dir = APP_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "jomerx_po.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS shops (
                shop_domain TEXT PRIMARY KEY,
                access_token TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT 'free',
                subscription_id TEXT DEFAULT '',
                installed_at TEXT NOT NULL,
                uninstalled_at TEXT DEFAULT NULL,
                last_active_at TEXT NOT NULL,
                monthly_po_count INTEGER NOT NULL DEFAULT 0,
                billing_period_month TEXT NOT NULL,
                is_test_plan INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS sku_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                buyer_key TEXT NOT NULL DEFAULT '*',
                raw_key TEXT NOT NULL,
                variant_id TEXT NOT NULL,
                shopify_sku TEXT NOT NULL,
                product_title TEXT NOT NULL,
                unit_price REAL NOT NULL DEFAULT 0.0,
                updated_at TEXT NOT NULL,
                UNIQUE(shop_domain, buyer_key, raw_key)
            );

            CREATE TABLE IF NOT EXISTS po_conversions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                created_at TEXT NOT NULL,
                filename TEXT NOT NULL,
                buyer_name TEXT DEFAULT '',
                po_number TEXT DEFAULT '',
                line_count INTEGER NOT NULL DEFAULT 0,
                matched_count INTEGER NOT NULL DEFAULT 0,
                total_amount REAL NOT NULL DEFAULT 0.0,
                draft_order_id TEXT NOT NULL,
                draft_order_name TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'demo',
                status TEXT NOT NULL DEFAULT 'created'
            );
            """
        )
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(shops)").fetchall()}
        if "is_test_plan" not in cols:
            conn.execute("ALTER TABLE shops ADD COLUMN is_test_plan INTEGER NOT NULL DEFAULT 0")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def ensure_shop(shop_domain: str, access_token: str | None = None) -> dict[str, Any]:
    init_db()
    now = _now_iso()
    month = _month_key()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO shops (
                    shop_domain, access_token, plan, installed_at,
                    uninstalled_at, last_active_at, monthly_po_count, billing_period_month
                ) VALUES (?, ?, 'free', ?, NULL, ?, 0, ?)
                """,
                (shop_domain, access_token or "", now, now, month),
            )
        else:
            reset_count = row["billing_period_month"] != month
            new_token = access_token if access_token is not None else row["access_token"]
            conn.execute(
                """
                UPDATE shops
                SET access_token = ?,
                    uninstalled_at = NULL,
                    last_active_at = ?,
                    monthly_po_count = ?,
                    billing_period_month = ?
                WHERE shop_domain = ?
                """,
                (
                    new_token,
                    now,
                    0 if reset_count else row["monthly_po_count"],
                    month,
                    shop_domain,
                ),
            )
        updated = conn.execute(
            "SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)
        ).fetchone()
        return dict(updated)


def get_shop(shop_domain: str) -> dict[str, Any] | None:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM shops WHERE shop_domain = ?", (shop_domain,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        # Reset quota counter automatically on new billing month
        cur_month = _month_key()
        if d["billing_period_month"] != cur_month:
            conn.execute(
                "UPDATE shops SET monthly_po_count = 0, billing_period_month = ? WHERE shop_domain = ?",
                (cur_month, shop_domain),
            )
            d["monthly_po_count"] = 0
            d["billing_period_month"] = cur_month
        return d


def set_shop_plan(
    shop_domain: str,
    plan_key: str,
    subscription_id: str = "",
    is_test_plan: bool = False,
) -> dict[str, Any]:
    if plan_key not in PLANS:
        raise ValueError(f"Unknown plan: {plan_key}")
    ensure_shop(shop_domain)
    with _connect() as conn:
        conn.execute(
            """
            UPDATE shops
            SET plan = ?, subscription_id = ?, is_test_plan = ?, last_active_at = ?
            WHERE shop_domain = ?
            """,
            (plan_key, subscription_id, 1 if is_test_plan else 0, _now_iso(), shop_domain),
        )
    return get_shop(shop_domain) or {}


def mark_shop_uninstalled(shop_domain: str) -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE shops
            SET uninstalled_at = ?, access_token = '', plan = 'free', subscription_id = ''
            WHERE shop_domain = ?
            """,
            (_now_iso(), shop_domain),
        )


def purge_shop_data(shop_domain: str) -> None:
    """GDPR shop/redact compliance: permanently erase all shop data."""
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM sku_aliases WHERE shop_domain = ?", (shop_domain,))
        conn.execute("DELETE FROM po_conversions WHERE shop_domain = ?", (shop_domain,))
        conn.execute("DELETE FROM shops WHERE shop_domain = ?", (shop_domain,))


def normalize_alias_key(raw: str) -> str:
    return " ".join((raw or "").strip().lower().split())


def save_sku_alias(
    shop_domain: str,
    raw_key: str,
    variant_id: str,
    shopify_sku: str,
    product_title: str,
    unit_price: float = 0.0,
    buyer_key: str = "*",
) -> None:
    norm_raw = normalize_alias_key(raw_key)
    if not norm_raw:
        return
    norm_buyer = normalize_alias_key(buyer_key) or "*"
    init_db()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO sku_aliases (
                shop_domain, buyer_key, raw_key, variant_id,
                shopify_sku, product_title, unit_price, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(shop_domain, buyer_key, raw_key) DO UPDATE SET
                variant_id = excluded.variant_id,
                shopify_sku = excluded.shopify_sku,
                product_title = excluded.product_title,
                unit_price = excluded.unit_price,
                updated_at = excluded.updated_at
            """,
            (
                shop_domain,
                norm_buyer,
                norm_raw,
                variant_id,
                shopify_sku,
                product_title,
                float(unit_price),
                _now_iso(),
            ),
        )


def get_sku_aliases(shop_domain: str, buyer_key: str = "*") -> dict[str, dict[str, Any]]:
    init_db()
    norm_buyer = normalize_alias_key(buyer_key) or "*"
    aliases: dict[str, dict[str, Any]] = {}
    with _connect() as conn:
        # First load shop-wide wildcard aliases, then override with buyer-specific aliases
        rows = conn.execute(
            """
            SELECT raw_key, buyer_key, variant_id, shopify_sku, product_title, unit_price
            FROM sku_aliases
            WHERE shop_domain = ? AND (buyer_key = '*' OR buyer_key = ?)
            ORDER BY CASE WHEN buyer_key = '*' THEN 0 ELSE 1 END
            """,
            (shop_domain, norm_buyer),
        ).fetchall()
        for r in rows:
            aliases[r["raw_key"]] = dict(r)
    return aliases


def count_sku_aliases(shop_domain: str | None = None) -> int:
    init_db()
    with _connect() as conn:
        if shop_domain:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM sku_aliases WHERE shop_domain = ?",
                (shop_domain,),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS c FROM sku_aliases").fetchone()
        return int(row["c"]) if row else 0


def record_po_conversion(
    shop_domain: str,
    filename: str,
    buyer_name: str,
    po_number: str,
    line_count: int,
    matched_count: int,
    total_amount: float,
    draft_order_id: str,
    draft_order_name: str,
    mode: str = "demo",
) -> int:
    ensure_shop(shop_domain)
    now = _now_iso()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO po_conversions (
                shop_domain, created_at, filename, buyer_name, po_number,
                line_count, matched_count, total_amount, draft_order_id,
                draft_order_name, mode, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'created')
            """,
            (
                shop_domain,
                now,
                filename,
                buyer_name,
                po_number,
                int(line_count),
                int(matched_count),
                round(float(total_amount), 2),
                draft_order_id,
                draft_order_name,
                mode,
            ),
        )
        conn.execute(
            """
            UPDATE shops
            SET monthly_po_count = monthly_po_count + 1,
                last_active_at = ?
            WHERE shop_domain = ?
            """,
            (now, shop_domain),
        )
        return int(cur.lastrowid or 0)


def get_recent_conversions(shop_domain: str, limit: int = 20) -> list[dict[str, Any]]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM po_conversions
            WHERE shop_domain = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (shop_domain, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_telemetry_summary() -> dict[str, Any]:
    """Aggregated metrics pulled by the local JOMERX Command Cockpit."""
    init_db()
    cutoff_30d = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    with _connect() as conn:
        shops = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM shops WHERE uninstalled_at IS NULL"
            ).fetchall()
        ]
        real_shops = [s for s in shops if not s["shop_domain"].startswith("demo-")]
        tracked_shops = real_shops if real_shops else shops

        plans_breakdown = {"free": 0, "starter": 0, "growth": 0}
        mrr = 0.0
        paying = 0
        active_30d = 0
        for s in tracked_shops:
            pk = s["plan"] if s["plan"] in plans_breakdown else "free"
            plans_breakdown[pk] += 1
            price = float(PLANS[pk]["price_usd"])
            is_test = bool(s.get("is_test_plan")) or s["shop_domain"].startswith("demo-")
            if price > 0 and not is_test:
                paying += 1
                mrr += price
            if (s["last_active_at"] or "") >= cutoff_30d:
                active_30d += 1

        ev_row = conn.execute(
            """
            SELECT COUNT(*) AS total_events,
                   COALESCE(SUM(line_count), 0) AS total_lines,
                   COALESCE(SUM(matched_count), 0) AS total_matched
            FROM po_conversions
            """
        ).fetchone()
        ev_30_row = conn.execute(
            "SELECT COUNT(*) AS c FROM po_conversions WHERE created_at >= ?",
            (cutoff_30d,),
        ).fetchone()
        alias_row = conn.execute("SELECT COUNT(*) AS c FROM sku_aliases").fetchone()

    total_lines = int(ev_row["total_lines"] or 0)
    total_matched = int(ev_row["total_matched"] or 0)
    match_rate = round((total_matched / total_lines) * 100.0, 1) if total_lines > 0 else None

    return {
        "installed_shops": len(tracked_shops),
        "active_shops_30d": active_30d,
        "paying_shops": paying,
        "mrr_usd": round(mrr, 2),
        "plans_breakdown": plans_breakdown,
        "total_events": int(ev_row["total_events"] or 0),
        "events_30d": int(ev_30_row["c"] or 0),
        "match_rate_pct": match_rate,
        "sku_aliases_learned": int(alias_row["c"] or 0),
    }
