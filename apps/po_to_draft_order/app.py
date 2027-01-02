"""App #1: Jomerx PO — PDF, Excel & CSV Purchase Order to Shopify Draft Order."""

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

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from .matcher import match_line_items
from .parser import parse_purchase_order
from .shopify_client import (
    DEMO_CATALOG,
    build_install_url,
    create_app_subscription,
    create_shopify_draft_order,
    exchange_code_for_token,
    exchange_id_token_for_offline_token,
    fetch_active_subscription_plan,
    fetch_shop_catalog,
    is_shopify_configured,
    is_valid_shop_domain,
    register_uninstall_webhook,
    verify_oauth_hmac,
    verify_webhook_hmac,
)
from .store import (
    PLANS,
    count_sku_aliases,
    ensure_shop,
    get_recent_conversions,
    get_shop,
    get_sku_aliases,
    get_telemetry_summary,
    init_db,
    mark_shop_uninstalled,
    purge_shop_data,
    record_po_conversion,
    save_sku_alias,
    set_shop_plan,
)

APP_DIR = Path(__file__).resolve().parent
APP_VERSION = "1.0.0"
DEFAULT_DEMO_SHOP = "demo-wholesale-coffee.myshopify.com"

SAMPLE_B2B_PO_TEXT = """PURCHASE ORDER #: PO-2026-4819
Buyer: Alpine Bistro & Roastery LLC
Email: purchasing@alpinebistro.example.com

SKU | Description | Qty | Unit Price
MUG-CER-12-BLU | Artisan Ceramic Coffee Mug 12oz Blue | 36 | 8.50
ESP-CUP-04-WHT | Double Wall Espresso Cup 4oz White | 48 | 6.25
BUYER-V60-GLASS | Glass Pour Over Dripper V60 | 12 | 14.00
FILT-100PK | Unbleached Cone Paper Filters 100pk | 60 | 3.40
ETH-YIRG-1KG | Ethiopian Yirgacheffe Whole Bean 1kg | 18 | 19.80
"""

app = FastAPI(title="Jomerx PO: PDF & Excel to Draft Order", version=APP_VERSION)
_oauth_states: set[str] = set()


def _verify_shopify_session_jwt(token: str, secret: str) -> dict[str, Any] | None:
    """Verify HS256 Shopify App Bridge session JWT without external dependencies."""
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
        if secret and request.url.path != "/api/telemetry":
            token = auth.split(" ", 1)[1].strip()
            if _verify_shopify_session_jwt(token, secret) is None:
                return JSONResponse({"detail": "Invalid Shopify session token"}, status_code=401)
    return await call_next(request)


@app.on_event("startup")
async def _on_startup() -> None:
    init_db()
    ensure_shop(DEFAULT_DEMO_SHOP)


class AliasPayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    buyer_name: str = "*"
    raw_sku: str
    variant_id: str
    shopify_sku: str
    product_title: str
    unit_price: float = 0.0


class DraftOrderLine(BaseModel):
    raw_sku: str = ""
    title: str = ""
    variant_id: str | None = None
    shopify_sku: str = ""
    quantity: int = Field(default=1, ge=1)
    unit_price: float = Field(default=0.0, ge=0.0)
    remember_alias: bool = True


class CreateDraftOrderPayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    filename: str = "manual-po.txt"
    po_number: str = ""
    buyer_name: str = ""
    buyer_email: str = ""
    note: str = ""
    lines: list[DraftOrderLine]


class SubscribePayload(BaseModel):
    shop: str = DEFAULT_DEMO_SHOP
    plan: str = Field(..., pattern="^(free|starter|growth)$")


class TokenExchangePayload(BaseModel):
    shop: str
    id_token: str


