"""SQLite persistence, entity resolution/merging, shortlist mutations, and snapshot serialization for Product Hunt."""

import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session as Db, selectinload

from ..store import read
from ..store.canonical import canonical_url
from ..store.db import page_row, participant_row, query_row
from ..store.evidence import EvidenceCache
from ..store.models import (
    Document,
    DocumentCitation,
    Page,
    PhListing,
    PhProduct,
    PhSpec,
    PhVendor,
    ResearchSession,
    Thread,
    Turn,
    TurnQuery,
    now,
)
from .models import ExtractedListing, ExtractedProduct, ExtractedVendor

VALID_STATUSES = ("candidate", "shortlisted", "eliminated")
STATUS_ORDER = {"shortlisted": 0, "candidate": 1, "eliminated": 2}
_UNSET = object()
_EMPTY_SPEC_VALUES = {"", "—", "-", "–", "n/a", "na", "none", "tbd", "unknown", "?", "not specified", "not listed"}


def is_meaningful_spec_value(value: object) -> bool:
    if value is None:
        return False
    text = " ".join(str(value).split()).strip()
    return text.lower() not in _EMPTY_SPEC_VALUES


_KEY_ABBREV = {
    "seq": "sequential",
    "rand": "random",
    "rnd": "random",
    "temp": "temperature",
    "temps": "temperature",
    "cap": "capacity",
    "max": "maximum",
    "min": "minimum",
    "avg": "average",
    "wt": "weight",
    "dim": "dimensions",
    "dims": "dimensions",
}


def _norm_spec_key(key: str) -> str:
    tokens = re.sub(r"[^a-z0-9]+", " ", key.lower()).split()
    return " ".join(_KEY_ABBREV.get(t, t) for t in tokens)


def normalize_spec_dict(raw_specs: Optional[dict], spec_columns: Optional[Iterable[str]] = None) -> dict:
    """Drop placeholder/TBD values and fold near-duplicate keys onto canonical `spec_columns` names."""
    if not raw_specs:
        return {}
    canon_cols = [c for c in (spec_columns or []) if c]
    canon_by_low = {c.lower(): c for c in canon_cols}
    canon_by_norm = {_norm_spec_key(c): c for c in canon_cols}
    out: dict = {}
    for k, v in raw_specs.items():
        if not is_meaningful_spec_value(v):
            continue
        key_clean = " ".join(str(k or "").split()).strip()
        if not key_clean:
            continue
        val_clean = " ".join(str(v).replace("<br>", " / ").replace("<br/>", " / ").replace("<br />", " / ").split()).strip()
        key_norm = _norm_spec_key(key_clean)
        target_key = canon_by_low.get(key_clean.lower()) or canon_by_norm.get(key_norm)
        if target_key is None and canon_cols and key_norm:
            best_col, best_score = None, 0.0
            for col in canon_cols:
                score = fuzz.token_set_ratio(key_norm, _norm_spec_key(col))
                if score > best_score:
                    best_col, best_score = col, score
            if best_col is not None and best_score >= 82:
                target_key = best_col
        out[target_key or key_clean] = val_clean
    return out


def compute_spec_coverage(products: List[PhProduct], spec_columns: List[str]) -> Tuple[int, int, float]:
    """Return (filled_cells, total_cells, ratio) across the given products and canonical spec_columns."""
    if not products or not spec_columns:
        return 0, 0, 1.0
    total = len(products) * len(spec_columns)
    filled = 0
    for p in products:
        specs = p.specs or {}
        for col in spec_columns:
            if is_meaningful_spec_value(specs.get(col)):
                filled += 1
    return filled, total, (filled / total) if total else 1.0


def missing_spec_columns(product: PhProduct, spec_columns: List[str]) -> List[str]:
    specs = product.specs or {}
    return [col for col in spec_columns if not is_meaningful_spec_value(specs.get(col))]


def _clean_key(s: Optional[str]) -> str:
    return " ".join((s or "").lower().split())


def _merge_str_list(existing: Optional[list], incoming: Optional[Iterable[str]], limit: int = 8) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in list(existing or []) + list(incoming or []):
        text = " ".join(str(item or "").split()).strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def ensure_conversation_thread(db: Db, session_id: str) -> Thread:
    thread = db.scalar(
        select(Thread).where(Thread.session_id == session_id, Thread.kind == "conversation", Thread.position == 0)
    )
    if thread is None:
        thread = Thread(session_id=session_id, kind="conversation", position=0)
        db.add(thread)
        db.flush()
    return thread


