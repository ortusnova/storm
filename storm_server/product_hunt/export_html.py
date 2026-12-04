"""Standalone, CSP-safe interactive HTML renderer for Product Hunt (used for preview, download, and Cloudflare Pages)."""

import html as htmllib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..publish import model_name

TEMPLATE = Path(__file__).resolve().parent.parent / "publish" / "product_template.html"


def _json_for_script(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def suggest_title(topic: str, spec: Optional[dict] = None) -> str:
    clean = " ".join((topic or "").split()).rstrip("?.! ")
    if clean and len(clean) <= 80:
        return clean
    if spec and spec.get("category"):
        geo = f" — {spec['geoAnchor']}" if spec.get("geoAnchor") else ""
        return f"{spec['category']}{geo}"[:90]
    return clean[:77].rsplit(" ", 1)[0] + "…" if len(clean) > 80 else (clean or "Product Comparison")


def _safe_sources(sources: dict) -> dict:
    out = {}
    for num, src in (sources or {}).items():
        url = str(src.get("url") or "")
        out[str(num)] = {
            "title": " ".join(str(src.get("title") or url).split())[:300],
            "url": url if re.match(r"https?://", url, re.I) else "",
        }
    return out


def render_product_html(
    snapshot: dict,
    *,
    title: Optional[str] = None,
    show_question: bool = False,
    model_spec: str = "",
    published: Optional[str] = None,
    updated: Optional[str] = None,
) -> str:
    """Render a self-contained interactive HTML report from a ProductHuntSnapshot."""
    spec = snapshot.get("spec") or {}
    report = snapshot.get("report") or {}
    topic = " ".join((snapshot.get("topic") or "").split())
    chosen_title = " ".join((title or "").split())[:200] or suggest_title(topic, spec)

    products = snapshot.get("products") or []
    listings = snapshot.get("listings") or []
    vendors = snapshot.get("vendors") or []
    desc = f"{chosen_title}: {len(products)} products, {len(listings)} listings, {len(vendors)} vendors."

    data = {
        "title": chosen_title,
        "topic": topic if show_question else "",
        "published": published or datetime.now().strftime("%B %-d, %Y"),
        "updated": updated or "",
        "model": model_name(model_spec) if model_spec else "",
        "spec": spec,
        "markdown": report.get("markdown") or "",
        "products": products,
        "listings": listings,
        "vendors": vendors,
        "sources": _safe_sources(snapshot.get("sources") or {}),
    }

    values = {
        "TITLE": htmllib.escape(chosen_title),
        "DESCRIPTION": htmllib.escape(desc[:200]),
        "DATA": _json_for_script(data),
    }
    return re.sub(r"__(TITLE|DESCRIPTION|DATA)__", lambda m: values[m.group(1)], TEMPLATE.read_text())
