"""Shopify Admin GraphQL, OAuth, Billing API, HMAC Verification & Demo Sandbox Catalog."""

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
        "variant_id": "gid://shopify/ProductVariant/1001",
        "sku": "MUG-CER-12-BLU",
        "barcode": "501234500101",
        "title": "Artisan Ceramic Coffee Mug 12oz - Cobalt Blue",
        "price": 8.50,
        "inventory_quantity": 420,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1002",
        "sku": "MUG-CER-12-BLK",
        "barcode": "501234500102",
        "title": "Artisan Ceramic Coffee Mug 12oz - Matte Black",
        "price": 8.50,
        "inventory_quantity": 310,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1003",
        "sku": "ESP-CUP-04-WHT",
        "barcode": "501234500103",
        "title": "Double-Wall Espresso Cup 4oz - Gloss White",
        "price": 6.25,
        "inventory_quantity": 580,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1004",
        "sku": "POUR-DRIP-V60",
        "barcode": "501234500104",
        "title": "Glass Pour-Over Coffee Dripper V60",
        "price": 14.00,
        "inventory_quantity": 195,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1005",
        "sku": "FILT-PAP-100",
        "barcode": "501234500105",
        "title": "Unbleached Cone Paper Filters (100-Pack)",
        "price": 3.40,
        "inventory_quantity": 1200,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1006",
        "sku": "BEAN-ETH-1KG",
        "barcode": "501234500106",
        "title": "Single Origin Ethiopian Yirgacheffe Whole Bean 1kg",
        "price": 19.80,
        "inventory_quantity": 140,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1007",
        "sku": "BEAN-COL-1KG",
        "barcode": "501234500107",
        "title": "Colombian Supremo Medium Roast Whole Bean 1kg",
        "price": 17.50,
        "inventory_quantity": 260,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1008",
        "sku": "KETL-GOOS-900",
        "barcode": "501234500108",
        "title": "Stainless Steel Gooseneck Pour Kettle 900ml",
        "price": 26.00,
        "inventory_quantity": 85,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1009",
        "sku": "TUMB-TRV-16-OLV",
        "barcode": "501234500109",
        "title": "Insulated Travel Tumbler 16oz - Olive Green",
        "price": 12.75,
        "inventory_quantity": 300,
    },
    {
        "variant_id": "gid://shopify/ProductVariant/1010",
        "sku": "SYRP-VAN-750",
        "barcode": "501234500110",
        "title": "Organic Madagascar Vanilla Barista Syrup 750ml",
        "price": 7.90,
        "inventory_quantity": 215,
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
    api_key = os.getenv("SHOPIFY_API_KEY", "")
    scopes = os.getenv("SHOPIFY_SCOPES", "read_products,write_draft_orders,read_customers")
    base_url = os.getenv("APP_BASE_URL", "http://127.0.0.1:8091").rstrip("/")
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
                "client_id": os.getenv("SHOPIFY_API_KEY", ""),
                "client_secret": os.getenv("SHOPIFY_API_SECRET", ""),
                "code": code,
            },
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])


async def exchange_id_token_for_offline_token(shop: str, id_token: str) -> str:
    """Shopify-managed installation Token Exchange (converts embedded session JWT into offline token).

    Tries expiring=1 first (mandatory for 2025/2026 Dev Dashboard apps), then falls back to legacy non-expiring.
    """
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


async def fetch_shop_catalog(shop: str, access_token: str, limit: int = 250) -> list[dict[str, Any]]:
    if not access_token or shop.startswith("demo-"):
        return DEMO_CATALOG

    query = """
    query GetCatalog($first: Int!) {
      productVariants(first: $first) {
        edges {
          node {
            id
            sku
            barcode
            displayName
            price
            inventoryQuantity
          }
        }
      }
    }
    """
    data = await _graphql(shop, access_token, query, {"first": min(250, limit)})
    edges = ((data.get("productVariants") or {}).get("edges")) or []
    catalog: list[dict[str, Any]] = []
    for edge in edges:
        node = edge.get("node") or {}
        catalog.append(
            {
                "variant_id": node.get("id", ""),
                "sku": node.get("sku") or "",
                "barcode": node.get("barcode") or "",
                "title": node.get("displayName") or "",
                "price": float(node.get("price") or 0.0),
                "inventory_quantity": int(node.get("inventoryQuantity") or 0),
            }
        )
    return catalog


