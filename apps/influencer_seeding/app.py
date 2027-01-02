"""App #2: Jomerx Seed — Influencer Gifting & Sample Forms for Shopify."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from .shopify_client import (
    build_install_url,
    create_app_subscription,
    create_zero_dollar_draft_order,
    exchange_code_for_token,
    exchange_id_token_for_offline_token,
    fetch_active_subscription_plan,
    fetch_shop_catalog,
    is_shopify_configured,
    is_valid_shop_domain,
    register_app_webhooks,
    verify_oauth_hmac,
    verify_webhook_hmac,
)
from .store import (
    PLANS,
    create_campaign,
    create_gift_claim,
    delete_campaign,
    ensure_shop,
    get_campaign_by_slug,
    get_claim,
    get_shop,
    get_telemetry_summary,
    init_db,
    list_campaigns,
    list_claims,
    mark_claim_draft_created,
    mark_shop_uninstalled,
    purge_shop_data,
    redact_customer_by_email,
    set_shop_plan,
    update_claim_status,
)

APP_DIR = Path(__file__).resolve().parent
APP_VERSION = "1.0.0"
DEFAULT_DEMO_SHOP = "demo-d2c-studio.myshopify.com"

app = FastAPI(title="Jomerx Seed: Influencer Gift Forms", version=APP_VERSION)
_oauth_states: set[str] = set()


def _verify_shopify_session_jwt(token: str, secret: str) -> dict[str, Any] | None:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
        expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        padded = sig_b64 + "=" * (-len(sig_b64) % 4)
        actual_sig = base64.urlsafe_b64decode(padded.encode("utf-8"))
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        payload_padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_padded.encode("utf-8")).decode("utf-8"))
        if payload.get("exp") and time.time() > float(payload["exp"]) + 30:
            return None
        return payload
    except Exception:
        return None


@app.middleware("http")
async def verify_session_token_middleware(request: Request, call_next):
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer ") and request.url.path.startswith("/api/"):
        secret = os.getenv("SHOPIFY_API_SECRET", "").strip()
        if secret and request.url.path != "/api/telemetry" and not request.url.path.startswith("/api/public/"):
            token = auth.split(" ", 1)[1].strip()
            if _verify_shopify_session_jwt(token, secret) is None:
                return JSONResponse({"detail": "Invalid Shopify session token"}, status_code=401)
    return await call_next(request)


@app.on_event("startup")
async def _on_startup() -> None:
    init_db()
    ensure_shop(DEFAULT_DEMO_SHOP)


class TokenExchangePayload(BaseModel):
    shop: str
    id_token: str


class CreateCampaignPayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    title: str = Field(..., min_length=2, max_length=120)
    brand_name: str = ""
    welcome_message: str = "Choose your favorite item & size below — we'll ship it straight to your door!"
    max_items: int = Field(default=1, ge=1, le=5)
    require_approval: bool = True
    require_ugc_consent: bool = True
    variant_ids: list[str] = Field(default_factory=list)


class PublicClaimPayload(BaseModel):
    creator_name: str = Field(..., min_length=2, max_length=100)
    creator_email: str = Field(..., min_length=4, max_length=120)
    social_handle: str = Field(default="", max_length=80)
    platform: str = Field(default="Instagram", max_length=30)
    address1: str = Field(..., min_length=3, max_length=160)
    address2: str = Field(default="", max_length=120)
    city: str = Field(..., min_length=2, max_length=80)
    province: str = Field(default="", max_length=80)
    zip: str = Field(..., min_length=2, max_length=30)
    country: str = Field(default="United States", max_length=60)
    variant_ids: list[str] = Field(..., min_length=1)
    ugc_consent: bool = False


class ClaimStatusPayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    status: str = Field(..., pattern="^(pending|posted|declined)$")
    post_url: str | None = None


class SubscribePayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    plan: str = Field(..., pattern="^(free|pro|scale)$")


def _resolve_shop(shop: str | None) -> str:
    candidate = (shop or "").strip().lower()
    if candidate and is_valid_shop_domain(candidate):
        return candidate
    return DEFAULT_DEMO_SHOP


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "app": "jomerx-seed",
        "version": APP_VERSION,
        "mode": "shopify" if is_shopify_configured() else "sandbox",
        "shopify_configured": is_shopify_configured(),
        "gdpr_webhooks_ready": True,
    }


@app.get("/api/telemetry")
async def api_telemetry(
    x_jomerx_telemetry_key: str | None = Header(default=None),
) -> dict[str, Any]:
    expected = os.getenv("JOMERX_TELEMETRY_KEY", "").strip()
    if expected and x_jomerx_telemetry_key != expected:
        raise HTTPException(status_code=401, detail="Invalid telemetry key")
    return get_telemetry_summary()


@app.get("/", response_class=HTMLResponse)
async def admin_home(
    request: Request,
    shop: str | None = Query(default=None),
    id_token: str | None = Query(default=None),
    embedded: str | None = Query(default=None),
):
    clean_shop = shop.strip().lower() if shop else ""
    if clean_shop and is_valid_shop_domain(clean_shop) and is_shopify_configured():
        params = dict(request.query_params)
        secret = os.getenv("SHOPIFY_API_SECRET", "")
        if "hmac" in params and not verify_oauth_hmac(params, secret):
            raise HTTPException(status_code=401, detail="Invalid Shopify HMAC signature")

        existing = get_shop(clean_shop)
        needs_token = (
            not existing
            or not existing.get("access_token")
            or bool(existing.get("uninstalled_at"))
        )
        if id_token and needs_token:
            try:
                token = await exchange_id_token_for_offline_token(clean_shop, id_token)
                ensure_shop(clean_shop, access_token=token)
                await register_app_webhooks(clean_shop, token)
                needs_token = False
            except Exception as exc:
                print(f"[Jomerx Seed] Server token exchange note for {clean_shop}: {exc}", flush=True)

        if needs_token and embedded != "1":
            state = secrets.token_urlsafe(16)
            _oauth_states.add(state)
            return RedirectResponse(url=build_install_url(clean_shop, state), status_code=302)

    html = (APP_DIR / "static" / "admin.html").read_text(encoding="utf-8")
    api_key = os.getenv("SHOPIFY_API_KEY", "").strip()
    if api_key and clean_shop and is_valid_shop_domain(clean_shop):
        bridge_tags = (
            f'<meta name="shopify-api-key" content="{api_key}">\n'
            '<script src="https://cdn.shopify.com/shopifycloud/app-bridge.js"></script>\n'
        )
        html = html.replace("<head>\n", f"<head>\n{bridge_tags}", 1)

    headers: dict[str, str] = {}
    if clean_shop and is_valid_shop_domain(clean_shop):
        headers["Content-Security-Policy"] = (
            f"frame-ancestors https://{clean_shop} https://admin.shopify.com;"
        )
    return HTMLResponse(content=html, headers=headers)


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_policy() -> HTMLResponse:
    support_email = os.getenv("SUPPORT_EMAIL", "support@jomerx.app")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Jomerx Seed — Privacy Policy</title>
<style>body{{font:15px/1.6 -apple-system,Segoe UI,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#1f2937}}h1,h2{{color:#111827}}</style>
</head><body>
<h1>Jomerx Seed — Privacy Policy</h1>
<p><strong>Effective Date:</strong> January 2027 · <strong>Publisher:</strong> JOMERX Studio</p>
<h2>1. Information We Collect</h2>
<p>Jomerx Seed accesses your store product catalog (<code>read_products</code>) and creates zero-dollar influencer gift Draft Orders (<code>write_draft_orders</code>). When an invited creator submits a gift claim form, we collect their name, email, social handle, and shipping address strictly for fulfilling that merchant's gift order.</p>
<h2>2. Data Protection &amp; GDPR Compliance</h2>
<p>We never sell or share creator or merchant data with third parties. All data is transmitted over TLS/HTTPS. Upon receiving Shopify's <code>customers/redact</code> webhook we permanently scrub the matching creator's personal details; upon <code>shop/redact</code> we permanently purge all store campaigns, claims, and tokens.</p>
<h2>3. Contact</h2>
<p>Privacy or deletion inquiries: <a href="mailto:{support_email}">{support_email}</a></p>
</body></html>"""
    )