def append_turn(
    db: Db,
    session_id: str,
    *,
    speaker_kind: str,
    speaker_name: str,
    turn_kind: str,
    markdown: str,
    job_id: Optional[str] = None,
    queries: Optional[List[str]] = None,
    phase: str = "hunt",
) -> Turn:
    thread = ensure_conversation_thread(db, session_id)
    last_pos = db.scalar(select(Turn.position).where(Turn.thread_id == thread.id).order_by(Turn.position.desc()).limit(1))
    pos = 0 if last_pos is None else last_pos + 1
    participant = participant_row(db, session_id, speaker_kind, speaker_name)
    turn = Turn(
        thread_id=thread.id,
        position=pos,
        participant_id=participant.id,
        job_id=job_id,
        kind=turn_kind,
        phase=phase,
        text=markdown,
    )
    db.add(turn)
    db.flush()
    if queries:
        seen = set()
        for q_text in queries:
            q_row = query_row(db, session_id, q_text)
            if q_row is None or q_row.id in seen:
                continue
            seen.add(q_row.id)
            db.add(TurnQuery(turn_id=turn.id, position=len(seen) - 1, query_id=q_row.id))
    return turn


def save_spec(
    db: Db,
    session_id: str,
    *,
    turn_position: int,
    stage: str = "discover",
    domain_mode: str,
    category: str,
    constraints: dict,
    spec_columns: list,
    geo_anchor: Optional[str],
    geo_lat: Optional[float],
    geo_lng: Optional[float],
    radius_miles: Optional[float],
) -> PhSpec:
    row = PhSpec(
        session_id=session_id,
        turn_position=turn_position,
        stage=stage if stage in ("discover", "source") else "discover",
        domain_mode=domain_mode,
        category=category,
        constraints=constraints or {},
        spec_columns=spec_columns or [],
        geo_anchor=geo_anchor,
        geo_lat=geo_lat,
        geo_lng=geo_lng,
        radius_miles=radius_miles,
    )
    db.add(row)
    db.flush()
    return row


def upsert_vendor(
    db: Db,
    session_id: str,
    vendor: ExtractedVendor,
    *,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
) -> PhVendor:
    existing = list(db.scalars(select(PhVendor).where(PhVendor.session_id == session_id)))
    name_key = _clean_key(vendor.name)
    state_key = _clean_key(vendor.state)
    host_key = urlparse(vendor.website or "").netloc.lower().replace("www.", "")

    match: Optional[PhVendor] = None
    for row in existing:
        if _clean_key(row.name) == name_key and (not state_key or not row.state or _clean_key(row.state) == state_key):
            match = row
            break
        if (
            host_key
            and row.website
            and urlparse(row.website).netloc.lower().replace("www.", "") == host_key
            and vendor.vendor_type != "local_dealer"
        ):
            match = row
            break

    if match is None:
        match = PhVendor(
            session_id=session_id,
            name=vendor.name.strip(),
            vendor_type=vendor.vendor_type,
            website=vendor.website,
            phone=vendor.phone,
            address=vendor.address,
            city=vendor.city,
            state=vendor.state,
            lat=lat,
            lng=lng,
            rating=vendor.rating,
            review_count=vendor.review_count,
        )
        db.add(match)
        db.flush()
        return match

    # Enrich missing fields without clobbering richer existing info.
    if vendor.website and not match.website:
        match.website = vendor.website
    if vendor.phone and not match.phone:
        match.phone = vendor.phone
    if vendor.address and not match.address:
        match.address = vendor.address
    if vendor.city and not match.city:
        match.city = vendor.city
    if vendor.state and not match.state:
        match.state = vendor.state
    if lat is not None and match.lat is None:
        match.lat, match.lng = lat, lng
    if vendor.rating is not None and match.rating is None:
        match.rating = vendor.rating
    if vendor.review_count is not None and match.review_count is None:
        match.review_count = vendor.review_count
    db.flush()
    return match