async def create_shopify_draft_order(
    shop: str,
    access_token: str,
    line_items: list[dict[str, Any]],
    po_number: str = "",
    buyer_name: str = "",
    buyer_email: str = "",
    note: str = "",
) -> dict[str, Any]:
    if not access_token or shop.startswith("demo-"):
        fake_num = abs(hash(f"{po_number}-{buyer_name}-{len(line_items)}")) % 9000 + 1000
        return {
            "id": f"gid://shopify/DraftOrder/{fake_num}",
            "name": f"#D{fake_num}",
            "invoiceUrl": f"https://{shop}/admin/draft_orders/{fake_num}",
            "mode": "demo",
        }

    gql_lines: list[dict[str, Any]] = []
    for ln in line_items:
        qty = max(1, int(ln.get("quantity") or 1))
        if ln.get("variant_id"):
            gql_lines.append({"variantId": ln["variant_id"], "quantity": qty})
        else:
            gql_lines.append(
                {
                    "title": ln.get("title") or ln.get("raw_sku") or "Custom B2B Item",
                    "originalUnitPrice": str(round(float(ln.get("unit_price") or 0.0), 2)),
                    "quantity": qty,
                }
            )

    note_parts = []
    if buyer_name:
        note_parts.append(f"Buyer: {buyer_name}")
    if buyer_email:
        note_parts.append(f"Contact: {buyer_email}")
    if note:
        note_parts.append(note)
    note_parts.append("Imported by Jomerx PO")

    # Note: We intentionally keep buyer email in the order note rather than DraftOrderInput.email
    # so merchants don't get blocked by Shopify Protected Customer Data (Level 2) restrictions.
    draft_input: dict[str, Any] = {
        "lineItems": gql_lines,
        "poNumber": po_number or None,
        "tags": ["jomerx-po", "wholesale"],
        "note": " | ".join(note_parts),
    }
    draft_input = {k: v for k, v in draft_input.items() if v is not None}

    mutation = """
    mutation DraftOrderCreate($input: DraftOrderInput!) {
      draftOrderCreate(input: $input) {
        draftOrder {
          id
          name
          invoiceUrl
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
        else draft.get("invoiceUrl", "")
    )
    return {
        "id": draft_gid,
        "name": draft.get("name", ""),
        "invoiceUrl": admin_url,
        "adminUrl": admin_url,
        "mode": "shopify",
    }


async def is_partner_dev_store(shop: str, access_token: str) -> bool:
    """Detect Shopify Development Stores so Billing API uses test=true on dev/review stores and test=false on real merchants."""
    if os.getenv("SHOPIFY_BILLING_TEST", "").strip() == "1":
        return True
    try:
        data = await _graphql(shop, access_token, "{ shop { plan { partnerDevelopment } } }")
        return bool(((data.get("shop") or {}).get("plan") or {}).get("partnerDevelopment"))
    except Exception:
        return False


async def fetch_active_subscription_plan(shop: str, access_token: str) -> tuple[str, str, bool] | None:
    """Read active Shopify subscription (plan_key, sub_id, is_test_charge)."""
    if not access_token or shop.startswith("demo-"):
        return None
    query = """
    {
      currentAppInstallation {
        activeSubscriptions {
          id
          name
          status
          test
        }
      }
    }
    """
    try:
        data = await _graphql(shop, access_token, query)
        subs = ((data.get("currentAppInstallation") or {}).get("activeSubscriptions")) or []
        for sub in subs:
            if (sub.get("status") or "").upper() == "ACTIVE":
                name_low = (sub.get("name") or "").lower()
                is_test = bool(sub.get("test"))
                if "growth" in name_low:
                    return ("growth", sub.get("id", ""), is_test)
                if "starter" in name_low or "pro" in name_low:
                    return ("starter", sub.get("id", ""), is_test)
        return ("free", "", False)
    except Exception:
        return None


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

    use_test_charge = await is_partner_dev_store(shop, access_token)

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
            "name": f"Jomerx PO - {plan['name']}",
            "returnUrl": return_url,
            "price": str(plan["price_usd"]),
            "trialDays": int(plan["trial_days"]),
            "test": use_test_charge,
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


async def register_uninstall_webhook(shop: str, access_token: str) -> bool:
    """Register app/uninstalled and mandatory GDPR compliance webhooks via GraphQL."""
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
