# Jomerx PO — Shopify App Store Launch Pack

Everything you need to deploy **App #1 (`Jomerx PO`)** to Render and submit it to the **Shopify App Store**.

---

## 1. App Store Listing Copy (Ready to Paste)

- **App Name (max 30 chars):** `Jomerx PO: PDF to Draft Order` *(29 chars)*
- **Tagline / Subtitle:** `Turn wholesale PDF, Excel & CSV purchase orders into Shopify Draft Orders in 1 click.`
- **Primary Category:** `Orders and shipping` -> `Wholesale / B2B` (or `Draft orders`)
- **Search Keywords:** `purchase order`, `pdf to draft order`, `b2b order entry`, `wholesale draft order`, `csv to draft order`, `excel purchase order`
- **Privacy Policy URL:** `https://jomerx-po.onrender.com/privacy`
- **Support URL:** `https://jomerx-po.onrender.com/support`

### Key Benefits (3 Bullets)
1. **Zero manual typing:** Drop any wholesale PDF, Excel (`.xlsx`), CSV, or pasted email PO to extract SKUs, quantities, and unit prices instantly.
2. **Remembers every buyer's SKUs:** Fix a customer's custom part code once and Jomerx PO automatically matches it with 100% accuracy on every future order.
3. **100% Admin-only & safe:** Lives cleanly inside your Shopify Admin without touching your storefront theme code, and creates native Shopify Draft Orders ready to invoice.

### Pricing Plans (Shopify Billing API)
| Plan | Price | Included Quota | Trial |
|---|---|---|---|
| **Free** | `$0 / month` | Up to 15 POs / month | Free forever |
| **Starter** | `$29 / month` | Up to 150 POs / month | 7-day free trial |
| **Growth** | `$69 / month` | Up to 600 POs / month | 7-day free trial |

---

## 2. Step-by-Step Deployment Checklist

### Step A — Push `D:\Projects\Jomerx` to GitHub
1. Create a new **private** repository on GitHub: `jomerx` (e.g., `https://github.com/joroinc/jomerx`).
2. Run inside `D:\Projects\Jomerx`:
   ```powershell
   git remote add origin https://github.com/joroinc/jomerx.git
   git branch -M main
   git push -u origin main
   ```

### Step B — Deploy on Render (Free Tier / Docker)
1. Go to **Render Dashboard** -> **New +** -> **Blueprint** (or **Web Service**).
2. Connect your `jomerx` GitHub repo — Render automatically detects `render.yaml` + `Dockerfile`.
3. Set Environment Variables in Render:
   - `APP_BASE_URL` = your live Render URL (e.g., `https://jomerx-po.onrender.com`)
   - `JOMERX_TELEMETRY_KEY` = any random secret string (paste the same URL + key into **JOMERX Command Cockpit -> Settings**!)
   - `SHOPIFY_API_KEY` & `SHOPIFY_API_SECRET` (from Step C below)
   - `SUPPORT_EMAIL` = your support email

### Step C — Shopify Partners & 0% RevShare Setup
1. Sign in / register at `https://partners.shopify.com` (Organization name: **JOMERX**).
2. Enroll in the **Shopify App Store 0% Revenue Share Plan** (one-time `$19` registration fee — 0% Shopify commission on your first `$1,000,000` lifetime revenue).
3. Go to **Apps** -> **Create app** -> **Create app manually**:
   - Name: `Jomerx PO: PDF to Draft Order`
   - App URL: `https://jomerx-po.onrender.com`
   - Allowed redirection URL: `https://jomerx-po.onrender.com/auth/callback`
   - Copy **Client ID** (`SHOPIFY_API_KEY`) and **Client secret** (`SHOPIFY_API_SECRET`) into Render and redeploy.
4. Under **Configuration -> Compliance webhooks**, enter:
   - `customers/data_request` -> `https://jomerx-po.onrender.com/webhooks/customers/data_request`
   - `customers/redact` -> `https://jomerx-po.onrender.com/webhooks/customers/redact`
   - `shop/redact` -> `https://jomerx-po.onrender.com/webhooks/shop/redact`
5. Create a free **Development Store** with a few sample products with SKUs -> click **Test your app** -> verify OAuth install, uploading `https://jomerx-po.onrender.com/api/sample-csv`, and creating a real Draft Order!

### Step D — Submit for Shopify App Review
- Paste the Reviewer Test Note:
  > *"1. Install the app on your test store. 2. Click 'Load Sample B2B PO' or download `/api/sample-csv` and upload it. 3. Map any SKU via the dropdown and click 'Create Shopify Draft Order' to see the native Draft Order created in Shopify Admin -> Orders -> Drafts."*
- Upload 3 clean screenshots (Upload screen, SKU Matching Review table, Created Draft Order in Shopify Admin) + 1200×1200 App Icon (your JOMERX **J** logo).
