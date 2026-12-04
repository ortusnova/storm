"""Product-aware page fetcher: JSON-LD extraction -> SearchProvider.read() -> PyMuPDF PDF -> HTML text."""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests
import trafilatura

from ..search import SearchProvider, USER_AGENT
from .models import ExtractedListing, ExtractedProduct, ExtractedVendor

log = logging.getLogger("storm.product_hunt.fetch")

_JSON_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)

_AVAIL_MAP = {
    "instock": "in_stock",
    "limitedavailability": "low_stock",
    "preorder": "on_order",
    "presale": "on_order",
    "backorder": "on_order",
    "outofstock": "out_of_stock",
    "soldout": "out_of_stock",
    "discontinued": "out_of_stock",
}

_COND_MAP = {
    "newcondition": "new",
    "usedcondition": "used",
    "refurbishedcondition": "refurbished",
    "damagedcondition": "used",
}


@dataclass
class FetchedPage:
    url: str
    title: str = ""
    snippet: str = ""
    text: str = ""
    json_ld_products: List[ExtractedProduct] = field(default_factory=list)
    json_ld_listings: List[ExtractedListing] = field(default_factory=list)
    source: str = "snippet"


def _float_or_none(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^0-9.]", "", str(val))
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


def _norm_schema_token(val: Any) -> str:
    s = str(val or "").strip()
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    return re.sub(r"[^a-z]", "", s.lower())


