"""Core Product Hunt pipeline: planning, two-track discovery, extraction, resolution, synthesis, and multi-turn follow-ups."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..search import SearchProblem, SearchProvider, SearchUnavailable
from ..store.canonical import canonical_url
from ..store.db import Database
from ..store.models import PhListing, PhProduct, PhSpec, PhVendor
from .fetch import FetchedPage, fetch_pages
from .geo import GeoPoint, expand_states_within_radius, geocode, haversine_miles
from .llm_json import call_json, call_text
from .models import (
    ExtractedListing,
    ExtractedProduct,
    ExtractedVendor,
    FollowUpPlan,
    PageExtraction,
    SearchPlan,
)
from .store_ops import (
    append_turn,
    match_listing_to_product,
    save_report_document,
    save_spec,
    serialize_listing,
    serialize_product,
    serialize_vendor,
    upsert_listing,
    upsert_product,
    upsert_vendor,
)

log = logging.getLogger("storm.product_hunt")

ProgressFn = Callable[[str, str], None]
WarnFn = Callable[[str], None]
CheckStopFn = Callable[[], None]


@dataclass
class HuntResult:
    markdown: str
    sources: Dict[int, dict]
    queries: List[str]
    document_id: int


def _noop_progress(_step: str, _text: str):
    pass


def _noop_warn(_text: str):
    pass


def _noop_stop():
    pass


# --------------------------------------------------------------------------- prompts

_PLANNER_SYSTEM = """You are a senior product research planner.
Decompose the user's product research request into a structured search plan.

Rules:
- Set domain_mode:
  * "local_physical" for big-ticket or regional physical goods bought through dealers (trailers, cars, trucks, RVs, boats, tractors, heavy equipment).
  * "ecommerce" for standard shippable products bought online (Amazon, Newegg, eBay, AliExpress, Alibaba, B&H, etc.).
  * "hybrid" when both local dealers and online marketplaces are relevant.
  If the user prompt explicitly specifies a forced domain_mode, preserve it.
- Propose 5 to 8 concise, meaningful `spec_columns` tailored to the category (e.g. for enclosed trailers: ["GVWR", "Curb Weight", "Payload", "Axles", "Frame Material", "Interior Height", "Rear Door"]).
- Extract `geo_anchor` (city/state/ZIP) and `radius_miles` when a geographic constraint is mentioned.
- Write 2-4 crisp `manufacturer_queries` targeting official brand specs, comparisons, and spec sheets (include "specifications" or "spec sheet").
- Write 3-6 crisp `listing_queries` targeting real pricing, inventory, dealers, or marketplaces (for ecommerce, target Amazon, Newegg, eBay, AliExpress, Alibaba or relevant retailers; for local_physical, target regional dealers & inventory aggregators).
- Keep every search query short (4-10 words), natural web search syntax, no quotes unless exact model codes."""


_EXTRACTOR_SYSTEM = """You are a meticulous product data extractor.
Given a fetched web page (title, URL, and text/PDF excerpt), extract structured product specifications and/or priced offers/dealer listings that match the user's target product category.

Rules:
- Only extract facts explicitly present on the page. Never invent prices, specs, phone numbers, or stock status.
- If a dealer lists a unit without a numeric price ("Call for Price", "Request Quote"), set listed_price=null and price_type="call_for_price".
- Set stock_status accurately: "in_stock", "low_stock", "on_order", "in_transit", "out_of_stock", or "unknown".
- For e-commerce/wholesale (Amazon, Newegg, eBay, AliExpress, Alibaba), capture shipping_cost, moq (minimum order quantity), condition, fulfillment, and seller/vendor details when shown.
- For physical dealers, capture vendor name, city, state, address, phone, and website when shown.
- Map extracted specs using the requested `spec_columns` names whenever applicable.
- If the page is irrelevant or contains no useful product/listing data, return empty arrays."""


_FOLLOWUP_SYSTEM = """You are the planner for a multi-turn Product Hunt conversation.
Decide whether the user's follow-up message can be answered cleanly from the products, listings, and vendors ALREADY stored in this session, OR whether new web searches are needed ("expand_search").

