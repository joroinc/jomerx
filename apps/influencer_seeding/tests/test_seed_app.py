"""Automated tests for Jomerx Seed (App #2) — campaigns, public claims, $0 Draft Orders, GDPR PII redact & HMAC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.influencer_seeding import app as seed_module


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "test_jomerx_seed.db"
    monkeypatch.setenv("JOMERX_SEED_DB_PATH", str(db_file))
    monkeypatch.setenv("SHOPIFY_API_SECRET", "seed_test_secret")
    monkeypatch.delenv("JOMERX_TELEMETRY_KEY", raising=False)
    with TestClient(seed_module.app) as c:
        yield c


def _sign(payload: bytes, secret: str = "seed_test_secret") -> str:
    return base64.b64encode(hmac.new(secret.encode(), payload, hashlib.sha256).digest()).decode()


def test_campaign_public_claim_and_approve_draft_order(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/privacy").status_code == 200
    assert client.get("/support").status_code == 200

    # Create campaign
    c_resp = client.post(
        "/api/campaigns",
        json={
            "shop": "demo-d2c-studio.myshopify.com",
            "title": "Summer Creator Drop",
            "brand_name": "Jomerx Demo Brand",
            "max_items": 2,
            "require_approval": True,
            "require_ugc_consent": True,
            "variant_ids": [
                "gid://shopify/ProductVariant/2001",
                "gid://shopify/ProductVariant/2004",
            ],
        },
    )
    assert c_resp.status_code == 200
    camp = c_resp.json()["campaign"]
    slug = camp["slug"]

    # Public creator form loads cleanly
    assert client.get(f"/gift/{slug}").status_code == 200
    meta = client.get(f"/api/public/gift/{slug}").json()
    assert len(meta["variants"]) == 2

    # Creator submits gift claim
    sub = client.post(
        f"/api/public/gift/{slug}/claim",
        json={
            "creator_name": "Elena Petrova",
            "creator_email": "elena@creator.example.com",
            "social_handle": "@elena.styles",
            "platform": "TikTok",
            "address1": "100 Congress Ave",
            "city": "Austin",
            "province": "TX",
            "zip": "78701",
            "country": "United States",
            "variant_ids": ["gid://shopify/ProductVariant/2001"],
            "ugc_consent": True,
        },
    )
    assert sub.status_code == 200
    claim_id = sub.json()["claim_id"]
    assert sub.json()["claim_status"] == "pending"

    # Merchant approves claim -> creates $0 Draft Order
    app_resp = client.post(f"/api/claims/{claim_id}/approve?shop=demo-d2c-studio.myshopify.com")
    assert app_resp.status_code == 200
    assert app_resp.json()["draft_order"]["name"].startswith("#G")
    assert app_resp.json()["claim"]["status"] == "draft_created"

    # Log creator's live post URL
    st_resp = client.post(
        f"/api/claims/{claim_id}/status",
        json={
            "shop": "demo-d2c-studio.myshopify.com",
            "status": "posted",
            "post_url": "https://tiktok.com/@elena.styles/video/12345",
        },
    )
    assert st_resp.status_code == 200
    assert st_resp.json()["claim"]["status"] == "posted"

    # Telemetry reflects gift order & 100% post rate
    tel = client.get("/api/telemetry").json()
    assert tel["total_events"] == 1
    assert tel["match_rate_pct"] == 100.0


def test_gdpr_customers_redact_scrubs_pii_and_hmac_401(client: TestClient) -> None:
    # Seed sample campaign + creator claim
    s = client.post("/api/campaigns/sample?shop=demo-d2c-studio.myshopify.com")
    assert s.status_code == 200

    payload = json.dumps(
        {
            "shop_domain": "demo-d2c-studio.myshopify.com",
            "customer": {"email": "maya.creator@example.com"},
        }
    ).encode("utf-8")

    # Invalid HMAC must return 401
    bad = client.post(
        "/webhooks/customers/redact",
        content=payload,
        headers={"X-Shopify-Hmac-Sha256": "bad_sig"},
    )
    assert bad.status_code == 401

    # Valid HMAC scrubs creator PII from gift_claims
    good = client.post(
        "/webhooks/customers/redact",
        content=payload,
        headers={
            "X-Shopify-Hmac-Sha256": _sign(payload),
            "X-Shopify-Shop-Domain": "demo-d2c-studio.myshopify.com",
        },
    )
    assert good.status_code == 200
    assert good.json()["redacted_records"] == 1

    boot = client.get("/api/bootstrap?shop=demo-d2c-studio.myshopify.com").json()
    assert boot["claims"][0]["creator_email"] == "[REDACTED]"
    assert boot["claims"][0]["shipping_address"] == {}


def test_oauth_redirect_and_entry_hmac_401(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHOPIFY_API_KEY", "seed_api_key_999")
    monkeypatch.setenv("SHOPIFY_API_SECRET", "seed_test_secret")

    redir = client.get("/?shop=new-brand.myshopify.com", follow_redirects=False)
    assert redir.status_code == 302
    assert "https://new-brand.myshopify.com/admin/oauth/authorize" in redir.headers["location"]

    bad_hmac = client.get("/?shop=new-brand.myshopify.com&hmac=forged", follow_redirects=False)
    assert bad_hmac.status_code == 401