def upsert_product(
    db: Db,
    session_id: str,
    product: ExtractedProduct,
    *,
    category: str = "",
    initial_status: str = "candidate",
    spec_columns: Optional[List[str]] = None,
) -> PhProduct:
    existing = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
    page_id = None
    if product.source_url:
        page_id = page_row(db, product.source_url, f"{product.brand} {product.model_name}".strip()).id

    norm_specs = normalize_spec_dict(product.specs, spec_columns)
    match: Optional[PhProduct] = None
    target_mpn = _clean_key(product.mpn or product.model_number)
    target_upc = _clean_key(product.upc_ean)
    target_full = _clean_key(f"{product.brand} {product.model_name}")

    for row in existing:
        if target_upc and row.upc_ean and _clean_key(row.upc_ean) == target_upc:
            match = row
            break
        if target_mpn and (row.mpn or row.model_number) and _clean_key(row.mpn or row.model_number) == target_mpn:
            match = row
            break
        row_full = _clean_key(f"{row.brand} {row.model_name}")
        if row_full == target_full or (len(target_full) >= 6 and fuzz.token_set_ratio(row_full, target_full) >= 92):
            match = row
            break

    status_val = initial_status if initial_status in VALID_STATUSES else "candidate"

    if match is None:
        match = PhProduct(
            session_id=session_id,
            brand=product.brand.strip(),
            model_name=product.model_name.strip(),
            model_number=product.model_number,
            mpn=product.mpn,
            upc_ean=product.upc_ean,
            category=product.category or category,
            msrp=product.msrp,
            currency=product.currency or "USD",
            specs=norm_specs,
            spec_page_id=page_id,
            summary=product.summary,
            status=status_val,
            pros=_merge_str_list([], product.pros),
            cons=_merge_str_list([], product.cons),
        )
        db.add(match)
        db.flush()
        return match

    # Merge specs, pros/cons & fill missing identifiers without clobbering user status/notes.
    merged = dict(match.specs or {})
    for k, v in norm_specs.items():
        if is_meaningful_spec_value(v) and not is_meaningful_spec_value(merged.get(k)):
            merged[k] = v
    match.specs = merged
    if product.pros:
        match.pros = _merge_str_list(match.pros, product.pros)
    if product.cons:
        match.cons = _merge_str_list(match.cons, product.cons)
    if product.brand and not match.brand:
        match.brand = product.brand.strip()
    if product.model_number and not match.model_number:
        match.model_number = product.model_number
    if product.mpn and not match.mpn:
        match.mpn = product.mpn
    if product.upc_ean and not match.upc_ean:
        match.upc_ean = product.upc_ean
    if product.msrp is not None and match.msrp is None:
        match.msrp = product.msrp
    if product.summary and not match.summary:
        match.summary = product.summary
    if page_id and not match.spec_page_id:
        match.spec_page_id = page_id
    db.flush()
    return match


def enrich_product_in_place(
    db: Db,
    session_id: str,
    product_id: int,
    *,
    specs: Optional[dict] = None,
    spec_columns: Optional[List[str]] = None,
    msrp: Optional[float] = None,
    currency: Optional[str] = None,
    model_number: Optional[str] = None,
    mpn: Optional[str] = None,
    upc_ean: Optional[str] = None,
    pros: Optional[Iterable[str]] = None,
    cons: Optional[Iterable[str]] = None,
    summary: Optional[str] = None,
    source_url: Optional[str] = None,
) -> int:
    """Merge newly extracted specs/metadata directly into an existing product; returns count of newly filled spec cells."""
    row = db.scalar(select(PhProduct).where(PhProduct.session_id == session_id, PhProduct.id == product_id))
    if row is None:
        return 0
    norm_specs = normalize_spec_dict(specs, spec_columns)
    merged = dict(row.specs or {})
    newly_filled = 0
    canon_set = set(spec_columns or [])
    for k, v in norm_specs.items():
        if is_meaningful_spec_value(v) and not is_meaningful_spec_value(merged.get(k)):
            merged[k] = v
            if not canon_set or k in canon_set:
                newly_filled += 1
    row.specs = merged
    if pros:
        row.pros = _merge_str_list(row.pros, pros)
    if cons:
        row.cons = _merge_str_list(row.cons, cons)
    if msrp is not None and row.msrp is None:
        row.msrp = msrp
        if currency:
            row.currency = currency
    if model_number and not row.model_number:
        row.model_number = model_number
    if mpn and not row.mpn:
        row.mpn = mpn
    if upc_ean and not row.upc_ean:
        row.upc_ean = upc_ean
    if summary and not row.summary:
        row.summary = summary
    if source_url and not row.spec_page_id:
        row.spec_page_id = page_row(db, source_url, f"{row.brand} {row.model_name}".strip()).id
    db.flush()
    return newly_filled


