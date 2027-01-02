"""SQLite persistence for Jomerx Seed (shops, gift campaigns, creator claims, telemetry)."""

from __future__ import annotations

import json
import os
import secrets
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
        "monthly_limit": 5,
        "trial_days": 0,
    },
    "pro": {
        "key": "pro",
        "name": "Pro",
        "price_usd": 29.0,
        "monthly_limit": 100,
        "trial_days": 7,
    },
    "scale": {
        "key": "scale",
        "name": "Scale",
        "price_usd": 69.0,
        "monthly_limit": 10000,
        "trial_days": 7,
    },
}


def get_db_path() -> Path:
    override = os.getenv("JOMERX_SEED_DB_PATH")
    if override:
        p = Path(override)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    data_dir = APP_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "jomerx_seed.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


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
                monthly_gift_count INTEGER NOT NULL DEFAULT 0,
                billing_period_month TEXT NOT NULL,
                is_test_plan INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                brand_name TEXT NOT NULL DEFAULT '',
                welcome_message TEXT NOT NULL DEFAULT '',
                max_items INTEGER NOT NULL DEFAULT 1,
                require_approval INTEGER NOT NULL DEFAULT 1,
                require_ugc_consent INTEGER NOT NULL DEFAULT 1,
                allowed_variants_json TEXT NOT NULL DEFAULT '[]',
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS gift_claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_domain TEXT NOT NULL,
                campaign_id INTEGER NOT NULL,
                campaign_title TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                creator_name TEXT NOT NULL,
                creator_email TEXT NOT NULL,
                social_handle TEXT NOT NULL DEFAULT '',
                platform TEXT NOT NULL DEFAULT 'Instagram',
                shipping_address_json TEXT NOT NULL DEFAULT '{}',
                selected_variants_json TEXT NOT NULL DEFAULT '[]',
                ugc_consent INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                draft_order_id TEXT DEFAULT '',
                draft_order_name TEXT DEFAULT '',
                draft_order_url TEXT DEFAULT '',
                post_url TEXT DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'demo'
            );
            """
        )
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(shops)").fetchall()}
        if "is_test_plan" not in cols:
            conn.execute("ALTER TABLE shops ADD COLUMN is_test_plan INTEGER NOT NULL DEFAULT 0")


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
                    uninstalled_at, last_active_at, monthly_gift_count, billing_period_month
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
                    monthly_gift_count = ?,
                    billing_period_month = ?
                WHERE shop_domain = ?
                """,
                (
                    new_token,
                    now,
                    0 if reset_count else row["monthly_gift_count"],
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
        cur_month = _month_key()
        if d["billing_period_month"] != cur_month:
            conn.execute(
                "UPDATE shops SET monthly_gift_count = 0, billing_period_month = ? WHERE shop_domain = ?",
                (cur_month, shop_domain),
            )
            d["monthly_gift_count"] = 0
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
            "UPDATE shops SET plan = ?, subscription_id = ?, is_test_plan = ?, last_active_at = ? WHERE shop_domain = ?",
            (plan_key, subscription_id, 1 if is_test_plan else 0, _now_iso(), shop_domain),
        )
    return get_shop(shop_domain) or {}


def mark_shop_uninstalled(shop_domain: str) -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            "UPDATE shops SET uninstalled_at = ?, access_token = '', plan = 'free', subscription_id = '' WHERE shop_domain = ?",
            (_now_iso(), shop_domain),
        )