Choose "answer_from_data" when the user asks to filter, sort, rank, summarize, compare already-discovered models, explain trade-offs, or ask about price/stock/distance within existing results.
Choose "expand_search" when the user asks to check new brands, new regions/cities/dealers, new marketplaces (e.g. Alibaba/AliExpress/Newegg/eBay), deeper specs not yet collected, or relaxed/different constraints requiring fresh listings."""


_SYNTH_SYSTEM = """You are a sharp, objective product research analyst writing an in-session Markdown comparison report.

Requirements:
- Write clean GitHub-Flavored Markdown (headings, concise bullet takeaways, and well-formatted Markdown tables).
- Cite concrete claims, specs, prices, and listings with numbered citations like [1], [2] matching ONLY the provided Source Index.
- Always include:
  1. **Executive Summary & Top Picks** (e.g. Best Overall / Best Value / Closest In-Stock / Lowest Landed Cost as relevant).
  2. **Specification Comparison** table comparing canonical products across the key spec columns.
  3. **Pricing, Inventory & Vendors** table showing price (or "Call for Price"), shipping/landed price or distance, MOQ/condition if applicable, stock status, vendor/location, and citation [n].
  4. **Buying Notes & Gaps** (call out missing prices, unverified stock, regional coverage gaps, or suggested next follow-up questions).