def update_product(
    db: Db,
    session_id: str,
    product_id: int,
    *,
    status: object = _UNSET,
    user_notes: object = _UNSET,
    mark_sourced: bool = False,
) -> Optional[PhProduct]:
    row = db.scalar(
        select(PhProduct)
        .where(PhProduct.session_id == session_id, PhProduct.id == product_id)
        .options(selectinload(PhProduct.spec_page), selectinload(PhProduct.listings))
    )
    if row is None:
        return None
    if status is not _UNSET:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid product status {status!r}; expected one of {', '.join(VALID_STATUSES)}.")
        row.status = str(status)
    if user_notes is not _UNSET:
        cleaned = (str(user_notes).strip() if user_notes is not None else "")
        row.user_notes = cleaned or None
    if mark_sourced:
        row.sourced_at = now()
    db.flush()
    return row


def apply_product_mutations(
    db: Db,
    session_id: str,
    *,
    shortlist_ids: Iterable[int] = (),
    eliminate_ids: Iterable[int] = (),
    restore_ids: Iterable[int] = (),
) -> int:
    """Apply chat-driven shortlist/eliminate/restore mutations to existing products in this session."""
    by_id = {
        p.id: p for p in db.scalars(select(PhProduct).where(PhProduct.session_id == session_id))
    }
    changed = 0
    for pid in shortlist_ids:
        if pid in by_id and by_id[pid].status != "shortlisted":
            by_id[pid].status = "shortlisted"
            changed += 1
    for pid in eliminate_ids:
        if pid in by_id and by_id[pid].status != "eliminated":
            by_id[pid].status = "eliminated"
            changed += 1
    for pid in restore_ids:
        if pid in by_id and by_id[pid].status != "candidate":
            by_id[pid].status = "candidate"
            changed += 1
    if changed:
        db.flush()
    return changed


def match_listing_to_product(
    listing: ExtractedListing,
    products: List[PhProduct],
    *,
    preferred_product_id: Optional[int] = None,
) -> Optional[PhProduct]:
    """Match a listing back to a canonical product via SKU/MPN, fuzzy token similarity, or target-product hint."""
    if not products:
        return None
    sku = _clean_key(listing.vin_or_sku)
    if sku:
        for p in products:
            if sku in (_clean_key(p.mpn), _clean_key(p.model_number), _clean_key(p.upc_ean)):
                return p

    needle = _clean_key(f"{listing.brand or ''} {listing.model_hint or ''} {listing.raw_title}")
    best: Tuple[float, Optional[PhProduct]] = (0.0, None)
    preferred: Optional[PhProduct] = None
    for p in products:
        if preferred_product_id is not None and p.id == preferred_product_id:
            preferred = p
        cand = _clean_key(f"{p.brand} {p.model_name} {p.model_number or ''} {p.mpn or ''}")
        if not cand:
            continue
        score = fuzz.token_set_ratio(needle, cand)
        if listing.brand and p.brand and _clean_key(listing.brand) == _clean_key(p.brand):
            score += 6
        if preferred_product_id is not None and p.id == preferred_product_id:
            score += 10
        if score > best[0]:
            best = (score, p)
    if best[0] >= 74:
        return best[1]
    # If this page was fetched specifically for a shortlisted product and the listing has at least partial overlap, link it.
    if preferred is not None and best[1] is preferred and best[0] >= 52:
        return preferred
    return None