def redact_customer_by_email(shop_domain: str, email: str) -> int:
    """GDPR customers/redact compliance: scrub creator PII for the requested customer email."""
    if not email:
        return 0
    init_db()
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE gift_claims
            SET creator_name = '[REDACTED]',
                creator_email = '[REDACTED]',
                social_handle = '[REDACTED]',
                shipping_address_json = '{}'
            WHERE shop_domain = ? AND LOWER(creator_email) = LOWER(?)
            """,
            (shop_domain, email.strip()),
        )
        return int(cur.rowcount or 0)


def purge_shop_data(shop_domain: str) -> None:
    """GDPR shop/redact compliance: permanently erase all shop data."""
    init_db()
    with _connect() as conn:
        conn.execute("DELETE FROM gift_claims WHERE shop_domain = ?", (shop_domain,))
        conn.execute("DELETE FROM campaigns WHERE shop_domain = ?", (shop_domain,))
        conn.execute("DELETE FROM shops WHERE shop_domain = ?", (shop_domain,))


def create_campaign(
    shop_domain: str,
    title: str,
    brand_name: str,
    welcome_message: str,
    max_items: int,
    require_approval: bool,
    require_ugc_consent: bool,
    allowed_variants: list[dict[str, Any]],
) -> dict[str, Any]:
    ensure_shop(shop_domain)
    slug = f"gift-{secrets.token_urlsafe(6).lower().replace('_', '-')}"
    now = _now_iso()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO campaigns (
                shop_domain, slug, title, brand_name, welcome_message,
                max_items, require_approval, require_ugc_consent,
                allowed_variants_json, active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                shop_domain,
                slug,
                title.strip(),
                brand_name.strip(),
                welcome_message.strip(),
                max(1, min(10, int(max_items))),
                1 if require_approval else 0,
                1 if require_ugc_consent else 0,
                json.dumps(allowed_variants, ensure_ascii=False),
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _hydrate_campaign(dict(row))


def _hydrate_campaign(row: dict[str, Any]) -> dict[str, Any]:
    row["require_approval"] = bool(row.get("require_approval"))
    row["require_ugc_consent"] = bool(row.get("require_ugc_consent"))
    row["active"] = bool(row.get("active"))
    try:
        row["allowed_variants"] = json.loads(row.get("allowed_variants_json") or "[]")
    except ValueError:
        row["allowed_variants"] = []
    return row


def list_campaigns(shop_domain: str) -> list[dict[str, Any]]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM campaigns WHERE shop_domain = ? ORDER BY id DESC",
            (shop_domain,),
        ).fetchall()
    return [_hydrate_campaign(dict(r)) for r in rows]


def get_campaign_by_slug(slug: str) -> dict[str, Any] | None:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM campaigns WHERE slug = ? AND active = 1", (slug.strip(),)
        ).fetchone()
    return _hydrate_campaign(dict(row)) if row else None


def delete_campaign(shop_domain: str, campaign_id: int) -> None:
    init_db()
    with _connect() as conn:
        conn.execute(
            "DELETE FROM campaigns WHERE shop_domain = ? AND id = ?",
            (shop_domain, campaign_id),
        )


def _hydrate_claim(row: dict[str, Any]) -> dict[str, Any]:
    row["ugc_consent"] = bool(row.get("ugc_consent"))
    try:
        row["shipping_address"] = json.loads(row.get("shipping_address_json") or "{}")
    except ValueError:
        row["shipping_address"] = {}
    try:
        row["selected_variants"] = json.loads(row.get("selected_variants_json") or "[]")
    except ValueError:
        row["selected_variants"] = []
    return row


def create_gift_claim(
    shop_domain: str,
    campaign_id: int,
    campaign_title: str,
    creator_name: str,
    creator_email: str,
    social_handle: str,
    platform: str,
    shipping_address: dict[str, Any],
    selected_variants: list[dict[str, Any]],
    ugc_consent: bool,
) -> dict[str, Any]:
    ensure_shop(shop_domain)
    now = _now_iso()
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO gift_claims (
                shop_domain, campaign_id, campaign_title, created_at,
                creator_name, creator_email, social_handle, platform,
                shipping_address_json, selected_variants_json, ugc_consent, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (
                shop_domain,
                campaign_id,
                campaign_title,
                now,
                creator_name.strip(),
                creator_email.strip(),
                social_handle.strip(),
                platform.strip() or "Instagram",
                json.dumps(shipping_address, ensure_ascii=False),
                json.dumps(selected_variants, ensure_ascii=False),
                1 if ugc_consent else 0,
            ),
        )
        row = conn.execute(
            "SELECT * FROM gift_claims WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return _hydrate_claim(dict(row))


def get_claim(shop_domain: str, claim_id: int) -> dict[str, Any] | None:
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM gift_claims WHERE shop_domain = ? AND id = ?",
            (shop_domain, claim_id),
        ).fetchone()
    return _hydrate_claim(dict(row)) if row else None


def list_claims(shop_domain: str, limit: int = 50) -> list[dict[str, Any]]:
    init_db()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM gift_claims WHERE shop_domain = ? ORDER BY id DESC LIMIT ?",
            (shop_domain, limit),
        ).fetchall()
    return [_hydrate_claim(dict(r)) for r in rows]


def mark_claim_draft_created(
    shop_domain: str,
    claim_id: int,
    draft_order_id: str,
    draft_order_name: str,
    draft_order_url: str,
    mode: str = "demo",
) -> dict[str, Any]:
    now = _now_iso()
    with _connect() as conn:
        conn.execute(
            """
            UPDATE gift_claims
            SET status = 'draft_created',
                draft_order_id = ?,
                draft_order_name = ?,
                draft_order_url = ?,
                mode = ?
            WHERE shop_domain = ? AND id = ?
            """,
            (draft_order_id, draft_order_name, draft_order_url, mode, shop_domain, claim_id),
        )
        conn.execute(
            "UPDATE shops SET monthly_gift_count = monthly_gift_count + 1, last_active_at = ? WHERE shop_domain = ?",
            (now, shop_domain),
        )
    return get_claim(shop_domain, claim_id) or {}


def update_claim_status(
    shop_domain: str,
    claim_id: int,
    status: str,
    post_url: str | None = None,
) -> dict[str, Any]:
    with _connect() as conn:
        if post_url is not None:
            conn.execute(
                "UPDATE gift_claims SET status = ?, post_url = ? WHERE shop_domain = ? AND id = ?",
                (status, post_url.strip(), shop_domain, claim_id),
            )
        else:
            conn.execute(
                "UPDATE gift_claims SET status = ? WHERE shop_domain = ? AND id = ?",
                (status, shop_domain, claim_id),
            )
    return get_claim(shop_domain, claim_id) or {}


def get_telemetry_summary() -> dict[str, Any]:
    """Aggregated telemetry polled by the local JOMERX Command Cockpit."""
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
        tracked = real_shops if real_shops else shops

        plans_breakdown = {"free": 0, "pro": 0, "scale": 0}
        mrr = 0.0
        paying = 0
        active_30d = 0
        for s in tracked:
            pk = s["plan"] if s["plan"] in plans_breakdown else "free"
            plans_breakdown[pk] += 1
            price = float(PLANS[pk]["price_usd"])
            is_test = bool(s.get("is_test_plan")) or s["shop_domain"].startswith("demo-")
            if price > 0 and not is_test:
                paying += 1
                mrr += price
            if (s["last_active_at"] or "") >= cutoff_30d:
                active_30d += 1

        total_ev = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM gift_claims WHERE status IN ('draft_created', 'posted')"
            ).fetchone()["c"]
            or 0
        )
        ev_30 = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM gift_claims WHERE status IN ('draft_created', 'posted') AND created_at >= ?",
                (cutoff_30d,),
            ).fetchone()["c"]
            or 0
        )
        posted_cnt = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM gift_claims WHERE status = 'posted'"
            ).fetchone()["c"]
            or 0
        )

    post_rate = round((posted_cnt / total_ev) * 100.0, 1) if total_ev > 0 else None
    return {
        "installed_shops": len(tracked),
        "active_shops_30d": active_30d,
        "paying_shops": paying,
        "mrr_usd": round(mrr, 2),
        "plans_breakdown": plans_breakdown,
        "total_events": total_ev,
        "events_30d": ev_30,
        "match_rate_pct": post_rate,
        "sku_aliases_learned": 0,
    }
