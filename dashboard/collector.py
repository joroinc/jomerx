"""Live telemetry collector polling JOMERX Shopify App backends (local or Render)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

APPS_CATALOG: list[dict[str, str]] = [
    {
        "id": "01_po_to_draft_order",
        "code": "01",
        "name": "Jomerx PO: PDF & Excel to Draft Order",
        "category": "B2B Wholesale Automation",
        "pricing": "Free (15/mo) · $29 Starter · $69 Growth",
        "stage": "MVP READY",
        "setting_url_key": "app01_url",
        "event_label": "POs Converted",
        "shopify_listing_url": "https://partners.shopify.com",
    },
    {
        "id": "02_influencer_seeding",
        "code": "02",
        "name": "Jomerx Seed: Influencer Gifting & Sample Forms",
        "category": "D2C Creator Seeding",
        "pricing": "Free (5/mo) · $29 Pro · $79 Scale",
        "stage": "QUEUED NEXT",
        "setting_url_key": "app02_url",
        "event_label": "Gift Orders",
        "shopify_listing_url": "https://partners.shopify.com",
    },
    {
        "id": "03_margin_guard",
        "code": "03",
        "name": "Jomerx MarginGuard: Supplier Cost & FX Alerts",
        "category": "Store Profit Protection",
        "pricing": "Free · $19 Starter · $49 Pro",
        "stage": "BACKLOG",
        "setting_url_key": "app03_url",
        "event_label": "Margin Alerts",
        "shopify_listing_url": "https://partners.shopify.com",
    },
]


async def _poll_shopify_app(
    client: httpx.AsyncClient,
    app_meta: dict[str, str],
    base_url: str,
    telemetry_key: str,
) -> dict[str, Any]:
    clean_base = (base_url or "").strip().rstrip("/")
    result: dict[str, Any] = {
        **app_meta,
        "base_url": clean_base,
        "configured": bool(clean_base),
        "online": False,
        "latency_ms": 0,
        "version": None,
        "mode": "unconfigured",
        "installed_shops": 0,
        "active_shops_30d": 0,
        "paying_shops": 0,
        "mrr_usd": 0.0,
        "total_events": 0,
        "events_30d": 0,
        "match_rate_pct": None,
        "sku_aliases_learned": 0,
        "webhooks_verified": False,
        "billing_ready": False,
        "plans_breakdown": {"free": 0, "starter": 0, "growth": 0},
        "error": None,
    }

    if not clean_base:
        result["mode"] = "roadmap"
        return result

    t0 = time.perf_counter()
    try:
        h_resp = await client.get(f"{clean_base}/health", timeout=15.0)
        result["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        if h_resp.status_code == 200:
            hd = h_resp.json()
            result["online"] = hd.get("status") == "ok"
            result["version"] = hd.get("version")
            result["mode"] = hd.get("mode") or "live"
            result["webhooks_verified"] = bool(hd.get("gdpr_webhooks_ready"))
            result["billing_ready"] = bool(hd.get("shopify_configured"))
        else:
            result["error"] = f"Health HTTP {h_resp.status_code}"
    except httpx.HTTPError as exc:
        result["latency_ms"] = int((time.perf_counter() - t0) * 1000)
        result["error"] = f"Offline ({exc.__class__.__name__})"

    if result["online"]:
        headers = {"X-Jomerx-Telemetry-Key": telemetry_key} if telemetry_key else {}
        try:
            t_resp = await client.get(
                f"{clean_base}/api/telemetry", headers=headers, timeout=10.0
            )
            if t_resp.status_code == 200:
                td = t_resp.json()
                result["installed_shops"] = int(td.get("installed_shops") or 0)
                result["active_shops_30d"] = int(td.get("active_shops_30d") or 0)
                result["paying_shops"] = int(td.get("paying_shops") or 0)
                result["mrr_usd"] = round(float(td.get("mrr_usd") or 0.0), 2)
                result["total_events"] = int(td.get("total_events") or 0)
                result["events_30d"] = int(td.get("events_30d") or 0)
                result["match_rate_pct"] = td.get("match_rate_pct")
                result["sku_aliases_learned"] = int(td.get("sku_aliases_learned") or 0)
                if td.get("plans_breakdown"):
                    result["plans_breakdown"] = td["plans_breakdown"]
            elif t_resp.status_code == 401:
                result["error"] = "Set matching Telemetry Key in Settings"
        except (httpx.HTTPError, ValueError):
            pass

    return result


async def collect_all_metrics(settings: dict[str, str]) -> dict[str, Any]:
    telemetry_key = (settings.get("telemetry_key") or "").strip()

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": "JOMERX-Cockpit/1.0"},
    ) as client:
        tasks = [
            _poll_shopify_app(
                client,
                meta,
                settings.get(meta["setting_url_key"], ""),
                telemetry_key,
            )
            for meta in APPS_CATALOG
        ]
        apps_data = list(await asyncio.gather(*tasks))

    online_apps = [a for a in apps_data if a["online"]]
    configured_apps = [a for a in apps_data if a["configured"]]
    avg_latency = (
        int(sum(a["latency_ms"] for a in online_apps) / len(online_apps))
        if online_apps
        else 0
    )

    totals = {
        "configured_apps": len(configured_apps),
        "live_apps": len(online_apps),
        "total_catalog_apps": len(apps_data),
        "avg_latency_ms": avg_latency,
        "total_shops": sum(a["installed_shops"] for a in apps_data),
        "active_shops_30d": sum(a["active_shops_30d"] for a in apps_data),
        "paying_shops": sum(a["paying_shops"] for a in apps_data),
        "mrr_usd": round(sum(a["mrr_usd"] for a in apps_data), 2),
        "total_events": sum(a["total_events"] for a in apps_data),
        "events_30d": sum(a["events_30d"] for a in apps_data),
        "sku_aliases_learned": sum(a["sku_aliases_learned"] for a in apps_data),
    }

    return {
        "apps": apps_data,
        "totals": totals,
    }