def upsert_listing(
    db: Db,
    session_id: str,
    listing: ExtractedListing,
    *,
    product_id: Optional[int],
    vendor_id: Optional[int],
    distance_miles: Optional[float],
) -> PhListing:
    url = listing.url.strip()
    c_url = canonical_url(url) if url else ""
    page_id = page_row(db, url, listing.raw_title).id if url else None

    landed = None
    if listing.listed_price is not None:
        landed = round(listing.listed_price + (listing.shipping_cost or 0.0), 2)

    existing = None
    if c_url:
        for row in db.scalars(select(PhListing).where(PhListing.session_id == session_id)):
            if canonical_url(row.url) == c_url and _clean_key(row.raw_title) == _clean_key(listing.raw_title):
                existing = row
                break

    if existing is None:
        row = PhListing(
            session_id=session_id,
            product_id=product_id,
            vendor_id=vendor_id,
            page_id=page_id,
            raw_title=listing.raw_title.strip(),
            url=url,
            listed_price=listing.listed_price,
            price_type=listing.price_type,
            shipping_cost=listing.shipping_cost,
            landed_price=landed,
            currency=listing.currency or "USD",
            moq=listing.moq,
            stock_status=listing.stock_status,
            condition=listing.condition,
            fulfillment=listing.fulfillment,
            distance_miles=round(distance_miles, 1) if distance_miles is not None else None,
            vin_or_sku=listing.vin_or_sku,
            extracted_specs=dict(listing.specs or {}),
            extraction_method=listing.extraction_method,
            notes=listing.notes,
            scraped_at=now(),
        )
        db.add(row)
        db.flush()
        return row

    # Refresh volatile fields (price, stock, timestamp) on re-scrape.
    if listing.listed_price is not None:
        existing.listed_price = listing.listed_price
        existing.price_type = listing.price_type
        existing.shipping_cost = listing.shipping_cost
        existing.landed_price = landed
    if listing.stock_status != "unknown":
        existing.stock_status = listing.stock_status
    if product_id and not existing.product_id:
        existing.product_id = product_id
    if vendor_id and not existing.vendor_id:
        existing.vendor_id = vendor_id
    if distance_miles is not None:
        existing.distance_miles = round(distance_miles, 1)
    if listing.specs:
        merged = dict(existing.extracted_specs or {})
        merged.update({k: v for k, v in listing.specs.items() if v not in (None, "")})
        existing.extracted_specs = merged
    existing.scraped_at = now()
    db.flush()
    return existing


def save_report_document(
    db: Db,
    session_id: str,
    *,
    markdown: str,
    sources: Dict[int, dict],
    at_turn: int,
    job_id: Optional[str] = None,
) -> Document:
    """Persist the latest Product Hunt Markdown report + its numbered source citations."""
    doc = Document(
        session_id=session_id,
        job_id=job_id,
        kind="product_report",
        stage="final",
        at_turn=at_turn,
        markdown=markdown,
    )
    db.add(doc)
    db.flush()
    ev_cache = EvidenceCache(db, session_id)
    for num, src in sorted(sources.items()):
        url = (src.get("url") or "").strip()
        if not url:
            continue
        page = page_row(db, url, src.get("title") or url)
        ev = ev_cache.get(
            {
                "url": url,
                "title": src.get("title") or url,
                "description": src.get("description") or "",
                "snippets": src.get("snippets") or [],
            }
        )
        db.add(DocumentCitation(document_id=doc.id, number=int(num), page_id=page.id, evidence_id=ev.id if ev else None))
    db.flush()
    return doc


def latest_report_document(db: Db, session_id: str) -> Optional[Document]:
    return db.scalar(
        select(Document)
        .where(Document.session_id == session_id, Document.kind == "product_report", Document.stage == "final")
        .order_by(Document.id.desc())
        .limit(1)
    )


def product_hunt_sources(db: Db, session_id: str) -> Dict[int, dict]:
    """Numbered sources built from the latest product_report citations (or session evidence)."""
    doc = latest_report_document(db, session_id)
    if doc is not None:
        cites = list(
            db.scalars(
                select(DocumentCitation)
                .where(DocumentCitation.document_id == doc.id)
                .order_by(DocumentCitation.number)
                .options(selectinload(DocumentCitation.page))
            )
        )
        if cites:
            return {
                c.number: {
                    "id": c.number,
                    "url": c.page.url or c.page.canonical_url,
                    "title": c.page.title or c.page.url,
                    "description": "",
                    "snippets": [],
                }
                for c in cites
            }
    return read.round_table_sources(db, session_id)


def serialize_product(p: PhProduct, *, listings: Optional[List[PhListing]] = None) -> dict:
    linked = listings if listings is not None else (list(p.listings) if "listings" in p.__dict__ else [])
    priced = [
        l.landed_price if l.landed_price is not None else l.listed_price
        for l in linked
        if (l.landed_price is not None or l.listed_price is not None)
    ]
    return {
        "id": p.id,
        "brand": p.brand,
        "modelName": p.model_name,
        "modelNumber": p.model_number,
        "mpn": p.mpn,
        "upcEan": p.upc_ean,
        "category": p.category,
        "msrp": p.msrp,
        "currency": p.currency,
        "specs": p.specs or {},
        "specUrl": p.spec_page.url if p.spec_page else None,
        "summary": p.summary,
        "status": p.status or "candidate",
        "userNotes": p.user_notes,
        "pros": list(p.pros or []),
        "cons": list(p.cons or []),
        "sourcedAt": p.sourced_at,
        "listingCount": len(linked),
        "bestPrice": min(priced) if priced else None,
    }


