# JOMERX — Shopify Micro-Apps Studio

**JOMERX** is the 3rd pillar in the JOREX / JOTRIX / JOMERX automated portfolio:
- **Tab 1 (`127.0.0.1:8765`)**: `JOREX` — Automated Forex Trading
- **Tab 2 (`127.0.0.1:8088`)**: `JOTRIX` — Data & API Marketplace (Apify + RapidAPI + MCP)
- **Tab 3 (`127.0.0.1:8090`)**: `JOMERX` — Shopify App Store Micro-SaaS Studio (0% Shopify commission up to $1M revenue)

---

## Structure

- `dashboard/` — Local **JOMERX Command Cockpit** (`http://127.0.0.1:8090/`), matching the exact JOREX/JOTRIX visual theme.
- `Launch_JOMERX_Cockpit.bat` — Standalone windowless launcher for Tab 3.
- `apps/po_to_draft_order/` — **App #1: Jomerx PO (PDF & Excel to Shopify Draft Order)**:
  - Deterministic zero-cost parser for `.pdf`, `.xlsx`, `.csv`, and pasted wholesale emails (plus optional `OPENAI_API_KEY` fallback for messy scanned PDFs).
  - **SKU Alias Memory** — remembers buyer-specific SKU fixes automatically.
  - Shopify OAuth 2.0, Admin GraphQL Catalog & Draft Order creation, Shopify Billing API (`Free / $29 Starter / $69 Growth`), and mandatory HMAC-verified GDPR webhooks.
  - Built-in **Demo Sandbox** on `http://127.0.0.1:8091/` so you can test immediately without Shopify credentials.

---

## Quick Local Commands

### Run JOMERX Command Cockpit (Tab 3)
Double-click `Launch_JOMERX_Cockpit.bat` inside `D:\Projects\Jomerx` (opens as a separate tab in your browser on `http://127.0.0.1:8090/`).

### Run App #1 Tests
```powershell
D:\Projects\Jomerx\.venv\Scripts\pytest.exe D:\Projects\Jomerx\apps\po_to_draft_order\tests\test_po_app.py -v
```

---

## Publishing App #1 to Shopify App Store (Next Steps)

1. Push `D:\Projects\Jomerx` to a private GitHub repo (e.g., `joroinc/jomerx`) and connect it to **Render** using the included `render.yaml` (`https://jomerx-po.onrender.com`).
2. Create your free **Shopify Partners** account at `https://partners.shopify.com` (enroll in the 0% revenue share plan — $19 one-time registration fee).
3. Create a new app in Shopify Partners:
   - **App URL:** `https://jomerx-po.onrender.com`
   - **Allowed redirection URL:** `https://jomerx-po.onrender.com/auth/callback`
   - **Scopes:** `read_products,write_draft_orders,read_customers`
   - **Compliance webhooks:**
     - `customers/data_request` -> `https://jomerx-po.onrender.com/webhooks/customers/data_request`
     - `customers/redact` -> `https://jomerx-po.onrender.com/webhooks/customers/redact`
     - `shop/redact` -> `https://jomerx-po.onrender.com/webhooks/shop/redact`
4. Copy `SHOPIFY_API_KEY` and `SHOPIFY_API_SECRET` into Render Environment Variables, plus set a random `JOMERX_TELEMETRY_KEY` (and paste the same URL + key into **JOMERX Command Cockpit -> Settings**).
5. Install on a free Shopify Development Store, record a 60-second demo video, and submit for Shopify App Review!
