"""Deterministic (zero-cost) Purchase Order parser for PDF, Excel (.xlsx), CSV, and raw text.

Optional OpenAI fallback can be enabled via OPENAI_API_KEY for unstructured/messy PDFs.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from typing import Any

import httpx
from openpyxl import load_workbook
from pypdf import PdfReader

SKU_HEADERS = {
    "sku", "item", "item code", "item #", "item no", "part", "part #", "part no",
    "code", "product code", "article", "article no", "barcode", "upc", "ean", "ref",
}
DESC_HEADERS = {
    "description", "product", "product name", "item description", "name", "title",
    "item name", "goods", "line item",
}
QTY_HEADERS = {
    "qty", "quantity", "units", "pcs", "pieces", "order qty", "ordered", "count", "box", "cases",
}
PRICE_HEADERS = {
    "unit price", "price", "rate", "cost", "unit cost", "net price", "wholesale", "each",
}

PO_NUM_RE = re.compile(
    r"(?:p\.?\s*o\.?\s*(?:no\.?|number|#)?|purchase\s+order\s*(?:no\.?|#)?|order\s*#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-_/]{2,24})",
    re.IGNORECASE,
)
BUYER_RE = re.compile(
    r"(?:buyer|bill\s+to|customer|company|ordered\s+by|from)\s*[:\-]\s*([A-Za-z0-9 &.,'\-]{2,60})",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
MONEY_RE = re.compile(r"^\s*[$€£]?\s*([0-9]+(?:[.,][0-9]{1,2})?)\s*[$€£]?\s*$")


def _clean_number(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    s = re.sub(r"[$€£,\s]", "", s)
    # Handle European decimal comma if no dot present
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _clean_qty(val: Any) -> int | None:
    num = _clean_number(val)
    if num is None or num <= 0:
        return None
    return max(1, int(round(num)))


def _detect_header_map(row: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row):
        norm = re.sub(r"\s+", " ", (cell or "").strip().lower())
        if not norm:
            continue
        if "sku" not in mapping and (norm in SKU_HEADERS or "sku" in norm or "part #" in norm):
            mapping["sku"] = idx
        elif "description" not in mapping and (norm in DESC_HEADERS or "desc" in norm or "product" in norm):
            mapping["description"] = idx
        elif "quantity" not in mapping and (norm in QTY_HEADERS or "qty" in norm or "quant" in norm):
            mapping["quantity"] = idx
        elif "unit_price" not in mapping and (norm in PRICE_HEADERS or "unit price" in norm or "price" in norm):
            mapping["unit_price"] = idx
    return mapping


def _extract_metadata_from_text(text: str) -> dict[str, str]:
    po_match = PO_NUM_RE.search(text)
    buyer_match = BUYER_RE.search(text)
    email_match = EMAIL_RE.search(text)
    return {
        "po_number": po_match.group(1).strip() if po_match else "",
        "buyer_name": buyer_match.group(1).strip().splitlines()[0] if buyer_match else "",
        "buyer_email": email_match.group(0).strip() if email_match else "",
    }


def _parse_rows_grid(rows: list[list[str]]) -> tuple[dict[str, str], list[dict[str, Any]]]:
    meta_lines: list[str] = []
    header_idx: int | None = None
    col_map: dict[str, int] = {}

    for i, row in enumerate(rows[:25]):
        non_empty = [c.strip() for c in row if (c or "").strip()]
        if not non_empty:
            continue
        candidate = _detect_header_map(row)
        if "quantity" in candidate and ("sku" in candidate or "description" in candidate):
            header_idx = i
            col_map = candidate
            break
        meta_lines.append(" ".join(non_empty))

    meta = _extract_metadata_from_text("\n".join(meta_lines))
    items: list[dict[str, Any]] = []

    if header_idx is None:
        # Fallback: treat rows as simple [SKU, Description, Qty, Price?]
        for row in rows:
            cells = [c.strip() for c in row if (c or "").strip()]
            if len(cells) < 2:
                continue
            qty = _clean_qty(cells[-1]) or (len(cells) >= 3 and _clean_qty(cells[-2]))
            if not qty:
                continue
            sku = cells[0]
            desc = cells[1] if len(cells) >= 3 else cells[0]
            price = _clean_number(cells[-1]) if len(cells) >= 4 else None
            if len(sku) <= 32 and not sku.lower().startswith(("total", "subtotal", "tax", "shipping")):
                items.append(
                    {
                        "raw_sku": sku,
                        "description": desc,
                        "quantity": qty,
                        "unit_price": price,
                    }
                )
        return meta, items

    for row in rows[header_idx + 1 :]:
        joined = " ".join(c.strip() for c in row if (c or "").strip()).lower()
        if not joined:
            continue
        if any(joined.startswith(stop) for stop in ("subtotal", "sub-total", "grand total", "total ", "tax", "shipping", "notes")):
            break

        sku = row[col_map["sku"]].strip() if "sku" in col_map and col_map["sku"] < len(row) else ""
        desc = row[col_map["description"]].strip() if "description" in col_map and col_map["description"] < len(row) else ""
        qty_raw = row[col_map["quantity"]] if "quantity" in col_map and col_map["quantity"] < len(row) else ""
        price_raw = row[col_map["unit_price"]] if "unit_price" in col_map and col_map["unit_price"] < len(row) else ""

        qty = _clean_qty(qty_raw)
        if not qty or (not sku and not desc):
            continue
        price = _clean_number(price_raw)
        items.append(
            {
                "raw_sku": sku,
                "description": desc or sku,
                "quantity": qty,
                "unit_price": price,
            }
        )

    return meta, items


def parse_csv_bytes(content: bytes) -> dict[str, Any]:
    text = content.decode("utf-8-sig", errors="replace")
    sample = text[:2048]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [[cell for cell in r] for r in reader]
    meta, items = _parse_rows_grid(rows)
    return {**meta, "items": items, "parser_engine": "csv-deterministic"}


def parse_xlsx_bytes(content: bytes) -> dict[str, Any]:
    wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    ws = wb.active
    rows: list[list[str]] = []
    for row in ws.iter_rows(values_only=True):
        rows.append(["" if c is None else str(c).strip() for c in row])
    wb.close()
    meta, items = _parse_rows_grid(rows)
    return {**meta, "items": items, "parser_engine": "xlsx-deterministic"}


# Pattern for structured PDF / email lines:
# e.g. "SKU-101 | Ceramic Coffee Mug 12oz | 24 | $8.50"
# or   "MUG-BLU-12   Ceramic Mug Blue   36   9.50   342.00"
# or   "24x MUG-BLU-12 Ceramic Mug Blue @ $9.50"
LINE_QTY_FIRST_RE = re.compile(
    r"^\s*(\d{1,5})\s*[xX×]\s+([A-Z0-9][A-Z0-9\-_.]{2,28})\s*(.*?)(?:@\s*[$€£]?(\d+(?:\.\d{1,2})?))?\s*$"
)
LINE_SKU_FIRST_RE = re.compile(
    r"^\s*([A-Z0-9][A-Z0-9\-_.]{2,24})\s+(.*?)\s+(\d{1,5})\s+[$€£]?(\d+(?:\.\d{1,2})?)(?:\s+[$€£]?\d+(?:\.\d{1,2})?)?\s*$"
)
LINE_SKU_DESC_QTY_RE = re.compile(
    r"^\s*([A-Z0-9][A-Z0-9\-_.]{2,24})\s+([A-Za-z][A-Za-z0-9 &.,'/\-()]{2,70}?)\s+(\d{1,5})\s*$"
)


def parse_plain_text(text: str, engine_label: str = "text-deterministic") -> dict[str, Any]:
    meta = _extract_metadata_from_text(text)
    items: list[dict[str, Any]] = []

    # Check if text is pipe/tab/comma delimited table first
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    delim_lines = [ln for ln in lines if ("|" in ln or "\t" in ln)]
    if len(delim_lines) >= 2:
        sep = "|" if sum("|" in ln for ln in delim_lines) >= sum("\t" in ln for ln in delim_lines) else "\t"
        grid = [[c.strip() for c in ln.split(sep)] for ln in lines]
        g_meta, g_items = _parse_rows_grid(grid)
        if g_items:
            for k, v in g_meta.items():
                if v and not meta.get(k):
                    meta[k] = v
            return {**meta, "items": g_items, "parser_engine": engine_label}

    skip_prefixes = (
        "purchase order", "p.o.", "po ", "bill to", "ship to", "buyer", "vendor",
        "date", "subtotal", "sub-total", "total", "tax", "shipping", "sku ", "item ",
        "page ", "notes", "terms", "payment",
    )

    for line in lines:
        low = line.lower()
        if any(low.startswith(p) for p in skip_prefixes):
            continue

        m1 = LINE_QTY_FIRST_RE.match(line)
        if m1:
            qty = int(m1.group(1))
            sku = m1.group(2).strip()
            desc = (m1.group(3) or "").strip(" -–|,") or sku
            price = _clean_number(m1.group(4)) if m1.group(4) else None
            items.append({"raw_sku": sku, "description": desc, "quantity": qty, "unit_price": price})
            continue

        m2 = LINE_SKU_FIRST_RE.match(line)
        if m2:
            sku = m2.group(1).strip()
            desc = m2.group(2).strip(" -–|,")
            qty = int(m2.group(3))
            price = _clean_number(m2.group(4))
            # Avoid matching dates like "2026-12-30 ..."
            if re.match(r"^\d{4}-\d{2}-\d{2}$", sku):
                continue
            items.append({"raw_sku": sku, "description": desc or sku, "quantity": qty, "unit_price": price})
            continue

        m3 = LINE_SKU_DESC_QTY_RE.match(line)
        if m3:
            sku = m3.group(1).strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}$", sku):
                continue
            items.append(
                {
                    "raw_sku": sku,
                    "description": m3.group(2).strip(),
                    "quantity": int(m3.group(3)),
                    "unit_price": None,
                }
            )

    return {**meta, "items": items, "parser_engine": engine_label}


async def _llm_fallback_parse(raw_text: str) -> dict[str, Any] | None:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key or not raw_text.strip():
        return None
    prompt = (
        "Extract purchase order metadata and line items as strict JSON with keys: "
        '{"po_number": str, "buyer_name": str, "buyer_email": str, '
        '"items": [{"raw_sku": str, "description": str, "quantity": int, "unit_price": float|null}]}.\n\n'
        f"DOCUMENT:\n{raw_text[:12000]}"
    )
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": os.getenv("OPENAI_PO_MODEL", "gpt-4o-mini"),
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                },
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                parsed["parser_engine"] = "openai-fallback"
                return parsed
    except Exception:
        return None
    return None


async def parse_purchase_order(
    filename: str = "",
    content: bytes | None = None,
    raw_text: str = "",
) -> dict[str, Any]:
    ext = os.path.splitext((filename or "").lower())[1]
    extracted_text = raw_text or ""

    if content:
        if ext in (".xlsx", ".xlsm"):
            res = parse_xlsx_bytes(content)
            if res["items"]:
                return res
        elif ext in (".csv", ".tsv"):
            res = parse_csv_bytes(content)
            if res["items"]:
                return res
        elif ext == ".pdf":
            reader = PdfReader(io.BytesIO(content))
            extracted_text = "\n".join((page.extract_text() or "") for page in reader.pages)
            res = parse_plain_text(extracted_text, engine_label="pdf-deterministic")
            if res["items"]:
                return res
        else:
            extracted_text = content.decode("utf-8-sig", errors="replace")
            res = parse_plain_text(extracted_text, engine_label="text-deterministic")
            if res["items"]:
                return res

    if extracted_text.strip():
        res = parse_plain_text(extracted_text, engine_label="text-deterministic")
        if res["items"]:
            return res
        llm_res = await _llm_fallback_parse(extracted_text)
        if llm_res and llm_res.get("items"):
            return llm_res
        return res

    return {
        "po_number": "",
        "buyer_name": "",
        "buyer_email": "",
        "items": [],
        "parser_engine": "empty",
    }