def _resolve_shop(shop: str | None) -> str:
    candidate = (shop or "").strip().lower()
    if candidate and is_valid_shop_domain(candidate):
        return candidate
    return DEFAULT_DEMO_SHOP


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "app": "jomerx-po",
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
        # Shopify automated security check: reject forged HMAC on entry URL with 401
        if "hmac" in params and not verify_oauth_hmac(params, secret):
            raise HTTPException(status_code=401, detail="Invalid Shopify HMAC signature")

        existing = get_shop(clean_shop)
        needs_token = (
            not existing
            or not existing.get("access_token")
            or bool(existing.get("uninstalled_at"))
        )
        if id_token and needs_token:
            # Modern Shopify-managed installation: exchange session JWT for offline access token
            try:
                token = await exchange_id_token_for_offline_token(clean_shop, id_token)
                ensure_shop(clean_shop, access_token=token)
                await register_uninstall_webhook(clean_shop, token)
                needs_token = False
            except Exception as exc:
                print(f"[Jomerx PO] Server-side token exchange note for {clean_shop}: {exc}", flush=True)

        # For non-embedded top-level browser installs, redirect directly (302) to Shopify OAuth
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
<html lang="en"><head><meta charset="utf-8"><title>Jomerx PO — Privacy Policy</title>
<style>body{{font:15px/1.6 -apple-system,Segoe UI,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#1f2937}}h1,h2{{color:#111827}}</style>
</head><body>
<h1>Jomerx PO — Privacy Policy</h1>
<p><strong>Effective Date:</strong> December 2026 · <strong>Publisher:</strong> JOMERX Studio</p>
<h2>1. Information We Access</h2>
<p>When you install Jomerx PO from the Shopify App Store, we access only the Shopify Admin permissions required for core functionality: reading your product catalog (<code>read_products</code>), reading customer records for B2B matching (<code>read_customers</code>), and creating Draft Orders (<code>write_draft_orders</code>).</p>
<h2>2. Uploaded Purchase Orders</h2>
<p>Uploaded PDF, Excel, and CSV purchase orders are parsed in memory to extract SKUs, quantities, and unit prices. Original uploaded files are not permanently stored. We store only learned SKU-to-variant alias mappings and conversion summary logs (PO number, totals, Draft Order ID) tied to your shop domain.</p>
<h2>3. GDPR &amp; Mandatory Shopify Compliance</h2>
<p>Jomerx PO does not store personal end-customer PII outside Shopify. Upon receiving Shopify's <code>app/uninstalled</code> webhook we revoke stored access tokens immediately; upon receiving <code>shop/redact</code> we permanently purge all shop records, SKU aliases, and conversion history.</p>
<h2>4. Contact</h2>
<p>Questions or data requests: <a href="mailto:{support_email}">{support_email}</a></p>
</body></html>"""
    )


@app.get("/support", response_class=HTMLResponse)
async def support_page() -> HTMLResponse:
    support_email = os.getenv("SUPPORT_EMAIL", "support@jomerx.app")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Jomerx PO — Support &amp; Quick Start</title>
<style>body{{font:15px/1.6 -apple-system,Segoe UI,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;color:#1f2937}}h1,h2{{color:#111827}}code{{background:#f3f4f6;padding:2px 6px;border-radius:4px}}</style>
</head><body>
<h1>Jomerx PO — Support &amp; Quick Start</h1>
<p>Convert wholesale PDF, Excel (<code>.xlsx</code>), CSV, and emailed Purchase Orders into Shopify Draft Orders in seconds.</p>
<h2>Quick Start (3 Steps)</h2>
<ol>
  <li>Open <strong>Jomerx PO</strong> inside your Shopify Admin under <em>Apps</em>.</li>
  <li>Drop a customer PDF, Excel, or CSV Purchase Order (or paste an emailed order).</li>
  <li>Review any highlighted lines — Jomerx PO remembers your SKU fixes for future orders — then click <strong>Create Shopify Draft Order</strong>.</li>
</ol>
<h2>Plans &amp; Billing</h2>
<p>All subscriptions are billed securely through Shopify Billing API. You can downgrade or cancel anytime directly inside the app or by uninstalling the app.</p>
<h2>Need Help?</h2>
<p>Email us at <a href="mailto:{support_email}">{support_email}</a> (typical response time: under 24 hours).</p>
</body></html>"""
    )


@app.get("/api/sample-csv")
async def api_sample_csv() -> PlainTextResponse:
    csv_text = (
        "SKU,Description,Qty,Unit Price\n"
        "MUG-CER-12-BLU,Artisan Ceramic Coffee Mug 12oz Blue,36,8.50\n"
        "ESP-CUP-04-WHT,Double-Wall Espresso Cup 4oz White,48,6.25\n"
        "BUYER-V60-GLASS,Glass Pour-Over Coffee Dripper V60,12,14.00\n"
        "FILT-PAP-100,Unbleached Cone Paper Filters 100-Pack,60,3.40\n"
        "BEAN-ETH-1KG,Ethiopian Yirgacheffe Whole Bean 1kg,18,19.80\n"
    )
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="jomerx_sample_b2b_po.csv"'},
    )


