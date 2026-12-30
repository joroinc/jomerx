"""Automated tests for Jomerx PO (App #1) — parsing, matching, SKU memory, webhooks, telemetry."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from apps.po_to_draft_order import app as po_module


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "test_jomerx_po.db"
    monkeypatch.setenv("JOMERX_PO_DB_PATH", str(db_file))
    monkeypatch.setenv("SHOPIFY_API_SECRET", "test_secret_123")
    monkeypatch.delenv("JOMERX_TELEMETRY_KEY", raising=False)
    with TestClient(po_module.app) as c:
        yield c


def _make_xlsx_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["PURCHASE ORDER #:", "PO-XLSX-7788"])
    ws.append(["Buyer:", "Nordic Coffee Co"])
    ws.append([])
    ws.append(["SKU", "Description", "Qty", "Unit Price"])
    ws.append(["MUG-CER-12-BLU", "Ceramic Mug Blue", 24, 8.50])
    ws.append(["CUSTOM-KETTLE-900", "Gooseneck Kettle 900ml", 10, 26.00])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_health_and_bootstrap(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["gdpr_webhooks_ready"] is True

    b = client.get("/api/bootstrap")
    assert b.status_code == 200
    data = b.json()
    assert data["catalog_count"] == 10
    assert data["plan"]["key"] == "free"


def test_parse_xlsx_and_sku_memory_learning(client: TestClient) -> None:
    xlsx = _make_xlsx_bytes()
    r = client.post(
        "/api/parse",
        data={"shop": "demo-wholesale-coffee.myshopify.com"},
        files={
            "file": (
                "nordic_po.xlsx",
                xlsx,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert r.status_code == 200
    parsed = r.json()
    assert parsed["po_number"] == "PO-XLSX-7788"
    assert parsed["buyer_name"] == "Nordic Coffee Co"
    assert len(parsed["lines"]) == 2
    assert parsed["lines"][0]["match_reason"] == "exact_sku"
    assert parsed["lines"][0]["status"] == "matched"

    # Now create Draft Order while mapping CUSTOM-KETTLE-900 -> KETL-GOOS-900 and remembering alias
    create_resp = client.post(
        "/api/draft-orders",
        json={
            "shop": "demo-wholesale-coffee.myshopify.com",
            "filename": "nordic_po.xlsx",
            "po_number": "PO-XLSX-7788",
            "buyer_name": "Nordic Coffee Co",
            "lines": [
                {
                    "raw_sku": "MUG-CER-12-BLU",
                    "title": "Artisan Ceramic Coffee Mug 12oz - Cobalt Blue",
                    "variant_id": "gid://shopify/ProductVariant/1001",
                    "shopify_sku": "MUG-CER-12-BLU",
                    "quantity": 24,
                    "unit_price": 8.50,
                    "remember_alias": True,
                },
                {
                    "raw_sku": "CUSTOM-KETTLE-900",
                    "title": "Stainless Steel Gooseneck Pour Kettle 900ml",
                    "variant_id": "gid://shopify/ProductVariant/1008",
                    "shopify_sku": "KETL-GOOS-900",
                    "quantity": 10,
                    "unit_price": 26.00,
                    "remember_alias": True,
                },
            ],
        },
    )
    assert create_resp.status_code == 200
    created = create_resp.json()
    assert created["draft_order"]["name"].startswith("#D")
    assert created["monthly_po_count"] == 1
    assert created["aliases_saved"] == 2

    # Re-upload the exact same XLSX: CUSTOM-KETTLE-900 must now match via learned_memory at 100%!
    r2 = client.post(
        "/api/parse",
        data={"shop": "demo-wholesale-coffee.myshopify.com"},
        files={"file": ("nordic_po.xlsx", xlsx, "application/octet-stream")},
    )
    assert r2.status_code == 200
    line2 = r2.json()["lines"][1]
    assert line2["match_reason"] == "learned_memory"
    assert line2["confidence"] == 100.0
    assert line2["matched_variant"]["sku"] == "KETL-GOOS-900"

    # Telemetry should reflect the conversion and learned aliases
    tel = client.get("/api/telemetry").json()
    assert tel["total_events"] == 1
    assert tel["sku_aliases_learned"] >= 2


def test_parse_csv_and_sample_po(client: TestClient) -> None:
    csv_bytes = (
        "SKU,Description,Qty,Unit Price\n"
        "BEAN-ETH-1KG,Ethiopian Whole Bean,12,19.80\n"
        "FILT-PAP-100,Cone Paper Filters,50,3.40\n"
    ).encode("utf-8")
    r = client.post(
        "/api/parse",
        data={"shop": "demo-wholesale-coffee.myshopify.com"},
        files={"file": ("order.csv", csv_bytes, "text/csv")},
    )
    assert r.status_code == 200
    assert r.json()["summary"]["matched_lines"] == 2

    s = client.post("/api/sample-po")
    assert s.status_code == 200
    assert s.json()["summary"]["total_lines"] == 5


def test_gdpr_webhooks_require_valid_hmac_and_purge_shop(client: TestClient) -> None:
    payload = json.dumps({"shop_domain": "demo-wholesale-coffee.myshopify.com"}).encode("utf-8")

    # Invalid HMAC must return 401 (tested strictly by Shopify App Review)
    bad = client.post(
        "/webhooks/shop/redact",
        content=payload,
        headers={"X-Shopify-Hmac-Sha256": "invalid_sig", "Content-Type": "application/json"},
    )
    assert bad.status_code == 401

    # Valid HMAC must return 200 and purge shop data
    sig = base64.b64encode(
        hmac.new(b"test_secret_123", payload, hashlib.sha256).digest()
    ).decode("utf-8")
    good = client.post(
        "/webhooks/shop/redact",
        content=payload,
        headers={
            "X-Shopify-Hmac-Sha256": sig,
            "X-Shopify-Shop-Domain": "demo-wholesale-coffee.myshopify.com",
            "Content-Type": "application/json",
        },
    )
    assert good.status_code == 200
    assert good.json()["purged"] is True


def test_compliance_pages_sample_csv_and_oauth_redirect(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/privacy").status_code == 200
    assert client.get("/support").status_code == 200

    csv_resp = client.get("/api/sample-csv")
    assert csv_resp.status_code == 200
    assert "MUG-CER-12-BLU" in csv_resp.text

    # When Shopify credentials are configured, an uninstalled shop visiting / must redirect directly to Shopify OAuth
    monkeypatch.setenv("SHOPIFY_API_KEY", "test_api_key_999")
    monkeypatch.setenv("SHOPIFY_API_SECRET", "test_secret_123")
    redir = client.get("/?shop=brand-new-store.myshopify.com", follow_redirects=False)
    assert redir.status_code == 302
    assert "https://brand-new-store.myshopify.com/admin/oauth/authorize" in redir.headers["location"]

    # Forged HMAC on entry URL must be rejected with 401
    bad_hmac = client.get("/?shop=brand-new-store.myshopify.com&hmac=forged", follow_redirects=False)
    assert bad_hmac.status_code == 401
