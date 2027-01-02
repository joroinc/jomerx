"""Shopify Admin GraphQL, OAuth, Token Exchange (expiring=1), Billing, Webhooks & Demo Catalog for Jomerx Seed."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from typing import Any
from urllib.parse import urlencode

import httpx

from .store import PLANS

API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2025-01")
SHOP_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9\-]*\.myshopify\.com$")

DEMO_CATALOG: list[dict[str, Any]] = [
    {
        "variant_id": "gid://shopify/ProductVariant/2001",
        "sku": "HOOD-BLK-S",
        "title": "Heavyweight Organic Hoodie - Jet Black / S",
        "price": 78.00,
        "image_url": "",
        "inventory_quantity": 64,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/2002",
        "sku": "HOOD-BLK-M",
        "title": "Heavyweight Organic Hoodie - Jet Black / M",
        "price": 78.00,
        "image_url": "",
        "inventory_quantity": 110,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/2003",
        "sku": "HOOD-BLK-L",
        "title": "Heavyweight Organic Hoodie - Jet Black / L",
        "price": 78.00,
        "image_url": "",
        "inventory_quantity": 92,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/2004",
        "sku": "SERUM-GLOW-30",
        "title": "Vitamin C Radiance Face Serum 30ml",
        "price": 44.00,
        "image_url": "",
        "inventory_quantity": 240,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/2005",
        "sku": "CAP-OLV-OS",
        "title": "Washed Cotton Dad Cap - Olive / One Size",
        "price": 32.00,
        "image_url": "",
        "inventory_quantity": 180,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/2006",
        "sku": "TOTE-CANV-NAT",
        "title": "Studio Canvas Everyday Tote - Natural",
        "price": 28.00,
        "image_url": "",
        "inventory_quantity": 320,
    },
]


def is_shopify_configured() -> bool:
    return bool(os.getenv("SHOPIFY_API_KEY") and os.getenv("SHOPIFY_API_SECRET"))


def is_valid_shop_domain(shop: str) -> bool:
    return bool(SHOP_DOMAIN_RE.match((shop or "").strip()))


def verify_oauth_hmac(query_params: dict[str, str], api_secret: str) -> bool:
    received = query_params.get("hmac", "")
    if not received or not api_secret:
        return False
    pairs = sorted((k, v) for k, v in query_params.items() if k not in ("hmac", "signature"))
    message = urlencode(pairs)
    digest = hmac.new(api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, received)


def verify_webhook_hmac(raw_body: bytes, hmac_header: str | None, api_secret: str) -> bool:
    if not hmac_header or not api_secret:
        return False
    digest = hmac.new(api_secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    computed = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(computed, hmac_header.strip())


def build_install_url(shop: str, state: str) -> str:
    api_key = os.getenv("SHOPIFY_API_KEY", "").strip()
    scopes = os.getenv("SHOPIFY_SCOPES", "read_products,write_draft_orders,read_customers")
    base_url = os.getenv("APP_BASE_URL", "http://127.0.0.1:8092").rstrip("/")
    params = urlencode(
        {
            "client_id": api_key,
            "scope": scopes,
            "redirect_uri": f"{base_url}/auth/callback",
            "state": state,
        }
    )
    return f"https://{shop}/admin/oauth/authorize?{params}"


async def exchange_code_for_token(shop: str, code: str) -> str:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"https://{shop}/admin/oauth/access_token",
            json={
                "client_id": os.getenv("SHOPIFY_API_KEY", "").strip(),
                "client_secret": os.getenv("SHOPIFY_API_SECRET", "").strip(),
                "code": code,
            },
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])


async def exchange_id_token_for_offline_token(shop: str, id_token: str) -> str:
    base_payload = {
        "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
        "client_id": os.getenv("SHOPIFY_API_KEY", "").strip(),
        "client_secret": os.getenv("SHOPIFY_API_SECRET", "").strip(),
        "subject_token": id_token,
        "subject_token_type": "urn:ietf:params:oauth:token-type:id_token",
        "requested_token_type": "urn:shopify:params:oauth:token-type:offline-access-token",
    }
    last_err = ""
    async with httpx.AsyncClient(timeout=15.0) as client:
        for extra in ({"expiring": "1"}, {}):
            resp = await client.post(
                f"https://{shop}/admin/oauth/access_token",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                data={**base_payload, **extra},
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("access_token"):
                    return str(data["access_token"])
                last_err = f"Missing access_token: {data}"
            else:
                last_err = f"HTTP {resp.status_code}: {resp.text[:300]}"
    raise RuntimeError(f"Shopify Token Exchange failed ({last_err})")


async def _graphql(shop: str, access_token: str, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"https://{shop}/admin/api/{API_VERSION}/graphql.json",
            headers={
                "X-Shopify-Access-Token": access_token,
                "Content-Type": "application/json",
            },
            json={"query": query, "variables": variables or {}},
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("errors"):
            raise RuntimeError(f"Shopify GraphQL error: {data['errors']}")
        return data.get("data") or {}


async def fetch_shop_catalog(shop: str, access_token: str, limit: int = 100) -> list[dict[str, Any]]:
    if not access_token or shop.startswith("demo-"):
        return DEMO_CATALOG

    query = """
    query GetGiftCatalog($first: Int!) {
      productVariants(first: $first) {
        edges {
          node {
            id
            sku
            displayName
            price
            inventoryQuantity
            image { url }
            product { featuredImage { url } }
          }
        }
      }
    }
    """
    data = await _graphql(shop, access_token, query, {"first": min(100, limit)})
    edges = ((data.get("productVariants") or {}).get("edges")) or []
    catalog: list[dict[str, Any]] = []
    for edge in edges:
        node = edge.get("node") or {}
        img = (node.get("image") or {}).get("url") or (
            ((node.get("product") or {}).get("featuredImage") or {}).get("url")
        ) or ""
        catalog.append(
            {
                "variant_id": node.get("id", ""),
                "sku": node.get("sku") or "",
                "title": node.get("displayName") or "",
                "price": float(node.get("price") or 0.0),
                "image_url": img,
                "inventory_quantity": int(node.get("inventoryQuantity") or 0),
            }
        )
    return catalog


async def create_zero_dollar_draft_order(
    shop: str,
    access_token: str,
    claim: dict[str, Any],
) -> dict[str, Any]:
    """Create a $0.00 influencer gift Draft Order in Shopify with Level 2 shipping address & email."""
    variants = claim.get("selected_variants") or []
    if not access_token or shop.startswith("demo-"):
        fake_num = abs(hash(f"seed-{claim.get('id')}-{claim.get('creator_email')}")) % 9000 + 1000
        return {
            "id": f"gid://shopify/DraftOrder/{fake_num}",
            "name": f"#G{fake_num}",
            "adminUrl": f"https://{shop}/admin/draft_orders/{fake_num}",
            "mode": "demo",
        }

    gql_lines: list[dict[str, Any]] = []
    for v in variants:
        qty = max(1, int(v.get("quantity") or 1))
        if v.get("variant_id"):
            gql_lines.append({"variantId": v["variant_id"], "quantity": qty})
        else:
            gql_lines.append(
                {
                    "title": v.get("title") or "Influencer Gift Item",
                    "originalUnitPrice": "0.00",
                    "quantity": qty,
                }
            )

    addr = claim.get("shipping_address") or {}
    full_name = (claim.get("creator_name") or "").strip()
    parts = full_name.split(" ", 1)
    first_name = parts[0] if parts else "Creator"
    last_name = parts[1] if len(parts) > 1 else ""

    note = (
        f"Influencer Gift via Jomerx Seed | Campaign: {claim.get('campaign_title', '')} | "
        f"Creator: {full_name} ({claim.get('platform', 'Instagram')} {claim.get('social_handle', '')}) | "
        f"UGC Rights: {'Approved' if claim.get('ugc_consent') else 'Not granted'}"
    )

    shipping_input = {
        "firstName": first_name,
        "lastName": last_name or first_name,
        "address1": (addr.get("address1") or "").strip(),
        "address2": (addr.get("address2") or "").strip(),
        "city": (addr.get("city") or "").strip(),
        "province": (addr.get("province") or "").strip(),
        "zip": (addr.get("zip") or "").strip(),
        "country": (addr.get("country") or "United States").strip(),
    }
    shipping_input = {k: v for k, v in shipping_input.items() if v}

    draft_input: dict[str, Any] = {
        "lineItems": gql_lines,
        "appliedDiscount": {
            "description": "Influencer Gift (Jomerx Seed)",
            "title": "Influencer Gift",
            "value": 100.0,
            "valueType": "PERCENTAGE",
        },
        "email": (claim.get("creator_email") or "").strip() or None,
        "shippingAddress": shipping_input if shipping_input.get("address1") else None,
        "tags": ["jomerx-seed", "influencer-gift", (claim.get("platform") or "social").lower()],
        "note": note,
    }
    draft_input = {k: v for k, v in draft_input.items() if v is not None}

    mutation = """
    mutation SeedDraftOrderCreate($input: DraftOrderInput!) {
      draftOrderCreate(input: $input) {
        draftOrder {
          id
          name
        }
        userErrors {
          field
          message
        }
      }
    }
    """
    data = await _graphql(shop, access_token, mutation, {"input": draft_input})
    payload = data.get("draftOrderCreate") or {}
    errors = payload.get("userErrors") or []
    if errors:
        raise RuntimeError("; ".join(e.get("message", "Unknown error") for e in errors))
    draft = payload.get("draftOrder") or {}
    draft_gid = draft.get("id", "")
    numeric_id = draft_gid.rsplit("/", 1)[-1] if "/" in draft_gid else ""
    admin_url = (
        f"https://{shop}/admin/draft_orders/{numeric_id}"
        if numeric_id.isdigit()
        else f"https://{shop}/admin/draft_orders"
    )
    return {
        "id": draft_gid,
        "name": draft.get("name", ""),
        "adminUrl": admin_url,
        "mode": "shopify",
    }


async def fetch_active_subscription_plan(shop: str, access_token: str) -> tuple[str, str, bool] | None:
    if not access_token or shop.startswith("demo-"):
        return None
    query = """
    {
      currentAppInstallation {
        activeSubscriptions { id name status test }
      }
    }
    """
    try:
        data = await _graphql(shop, access_token, query)
        subs = ((data.get("currentAppInstallation") or {}).get("activeSubscriptions")) or []
        for sub in subs:
            if (sub.get("status") or "").upper() == "ACTIVE":
                low = (sub.get("name") or "").lower()
                is_test = bool(sub.get("test"))
                if "scale" in low:
                    return ("scale", sub.get("id", ""), is_test)
                if "pro" in low:
                    return ("pro", sub.get("id", ""), is_test)
        return ("free", "", False)
    except Exception:
        return None


async def is_partner_dev_store(shop: str, access_token: str) -> bool:
    if os.getenv("SHOPIFY_BILLING_TEST", "").strip() == "1":
        return True
    try:
        data = await _graphql(shop, access_token, "{ shop { plan { partnerDevelopment } } }")
        return bool(((data.get("shop") or {}).get("plan") or {}).get("partnerDevelopment"))
    except Exception:
        return False


async def create_app_subscription(
    shop: str,
    access_token: str,
    plan_key: str,
    return_url: str,
) -> dict[str, Any]:
    plan = PLANS[plan_key]
    if not access_token or shop.startswith("demo-"):
        return {
            "confirmationUrl": return_url,
            "subscriptionId": f"demo-sub-{plan_key}",
            "mode": "demo",
        }
    use_test = await is_partner_dev_store(shop, access_token)
    mutation = """
    mutation CreateSub($name: String!, $returnUrl: URL!, $price: Decimal!, $trialDays: Int!, $test: Boolean!) {
      appSubscriptionCreate(
        name: $name,
        returnUrl: $returnUrl,
        trialDays: $trialDays,
        test: $test,
        lineItems: [{
          plan: {
            appRecurringPricingDetails: {
              price: { amount: $price, currencyCode: USD }
              interval: EVERY_30_DAYS
            }
          }
        }]
      ) {
        confirmationUrl
        appSubscription { id status }
        userErrors { field message }
      }
    }
    """
    data = await _graphql(
        shop,
        access_token,
        mutation,
        {
            "name": f"Jomerx Seed - {plan['name']}",
            "returnUrl": return_url,
            "price": str(plan["price_usd"]),
            "trialDays": int(plan["trial_days"]),
            "test": use_test,
        },
    )
    payload = data.get("appSubscriptionCreate") or {}
    errors = payload.get("userErrors") or []
    if errors:
        raise RuntimeError("; ".join(e.get("message", "Billing error") for e in errors))
    sub = payload.get("appSubscription") or {}
    return {
        "confirmationUrl": payload.get("confirmationUrl", return_url),
        "subscriptionId": sub.get("id", ""),
        "mode": "shopify",
    }


async def register_app_webhooks(shop: str, access_token: str) -> bool:
    if not access_token or shop.startswith("demo-"):
        return False
    base_url = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        return False
    mutation = """
    mutation WebhookCreate($topic: WebhookSubscriptionTopic!, $callbackUrl: URL!) {
      webhookSubscriptionCreate(
        topic: $topic,
        webhookSubscription: { callbackUrl: $callbackUrl, format: JSON }
      ) {
        webhookSubscription { id }
        userErrors { field message }
      }
    }
    """
    topics = [
        ("APP_UNINSTALLED", f"{base_url}/webhooks/app/uninstalled"),
        ("CUSTOMERS_DATA_REQUEST", f"{base_url}/webhooks/customers/data_request"),
        ("CUSTOMERS_REDACT", f"{base_url}/webhooks/customers/redact"),
        ("SHOP_REDACT", f"{base_url}/webhooks/shop/redact"),
    ]
    any_ok = False
    for topic, url in topics:
        try:
            await _graphql(shop, access_token, mutation, {"topic": topic, "callbackUrl": url})
            any_ok = True
        except Exception:
            pass
    return any_ok