- Never fabricate numbers, prices, stock, or URLs not present in the provided structured data."""


# --------------------------------------------------------------------------- helpers


def _run_searches(
    provider: SearchProvider,
    queries: List[str],
    k: int,
    problem: SearchProblem,
    warn: WarnFn,
    check_stop: CheckStopFn,
) -> List[dict]:
    """Execute deduplicated web searches through SearchProvider, collecting hits."""
    clean = []
    seen_q = set()
    for q in queries:
        qs = " ".join((q or "").split()).strip()
        if qs and qs.lower() not in seen_q:
            seen_q.add(qs.lower())
            clean.append(qs)
    if not clean:
        return []

    all_hits: List[dict] = []
    seen_urls = set()

    def run_one(q: str):
        try:
            hits, unresponsive = provider.search(q, k)
            problem.record(len(hits), unresponsive)
            if not hits:
                summary = problem.summary()
                if summary:
                    warn(summary)
            return q, hits
        except SearchUnavailable as e:
            problem.record(0, [[provider.label, str(e)]])
            warn(str(e))
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("Search failed for %r: %s", q, e)
            problem.record(0, [[provider.label, f"{type(e).__name__}: {e}"]])
            summary = problem.summary()
            if summary:
                warn(summary)
            return q, []

    with ThreadPoolExecutor(max_workers=min(4, len(clean))) as pool:
        futures = [pool.submit(run_one, q) for q in clean]
        for fut in futures:
            check_stop()
            q, hits = fut.result()
            for h in hits:
                url = (h.get("url") or "").strip()
                if not url:
                    continue
                c_url = canonical_url(url)
                if c_url in seen_urls:
                    continue
                seen_urls.add(c_url)
                all_hits.append({**h, "query": q})
    return all_hits


def _extract_page(
    fast_lm,
    page: FetchedPage,
    *,
    category: str,
    spec_columns: List[str],
    domain_mode: str,
    constraints: dict,
) -> PageExtraction:
    """Combine deterministic JSON-LD findings with fast-LLM extraction over pruned page text."""
    prods: List[ExtractedProduct] = list(page.json_ld_products)
    listings: List[ExtractedListing] = list(page.json_ld_listings)

    body = (page.text or page.snippet or "").strip()
    if not body:
        return PageExtraction(products=prods, listings=listings)

    # If JSON-LD already gave structured listings AND body is very short, skip redundant LLM call.
    if listings and len(body) < 250:
        return PageExtraction(products=prods, listings=listings)

    user_prompt = (
        f"Target category: {category}\n"
        f"Domain mode: {domain_mode}\n"
        f"Constraints: {json.dumps(constraints, ensure_ascii=False)}\n"
        f"Preferred spec columns: {json.dumps(spec_columns, ensure_ascii=False)}\n"
        f"Page URL: {page.url}\n"
        f"Page Title: {page.title}\n"
        f"Page Snippet: {page.snippet}\n\n"
        f"Page Content:\n{body[:8000]}"
    )
    try:
        llm_res = call_json(fast_lm, _EXTRACTOR_SYSTEM, user_prompt, PageExtraction, max_retries=1)
        for p in llm_res.products:
            if not p.source_url:
                p.source_url = page.url
            prods.append(p)
        for item in llm_res.listings:
            if not item.url:
                item.url = page.url
            item.extraction_method = "pdf" if page.source == "pdf" else "llm_markdown"
            listings.append(item)
    except Exception as e:  # noqa: BLE001
        log.warning("Extraction failed for %s: %s", page.url, e)

    return PageExtraction(products=prods, listings=listings)


def _ingest_extractions(
    database: Database,
    session_id: str,
    extractions: List[Tuple[FetchedPage, PageExtraction]],
    *,
    category: str,
    domain_mode: str,
    geo_anchor: Optional[GeoPoint],
    radius_miles: Optional[float],
    allow_geo_network: bool = True,
) -> Tuple[int, int]:
    """Persist extracted products, vendors, and geo-filtered listings into SQLite."""
    # Pre-geocode unique vendor locations outside the DB write lock so we don't block writers.
    vendor_coords: Dict[str, Optional[GeoPoint]] = {}
    if geo_anchor is not None:
        for _, ext in extractions:
            for item in ext.listings:
                v = item.vendor
                if v is None:
                    continue
                loc_q = ", ".join(p for p in [v.address, v.city, v.state] if p).strip()
                if loc_q and loc_q not in vendor_coords:
                    vendor_coords[loc_q] = geocode(database, loc_q, allow_network=allow_geo_network)

    added_products = 0
    added_listings = 0

    with database.write() as db:
        # 1. Upsert canonical products first so listings can resolve against them.
        for _, ext in extractions:
            for prod in ext.products:
                if not prod.model_name.strip():
                    continue
                upsert_product(db, session_id, prod, category=category)
                added_products += 1

        all_products = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))

        # 2. Upsert vendors & listings, applying distance calculation / radius filter.
        for page, ext in extractions:
            for item in ext.listings:
                if not item.raw_title.strip():
                    continue
                if not item.url:
                    item.url = page.url

                vendor_row: Optional[PhVendor] = None
                dist: Optional[float] = None

                v = item.vendor
                if v is None and item.url:
                    host = urlparse(item.url).netloc.replace("www.", "")
                    if host:
                        v = ExtractedVendor(
                            name=host,
                            vendor_type="local_dealer" if domain_mode == "local_physical" else "online_retailer",
                            website=f"https://{host}",
                        )

                if v is not None:
                    loc_q = ", ".join(p for p in [v.address, v.city, v.state] if p).strip()
                    pt = vendor_coords.get(loc_q) if loc_q else None
                    if pt is not None and geo_anchor is not None:
                        dist = haversine_miles(geo_anchor.lat, geo_anchor.lng, pt.lat, pt.lng)
                        # Filter out clearly out-of-range physical dealers (15% grace for state centroids).
                        if (
                            domain_mode == "local_physical"
                            and radius_miles
                            and v.vendor_type == "local_dealer"
                            and dist > radius_miles * 1.15
                        ):
                            continue
                    vendor_row = upsert_vendor(
                        db,
                        session_id,
                        v,
                        lat=pt.lat if pt else None,
                        lng=pt.lng if pt else None,
                    )

                matched = match_listing_to_product(item, all_products)
                if matched is None and (item.brand or item.model_hint):
                    # Create a lightweight canonical product from a well-identified listing if none existed.
                    synth_prod = ExtractedProduct(
                        brand=item.brand or "",
                        model_name=item.model_hint or item.raw_title,
                        mpn=item.vin_or_sku,
                        msrp=item.listed_price if item.price_type == "msrp" else None,
                        currency=item.currency,
                        specs=item.specs,
                        source_url=item.url,
                    )
                    matched = upsert_product(db, session_id, synth_prod, category=category)
                    all_products.append(matched)

                upsert_listing(
                    db,
                    session_id,
                    item,
                    product_id=matched.id if matched else None,
                    vendor_id=vendor_row.id if vendor_row else None,
                    distance_miles=dist,
                )
                added_listings += 1

    return added_products, added_listings


def _collect_sources(database: Database, session_id: str, fetched: List[FetchedPage]) -> Dict[int, dict]:
    """Build a deterministic 1-indexed citation map covering products, listings, and fetched pages."""
    sources: Dict[int, dict] = {}
    by_canon: Dict[str, int] = {}

    def add(url: Optional[str], title: Optional[str] = None, snippet: str = ""):
        if not url or not url.startswith(("http://", "https://")):
            return
        c = canonical_url(url)
        if c in by_canon:
            return
        num = len(sources) + 1
        by_canon[c] = num
        sources[num] = {
            "id": num,
            "url": url,
            "title": (title or url)[:200],
            "description": snippet[:300],
            "snippets": [snippet] if snippet else [],
        }

    with database.read() as db:
        for p in db.scalars(
            select(PhProduct).where(PhProduct.session_id == session_id).options(selectinload(PhProduct.spec_page))
        ):
            if p.spec_page:
                add(p.spec_page.url, p.spec_page.title or f"{p.brand} {p.model_name}".strip())
        for l in db.scalars(select(PhListing).where(PhListing.session_id == session_id)):
            add(l.url, l.raw_title, l.notes or "")
        for v in db.scalars(select(PhVendor).where(PhVendor.session_id == session_id)):
            if v.website:
                add(v.website, v.name)
    for page in fetched:
        add(page.url, page.title, page.snippet)
    return sources


def _synthesize_markdown(
    strong_lm,
    database: Database,
    session_id: str,
    *,
    user_request: str,
    sources: Dict[int, dict],
    conversation_tail: List[dict],
) -> str:
    """Synthesize a crisp, cited Markdown report from the structured SQLite tables."""
    url_to_num = {canonical_url(s["url"]): num for num, s in sources.items()}

    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        products = [
            {
                **serialize_product(p),
                "cite": url_to_num.get(canonical_url(p.spec_page.url)) if p.spec_page else None,
            }
            for p in db.scalars(
                select(PhProduct)
                .where(PhProduct.session_id == session_id)
                .options(selectinload(PhProduct.spec_page))
                .order_by(PhProduct.brand, PhProduct.model_name)
            )
        ]
        listings = [
            {
                **serialize_listing(l),
                "cite": url_to_num.get(canonical_url(l.url)) if l.url else None,
            }
            for l in db.scalars(
                select(PhListing)
                .where(PhListing.session_id == session_id)
                .options(selectinload(PhListing.product), selectinload(PhListing.vendor))
                .order_by(PhListing.landed_price.asc().nulls_last(), PhListing.distance_miles.asc().nulls_last())
            )
        ]
        vendors = [serialize_vendor(v) for v in db.scalars(select(PhVendor).where(PhVendor.session_id == session_id))]

    source_index = "\n".join(f"[{n}] {s['title']} — {s['url']}" for n, s in sorted(sources.items()))
    payload = {
        "spec": {
            "domainMode": spec.domain_mode if spec else "hybrid",
            "category": spec.category if spec else "",
            "constraints": spec.constraints if spec else {},
            "specColumns": spec.spec_columns if spec else [],
            "geoAnchor": spec.geo_anchor if spec else None,
            "radiusMiles": spec.radius_miles if spec else None,
        },
        "products": products[:30],
        "listings": listings[:45],
        "vendors": vendors[:30],
    }
    history_text = ""
    if conversation_tail:
        history_text = "Recent conversation:\n" + "\n".join(
            f"- {t['role']}: {t['text'][:500]}" for t in conversation_tail[-4:]
        )

    user_prompt = (
        f"User request:\n{user_request}\n\n"
        f"{history_text}\n\n"
        f"Structured Data (SQLite ground truth):\n{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"Source Index (cite using [n] ONLY from this list):\n{source_index}"
    )
    return call_text(strong_lm, _SYNTH_SYSTEM, user_prompt)


# --------------------------------------------------------------------------- public entry points


def run_initial_hunt(
    *,
    database: Database,
    session_id: str,
    topic: str,
    domain_mode_override: str,
    strong_lm,
    fast_lm,
    provider: SearchProvider,
    results_per_query: int = 5,
    max_pages: int = 12,
    job_id: Optional[str] = None,
    problem: Optional[SearchProblem] = None,
    progress: ProgressFn = _noop_progress,
    warn: WarnFn = _noop_warn,
    check_stop: CheckStopFn = _noop_stop,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
) -> HuntResult:
    """Turn 1: Plan -> Parallel Discovery -> Extraction & Geo Filter -> Entity Resolve -> Synthesize."""
    problem = problem or SearchProblem()

    # 1. Plan
    progress("planning", "Analyzing requirements and building search plan")
    mode_hint = (
        f"Forced domain_mode: {domain_mode_override}."
        if domain_mode_override in ("local_physical", "ecommerce", "hybrid")
        else "Choose the most fitting domain_mode (local_physical, ecommerce, or hybrid)."
    )
    plan = call_json(
        strong_lm,
        _PLANNER_SYSTEM,
        f"Request: {topic}\n{mode_hint}",
        SearchPlan,
    )
    if domain_mode_override in ("local_physical", "ecommerce", "hybrid"):
        plan.domain_mode = domain_mode_override
    check_stop()

    # 2. Geo anchor & regional state expansion
    geo_point: Optional[GeoPoint] = None
    expanded_states: List[str] = []
    if plan.geo_anchor:
        progress("geo", f"Geocoding {plan.geo_anchor}")
        geo_point = geocode(database, plan.geo_anchor, allow_network=allow_geo_network)
        if geo_point and plan.radius_miles:
            expanded_states = expand_states_within_radius(geo_point.lat, geo_point.lng, plan.radius_miles)

    with database.write() as db:
        save_spec(
            db,
            session_id,
            turn_position=0,
            domain_mode=plan.domain_mode,
            category=plan.category or topic[:80],
            constraints=plan.constraints,
            spec_columns=plan.spec_columns,
            geo_anchor=plan.geo_anchor,
            geo_lat=geo_point.lat if geo_point else None,
            geo_lng=geo_point.lng if geo_point else None,
            radius_miles=plan.radius_miles,
        )

    # Augment regional dealer queries with neighboring states inside the radius.
    listing_queries = list(plan.listing_queries)
    if expanded_states and plan.domain_mode in ("local_physical", "hybrid"):
        neighbors = [s for s in expanded_states if s.lower() not in (plan.geo_anchor or "").lower()][:4]
        if neighbors and plan.category:
            listing_queries.append(f"{plan.category} dealer inventory {' OR '.join(neighbors[:3])}")

    all_queries = (plan.manufacturer_queries[:4] + listing_queries[:6]) or [topic]

    # 3. Parallel search discovery
    progress("searching", f"Searching {len(all_queries)} queries via {provider.label}")
    hits = _run_searches(provider, all_queries, results_per_query, problem, warn, check_stop)
    if not hits:
        detail = problem.summary() or "Every search came back empty."
        raise RuntimeError(f"Product Hunt found no search results. {detail}")
    check_stop()

    # 4. Fetch pages (JSON-LD + Keenable/provider batch read + PDF)
    progress("fetching", f"Reading up to {min(len(hits), max_pages)} pages and spec sheets")
    pages = fetch_pages(provider, hits, max_pages=max_pages, direct_sniff=direct_sniff, check_stop=check_stop)
    check_stop()

    # 5. Parallel structured extraction
    progress("extracting", f"Extracting specs, prices, and inventory from {len(pages)} pages")
    extractions: List[Tuple[FetchedPage, PageExtraction]] = []
    if pages:
        with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
            futs = [
                (
                    page,
                    pool.submit(
                        _extract_page,
                        fast_lm,
                        page,
                        category=plan.category or topic,
                        spec_columns=plan.spec_columns,
                        domain_mode=plan.domain_mode,
                        constraints=plan.constraints,
                    ),
                )
                for page in pages
            ]
            for page, fut in futs:
                check_stop()
                extractions.append((page, fut.result()))

    # 6. Persist, geocode dealers, filter distance, resolve entities
    progress("resolving", "Normalizing specifications, vendors, and matching listings")
    _ingest_extractions(
        database,
        session_id,
        extractions,
        category=plan.category or topic,
        domain_mode=plan.domain_mode,
        geo_anchor=geo_point,
        radius_miles=plan.radius_miles,
        allow_geo_network=allow_geo_network,
    )
    check_stop()

    # 7. Synthesize cited Markdown turn & report
    sources = _collect_sources(database, session_id, pages)
    progress("synthesizing", "Writing comparison report")
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        user_request=topic,
        sources=sources,
        conversation_tail=[],
    )

    with database.write() as db:
        turn = append_turn(
            db,
            session_id,
            speaker_kind="assistant",
            speaker_name="Product Hunt",
            turn_kind="Research Report",
            markdown=markdown,
            job_id=job_id,
            queries=all_queries,
            phase="hunt",
        )
        doc = save_report_document(
            db,
            session_id,
            markdown=markdown,
            sources=sources,
            at_turn=turn.position,
            job_id=job_id,
        )
        doc_id = doc.id

    return HuntResult(markdown=markdown, sources=sources, queries=all_queries, document_id=doc_id)


def run_followup_turn(
    *,
    database: Database,
    session_id: str,
    user_message: str,
    strong_lm,
    fast_lm,
    provider: SearchProvider,
    results_per_query: int = 5,
    max_pages: int = 10,
    job_id: Optional[str] = None,
    problem: Optional[SearchProblem] = None,
    progress: ProgressFn = _noop_progress,
    warn: WarnFn = _noop_warn,
    check_stop: CheckStopFn = _noop_stop,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
) -> HuntResult:
    """Turn 2+: Route between instant SQLite analysis or incremental web discovery, then synthesize."""
    problem = problem or SearchProblem()

    with database.write() as db:
        user_turn = append_turn(
            db,
            session_id,
            speaker_kind="user",
            speaker_name="You",
            turn_kind="Follow-up",
            markdown=user_message,
            job_id=job_id,
            phase="followup",
        )
        user_pos = user_turn.position

    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        prod_count = len(list(db.scalars(select(PhProduct.id).where(PhProduct.session_id == session_id))))
        list_count = len(list(db.scalars(select(PhListing.id).where(PhListing.session_id == session_id))))
        existing_brands = sorted(
            {p.brand for p in db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)) if p.brand}
        )
        from ..store import read as store_read

        history = [
            {"role": t.participant.name, "text": t.text}
            for t in store_read.conversation_turns(db, session_id)
        ]

    progress("planning", "Deciding whether to refine existing data or search for more")
    route_prompt = (
        f"Current spec: category={spec.category if spec else ''}, domain_mode={spec.domain_mode if spec else 'hybrid'}, "
        f"constraints={json.dumps(spec.constraints if spec else {})}, "
        f"geo={spec.geo_anchor if spec else None} ({spec.radius_miles if spec else None} mi)\n"
        f"Stored data: {prod_count} products ({', '.join(existing_brands[:12])}), {list_count} listings.\n\n"
        f"User follow-up: {user_message}"
    )
    followup = call_json(strong_lm, _FOLLOWUP_SYSTEM, route_prompt, FollowUpPlan)
    check_stop()

    domain_mode = spec.domain_mode if spec else "hybrid"
    category = spec.category if spec else user_message[:80]
    merged_constraints = dict(spec.constraints if spec else {})
    merged_constraints.update(followup.updated_constraints or {})
    merged_columns = list(spec.spec_columns if spec else [])
    for col in followup.new_spec_columns or []:
        if col not in merged_columns:
            merged_columns.append(col)

    geo_anchor_text = followup.new_geo_anchor or (spec.geo_anchor if spec else None)
    radius_miles = followup.new_radius_miles if followup.new_radius_miles is not None else (spec.radius_miles if spec else None)
    geo_point: Optional[GeoPoint] = None
    if geo_anchor_text:
        if spec and geo_anchor_text == spec.geo_anchor and spec.geo_lat is not None and spec.geo_lng is not None:
            geo_point = GeoPoint(lat=spec.geo_lat, lng=spec.geo_lng, formatted_address=geo_anchor_text)
        else:
            geo_point = geocode(database, geo_anchor_text, allow_network=allow_geo_network)

    if followup.updated_constraints or followup.new_spec_columns or followup.new_geo_anchor or followup.new_radius_miles is not None:
        with database.write() as db:
            save_spec(
                db,
                session_id,
                turn_position=user_pos,
                domain_mode=domain_mode,
                category=category,
                constraints=merged_constraints,
                spec_columns=merged_columns,
                geo_anchor=geo_anchor_text,
                geo_lat=geo_point.lat if geo_point else None,
                geo_lng=geo_point.lng if geo_point else None,
                radius_miles=radius_miles,
            )

    pages: List[FetchedPage] = []
    ran_queries: List[str] = []

    if followup.action == "expand_search":
        ran_queries = (followup.manufacturer_queries[:3] + followup.listing_queries[:5]) or [user_message]
        progress("searching", f"Expanding search with {len(ran_queries)} queries")
        hits = _run_searches(provider, ran_queries, results_per_query, problem, warn, check_stop)
        if hits:
            progress("fetching", f"Reading {min(len(hits), max_pages)} new pages")
            pages = fetch_pages(provider, hits, max_pages=max_pages, direct_sniff=direct_sniff, check_stop=check_stop)
            check_stop()
            progress("extracting", f"Extracting structured data from {len(pages)} pages")
            extractions: List[Tuple[FetchedPage, PageExtraction]] = []
            with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
                futs = [
                    (
                        page,
                        pool.submit(
                            _extract_page,
                            fast_lm,
                            page,
                            category=category,
                            spec_columns=merged_columns,
                            domain_mode=domain_mode,
                            constraints=merged_constraints,
                        ),
                    )
                    for page in pages
                ]
                for page, fut in futs:
                    check_stop()
                    extractions.append((page, fut.result()))
            progress("resolving", "Merging new findings into session database")
            _ingest_extractions(
                database,
                session_id,
                extractions,
                category=category,
                domain_mode=domain_mode,
                geo_anchor=geo_point,
                radius_miles=radius_miles,
                allow_geo_network=allow_geo_network,
            )
            check_stop()

    sources = _collect_sources(database, session_id, pages)
    progress("synthesizing", "Updating comparison report")
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        user_request=user_message,
        sources=sources,
        conversation_tail=history,
    )

    with database.write() as db:
        turn = append_turn(
            db,
            session_id,
            speaker_kind="assistant",
            speaker_name="Product Hunt",
            turn_kind="Follow-up Report",
            markdown=markdown,
            job_id=job_id,
            queries=ran_queries,
            phase="followup",
        )
        doc = save_report_document(
            db,
            session_id,
            markdown=markdown,
            sources=sources,
            at_turn=turn.position,
            job_id=job_id,
        )
        doc_id = doc.id

    return HuntResult(markdown=markdown, sources=sources, queries=ran_queries, document_id=doc_id)