# --- SHOPIFY OAUTH ---

@app.get("/auth/install")
async def auth_install(shop: str = Query(...)) -> RedirectResponse:
    if not is_valid_shop_domain(shop):
        raise HTTPException(status_code=400, detail="Invalid Shopify domain")
    if not is_shopify_configured():
        raise HTTPException(
            status_code=503,
            detail="SHOPIFY_API_KEY and SHOPIFY_API_SECRET are not configured yet.",
        )
    state = secrets.token_urlsafe(16)
    _oauth_states.add(state)
    return RedirectResponse(url=build_install_url(shop, state))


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
    await register_uninstall_webhook(shop, token)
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

    # Always exchange fresh App Bridge id_token so expiring offline tokens stay fresh
    try:
        token = await exchange_id_token_for_offline_token(clean_shop, payload.id_token)
        existing = get_shop(clean_shop)
        first_connect = not existing or not existing.get("access_token")
        ensure_shop(clean_shop, access_token=token)
        if first_connect:
            await register_uninstall_webhook(clean_shop, token)
        return {"status": "connected", "connected": True}
    except Exception as exc:
        print(f"[Jomerx PO] Client token exchange failed for {clean_shop}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail=str(exc))


# --- CORE PO WORKFLOW API ---

@app.get("/api/bootstrap")
async def api_bootstrap(shop: str | None = Query(default=None)) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    token = shop_row.get("access_token", "")
    if token and not shop_domain.startswith("demo-"):
        active = await fetch_active_subscription_plan(shop_domain, token)
        if active is not None:
            synced_plan, synced_sub_id, synced_is_test = active
            if (
                synced_plan != shop_row["plan"]
                or synced_sub_id != (shop_row.get("subscription_id") or "")
                or bool(synced_is_test) != bool(shop_row.get("is_test_plan"))
            ):
                shop_row = set_shop_plan(
                    shop_domain, synced_plan, synced_sub_id, is_test_plan=synced_is_test
                )
    plan_info = PLANS.get(shop_row["plan"], PLANS["free"])
    catalog = await fetch_shop_catalog(shop_domain, token)
    return {
        "shop": shop_domain,
        "mode": "shopify" if shop_row.get("access_token") else "demo",
        "shopify_configured": is_shopify_configured(),
        "plan": plan_info,
        "plans": list(PLANS.values()),
        "monthly_po_count": shop_row["monthly_po_count"],
        "monthly_limit": plan_info["monthly_limit"],
        "sku_aliases_count": count_sku_aliases(shop_domain),
        "catalog_count": len(catalog),
        "catalog": catalog,
        "recent_conversions": get_recent_conversions(shop_domain, limit=15),
    }


@app.post("/api/parse")
async def api_parse(
    shop: str = Form(default=DEFAULT_DEMO_SHOP),
    raw_text: str = Form(default=""),
    file: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    filename = file.filename if file and file.filename else "pasted-order.txt"
    content = await file.read() if file is not None else None

    if not content and not raw_text.strip():
        raise HTTPException(status_code=400, detail="Upload a PDF/XLSX/CSV file or paste PO text.")

    parsed = await parse_purchase_order(filename=filename, content=content, raw_text=raw_text)
    catalog = await fetch_shop_catalog(shop_domain, shop_row.get("access_token", ""))
    aliases = get_sku_aliases(shop_domain, buyer_key=parsed.get("buyer_name") or "*")
    matched = match_line_items(parsed.get("items") or [], catalog, aliases)

    return {
        "filename": filename,
        "parser_engine": parsed.get("parser_engine", "deterministic"),
        "po_number": parsed.get("po_number", ""),
        "buyer_name": parsed.get("buyer_name", ""),
        "buyer_email": parsed.get("buyer_email", ""),
        "lines": matched,
        "summary": {
            "total_lines": len(matched),
            "matched_lines": sum(1 for m in matched if m["status"] == "matched"),
            "review_lines": sum(1 for m in matched if m["status"] == "review"),
            "unmatched_lines": sum(1 for m in matched if m["status"] == "unmatched"),
            "estimated_total": round(sum(m["line_total"] for m in matched), 2),
        },
    }


@app.post("/api/sample-po")
async def api_sample_po(shop: str = Query(default=DEFAULT_DEMO_SHOP)) -> dict[str, Any]:
    shop_domain = _resolve_shop(shop)
    shop_row = ensure_shop(shop_domain)
    parsed = await parse_purchase_order(
        filename="Sample_B2B_PO_4819.pdf",
        raw_text=SAMPLE_B2B_PO_TEXT,
    )
    catalog = await fetch_shop_catalog(shop_domain, shop_row.get("access_token", ""))
    aliases = get_sku_aliases(shop_domain, buyer_key=parsed.get("buyer_name") or "*")
    matched = match_line_items(parsed.get("items") or [], catalog, aliases)
    return {
        "filename": "Sample_B2B_PO_4819.pdf",
        "parser_engine": "sample-b2b-po",
        "po_number": parsed.get("po_number", ""),
        "buyer_name": parsed.get("buyer_name", ""),
        "buyer_email": parsed.get("buyer_email", ""),
        "lines": matched,
        "summary": {
            "total_lines": len(matched),
            "matched_lines": sum(1 for m in matched if m["status"] == "matched"),
            "review_lines": sum(1 for m in matched if m["status"] == "review"),
            "unmatched_lines": sum(1 for m in matched if m["status"] == "unmatched"),
            "estimated_total": round(sum(m["line_total"] for m in matched), 2),
        },
    }


@app.post("/api/aliases")
async def api_save_alias(payload: AliasPayload) -> dict[str, Any]:
    shop_domain = _resolve_shop(payload.shop)
    save_sku_alias(
        shop_domain=shop_domain,
        raw_key=payload.raw_sku,
        variant_id=payload.variant_id,
        shopify_sku=payload.shopify_sku,
        product_title=payload.product_title,
        unit_price=payload.unit_price,
        buyer_key=payload.buyer_name or "*",
    )
    return {"status": "saved", "sku_aliases_count": count_sku_aliases(shop_domain)}


@app.post("/api/draft-orders")
async def api_create_draft_order(payload: CreateDraftOrderPayload) -> dict[str, Any]:
    if not payload.lines:
        raise HTTPException(status_code=400, detail="At least one line item is required.")

    shop_domain = _resolve_shop(payload.shop)
    shop_row = ensure_shop(shop_domain)
    plan_info = PLANS.get(shop_row["plan"], PLANS["free"])

    if shop_row["monthly_po_count"] >= plan_info["monthly_limit"]:
        raise HTTPException(
            status_code=402,
            detail=(
                f"Monthly quota reached ({shop_row['monthly_po_count']}/{plan_info['monthly_limit']} POs on "
                f"{plan_info['name']} plan). Upgrade to Starter or Growth to continue."
            ),
        )

    # Learn SKU mappings for future POs from this buyer
    aliases_saved = 0
    matched_count = 0
    total_amount = 0.0
    line_dicts: list[dict[str, Any]] = []

    for ln in payload.lines:
        total_amount += ln.unit_price * ln.quantity
        if ln.variant_id:
            matched_count += 1
            if ln.remember_alias and ln.raw_sku.strip():
                save_sku_alias(
                    shop_domain=shop_domain,
                    raw_key=ln.raw_sku,
                    variant_id=ln.variant_id,
                    shopify_sku=ln.shopify_sku,
                    product_title=ln.title,
                    unit_price=ln.unit_price,
                    buyer_key=payload.buyer_name or "*",
                )
                aliases_saved += 1
        line_dicts.append(ln.model_dump())

    try:
        draft = await create_shopify_draft_order(
            shop=shop_domain,
            access_token=shop_row.get("access_token", ""),
            line_items=line_dicts,
            po_number=payload.po_number,
            buyer_name=payload.buyer_name,
            buyer_email=payload.buyer_email,
            note=payload.note,
        )
    except Exception as exc:
        print(f"[Jomerx PO] draftOrderCreate failed for {shop_domain}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail=f"Shopify Draft Order error: {exc}")

    conv_id = record_po_conversion(
        shop_domain=shop_domain,
        filename=payload.filename,
        buyer_name=payload.buyer_name,
        po_number=payload.po_number,
        line_count=len(payload.lines),
        matched_count=matched_count,
        total_amount=total_amount,
        draft_order_id=draft["id"],
        draft_order_name=draft["name"],
        mode=draft["mode"],
    )

    updated_shop = get_shop(shop_domain) or shop_row
    return {
        "conversion_id": conv_id,
        "draft_order": draft,
        "aliases_saved": aliases_saved,
        "monthly_po_count": updated_shop["monthly_po_count"],
        "monthly_limit": plan_info["monthly_limit"],
        "sku_aliases_count": count_sku_aliases(shop_domain),
    }


# --- SHOPIFY BILLING API ---

@app.post("/api/billing/subscribe")
async def api_subscribe(payload: SubscribePayload) -> dict[str, Any]:
    shop_domain = _resolve_shop(payload.shop)
    shop_row = ensure_shop(shop_domain)
    if payload.plan == "free":
        set_shop_plan(shop_domain, "free", "")
        return {"status": "updated", "plan": PLANS["free"], "confirmationUrl": None}

    base_url = os.getenv("APP_BASE_URL", "http://127.0.0.1:8091").rstrip("/")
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
        # If Shopify Managed App Pricing is enabled, redirect cleanly to Shopify's hosted pricing plans page
        if "managed pricing" in err_str.lower() or "app pricing" in err_str.lower():
            store_handle = shop_domain.replace(".myshopify.com", "")
            app_handle = os.getenv("SHOPIFY_APP_HANDLE", "jomerx-po-pdf-to-draft-order").strip()
            return {
                "status": "redirect",
                "confirmationUrl": f"https://admin.shopify.com/store/{store_handle}/charges/{app_handle}/pricing_plans",
            }
        print(f"[Jomerx PO] appSubscriptionCreate failed for {shop_domain}: {exc}", flush=True)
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
    # Jomerx PO does not store personal customer PII beyond transient draft order creation
    return JSONResponse({"status": "ok", "stored_customer_pii": False})


@app.post("/webhooks/customers/redact")
async def wh_customers_redact(
    request: Request,
    x_shopify_hmac_sha256: str | None = Header(default=None),
) -> JSONResponse:
    await _verify_webhook_or_401(request, x_shopify_hmac_sha256)
    return JSONResponse({"status": "ok", "redacted": True})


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