@app.get("/support", response_class=HTMLResponse)
async def support_page() -> HTMLResponse:
    support_email = os.getenv("SUPPORT_EMAIL", "support@jomerx.app")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Jomerx Seed — Support &amp; Quick Start</title>
<style>body{{font:15px/1.6 -apple-system,Segoe UI,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#1f2937}}h1,h2{{color:#111827}}</style>
</head><body>
<h1>Jomerx Seed — Support &amp; Quick Start</h1>
<p>Send private influencer gift links, let creators pick their own size and shipping address, and generate $0 Shopify Draft Orders in one click.</p>
<h2>Quick Start (3 Steps)</h2>
<ol>
  <li>Create a Gift Campaign inside Shopify Admin and select the eligible products.</li>
  <li>Copy the unique Gift Form URL and share it with your invited influencers or UGC creators.</li>
  <li>Approve incoming claims in one click to create a $0 Shopify Draft Order ready for fulfillment, then log creator post links.</li>
</ol>
<h2>Need Help?</h2>
<p>Email <a href="mailto:{support_email}">{support_email}</a> (response time under 24 hours).</p>
</body></html>"""
    )


# --- SHOPIFY OAUTH & TOKEN EXCHANGE ---

@app.get("/auth/install")
async def auth_install(shop: str = Query(...)) -> RedirectResponse:
    if not is_valid_shop_domain(shop):
        raise HTTPException(status_code=400, detail="Invalid Shopify domain")
    if not is_shopify_configured():
        raise HTTPException(status_code=503, detail="Shopify credentials not configured")
    state = secrets.token_urlsafe(16)
    _oauth_states.add(state)
    return RedirectResponse(url=build_install_url(shop, state), status_code=302)


@app.get("/auth/callback")
async def auth_callback(request: Request) -> RedirectResponse:
    params = dict(request.query_params)
    shop = params.get("shop", "")
    code = params.get("code", "")
    state = params.get("state", "")
    secret = os.getenv("SHOPIFY_API_SECRET", "")

    if not is_valid_shop_domain(shop) or not code:
        raise HTTPException(status_code=400, detail="Missing shop or code")
    if state not in _oauth_states:
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    if not verify_oauth_hmac(params, secret):
        raise HTTPException(status_code=401, detail="Invalid OAuth HMAC")

    _oauth_states.discard(state)
    token = await exchange_code_for_token(shop, code)
    ensure_shop(shop, access_token=token)
    await register_app_webhooks(shop, token)
    host = params.get("host", "")
    api_key = os.getenv("SHOPIFY_API_KEY", "").strip()
    if host and api_key:
        store_handle = shop.replace(".myshopify.com", "")
        return RedirectResponse(
            url=f"https://admin.shopify.com/store/{store_handle}/apps/{api_key}",
            status_code=302,
        )
    return RedirectResponse(url=f"/?shop={shop}", status_code=302)


@app.post("/api/auth/token-exchange")
async def api_token_exchange(payload: TokenExchangePayload) -> dict[str, Any]:
    clean_shop = payload.shop.strip().lower()
    if not is_valid_shop_domain(clean_shop):
        raise HTTPException(status_code=400, detail="Invalid shop domain")
    if not is_shopify_configured():
        return {"status": "sandbox", "connected": False}
    try:
        token = await exchange_id_token_for_offline_token(clean_shop, payload.id_token)
        existing = get_shop(clean_shop)
        first_connect = not existing or not existing.get("access_token")
        ensure_shop(clean_shop, access_token=token)
        if first_connect:
            await register_app_webhooks(clean_shop, token)
        return {"status": "connected", "connected": True}
    except Exception as exc:
        print(f"[Jomerx Seed] Client token exchange failed for {clean_shop}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail=str(exc))


# --- MERCHANT ADMIN API ---

@app.get("/api/bootstrap")
async def api_bootstrap(request: Request, shop: str | None = Query(default=None)) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    token = shop_row.get("access_token", "")
    if token and not shop_domain.startswith("demo-"):
        active = await fetch_active_subscription_plan(shop_domain, token)
        if active is not None:
            synced_plan, synced_sub, synced_is_test = active
            if (
                synced_plan != shop_row["plan"]
                or synced_sub != (shop_row.get("subscription_id") or "")
                or bool(synced_is_test) != bool(shop_row.get("is_test_plan"))
            ):
                shop_row = set_shop_plan(
                    shop_domain, synced_plan, synced_sub, is_test_plan=synced_is_test
                )

    plan_info = PLANS.get(shop_row["plan"], PLANS["free"])
    catalog = await fetch_shop_catalog(shop_domain, token)
    base_url = os.getenv("APP_BASE_URL", str(request.base_url)).rstrip("/")
    campaigns = list_campaigns(shop_domain)
    for c in campaigns:
        c["public_url"] = f"{base_url}/gift/{c['slug']}"

    return {
        "shop": shop_domain,
        "mode": "shopify" if token else "demo",
        "plan": plan_info,
        "plans": list(PLANS.values()),
        "monthly_gift_count": shop_row["monthly_gift_count"],
        "monthly_limit": plan_info["monthly_limit"],
        "catalog": catalog,
        "campaigns": campaigns,
        "claims": list_claims(shop_domain, limit=50),
    }


@app.post("/api/campaigns")
async def api_create_campaign(request: Request, payload: CreateCampaignPayload) -> dict[str, Any]:
    shop_domain = _resolve_shop(payload.shop)
    shop_row = ensure_shop(shop_domain)
    catalog = await fetch_shop_catalog(shop_domain, shop_row.get("access_token", ""))
    by_id = {c["variant_id"]: c for c in catalog}

    chosen = [by_id[vid] for vid in payload.variant_ids if vid in by_id]
    if not chosen:
        chosen = catalog[:6]

    camp = create_campaign(
        shop_domain=shop_domain,
        title=payload.title,
        brand_name=payload.brand_name or shop_domain.replace(".myshopify.com", "").replace("-", " ").title(),
        welcome_message=payload.welcome_message,
        max_items=payload.max_items,
        require_approval=payload.require_approval,
        require_ugc_consent=payload.require_ugc_consent,
        allowed_variants=chosen,
    )
    base_url = os.getenv("APP_BASE_URL", str(request.base_url)).rstrip("/")
    camp["public_url"] = f"{base_url}/gift/{camp['slug']}"
    return {"campaign": camp}


@app.post("/api/campaigns/sample")
async def api_create_sample_campaign(request: Request, shop: str = Query(default=DEFAULT_DEMO_SHOP)) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    catalog = await fetch_shop_catalog(shop_domain, shop_row.get("access_token", ""))
    camp = create_campaign(
        shop_domain=shop_domain,
        title="Spring Creator VIP Seeding",
        brand_name=shop_domain.replace(".myshopify.com", "").replace("-", " ").title(),
        welcome_message="Pick your favorite piece and enter your shipping address below — we'll send your complimentary gift right away.",
        max_items=2,
        require_approval=True,
        require_ugc_consent=True,
        allowed_variants=catalog[:6],
    )
    # Also seed 1 sample creator claim so merchants/reviewers can test 1-click approval immediately
    sample_variant = catalog[0] if catalog else {"variant_id": "", "title": "Sample Gift Item", "sku": "SAMPLE-1", "price": 0.0}
    claim = create_gift_claim(
        shop_domain=shop_domain,
        campaign_id=camp["id"],
        campaign_title=camp["title"],
        creator_name="Maya Rivera",
        creator_email="maya.creator@example.com",
        social_handle="@mayarivera.style",
        platform="Instagram",
        shipping_address={
            "address1": "742 Evergreen Terrace",
            "city": "Austin",
            "province": "TX",
            "zip": "78701",
            "country": "United States",
        },
        selected_variants=[{**sample_variant, "quantity": 1}],
        ugc_consent=True,
    )
    base_url = os.getenv("APP_BASE_URL", str(request.base_url)).rstrip("/")
    camp["public_url"] = f"{base_url}/gift/{camp['slug']}"
    return {"campaign": camp, "sample_claim": claim}


@app.delete("/api/campaigns/{campaign_id}")
async def api_delete_campaign(campaign_id: int, shop: str = Query(default=DEFAULT_DEMO_SHOP)) -> dict[str, str]:
    delete_campaign(_resolve_shop(shop), campaign_id)
    return {"status": "deleted"}


@app.post("/api/claims/{claim_id}/approve")
async def api_approve_claim(claim_id: int, shop: str = Query(default=DEFAULT_DEMO_SHOP)) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    plan_info = PLANS.get(shop_row["plan"], PLANS["free"])
    if shop_row["monthly_gift_count"] >= plan_info["monthly_limit"]:
        raise HTTPException(
            status_code=402,
            detail=f"Monthly gift limit reached ({shop_row['monthly_gift_count']}/{plan_info['monthly_limit']} on {plan_info['name']} plan). Upgrade to Pro or Scale.",
        )

    claim = get_claim(shop_domain, claim_id)
    if not claim:
        raise HTTPException(status_code=404, detail="Gift claim not found")

    try:
        draft = await create_zero_dollar_draft_order(
            shop=shop_domain,
            access_token=shop_row.get("access_token", ""),
            claim=claim,
        )
    except Exception as exc:
        print(f"[Jomerx Seed] draftOrderCreate failed for {shop_domain}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail=f"Shopify Draft Order error: {exc}")

    updated = mark_claim_draft_created(
        shop_domain=shop_domain,
        claim_id=claim_id,
        draft_order_id=draft["id"],
        draft_order_name=draft["name"],
        draft_order_url=draft["adminUrl"],
        mode=draft["mode"],
    )
    return {"claim": updated, "draft_order": draft}


@app.post("/api/claims/{claim_id}/status")
async def api_update_claim_status(claim_id: int, payload: ClaimStatusPayload) -> dict[str, Any]:
    updated = update_claim_status(
        shop_domain=_resolve_shop(payload.shop),
        claim_id=claim_id,
        status=payload.status,
        post_url=payload.post_url,
    )
    return {"claim": updated}


# --- PUBLIC INFLUENCER GIFT FORM (NO THEME MODIFICATIONS) ---

@app.get("/gift/{slug}", response_class=HTMLResponse)
async def public_gift_page(slug: str) -> HTMLResponse:
    camp = get_campaign_by_slug(slug)
    if not camp:
        return HTMLResponse(
            "<!doctype html><html><body style='font:16px Segoe UI,sans-serif;text-align:center;padding:80px'><h2>Gift link expired or not found</h2><p>Please contact the brand for a fresh creator invite link.</p></body></html>",
            status_code=404,
        )
    html = (APP_DIR / "static" / "claim.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/api/public/gift/{slug}")
async def api_public_gift_meta(slug: str) -> dict[str, Any]:
    camp = get_campaign_by_slug(slug)
    if not camp:
        raise HTTPException(status_code=404, detail="Gift campaign not found")
    return {
        "slug": camp["slug"],
        "title": camp["title"],
        "brand_name": camp["brand_name"],
        "welcome_message": camp["welcome_message"],
        "max_items": camp["max_items"],
        "require_ugc_consent": camp["require_ugc_consent"],
        "variants": camp["allowed_variants"],
    }


@app.post("/api/public/gift/{slug}/claim")
async def api_public_submit_claim(slug: str, payload: PublicClaimPayload) -> dict[str, Any]:
    camp = get_campaign_by_slug(slug)
    if not camp:
        raise HTTPException(status_code=404, detail="Gift campaign not found")

    if len(payload.variant_ids) > camp["max_items"]:
        raise HTTPException(
            status_code=400,
            detail=f"You can select up to {camp['max_items']} item(s) for this campaign.",
        )

    allowed_by_id = {v["variant_id"]: v for v in camp["allowed_variants"]}
    selected = [{**allowed_by_id[vid], "quantity": 1} for vid in payload.variant_ids if vid in allowed_by_id]
    if not selected:
        raise HTTPException(status_code=400, detail="Please select at least one eligible product.")

    claim = create_gift_claim(
        shop_domain=camp["shop_domain"],
        campaign_id=camp["id"],
        campaign_title=camp["title"],
        creator_name=payload.creator_name,
        creator_email=payload.creator_email,
        social_handle=payload.social_handle,
        platform=payload.platform,
        shipping_address={
            "address1": payload.address1,
            "address2": payload.address2,
            "city": payload.city,
            "province": payload.province,
            "zip": payload.zip,
            "country": payload.country,
        },
        selected_variants=selected,
        ugc_consent=payload.ugc_consent,
    )

    # Auto-create Draft Order if merchant disabled manual approval gate
    if not camp["require_approval"]:
        shop_row = ensure_shop(camp["shop_domain"])
        plan_info = PLANS.get(shop_row["plan"], PLANS["free"])
        if shop_row["monthly_gift_count"] < plan_info["monthly_limit"]:
            try:
                draft = await create_zero_dollar_draft_order(
                    shop=camp["shop_domain"],
                    access_token=shop_row.get("access_token", ""),
                    claim=claim,
                )
                claim = mark_claim_draft_created(
                    shop_domain=camp["shop_domain"],
                    claim_id=claim["id"],
                    draft_order_id=draft["id"],
                    draft_order_name=draft["name"],
                    draft_order_url=draft["adminUrl"],
                    mode=draft["mode"],
                )
            except Exception as exc:
                print(f"[Jomerx Seed] Auto-draft note: {exc}", flush=True)

    return {"status": "submitted", "claim_id": claim["id"], "claim_status": claim["status"]}


# --- BILLING & MANAGED PRICING ---

@app.post("/api/billing/subscribe")
async def api_subscribe(payload: SubscribePayload) -> dict[str, Any]:
    shop_domain = _resolve_shop(payload.shop)
    shop_row = ensure_shop(shop_domain)
    if payload.plan == "free":
        set_shop_plan(shop_domain, "free", "")
        return {"status": "updated", "plan": PLANS["free"], "confirmationUrl": None}

    base_url = os.getenv("APP_BASE_URL", "http://127.0.0.1:8092").rstrip("/")
    return_url = f"{base_url}/api/billing/callback?shop={shop_domain}&plan={payload.plan}"
    try:
        sub = await create_app_subscription(
            shop=shop_domain,
            access_token=shop_row.get("access_token", ""),
            plan_key=payload.plan,
            return_url=return_url,
        )
    except Exception as exc:
        err_str = str(exc)
        if "managed pricing" in err_str.lower() or "app pricing" in err_str.lower():
            store_handle = shop_domain.replace(".myshopify.com", "")
            app_handle = os.getenv("SHOPIFY_APP_HANDLE", "jomerx-seed-influencer-gifts").strip()
            return {
                "status": "redirect",
                "confirmationUrl": f"https://admin.shopify.com/store/{store_handle}/charges/{app_handle}/pricing_plans",
            }
        raise HTTPException(status_code=502, detail=f"Shopify Billing error: {exc}")

    if sub["mode"] == "demo":
        set_shop_plan(shop_domain, payload.plan, sub["subscriptionId"])
        return {"status": "updated", "plan": PLANS[payload.plan], "confirmationUrl": None}
    return {"status": "redirect", "confirmationUrl": sub["confirmationUrl"]}


@app.get("/api/billing/callback")
async def api_billing_callback(
    shop: str = Query(...),
    plan: str = Query(...),
    charge_id: str = Query(default=""),
) -> RedirectResponse:
    shop_domain = _resolve_shop(shop)
    if plan in PLANS:
        set_shop_plan(shop_domain, plan, charge_id)
    return RedirectResponse(url=f"/?shop={shop_domain}&upgraded={plan}")


# --- MANDATORY SHOPIFY COMPLIANCE & LIFECYCLE WEBHOOKS ---

async def _verify_webhook_or_401(request: Request, x_shopify_hmac_sha256: str | None) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.getenv("SHOPIFY_API_SECRET", "")
    if not verify_webhook_hmac(raw_body, x_shopify_hmac_sha256, secret):
        raise HTTPException(status_code=401, detail="Invalid Shopify webhook HMAC")
    try:
        return await request.json()
    except Exception:
        return {}


@app.post("/webhooks/app/uninstalled")
async def wh_app_uninstalled(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
    x_shopify_shop_domain: str | None = Header(default=None),
) -> JSONResponse:
    body = await _verify_webhook_or_401(request, x_shopify_hmac_sha256)
    shop = x_shopify_shop_domain or body.get("myshopify_domain") or ""
    if shop:
        mark_shop_uninstalled(shop)
    return JSONResponse({"status": "ok"})


@app.post("/webhooks/customers/data_request")
async def wh_customers_data_request(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
) -> JSONResponse:
    await _verify_webhook_or_401(request, x_shopify_hmac_sha256)
    return JSONResponse({"status": "ok", "handled": True})


@app.post("/webhooks/customers/redact")
async def wh_customers_redact(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
    x_shopify_shop_domain: str | None = Header(default=None),
) -> JSONResponse:
    body = await _verify_webhook_or_401(request, x_shopify_hmac_sha256)
    shop = x_shopify_shop_domain or body.get("shop_domain") or ""
    email = ((body.get("customer") or {}).get("email")) or ""
    redacted_count = redact_customer_by_email(shop, email) if (shop and email) else 0
    return JSONResponse({"status": "ok", "redacted_records": redacted_count})


@app.post("/webhooks/shop/redact")
async def wh_shop_redact(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
    x_shopify_shop_domain: str | None = Header(default=None),
) -> JSONResponse:
    body = await _verify_webhook_or_401(request, x_shopify_hmac_sha256)
    shop = x_shopify_shop_domain or body.get("shop_domain") or ""
    if shop:
        purge_shop_data(shop)
    return JSONResponse({"status": "ok", "purged": bool(shop)})
