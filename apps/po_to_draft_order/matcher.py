"""Catalog matcher combining Learned SKU Memory + Exact SKU/Barcode + Fuzzy Similarity."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from .store import normalize_alias_key


def _norm_code(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (code or "").lower())


def _token_similarity(a: str, b: str) -> float:
    a_clean = re.sub(r"[^a-z0-9\s]", " ", (a or "").lower()).strip()
    b_clean = re.sub(r"[^a-z0-9\s]", " ", (b or "").lower()).strip()
    if not a_clean or not b_clean:
        return 0.0
    seq_ratio = SequenceMatcher(None, a_clean, b_clean).ratio()
    a_toks = set(a_clean.split())
    b_toks = set(b_clean.split())
    jaccard = len(a_toks & b_toks) / max(1, len(a_toks | b_toks))
    return round(0.55 * seq_ratio + 0.45 * jaccard, 4)


def match_line_items(
    parsed_items: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    aliases: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    by_variant_id = {c["variant_id"]: c for c in catalog}
    by_norm_sku = {_norm_code(c.get("sku", "")): c for c in catalog if c.get("sku")}
    by_norm_barcode = {
        _norm_code(c.get("barcode", "")): c for c in catalog if c.get("barcode")
    }

    matched_lines: list[dict[str, Any]] = []

    for idx, item in enumerate(parsed_items, start=1):
        raw_sku = (item.get("raw_sku") or "").strip()
        desc = (item.get("description") or "").strip()
        qty = max(1, int(item.get("quantity") or 1))
        po_price = item.get("unit_price")

        alias_key_sku = normalize_alias_key(raw_sku)
        alias_key_desc = normalize_alias_key(desc)
        norm_raw_code = _norm_code(raw_sku)

        chosen: dict[str, Any] | None = None
        confidence = 0.0
        reason = "unmatched"

        # 1. Learned SKU Alias Memory (highest priority!)
        mem = aliases.get(alias_key_sku) or aliases.get(alias_key_desc)
        if mem and mem["variant_id"] in by_variant_id:
            chosen = by_variant_id[mem["variant_id"]]
            confidence = 1.0
            reason = "learned_memory"
        # 2. Exact SKU or Barcode match
        elif norm_raw_code and norm_raw_code in by_norm_sku:
            chosen = by_norm_sku[norm_raw_code]
            confidence = 0.99
            reason = "exact_sku"
        elif norm_raw_code and norm_raw_code in by_norm_barcode:
            chosen = by_norm_barcode[norm_raw_code]
            confidence = 0.98
            reason = "exact_barcode"

        # Compute ranked candidate list for suggestions / fuzzy fallback
        scored: list[tuple[float, dict[str, Any]]] = []
        for c in catalog:
            sku_score = (
                SequenceMatcher(None, norm_raw_code, _norm_code(c.get("sku", ""))).ratio()
                if norm_raw_code and c.get("sku")
                else 0.0
            )
            title_score = _token_similarity(f"{raw_sku} {desc}".strip(), c.get("title", ""))
            score = round(max(sku_score * 0.92, title_score), 4)
            scored.append((score, c))
        scored.sort(key=lambda x: x[0], reverse=True)

        if chosen is None and scored and scored[0][0] >= 0.55:
            confidence, chosen = scored[0]
            reason = "fuzzy_match"

        if confidence >= 0.85:
            status = "matched"
        elif confidence >= 0.55:
            status = "review"
        else:
            status = "unmatched"

        unit_price = (
            float(po_price)
            if po_price is not None
            else (float(chosen["price"]) if chosen else 0.0)
        )

        matched_lines.append(
            {
                "line_no": idx,
                "raw_sku": raw_sku,
                "description": desc,
                "quantity": qty,
                "po_unit_price": po_price,
                "unit_price": round(unit_price, 2),
                "line_total": round(unit_price * qty, 2),
                "status": status,
                "confidence": round(confidence * 100, 1),
                "match_reason": reason,
                "matched_variant": chosen,
                "candidates": [
                    {
                        "variant_id": c["variant_id"],
                        "sku": c["sku"],
                        "title": c["title"],
                        "price": c["price"],
                        "score": round(sc * 100, 1),
                    }
                    for sc, c in scored[:4]
                ],
            }
        )

    return matched_lines
