# Jomerx Seed (App #2) — Shopify App Store Launch Pack

All copy below is character-counted and pre-checked against Shopify App Store AI listing guidelines (zero unsubstantiated percentage claims, zero pricing text in screenshots).

---

## 1. App Store Listing Copy (Ready to Paste)

- **App Name (max 30 chars):** `Jomerx Seed: Influencer Gifts` *(29 chars)*
- **App Card Subtitle (max 62 chars):** `Private creator gift links that create $0 Draft Orders fast.` *(60 chars)*
- **Primary Category:** `Marketing and conversion` -> `Influencer marketing` *(or `Affiliate programs`)*
- **Secondary Category:** `Orders and shipping` -> `Orders` -> `Order editing`
- **Privacy Policy URL:** `https://jomerx-seed.onrender.com/privacy`
- **Support URL:** `https://jomerx-seed.onrender.com/support`

### App Introduction *(max 100 chars — 96 chars)*
```text
Send private influencer gift links, collect sizes and addresses, and create $0 Draft Orders fast.
```

### App Details *(max 500 chars — 461 chars)*
```text
Stop managing influencer product seeding in spreadsheets and DMs. Create a private gift campaign inside Shopify Admin, pick eligible products, and share your link with invited creators. Creators choose their own size and enter their shipping address and social handle—with zero leaked discount codes. Approve incoming claims in one click to create a $0 Shopify Draft Order ready for fulfillment, then log creator post links in one clean pipeline. Zero theme edits.
```

### Feature List *(5 bullets, each under 80 chars)*
```text
Private hosted gift links with zero leaked 100%-off coupon codes
```
```text
Creators pick exact product sizes, colors, and shipping addresses
```
```text
One-click merchant approval creates native $0 Shopify Draft Orders
```
```text
Optional UGC content rights consent checkbox on every gift claim
```
```text
Track creator seeding status and live Instagram or TikTok post links
```

### Search Terms *(5 keywords)*
`influencer gifting`, `product seeding`, `gift form`, `creator seeding`, `sample orders`

---

## 2. Managed Pricing Plans (Shopify Partner Dashboard)

| Plan | Internal Handle | Monthly Price | Trial | Allowance |
|---|---|---|---|---|
| **Free** | `free` | `$0` *(check Free for dev stores)* | None | Up to 5 gift orders / month |
| **Pro** | `pro` | `$29` | 7 days | Up to 100 gift orders / month |
| **Scale** | `scale` | `$69` | 7 days | Unlimited gift orders |

---

## 3. Protected Customer Data (Level 2)

In Shopify Dev Dashboard -> `Jomerx Seed` -> **Settings** -> **Protected customer data**:
- **Level 1: Customer data** -> `Select` -> *App functionality* (creating $0 gift Draft Orders)
- **Level 2: Protected customer fields:**
  - **First and last name** -> `Select` -> *App functionality* (recipient name for shipping influencer gifts)
  - **Email** -> `Select` -> *App functionality* (creator contact email attached to gift Draft Order)
  - **Address (shipping and billing)** -> `Select` -> *App functionality* (shipping address submitted by creator for gift fulfillment)
- **Data protection details (9 questions):** review & confirm (all HTTPS, no third-party sharing, automatic PII scrubbing on `customers/redact` and purge on `shop/redact`).

---

## 4. App Testing Information (For Shopify Reviewers)

- **Test account:**
  ```text
  No separate login credentials required. Jomerx Seed authenticates automatically inside Shopify Admin via Shopify OAuth and App Bridge.
  ```
- **Testing instructions:**
  ```text
  1. Install Jomerx Seed on your Shopify test store (no external account required).
  2. Open Apps -> Jomerx Seed: Influencer Gifts inside Shopify Admin.
  3. Click "Create Sample Campaign & Claim" (or create a custom campaign choosing any products from your catalog).
  4. Click "Open Form" on the campaign row to test the public creator gift form, pick an item, fill in a sample shipping address, and submit a claim.
  5. Return to the app admin and click "Approve & Create $0 Draft" on any pending claim to create a $0 Draft Order in Orders -> Drafts.
  6. Click "Log Post Link" on an approved claim to test tracking a creator's social post URL.
  ```