def serialize_vendor(v: PhVendor) -> dict:
    return {
        "id": v.id,
        "name": v.name,
        "vendorType": v.vendor_type,
        "website": v.website,
        "phone": v.phone,
        "address": v.address,
        "city": v.city,
        "state": v.state,
        "lat": v.lat,
        "lng": v.lng,
        "rating": v.rating,
        "reviewCount": v.review_count,
    }


def serialize_listing(l: PhListing) -> dict:
    return {
        "id": l.id,
        "productId": l.product_id,
        "productName": f"{l.product.brand} {l.product.model_name}".strip() if l.product else None,
        "vendorId": l.vendor_id,
        "vendorName": l.vendor.name if l.vendor else None,
        "vendorLocation": ", ".join(p for p in [l.vendor.city, l.vendor.state] if p) if l.vendor else None,
        "rawTitle": l.raw_title,
        "url": l.url,
        "listedPrice": l.listed_price,
        "priceType": l.price_type,
        "shippingCost": l.shipping_cost,
        "landedPrice": l.landed_price,
        "currency": l.currency,
        "moq": l.moq,
        "stockStatus": l.stock_status,
        "condition": l.condition,
        "fulfillment": l.fulfillment,
        "distanceMiles": l.distance_miles,
        "vinOrSku": l.vin_or_sku,
        "specs": l.extracted_specs or {},
        "extractionMethod": l.extraction_method,
        "notes": l.notes,
        "scrapedAt": l.scraped_at,
    }


def serialize_spec(s: Optional[PhSpec]) -> Optional[dict]:
    if s is None:
        return None
    return {
        "stage": s.stage or "discover",
        "domainMode": s.domain_mode,
        "category": s.category,
        "constraints": s.constraints or {},
        "specColumns": s.spec_columns or [],
        "geoAnchor": s.geo_anchor,
        "geoLat": s.geo_lat,
        "geoLng": s.geo_lng,
        "radiusMiles": s.radius_miles,
    }


def hunt_snapshot(db: Db, row: ResearchSession) -> dict:
    """Full JSON snapshot for a Product Hunt session (matches web/shared/types.ts `ProductHuntSnapshot`)."""
    sources = product_hunt_sources(db, row.id)
    known = set(sources)
    turns = [read.round_table_turn(t, known) for t in read.conversation_turns(db, row.id)]

    latest_spec = db.scalar(
        select(PhSpec).where(PhSpec.session_id == row.id).order_by(PhSpec.id.desc()).limit(1)
    )
    products = list(
        db.scalars(
            select(PhProduct)
            .where(PhProduct.session_id == row.id)
            .options(selectinload(PhProduct.spec_page), selectinload(PhProduct.listings))
            .order_by(PhProduct.brand, PhProduct.model_name)
        )
    )
    products.sort(key=lambda p: (STATUS_ORDER.get(p.status or "candidate", 1), (p.brand or "").lower(), p.model_name.lower()))
    vendors = list(
        db.scalars(select(PhVendor).where(PhVendor.session_id == row.id).order_by(PhVendor.name))
    )
    listings = list(
        db.scalars(
            select(PhListing)
            .where(PhListing.session_id == row.id)
            .options(selectinload(PhListing.product), selectinload(PhListing.vendor))
            .order_by(PhListing.landed_price.asc().nulls_last(), PhListing.distance_miles.asc().nulls_last(), PhListing.id)
        )
    )

    doc = latest_report_document(db, row.id)
    pub = None
    if doc is not None:
        pub = read.publication(db, doc.id)
        if pub is not None:
            # For Product Hunt, outdated checks whether the report document is newer than published_at/updated_at.
            pub["outdated"] = doc.created_at > pub["updated"]

    return {
        "domainMode": row.domain_mode or "auto",
        "spec": serialize_spec(latest_spec),
        "turns": turns,
        "products": [serialize_product(p) for p in products],
        "vendors": [serialize_vendor(v) for v in vendors],
        "listings": [serialize_listing(l) for l in listings],
        "sources": sources,
        "report": {
            "markdown": doc.markdown,
            "atTurn": doc.at_turn,
            "created": doc.created_at,
            "publication": pub,
        }
        if doc
        else None,
    }