def _walk_json_ld(obj: Any, out: List[dict]):
    if isinstance(obj, list):
        for item in obj:
            _walk_json_ld(item, out)
    elif isinstance(obj, dict):
        if "@graph" in obj:
            _walk_json_ld(obj["@graph"], out)
        t = obj.get("@type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        if any(str(x).lower() in ("product", "vehicle", "car", "offer", "aggregateoffer") for x in types):
            out.append(obj)


def _vendor_from_seller(seller: Any, url: str) -> Optional[ExtractedVendor]:
    host = urlparse(url).netloc.replace("www.", "")
    if isinstance(seller, dict):
        name = str(seller.get("name") or host).strip()
        addr = seller.get("address")
        address_str, city, state = None, None, None
        if isinstance(addr, dict):
            city = addr.get("addressLocality")
            state = addr.get("addressRegion")
            parts = [addr.get("streetAddress"), city, state, addr.get("postalCode")]
            address_str = ", ".join(str(p) for p in parts if p) or None
        elif isinstance(addr, str):
            address_str = addr
        if name:
            return ExtractedVendor(
                name=name,
                vendor_type="local_dealer" if address_str else "online_retailer",
                website=seller.get("url") or f"https://{host}",
                phone=seller.get("telephone"),
                address=address_str,
                city=city,
                state=state,
            )
    if host:
        return ExtractedVendor(name=host, vendor_type="online_retailer", website=f"https://{host}")
    return None


def extract_json_ld(html: str, url: str) -> Tuple[List[ExtractedProduct], List[ExtractedListing]]:
    """Deterministically parse schema.org Product/Offer JSON-LD blocks from raw HTML."""
    products: List[ExtractedProduct] = []
    listings: List[ExtractedListing] = []
    if not html:
        return products, listings

    nodes: List[dict] = []
    for match in _JSON_LD_RE.findall(html):
        raw = match.strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        _walk_json_ld(parsed, nodes)

    for node in nodes:
        t = node.get("@type")
        types = [str(x).lower() for x in (t if isinstance(t, list) else [t])]
        if not any(x in ("product", "vehicle", "car") for x in types):
            continue
        name = str(node.get("name") or "").strip()
        if not name:
            continue
        brand_obj = node.get("brand")
        brand = str(brand_obj.get("name") if isinstance(brand_obj, dict) else (brand_obj or "")).strip()
        sku = str(node.get("sku") or node.get("vehicleIdentificationNumber") or "").strip() or None
        mpn = str(node.get("mpn") or "").strip() or None
        gtin = str(node.get("gtin13") or node.get("gtin12") or node.get("gtin") or "").strip() or None

        specs: Dict[str, Any] = {}
        for prop in node.get("additionalProperty") or []:
            if isinstance(prop, dict) and prop.get("name") and prop.get("value") is not None:
                specs[str(prop["name"]).strip()] = prop["value"]
        if node.get("weight"):
            specs["Weight"] = node["weight"]

        offers_raw = node.get("offers")
        offers = offers_raw if isinstance(offers_raw, list) else ([offers_raw] if isinstance(offers_raw, dict) else [])
        first_price = None

        for offer in offers:
            if not isinstance(offer, dict):
                continue
            price = _float_or_none(offer.get("price") or offer.get("lowPrice"))
            if first_price is None and price is not None:
                first_price = price
            currency = str(offer.get("priceCurrency") or "USD").upper()
            avail = _AVAIL_MAP.get(_norm_schema_token(offer.get("availability")), "unknown")
            cond = _COND_MAP.get(_norm_schema_token(offer.get("itemCondition")), "new")
            ship = None
            sd = offer.get("shippingDetails")
            if isinstance(sd, dict) and isinstance(sd.get("shippingRate"), dict):
                ship = _float_or_none(sd["shippingRate"].get("value"))
            vendor = _vendor_from_seller(offer.get("seller"), url)
            listings.append(
                ExtractedListing(
                    raw_title=name,
                    url=str(offer.get("url") or url),
                    brand=brand or None,
                    model_hint=name,
                    listed_price=price,
                    price_type="fixed" if price is not None else "call_for_price",
                    shipping_cost=ship,
                    currency=currency,
                    stock_status=avail,
                    condition=cond,
                    vin_or_sku=sku or mpn,
                    vendor=vendor,
                    specs=specs,
                    extraction_method="json_ld",
                )
            )

        products.append(
            ExtractedProduct(
                brand=brand,
                model_name=name,
                model_number=mpn or sku,
                mpn=mpn,
                upc_ean=gtin,
                msrp=first_price,
                specs=specs,
                summary=str(node.get("description") or "")[:400] or None,
                source_url=url,
            )
        )

    return products, listings


def extract_pdf_text(data: bytes, max_chars: int = 24000) -> str:
    """Extract text and tables from manufacturer spec-sheet PDFs using PyMuPDF."""
    try:
        import fitz  # pymupdf
    except ImportError:
        return ""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        log.debug("PyMuPDF could not open PDF: %s", e)
        return ""
    chunks: List[str] = []
    total = 0
    try:
        for page in doc:
            text = page.get_text("text") or ""
            if text:
                chunks.append(text.strip())
                total += len(text)
                if total >= max_chars:
                    break
    finally:
        doc.close()
    return "\n\n".join(chunks)[:max_chars]


def _direct_fetch_one(url: str, timeout: float = 8.0) -> Tuple[str, List[ExtractedProduct], List[ExtractedListing], str]:
    """Quick direct HTTP fetch for PDF spec sheets or JSON-LD sniffing."""
    try:
        r = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/pdf,*/*;q=0.8"},
            timeout=(4, timeout),
        )
        if r.status_code != 200:
            return "", [], [], ""
        ctype = (r.headers.get("content-type") or "").lower()
        if "pdf" in ctype or url.lower().split("?")[0].endswith(".pdf"):
            return extract_pdf_text(r.content), [], [], "pdf"
        if "html" in ctype:
            html = r.text
            prods, listings = extract_json_ld(html, url)
            text = trafilatura.extract(html, include_comments=False, include_tables=True) or ""
            return text[:20000], prods, listings, "json_ld" if (prods or listings) else "html"
    except Exception:  # noqa: BLE001
        return "", [], [], ""
    return "", [], [], ""


def fetch_pages(
    provider: SearchProvider,
    hits: List[dict],
    *,
    max_pages: int = 12,
    direct_sniff: bool = True,
    check_stop=None,
) -> List[FetchedPage]:
    """Fetch content for search hits: Keenable/provider batch read + PDF/JSON-LD augmentation."""
    selected = []
    seen = set()
    for hit in hits:
        url = (hit.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        selected.append(hit)
        if len(selected) >= max_pages:
            break
    if not selected:
        return []
    if check_stop:
        check_stop()

    urls = [h["url"] for h in selected]
    # Primary fast path: provider.read() (batched Keenable /v1/fetch when Keenable is active).
    provider_texts: Dict[str, str] = {}
    non_pdf_urls = [u for u in urls if not u.lower().split("?")[0].endswith(".pdf")]
    if non_pdf_urls:
        try:
            provider_texts = provider.read(non_pdf_urls)
        except Exception as e:  # noqa: BLE001
            log.warning("Provider read failed: %s", e)

    if check_stop:
        check_stop()

    # Direct fetch for PDFs (and optionally HTML pages to grab deterministic schema.org JSON-LD).
    direct_results: Dict[str, Tuple[str, List[ExtractedProduct], List[ExtractedListing], str]] = {}
    if direct_sniff:
        to_sniff = [u for u in urls if u.lower().split("?")[0].endswith(".pdf") or u not in provider_texts]
        # Also sniff up to 6 non-PDF pages for zero-token JSON-LD price/stock extraction.
        for u in non_pdf_urls:
            if u not in to_sniff and len(to_sniff) < min(len(urls), 8):
                to_sniff.append(u)
        if to_sniff:
            with ThreadPoolExecutor(max_workers=min(6, len(to_sniff))) as pool:
                for u, res in zip(to_sniff, pool.map(_direct_fetch_one, to_sniff)):
                    direct_results[u] = res

    pages: List[FetchedPage] = []
    for hit in selected:
        url = hit["url"]
        p_text = (provider_texts.get(url) or "").strip()
        d_text, prods, listings, d_source = direct_results.get(url, ("", [], [], ""))
        text = p_text if len(p_text) >= len(d_text) else d_text
        source = d_source if (prods or listings or d_source == "pdf") else ("provider_read" if p_text else (d_source or "snippet"))
        pages.append(
            FetchedPage(
                url=url,
                title=str(hit.get("title") or "").strip(),
                snippet=str(hit.get("snippet") or "").strip(),
                text=text[:20000],
                json_ld_products=prods,
                json_ld_listings=listings,
                source=source,
            )
        )
    return pages
