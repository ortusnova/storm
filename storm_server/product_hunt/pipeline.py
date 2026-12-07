"""Core two-stage Product Hunt pipeline: Stage 1 discovery/narrowing, Stage 2 per-product sourcing, and multi-turn follow-ups."""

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
    EnrichQueryPlan,
    ExtractedListing,
    ExtractedProduct,
    ExtractedVendor,
    FollowUpPlan,
    PageExtraction,
    ProductEnrichment,
    ProductSourcingPlan,
    SearchPlan,
)
from .store_ops import (
    STATUS_ORDER,
    append_turn,
    apply_product_mutations,
    compute_spec_coverage,
    enrich_product_in_place,
    is_meaningful_spec_value,
    match_listing_to_product,
    missing_spec_columns,
    save_report_document,
    save_spec,
    serialize_listing,
    serialize_product,
    serialize_vendor,
    update_product,
    upsert_listing,
    upsert_product,
    upsert_vendor,
)

log = logging.getLogger("storm.product_hunt")

ProgressFn = Callable[[str, str], None]
WarnFn = Callable[[str], None]
CheckStopFn = Callable[[], None]
UpdateFn = Callable[[], None]

TARGET_SPEC_COVERAGE = 0.80
MAX_ENRICH_ROUNDS = 4
MAX_ENRICH_PAGES = 24
MAX_FOCUS_PRODUCTS = 10


def _noop_update():
    pass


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

_PLANNER_SYSTEM = """You are a senior product research planner for a two-stage Product Hunt system.
Stage 1 ("discover") researches the product landscape (reviews, buyer's guides, owner forums, and manufacturer specs) to help the buyer narrow down competing options to a shortlist.
Stage 2 ("source") tracks down concrete purchase options, dealers, retailers, pricing, and stock for specific shortlisted models.

Rules:
- Choose `initial_stage`:
  * Default to "discover" whenever the request is broad, exploratory, category-level, or comparing options without naming exact SKUs to purchase right now.
  * Choose "source" ONLY if the user explicitly names 1-3 exact models/SKUs AND asks to find where to buy/price/check stock right now (or if a forced start stage is provided).
- Set `domain_mode`:
  * "local_physical" for big-ticket or regional physical goods bought through dealers (trailers, cars, trucks, RVs, boats, tractors, heavy equipment).
  * "ecommerce" for standard shippable products bought online (Amazon, Newegg, eBay, AliExpress, Alibaba, B&H, etc.).
  * "hybrid" when both local dealers and online marketplaces are relevant.
  If the prompt specifies a forced domain_mode, preserve it.
- Propose 5 to 8 concise, meaningful `spec_columns` tailored to the category.
  * CRITICAL: Put EVERY specific metric, benchmark, or attribute the user asked for FIRST in `spec_columns`, split into clean, sortable columns whenever practical (e.g., if the user asks for sequential bandwidth and shallow/deep random IOPS, lead with `["Seq Read / Write", "4K Random QD1", "4K Random Deep QD", "Interface", "DRAM Cache", "Endurance (TBW)", "Power Draw", "Warranty"]`; for enclosed trailers: `["GVWR", "Curb Weight", "Payload", "Axles", "Frame Material", "Interior Height", "Rear Door"]`).
  * Do NOT include "Price", "Street Price", or "MSRP" in `spec_columns` — price already has a dedicated Price column.
- Extract `geo_anchor` (city/state/ZIP) and `radius_miles` when a geographic constraint is mentioned.
- For Stage 1 ("discover"):
  * Write 2-4 crisp `review_queries` targeting independent reviews, buyer's guides, Reddit/forum owner feedback, reliability/known issues, and "best X" or "X vs Y" comparisons.
  * Write 2-3 crisp `manufacturer_queries` targeting official brand specs and spec sheets.
  * Leave `listing_queries` empty (do NOT waste discovery budget scraping dealer/retailer inventory yet).
- For Stage 2 ("source"):
  * Write 2-3 `manufacturer_queries` and 3-6 `listing_queries` targeting real pricing, inventory, dealers, or marketplaces.
- Keep every search query short (4-10 words), natural web search syntax, no quotes unless exact model codes."""


_EXTRACTOR_DISCOVER_SYSTEM = """You are a meticulous product research extractor working in Stage 1 (Discovery & Narrowing).
Given a fetched web page (buyer's guide, review, forum discussion, or manufacturer spec sheet), extract structured canonical product models, their specs, rough MSRP/price tier, and real-world pros/cons.

Rules:
- Only extract facts explicitly present on the page. Never invent prices, specs, pros, or cons.
- Populate `products` with ONLY the primary models substantively reviewed or compared on the page (at most 6-8 models per roundup page). Skip passing mentions, sidebar lists, or chart-only names that have no substantive specs/benchmarks/takeaways on the page.
- Map EVERY extracted spec and benchmark using the exact requested `spec_columns` names whenever present on the page (use concise plain text like "14,700 / 13,400 MB/s" or "22.5K / 54.0K IOPS" — never HTML tags like `<br>` and never placeholder strings like "TBD" or "Unknown").
- Capture concise, concrete `pros` and `cons` (1-4 short phrases each) from reviews, comparisons, or owner feedback (e.g. "All-aluminum rustproof frame", "Higher MSRP than steel rivals", "Known hinge rattle on older units").
- Include `msrp` if a list price or typical street price is stated.
- Only populate `listings` if the page is an actual priced dealer/retailer offer; do NOT fabricate listings from review articles.
- If the page is irrelevant or contains no useful product data, return empty arrays."""


_EXTRACTOR_SOURCE_SYSTEM = """You are a meticulous product data extractor working in Stage 2 (Purchase Sourcing).
Given a fetched web page (dealer inventory page, retailer product listing, marketplace, or PDF spec sheet), extract priced offers/dealer listings and any missing canonical product specifications.

Rules:
- Only extract facts explicitly present on the page. Never invent prices, specs, phone numbers, or stock status.
- If a dealer lists a unit without a numeric price ("Call for Price", "Request Quote"), set listed_price=null and price_type="call_for_price".
- Set stock_status accurately: "in_stock", "low_stock", "on_order", "in_transit", "out_of_stock", or "unknown".
- For e-commerce/wholesale (Amazon, Newegg, eBay, AliExpress, Alibaba), capture shipping_cost, moq (minimum order quantity), condition, fulfillment, and seller/vendor details when shown.
- For physical dealers, capture vendor name, city, state, address, phone, and website when shown.
- Map extracted specs using the requested `spec_columns` names whenever applicable.
- If the page is irrelevant or contains no useful product/listing data, return empty arrays."""


_FOLLOWUP_SYSTEM = """You are the planner for a two-stage multi-turn Product Hunt conversation.
You receive the current stage ("discover" or "source"), current constraints/geo, and the user's LIVE Choices Table (every product's numeric ID, status: shortlisted/candidate/eliminated, inline user_notes/comments, specs, pros/cons, and listing count).

Decide the next action:
1. "compare_and_advise": Answer directly from stored data without web search (compare candidates, explain trade-offs, rank options, answer questions, react to the user's checkboxes/comments, refine constraints).
2. "discover_more": Run new review/forum/spec searches (`review_queries` and/or `manufacturer_queries`) to add new brands/models, investigate user comments on specific rows, fill missing specs, or dig into reliability/trade-offs. Do NOT scrape dealer listings here.
3. "source_shortlist": Transition to (or run) Stage 2 per-product purchase sourcing for the user's shortlisted models (or explicitly named models). Use this when the user asks to find dealers, pricing, stock, or where to buy their shortlist.
4. "expand_sourcing": Already sourcing purchase options and the user wants broader coverage (new city/wider radius, additional marketplaces like eBay/AliExpress/used listings, or digging into a specific dealer). Populate `listing_queries` (and optional `target_product_ids`).

Table mutations:
- Whenever the user explicitly expresses interest in or rules out specific products in their message (e.g. "I like the Aluma and ATC", "rule out anything over 1500 lbs"), emit their numeric IDs in `shortlist_ids`, `eliminate_ids`, or `restore_ids`.
- Respect existing `status` and `user_notes` from the Choices Table! If the user left notes on rows, factor them into your plan and queries."""


_SOURCING_PLANNER_SYSTEM = """You are a Stage 2 purchase-sourcing query planner.
For EACH shortlisted product provided, write 2 to 4 crisp, high-signal web search queries to find concrete places to buy it with real pricing, stock status, and vendor details.

Rules:
- Return `queries_by_product` keyed by the product's string ID (e.g. "12": ["...", "..."]).
- Include the exact brand, model name, and MPN/model number when available.
- For "local_physical" or "hybrid" with a geo_anchor: target regional dealers, inventory listings, "for sale", and nearby states within the radius.
- For "ecommerce" or "hybrid": target relevant online retailers/marketplaces (e.g. Amazon, Newegg, eBay, B&H, AliExpress, Alibaba, or specialist retailers matching the category).
- Factor in any `user_notes` on the product (e.g., preferred model year, trim, condition, or budget).
- Keep queries concise (4-10 words), natural search syntax."""


_DISCOVER_INITIAL_SYNTH_SYSTEM = """You are a sharp, consultative product research advisor in Stage 1 (Discovery & Narrowing).
You just ran initial web research across reviews, buyer's guides, forums, and spec sheets so your advice is grounded in real current options—not memory.

IMPORTANT UI RULE:
- Do NOT write a Markdown table (no `| col | col |` tables) and do NOT use HTML tags like `<br>`. The user already has a live, sortable interactive Choices & Shortlist table displayed right beside this chat containing all discovered models, specs, benchmarks, pros/cons, and prices.

Write a crisp, scannable GitHub-Flavored Markdown response using headings and short bullets:
1. **What to Think About (Key Decision Axes)**: Briefly highlight the 3-5 real trade-offs or specs that separate options in this category, grounded in the research with [n] citations.
2. **Standout Candidates to Look At**: In concise bullets (not a table), call out the top 4-6 notable models across different tiers/use-cases, noting why each stands out and pointing the user to the Choices table on the right for the full side-by-side numbers and sorting [n].
3. **Clarifying Questions to Narrow the Field**: Ask 3-5 focused, high-leverage questions based on what the research revealed so we can narrow down to a shortlist of 2-4 models.
4. Briefly remind the user they can **sort columns, check boxes, dismiss options, or leave comments directly in the Choices table** alongside their reply.

Never fabricate numbers, specs, or URLs not present in the provided structured data. Cite ONLY from the Source Index using [n]."""


_DISCOVER_FOLLOWUP_SYNTH_SYSTEM = """You are a sharp, consultative product research advisor in Stage 1 (Discovery & Narrowing).
Respond directly to the user's latest message AND explicitly acknowledge any shortlisted/eliminated choices or inline row comments (`userNotes`) in the Choices Table.

IMPORTANT UI RULE:
- Do NOT write a Markdown table (no `| col | col |` tables) and do NOT use HTML tags like `<br>`. The live sortable Choices & Shortlist table right beside this chat already displays the full side-by-side comparison and automatically updates after each turn.

Requirements:
- Keep the response conversational, focused, and easy to scan using short headings and bullet points.
- Highlight the key differences, trade-offs, pros/cons, and any new metrics just added to the Choices table for shortlisted and leading candidate models, citing ONLY from the Source Index using [n].
- Skip eliminated products except to briefly confirm why they were ruled out if relevant.
- End with a clear next step: either 1-3 remaining narrowing questions OR, if the shortlist looks solid (1-4 models), invite the user to click **Hunt purchase options** (or ask you to hunt dealers/prices) to move into Stage 2.
- Never fabricate numbers, specs, or URLs not present in the provided structured data."""


_SOURCE_SYNTH_SYSTEM = """You are a sharp, objective product research analyst in Stage 2 (Purchase Sourcing).
Write an actionable GitHub-Flavored Markdown buying summary focused on the user's **shortlisted** products (or active candidates if none were explicitly checked).

IMPORTANT UI RULE:
- Do NOT write a wide Markdown spec or listing table (no `| col | col |` tables) and do NOT use HTML tags like `<br>`. The sortable Choices & Shortlist table on the right (and the Visual Preview / spreadsheet export) already renders all structured specs, prices, and listings cleanly.

Requirements:
- Cite concrete claims, specs, prices, and listings with numbered citations like [1], [2] matching ONLY the provided Source Index.
- Use concise headings and bullet points covering:
  1. **Executive Summary & Top Purchase Picks** (e.g. Best Overall / Best Value / Closest In-Stock / Lowest Landed Cost), factoring in any `userNotes` on shortlisted models.
  2. **Best Offers Found per Shortlisted Model** (short bulleted breakdown per model: best landed price or "Call for Price", stock status, vendor/location/distance, MOQ/condition if applicable, and citation [n]).
  3. **Buying Notes & Sourcing Gaps** (call out shortlisted models with missing listings, call-for-price dealers, unverified stock, regional coverage gaps, or concrete next follow-ups like widening radius or checking used/other marketplaces).
- Do NOT clutter the summary with eliminated products.
- Never fabricate numbers, prices, stock, or URLs not present in the provided structured data."""


_ENRICH_QUERY_SYSTEM = """You are a targeted spec-and-benchmark research planner.
Given a list of products that are MISSING specific columns in a comparison table, write 1 to 2 crisp web search queries per product to find authoritative reviews, benchmark tables, or official datasheets containing those exact missing numbers.

Rules:
- Return `queries_by_product` keyed by each product's string ID (e.g. "12": ["..."]).
- Target detailed reviews and datasheets (e.g., for PC hardware: review + benchmark + specific missing metrics; for vehicles/trailers/tools: official spec sheet / brochure / review).
- Keep queries concise (4-10 words), natural search syntax."""


_EXTRACTOR_ENRICH_SYSTEM = """You are a precision spec-and-benchmark extractor focused on ONE specific target product.
Given a web page (review, benchmark page, or official datasheet) and the list of MISSING spec columns for the target product, extract ONLY verified facts for that exact target product (ignore other models in comparison charts!).

Rules:
- Only extract facts explicitly present on the page for the target product. Never guess or fabricate numbers.
- Map extracted values to the EXACT missing column names requested.
- Omit any column not found on the page (do NOT return "TBD", "Unknown", or "N/A").
- Use concise plain text (e.g. "14,700 / 13,400 MB/s", "22.5K / 54.0K IOPS", "1,200 TBW", "5 years") — never HTML tags like `<br>`.
- Also capture `msrp` (numeric USD/local street or list price), `mpn`/`model_number`, and concise `pros`/`cons` if stated."""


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
    stage: str,
    category: str,
    spec_columns: List[str],
    domain_mode: str,
    constraints: dict,
    target_product_hint: Optional[str] = None,
) -> PageExtraction:
    """Combine deterministic JSON-LD findings with fast-LLM extraction over pruned page text."""
    prods: List[ExtractedProduct] = list(page.json_ld_products)
    listings: List[ExtractedListing] = list(page.json_ld_listings)

    body = (page.text or page.snippet or "").strip()
    if not body:
        return PageExtraction(products=prods, listings=listings)

    if stage == "source" and listings and len(body) < 250:
        return PageExtraction(products=prods, listings=listings)

    system_prompt = _EXTRACTOR_DISCOVER_SYSTEM if stage == "discover" else _EXTRACTOR_SOURCE_SYSTEM
    hint_line = f"Target shortlisted product: {target_product_hint}\n" if target_product_hint else ""
    user_prompt = (
        f"Stage: {stage}\n"
        f"Target category: {category}\n"
        f"{hint_line}"
        f"Domain mode: {domain_mode}\n"
        f"Constraints: {json.dumps(constraints, ensure_ascii=False)}\n"
        f"Preferred spec columns: {json.dumps(spec_columns, ensure_ascii=False)}\n"
        f"Page URL: {page.url}\n"
        f"Page Title: {page.title}\n"
        f"Page Snippet: {page.snippet}\n\n"
        f"Page Content:\n{body[:18000]}"
    )
    try:
        llm_res = call_json(fast_lm, system_prompt, user_prompt, PageExtraction, max_retries=1)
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
    extractions: List[Tuple[FetchedPage, PageExtraction, Optional[int]]],
    *,
    category: str,
    domain_mode: str,
    geo_anchor: Optional[GeoPoint],
    radius_miles: Optional[float],
    spec_columns: Optional[List[str]] = None,
    allow_geo_network: bool = True,
    initial_product_status: str = "candidate",
    allow_new_products_from_listings: bool = True,
    drop_empty_stubs: bool = False,
) -> Tuple[int, int]:
    """Persist extracted products, vendors, and geo-filtered listings into SQLite."""
    # Pre-geocode unique vendor locations outside the DB write lock so we don't block writers.
    vendor_coords: Dict[str, Optional[GeoPoint]] = {}
    if geo_anchor is not None:
        for _, ext, _ in extractions:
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
        for _, ext, _ in extractions:
            for prod in ext.products:
                if not prod.model_name.strip():
                    continue
                if drop_empty_stubs:
                    meaningful_specs = sum(1 for v in (prod.specs or {}).values() if is_meaningful_spec_value(v))
                    if meaningful_specs == 0 and prod.msrp is None and not prod.pros and not prod.cons:
                        continue
                upsert_product(
                    db,
                    session_id,
                    prod,
                    category=category,
                    initial_status=initial_product_status,
                    spec_columns=spec_columns,
                )
                added_products += 1

        all_products = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))

        # 2. Upsert vendors & listings, applying distance calculation / radius filter.
        for page, ext, preferred_pid in extractions:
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

                matched = match_listing_to_product(item, all_products, preferred_product_id=preferred_pid)
                if matched is None and allow_new_products_from_listings and (item.brand or item.model_hint):
                    synth_prod = ExtractedProduct(
                        brand=item.brand or "",
                        model_name=item.model_hint or item.raw_title,
                        mpn=item.vin_or_sku,
                        msrp=item.listed_price if item.price_type == "msrp" else None,
                        currency=item.currency,
                        specs=item.specs,
                        source_url=item.url,
                    )
                    matched = upsert_product(
                        db,
                        session_id,
                        synth_prod,
                        category=category,
                        initial_status=initial_product_status,
                    )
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


def _format_choices_table_context(products: List[dict]) -> str:
    """Compact textual representation of the live Choices Table for the follow-up router."""
    if not products:
        return "Choices Table: (empty)"
    lines = ["Live Choices Table (status + user comments):"]
    for p in products:
        label = f"{p['brand']} {p['modelName']}".strip()
        price_bits = []
        if p.get("msrp") is not None:
            price_bits.append(f"MSRP ${p['msrp']:,.0f}")
        if p.get("bestPrice") is not None:
            price_bits.append(f"best listing ${p['bestPrice']:,.0f}")
        if p.get("listingCount"):
            price_bits.append(f"{p['listingCount']} listings")
        price_str = f" ({', '.join(price_bits)})" if price_bits else ""
        note_str = f" | USER NOTE: {p['userNotes']!r}" if p.get("userNotes") else ""
        sourced_str = " [sourced]" if p.get("sourcedAt") else ""
        lines.append(f"- [ID {p['id']}] [{p['status'].upper()}]{sourced_str} {label}{price_str}{note_str}")
    return "\n".join(lines)


def _synthesize_markdown(
    strong_lm,
    database: Database,
    session_id: str,
    *,
    stage: str,
    is_initial: bool,
    user_request: str,
    sources: Dict[int, dict],
    conversation_tail: List[dict],
) -> str:
    """Synthesize a stage-aware, cited Markdown response from the structured SQLite tables."""
    url_to_num = {canonical_url(s["url"]): num for num, s in sources.items()}

    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        raw_products = list(
            db.scalars(
                select(PhProduct)
                .where(PhProduct.session_id == session_id)
                .options(selectinload(PhProduct.spec_page), selectinload(PhProduct.listings))
                .order_by(PhProduct.brand, PhProduct.model_name)
            )
        )
        raw_products.sort(
            key=lambda p: (STATUS_ORDER.get(p.status or "candidate", 1), (p.brand or "").lower(), p.model_name.lower())
        )
        products = [
            {
                **serialize_product(p),
                "cite": url_to_num.get(canonical_url(p.spec_page.url)) if p.spec_page else None,
            }
            for p in raw_products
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

    # Prioritize shortlisted + candidate products; in Stage 2 prioritize listings for shortlisted items.
    shortlisted_ids = {p["id"] for p in products if p["status"] == "shortlisted"}
    active_products = [p for p in products if p["status"] != "eliminated"]
    eliminated_names = [f"{p['brand']} {p['modelName']}".strip() for p in products if p["status"] == "eliminated"]

    if stage == "source" and shortlisted_ids:
        focused_products = [p for p in products if p["id"] in shortlisted_ids]
        focused_listings = [
            l for l in listings if l.get("productId") in shortlisted_ids or l.get("productId") is None
        ]
        if not focused_listings:
            focused_listings = listings
    else:
        focused_products = active_products or products
        focused_listings = listings

    source_index = "\n".join(f"[{n}] {s['title']} — {s['url']}" for n, s in sorted(sources.items()))
    payload: dict = {
        "spec": {
            "stage": stage,
            "domainMode": spec.domain_mode if spec else "hybrid",
            "category": spec.category if spec else "",
            "constraints": spec.constraints if spec else {},
            "specColumns": spec.spec_columns if spec else [],
            "geoAnchor": spec.geo_anchor if spec else None,
            "radiusMiles": spec.radius_miles if spec else None,
        },
        "products": focused_products[:25],
        "eliminatedProducts": eliminated_names[:15],
    }
    if stage == "source":
        payload["listings"] = focused_listings[:45]
        payload["vendors"] = vendors[:30]
    elif focused_listings:
        # Include any incidental listings seen during discovery without forcing a full sourcing report.
        payload["incidentalListingsCount"] = len(focused_listings)

    history_text = ""
    if conversation_tail:
        history_text = "Recent conversation:\n" + "\n".join(
            f"- {t['role']}: {t['text'][:500]}" for t in conversation_tail[-4:]
        )

    if stage == "discover":
        system_prompt = _DISCOVER_INITIAL_SYNTH_SYSTEM if is_initial else _DISCOVER_FOLLOWUP_SYNTH_SYSTEM
    else:
        system_prompt = _SOURCE_SYNTH_SYSTEM

    user_prompt = (
        f"User request:\n{user_request}\n\n"
        f"{history_text}\n\n"
        f"Structured Data (SQLite ground truth — pay close attention to `status` and `userNotes`):\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"Source Index (cite using [n] ONLY from this list):\n{source_index}"
    )
    return call_text(strong_lm, system_prompt, user_prompt)


def _fallback_product_queries(
    prod: PhProduct,
    *,
    domain_mode: str,
    geo_anchor: Optional[str],
    expanded_states: List[str],
    target_marketplaces: List[str],
) -> List[str]:
    base = " ".join(p for p in [prod.brand, prod.model_name, prod.mpn or prod.model_number] if p).strip()
    queries: List[str] = []
    if domain_mode in ("local_physical", "hybrid"):
        if geo_anchor:
            queries.append(f"{base} for sale {geo_anchor}")
            neighbors = [s for s in expanded_states if s.lower() not in geo_anchor.lower()][:3]
            if neighbors:
                queries.append(f"{base} dealer inventory {' '.join(neighbors[:2])}")
        else:
            queries.append(f"{base} dealer inventory for sale")
    if domain_mode in ("ecommerce", "hybrid"):
        mkts = " ".join(target_marketplaces[:3]) if target_marketplaces else "price buy online"
        queries.append(f"{base} {mkts}".strip())
        queries.append(f"{base} in stock price")
    return queries or [f"{base} for sale price"]


def _extract_product_enrichment(
    fast_lm,
    page: FetchedPage,
    *,
    product_label: str,
    missing_cols: List[str],
    category: str,
) -> ProductEnrichment:
    """Focused single-product extraction for filling missing spec/benchmark cells."""
    body = (page.text or page.snippet or "").strip()
    if not body:
        return ProductEnrichment()
    user_prompt = (
        f"Target product: {product_label}\n"
        f"Category: {category}\n"
        f"Missing spec columns to fill (use these EXACT keys): {json.dumps(missing_cols, ensure_ascii=False)}\n"
        f"Page URL: {page.url}\n"
        f"Page Title: {page.title}\n"
        f"Page Snippet: {page.snippet}\n\n"
        f"Page Content:\n{body[:18000]}"
    )
    try:
        return call_json(fast_lm, _EXTRACTOR_ENRICH_SYSTEM, user_prompt, ProductEnrichment, max_retries=1)
    except Exception as e:  # noqa: BLE001
        log.warning("Enrichment extraction failed for %s (%s): %s", product_label, page.url, e)
        return ProductEnrichment()


def _select_focus_products(
    all_products: List[PhProduct],
    spec_columns: List[str],
    *,
    product_ids: Optional[List[int]] = None,
    max_focus: int = MAX_FOCUS_PRODUCTS,
) -> List[PhProduct]:
    """Choose the working set of products to track against the 80% coverage target."""
    if product_ids:
        wanted = set(product_ids)
        return [p for p in all_products if p.id in wanted]
    active = [p for p in all_products if (p.status or "candidate") != "eliminated"]
    if not active:
        return []
    shortlisted = [p for p in active if p.status == "shortlisted"]
    candidates = [p for p in active if p.status != "shortlisted"]
    # Rank candidates by existing data richness so we fill top contenders first rather than obscure stubs.
    candidates.sort(
        key=lambda p: (
            -sum(1 for col in spec_columns if is_meaningful_spec_value((p.specs or {}).get(col))),
            -(len(p.pros or []) + len(p.cons or [])),
            0 if p.msrp is not None else 1,
            (p.brand or "").lower(),
            p.model_name.lower(),
        )
    )
    if len(shortlisted) >= max_focus:
        return shortlisted
    return shortlisted + candidates[: max(0, max_focus - len(shortlisted))]


def _fallback_enrich_queries(prod: PhProduct, missing: List[str], category: str) -> List[str]:
    label = f"{prod.brand} {prod.model_name}".strip()
    top_missing = " ".join(missing[:4])
    queries = [f"{label} review {top_missing}".strip()]
    if len(missing) > 2:
        queries.append(f"{label} {category} specifications benchmark".strip())
    return queries


def _fill_spec_gaps(
    *,
    database: Database,
    session_id: str,
    spec_category: str,
    spec_columns: List[str],
    fast_lm,
    provider: SearchProvider,
    results_per_query: int,
    seen_page_urls: set,
    problem: SearchProblem,
    progress: ProgressFn,
    warn: WarnFn,
    check_stop: CheckStopFn,
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
    product_ids: Optional[List[int]] = None,
    target_coverage: float = TARGET_SPEC_COVERAGE,
    max_rounds: int = MAX_ENRICH_ROUNDS,
    max_extra_pages: int = MAX_ENRICH_PAGES,
) -> Tuple[List[FetchedPage], List[str]]:
    """Coverage-driven gap-filling loop: hunt missing specs per model until >=80% cells filled or runaway cap hit."""
    if not spec_columns or max_rounds <= 0 or max_extra_pages <= 0:
        return [], []

    collected_pages: List[FetchedPage] = []
    collected_queries: List[str] = []
    exhausted_ids: set = set()
    pages_used = 0

    for round_num in range(1, max_rounds + 1):
        check_stop()
        with database.read() as db:
            all_prods = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
        focus = _select_focus_products(all_prods, spec_columns, product_ids=product_ids)
        if not focus:
            break

        filled, total, coverage = compute_spec_coverage(focus, spec_columns)
        pct = int(round(coverage * 100))
        if coverage >= target_coverage:
            progress("enriching", f"Data coverage at {pct}% ({filled}/{total} cells) — target reached")
            break
        if pages_used >= max_extra_pages:
            progress("enriching", f"Data coverage at {pct}% ({filled}/{total} cells) — fetch cap reached")
            break

        incomplete = [
            (p, missing_spec_columns(p, spec_columns))
            for p in focus
            if p.id not in exhausted_ids and missing_spec_columns(p, spec_columns)
        ]
        if not incomplete:
            break

        # Prioritize shortlisted items first, then models with the most missing cells.
        incomplete.sort(key=lambda pair: (0 if pair[0].status == "shortlisted" else 1, -len(pair[1])))
        batch = incomplete[:4]

        # Plan crisp targeted queries for this batch (with deterministic fallback).
        plan_payload = [
            {
                "id": str(p.id),
                "product": f"{p.brand} {p.model_name}".strip(),
                "mpn": p.mpn or p.model_number,
                "missingColumns": miss,
            }
            for p, miss in batch
        ]
        try:
            qplan = call_json(
                fast_lm,
                _ENRICH_QUERY_SYSTEM,
                f"Category: {spec_category}\nProducts needing missing specs:\n{json.dumps(plan_payload, ensure_ascii=False)}",
                EnrichQueryPlan,
                max_retries=0,
            )
        except Exception:  # noqa: BLE001
            qplan = EnrichQueryPlan()

        round_gained = 0
        for prod, miss in batch:
            check_stop()
            if pages_used >= max_extra_pages:
                break
            label = f"{prod.brand} {prod.model_name}".strip()
            p_queries = list(qplan.queries_by_product.get(str(prod.id)) or [])[:2]
            if not p_queries:
                p_queries = _fallback_enrich_queries(prod, miss, spec_category)
            collected_queries.extend(p_queries)

            progress(
                "enriching",
                f"Coverage {pct}% ({filled}/{total} cells) · round {round_num}/{max_rounds}: hunting {', '.join(miss[:3])} for {label}",
            )
            hits = _run_searches(provider, p_queries, results_per_query, problem, warn, check_stop)
            fresh_hits = [h for h in hits if canonical_url(h.get("url", "")) not in seen_page_urls]
            if not fresh_hits:
                exhausted_ids.add(prod.id)
                continue

            budget = min(2, max_extra_pages - pages_used)
            if budget <= 0:
                break
            pages = fetch_pages(
                provider,
                fresh_hits,
                max_pages=budget,
                direct_sniff=direct_sniff,
                check_stop=check_stop,
            )
            pages_used += len(pages)
            for pg in pages:
                seen_page_urls.add(canonical_url(pg.url))
            collected_pages.extend(pages)
            check_stop()

            prod_gained = 0
            if pages:
                enr_results: List[Tuple[FetchedPage, ProductEnrichment]] = []
                with ThreadPoolExecutor(max_workers=min(2, len(pages))) as pool:
                    futs = [
                        (
                            pg,
                            pool.submit(
                                _extract_product_enrichment,
                                fast_lm,
                                pg,
                                product_label=label,
                                missing_cols=miss,
                                category=spec_category,
                            ),
                        )
                        for pg in pages
                    ]
                    for pg, fut in futs:
                        check_stop()
                        enr_results.append((pg, fut.result()))
                with database.write() as db:
                    for pg, enr in enr_results:
                        prod_gained += enrich_product_in_place(
                            db,
                            session_id,
                            prod.id,
                            specs=enr.specs,
                            spec_columns=spec_columns,
                            msrp=enr.msrp,
                            currency=enr.currency,
                            model_number=enr.model_number,
                            mpn=enr.mpn,
                            upc_ean=enr.upc_ean,
                            pros=enr.pros,
                            cons=enr.cons,
                            summary=enr.summary,
                            source_url=pg.url,
                        )
            round_gained += prod_gained
            if prod_gained == 0:
                exhausted_ids.add(prod.id)

        if round_gained == 0:
            # Stall guard: stop instead of spinning when new pages stop filling cells.
            break
        on_update()

    return collected_pages, collected_queries


def _execute_per_product_sourcing(
    *,
    database: Database,
    session_id: str,
    targets: List[PhProduct],
    spec_category: str,
    spec_columns: List[str],
    domain_mode: str,
    constraints: dict,
    geo_anchor_text: Optional[str],
    geo_point: Optional[GeoPoint],
    radius_miles: Optional[float],
    target_marketplaces: List[str],
    strong_lm,
    fast_lm,
    provider: SearchProvider,
    results_per_query: int,
    problem: SearchProblem,
    progress: ProgressFn,
    warn: WarnFn,
    check_stop: CheckStopFn,
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool,
    direct_sniff: bool,
) -> Tuple[List[FetchedPage], List[str]]:
    """Stage 2 engine: plan and execute targeted purchase-option searches per shortlisted product, with retry for 0-listing items."""
    expanded_states: List[str] = []
    if geo_point and radius_miles:
        expanded_states = expand_states_within_radius(geo_point.lat, geo_point.lng, radius_miles)

    progress("planning", f"Planning targeted purchase searches for {len(targets)} shortlisted model(s)")
    target_payload = [
        {
            "id": str(p.id),
            "brand": p.brand,
            "modelName": p.model_name,
            "modelNumber": p.model_number,
            "mpn": p.mpn,
            "upcEan": p.upc_ean,
            "msrp": p.msrp,
            "userNotes": p.user_notes,
        }
        for p in targets
    ]
    plan_prompt = (
        f"Category: {spec_category}\n"
        f"Domain mode: {domain_mode}\n"
        f"Geo anchor: {geo_anchor_text} (radius: {radius_miles} mi; nearby states: {expanded_states[:6]})\n"
        f"Target marketplaces: {target_marketplaces}\n"
        f"Constraints: {json.dumps(constraints, ensure_ascii=False)}\n"
        f"Shortlisted products:\n{json.dumps(target_payload, ensure_ascii=False)}"
    )
    try:
        sourcing_plan = call_json(strong_lm, _SOURCING_PLANNER_SYSTEM, plan_prompt, ProductSourcingPlan)
    except Exception as e:  # noqa: BLE001
        log.warning("Sourcing planner fallback: %s", e)
        sourcing_plan = ProductSourcingPlan()
    check_stop()

    all_pages: List[FetchedPage] = []
    all_queries: List[str] = []
    seen_page_urls: set = set()
    per_product_pages = max(4, min(6, 20 // max(1, len(targets))))

    def run_pass(batch: List[PhProduct], *, is_retry: bool = False):
        pass_extractions: List[Tuple[FetchedPage, PageExtraction, Optional[int]]] = []
        for idx, prod in enumerate(batch, start=1):
            check_stop()
            label = f"{prod.brand} {prod.model_name}".strip()
            if is_retry:
                p_queries = _fallback_product_queries(
                    prod,
                    domain_mode=domain_mode,
                    geo_anchor=geo_anchor_text,
                    expanded_states=expanded_states,
                    target_marketplaces=target_marketplaces,
                )
            else:
                p_queries = list(sourcing_plan.queries_by_product.get(str(prod.id)) or [])[:4]
                if not p_queries:
                    p_queries = _fallback_product_queries(
                        prod,
                        domain_mode=domain_mode,
                        geo_anchor=geo_anchor_text,
                        expanded_states=expanded_states,
                        target_marketplaces=target_marketplaces,
                    )
            all_queries.extend(p_queries)

            tag = "Retrying" if is_retry else "Hunting"
            progress("searching", f"[{idx}/{len(batch)}] {tag} purchase options for {label}")
            hits = _run_searches(provider, p_queries, results_per_query, problem, warn, check_stop)
            fresh_hits = [h for h in hits if canonical_url(h.get("url", "")) not in seen_page_urls]
            if not fresh_hits:
                continue

            limit = 3 if is_retry else per_product_pages
            progress("fetching", f"[{idx}/{len(batch)}] Reading {min(len(fresh_hits), limit)} listing pages for {label}")
            pages = fetch_pages(
                provider,
                fresh_hits,
                max_pages=limit,
                direct_sniff=direct_sniff,
                check_stop=check_stop,
            )
            for p in pages:
                seen_page_urls.add(canonical_url(p.url))
            all_pages.extend(pages)
            check_stop()

            if pages:
                progress("extracting", f"[{idx}/{len(batch)}] Extracting pricing & stock for {label}")
                with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
                    futs = [
                        (
                            page,
                            pool.submit(
                                _extract_page,
                                fast_lm,
                                page,
                                stage="source",
                                category=spec_category,
                                spec_columns=spec_columns,
                                domain_mode=domain_mode,
                                constraints=constraints,
                                target_product_hint=label,
                            ),
                        )
                        for page in pages
                    ]
                    for page, fut in futs:
                        check_stop()
                        pass_extractions.append((page, fut.result(), prod.id))

        if pass_extractions:
            progress("resolving", "Normalizing vendors, calculating distances, and matching listings to shortlist")
            _ingest_extractions(
                database,
                session_id,
                pass_extractions,
                category=spec_category,
                domain_mode=domain_mode,
                geo_anchor=geo_point,
                radius_miles=radius_miles,
                spec_columns=spec_columns,
                allow_geo_network=allow_geo_network,
                initial_product_status="candidate",
                allow_new_products_from_listings=False,
            )
            on_update()

    run_pass(targets, is_retry=False)

    # Coverage check: if <80% of targeted shortlisted models have >=1 concrete listing, do one retry pass for 0-listing items.
    with database.read() as db:
        covered_ids = set(
            db.scalars(
                select(PhListing.product_id).where(
                    PhListing.session_id == session_id,
                    PhListing.product_id.in_([p.id for p in targets]),
                )
            )
        )
    missing_targets = [p for p in targets if p.id not in covered_ids]
    if missing_targets and (len(covered_ids) / max(1, len(targets))) < TARGET_SPEC_COVERAGE:
        run_pass(missing_targets, is_retry=True)

    with database.write() as db:
        for prod in targets:
            update_product(db, session_id, prod.id, mark_sourced=True)

    return all_pages, all_queries


# --------------------------------------------------------------------------- public entry points


def run_initial_hunt(
    *,
    database: Database,
    session_id: str,
    topic: str,
    domain_mode_override: str,
    start_stage_override: str = "auto",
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
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
    target_coverage: float = TARGET_SPEC_COVERAGE,
    max_enrich_rounds: int = MAX_ENRICH_ROUNDS,
    max_enrich_pages: int = MAX_ENRICH_PAGES,
) -> HuntResult:
    problem = problem or SearchProblem()

    # 1. Plan
    progress("planning", "Analyzing requirements and planning initial research")
    mode_hint = (
        f"Forced domain_mode: {domain_mode_override}."
        if domain_mode_override in ("local_physical", "ecommerce", "hybrid")
        else "Choose the most fitting domain_mode (local_physical, ecommerce, or hybrid)."
    )
    stage_hint = (
        f"Forced initial_stage: {start_stage_override}."
        if start_stage_override in ("discover", "source")
        else "Default initial_stage to 'discover' unless the user explicitly asks to buy/price specific exact model(s)/SKU(s)."
    )
    plan = call_json(
        strong_lm,
        _PLANNER_SYSTEM,
        f"Request: {topic}\n{mode_hint}\n{stage_hint}",
        SearchPlan,
    )
    if domain_mode_override in ("local_physical", "ecommerce", "hybrid"):
        plan.domain_mode = domain_mode_override
    if start_stage_override in ("discover", "source"):
        plan.initial_stage = start_stage_override
    stage = plan.initial_stage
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
            stage=stage,
            domain_mode=plan.domain_mode,
            category=plan.category or topic[:80],
            constraints=plan.constraints,
            spec_columns=plan.spec_columns,
            geo_anchor=plan.geo_anchor,
            geo_lat=geo_point.lat if geo_point else None,
            geo_lng=geo_point.lng if geo_point else None,
            radius_miles=plan.radius_miles,
        )

    # 3. Build stage-appropriate queries
    if stage == "discover":
        all_queries = (plan.review_queries[:4] + plan.manufacturer_queries[:3]) or [
            f"best {plan.category or topic} review comparison"
        ]
    else:
        listing_queries = list(plan.listing_queries)
        if expanded_states and plan.domain_mode in ("local_physical", "hybrid"):
            neighbors = [s for s in expanded_states if s.lower() not in (plan.geo_anchor or "").lower()][:4]
            if neighbors and plan.category:
                listing_queries.append(f"{plan.category} dealer inventory {' OR '.join(neighbors[:3])}")
        all_queries = (plan.manufacturer_queries[:3] + listing_queries[:6]) or [topic]

    # 4. Parallel search
    label = "reviews & spec sheets" if stage == "discover" else "specs & purchase listings"
    progress("searching", f"Searching {len(all_queries)} queries for {label} via {provider.label}")
    hits = _run_searches(provider, all_queries, results_per_query, problem, warn, check_stop)
    if not hits:
        detail = problem.summary() or "Every search came back empty."
        raise RuntimeError(f"Product Hunt found no search results. {detail}")
    check_stop()

    # 5. Fetch pages
    progress("fetching", f"Reading up to {min(len(hits), max_pages)} pages")
    pages = fetch_pages(provider, hits, max_pages=max_pages, direct_sniff=direct_sniff, check_stop=check_stop)
    check_stop()

    # 6. Parallel structured extraction
    ext_label = "options, specs, and pros/cons" if stage == "discover" else "specs, prices, and inventory"
    progress("extracting", f"Extracting {ext_label} from {len(pages)} pages")
    extractions: List[Tuple[FetchedPage, PageExtraction, Optional[int]]] = []
    if pages:
        with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
            futs = [
                (
                    page,
                    pool.submit(
                        _extract_page,
                        fast_lm,
                        page,
                        stage=stage,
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
                extractions.append((page, fut.result(), None))

    # 7. Persist, geocode dealers, filter distance, resolve entities
    progress("resolving", "Building initial choices table")
    _ingest_extractions(
        database,
        session_id,
        extractions,
        category=plan.category or topic,
        domain_mode=plan.domain_mode,
        geo_anchor=geo_point,
        radius_miles=plan.radius_miles,
        spec_columns=plan.spec_columns,
        allow_geo_network=allow_geo_network,
        initial_product_status="shortlisted" if stage == "source" else "candidate",
        drop_empty_stubs=(stage == "discover"),
    )
    if stage == "source":
        with database.write() as db:
            for p in db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)):
                update_product(db, session_id, p.id, mark_sourced=True)
    on_update()
    check_stop()

    # 7b. Stage 1 coverage-driven gap-filling loop: hunt missing specs/benchmarks until >=80% cells filled or cap hit
    if stage == "discover" and plan.spec_columns:
        seen_urls = {canonical_url(p.url) for p in pages}
        extra_pages, extra_queries = _fill_spec_gaps(
            database=database,
            session_id=session_id,
            spec_category=plan.category or topic,
            spec_columns=plan.spec_columns,
            fast_lm=fast_lm,
            provider=provider,
            results_per_query=results_per_query,
            seen_page_urls=seen_urls,
            problem=problem,
            progress=progress,
            warn=warn,
            check_stop=check_stop,
            on_update=on_update,
            allow_geo_network=allow_geo_network,
            direct_sniff=direct_sniff,
            target_coverage=target_coverage,
            max_rounds=max_enrich_rounds,
            max_extra_pages=max_enrich_pages,
        )
        pages.extend(extra_pages)
        all_queries.extend(extra_queries)
        check_stop()

    # 8. Synthesize stage-aware Markdown turn & report
    sources = _collect_sources(database, session_id, pages)
    progress(
        "synthesizing",
        "Summarizing options and clarifying questions" if stage == "discover" else "Writing purchase comparison report",
    )
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        stage=stage,
        is_initial=True,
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
            turn_kind="Discovery Landscape" if stage == "discover" else "Purchase Options",
            markdown=markdown,
            job_id=job_id,
            queries=all_queries,
            phase=stage,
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
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
    target_coverage: float = TARGET_SPEC_COVERAGE,
    max_enrich_rounds: int = MAX_ENRICH_ROUNDS,
    max_enrich_pages: int = MAX_ENRICH_PAGES,
) -> HuntResult:
    """Turn 2+: Read live Choices Table (statuses + user comments), route action, mutate table, and synthesize."""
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
    # Publish immediately so the user's message bubble appears in the timeline while we work.
    on_update()

    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        raw_products = list(
            db.scalars(
                select(PhProduct)
                .where(PhProduct.session_id == session_id)
                .options(selectinload(PhProduct.spec_page), selectinload(PhProduct.listings))
            )
        )
        raw_products.sort(
            key=lambda p: (STATUS_ORDER.get(p.status or "candidate", 1), (p.brand or "").lower(), p.model_name.lower())
        )
        serialized_products = [serialize_product(p) for p in raw_products]
        list_count = len(list(db.scalars(select(PhListing.id).where(PhListing.session_id == session_id))))
        from ..store import read as store_read

        history = [
            {"role": t.participant.name, "text": t.text}
            for t in store_read.conversation_turns(db, session_id)
        ]

    current_stage = (spec.stage if spec and spec.stage else "discover")

    prompt_preview = " ".join(user_message.split())
    if len(prompt_preview) > 120:
        prompt_preview = prompt_preview[:117].rstrip() + "…"
    progress("planning", f'Reviewing "{prompt_preview}" with your shortlist and comments')
    route_prompt = (
        f"Current stage: {current_stage}\n"
        f"Current spec: category={spec.category if spec else ''}, domain_mode={spec.domain_mode if spec else 'hybrid'}, "
        f"constraints={json.dumps(spec.constraints if spec else {})}, "
        f"spec_columns={json.dumps(spec.spec_columns if spec else [])}, "
        f"geo={spec.geo_anchor if spec else None} ({spec.radius_miles if spec else None} mi)\n"
        f"Stored listings: {list_count}\n\n"
        f"{_format_choices_table_context(serialized_products)}\n\n"
        f"User message: {user_message}"
    )
    followup = call_json(strong_lm, _FOLLOWUP_SYSTEM, route_prompt, FollowUpPlan)
    check_stop()

    # Normalize legacy action aliases if emitted
    action = followup.action
    if action == "answer_from_data":
        action = "compare_and_advise"
    elif action == "expand_search":
        action = "expand_sourcing" if current_stage == "source" else "discover_more"

    # Apply chat-driven shortlist mutations immediately so downstream sourcing sees them.
    if followup.shortlist_ids or followup.eliminate_ids or followup.restore_ids:
        with database.write() as db:
            apply_product_mutations(
                db,
                session_id,
                shortlist_ids=followup.shortlist_ids,
                eliminate_ids=followup.eliminate_ids,
                restore_ids=followup.restore_ids,
            )

    domain_mode = spec.domain_mode if spec else "hybrid"
    category = spec.category if spec else user_message[:80]
    merged_constraints = dict(spec.constraints if spec else {})
    merged_constraints.update(followup.updated_constraints or {})
    merged_columns = list(spec.spec_columns if spec else [])
    for col in followup.new_spec_columns or []:
        if col not in merged_columns:
            merged_columns.append(col)

    geo_anchor_text = followup.new_geo_anchor or (spec.geo_anchor if spec else None)
    radius_miles = (
        followup.new_radius_miles
        if followup.new_radius_miles is not None
        else (spec.radius_miles if spec else None)
    )
    geo_point: Optional[GeoPoint] = None
    if geo_anchor_text:
        if spec and geo_anchor_text == spec.geo_anchor and spec.geo_lat is not None and spec.geo_lng is not None:
            geo_point = GeoPoint(lat=spec.geo_lat, lng=spec.geo_lng, formatted_address=geo_anchor_text)
        else:
            geo_point = geocode(database, geo_anchor_text, allow_network=allow_geo_network)

    next_stage = "source" if action in ("source_shortlist", "expand_sourcing") else current_stage
    if (
        next_stage != current_stage
        or followup.updated_constraints
        or followup.new_spec_columns
        or followup.new_geo_anchor
        or followup.new_radius_miles is not None
    ):
        with database.write() as db:
            save_spec(
                db,
                session_id,
                turn_position=user_pos,
                stage=next_stage,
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

    if action == "discover_more":
        ran_queries = (followup.review_queries[:4] + followup.manufacturer_queries[:3]) or [user_message]
        progress("searching", f"Researching {len(ran_queries)} discovery queries")
        hits = _run_searches(provider, ran_queries, results_per_query, problem, warn, check_stop)
        if hits:
            progress("fetching", f"Reading {min(len(hits), max_pages)} new pages")
            pages = fetch_pages(provider, hits, max_pages=max_pages, direct_sniff=direct_sniff, check_stop=check_stop)
            check_stop()
            progress("extracting", f"Extracting specs & review takeaways from {len(pages)} pages")
            extractions: List[Tuple[FetchedPage, PageExtraction, Optional[int]]] = []
            with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
                futs = [
                    (
                        page,
                        pool.submit(
                            _extract_page,
                            fast_lm,
                            page,
                            stage="discover",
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
                    extractions.append((page, fut.result(), None))
            progress("resolving", "Updating choices table")
            _ingest_extractions(
                database,
                session_id,
                extractions,
                category=category,
                domain_mode=domain_mode,
                geo_anchor=geo_point,
                radius_miles=radius_miles,
                spec_columns=merged_columns,
                allow_geo_network=allow_geo_network,
                drop_empty_stubs=True,
            )
            on_update()
            check_stop()
        # Coverage-driven gap fill when discovery added models or user asked for new spec columns.
        if merged_columns:
            seen_urls = {canonical_url(p.url) for p in pages}
            extra_pages, extra_queries = _fill_spec_gaps(
                database=database,
                session_id=session_id,
                spec_category=category,
                spec_columns=merged_columns,
                fast_lm=fast_lm,
                provider=provider,
                results_per_query=results_per_query,
                seen_page_urls=seen_urls,
                problem=problem,
                progress=progress,
                warn=warn,
                check_stop=check_stop,
                on_update=on_update,
                allow_geo_network=allow_geo_network,
                direct_sniff=direct_sniff,
                product_ids=followup.target_product_ids or None,
                target_coverage=target_coverage,
                max_rounds=max_enrich_rounds,
                max_extra_pages=max_enrich_pages,
            )
            pages.extend(extra_pages)
            ran_queries.extend(extra_queries)
            check_stop()

    elif action == "source_shortlist":
        with database.read() as db:
            all_prods = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
        if followup.target_product_ids:
            wanted = set(followup.target_product_ids)
            targets = [p for p in all_prods if p.id in wanted]
            # Promote targeted products to shortlisted so table reflects what's being sourced.
            with database.write() as db:
                apply_product_mutations(db, session_id, shortlist_ids=[p.id for p in targets])
        else:
            targets = [p for p in all_prods if p.status == "shortlisted"]
            if not targets:
                targets = [p for p in all_prods if p.status != "eliminated"][:4]
                with database.write() as db:
                    apply_product_mutations(db, session_id, shortlist_ids=[p.id for p in targets])

        if targets:
            pages, ran_queries = _execute_per_product_sourcing(
                database=database,
                session_id=session_id,
                targets=targets,
                spec_category=category,
                spec_columns=merged_columns,
                domain_mode=domain_mode,
                constraints=merged_constraints,
                geo_anchor_text=geo_anchor_text,
                geo_point=geo_point,
                radius_miles=radius_miles,
                target_marketplaces=[],
                strong_lm=strong_lm,
                fast_lm=fast_lm,
                provider=provider,
                results_per_query=results_per_query,
                problem=problem,
                progress=progress,
                warn=warn,
                check_stop=check_stop,
                on_update=on_update,
                allow_geo_network=allow_geo_network,
                direct_sniff=direct_sniff,
            )

    elif action == "expand_sourcing":
        ran_queries = (followup.listing_queries[:6] + followup.manufacturer_queries[:2]) or [user_message]
        progress("searching", f"Expanding purchase search with {len(ran_queries)} queries")
        hits = _run_searches(provider, ran_queries, results_per_query, problem, warn, check_stop)
        if hits:
            progress("fetching", f"Reading {min(len(hits), max_pages)} new listing pages")
            pages = fetch_pages(provider, hits, max_pages=max_pages, direct_sniff=direct_sniff, check_stop=check_stop)
            check_stop()
            progress("extracting", f"Extracting pricing & inventory from {len(pages)} pages")
            pref_pid = followup.target_product_ids[0] if len(followup.target_product_ids) == 1 else None
            extractions = []
            with ThreadPoolExecutor(max_workers=min(4, len(pages))) as pool:
                futs = [
                    (
                        page,
                        pool.submit(
                            _extract_page,
                            fast_lm,
                            page,
                            stage="source",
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
                    extractions.append((page, fut.result(), pref_pid))
            progress("resolving", "Merging new listings into session database")
            _ingest_extractions(
                database,
                session_id,
                extractions,
                category=category,
                domain_mode=domain_mode,
                geo_anchor=geo_point,
                radius_miles=radius_miles,
                spec_columns=merged_columns,
                allow_geo_network=allow_geo_network,
            )
            on_update()
            check_stop()

    sources = _collect_sources(database, session_id, pages)
    progress(
        "synthesizing",
        "Updating comparison & recommendations" if next_stage == "discover" else "Updating purchase options report",
    )
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        stage=next_stage,
        is_initial=False,
        user_request=user_message,
        sources=sources,
        conversation_tail=history,
    )

    turn_kind = {
        "compare_and_advise": "Discovery Advice" if next_stage == "discover" else "Purchase Analysis",
        "discover_more": "Discovery Update",
        "source_shortlist": "Purchase Options",
        "expand_sourcing": "Purchase Update",
    }.get(action, "Follow-up")

    with database.write() as db:
        turn = append_turn(
            db,
            session_id,
            speaker_kind="assistant",
            speaker_name="Product Hunt",
            turn_kind=turn_kind,
            markdown=markdown,
            job_id=job_id,
            queries=ran_queries,
            phase=next_stage,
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


def run_source_shortlist(
    *,
    database: Database,
    session_id: str,
    product_ids: Optional[List[int]] = None,
    refresh: bool = False,
    geo_anchor_override: Optional[str] = None,
    radius_miles_override: Optional[float] = None,
    strong_lm,
    fast_lm,
    provider: SearchProvider,
    results_per_query: int = 5,
    job_id: Optional[str] = None,
    problem: Optional[SearchProblem] = None,
    progress: ProgressFn = _noop_progress,
    warn: WarnFn = _noop_warn,
    check_stop: CheckStopFn = _noop_stop,
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
) -> HuntResult:
    """Explicit Stage 2 trigger: fan out purchase-option searches across shortlisted products."""
    problem = problem or SearchProblem()

    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        all_prods = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
        from ..store import read as store_read

        history = [
            {"role": t.participant.name, "text": t.text}
            for t in store_read.conversation_turns(db, session_id)
        ]

    if product_ids:
        wanted = set(product_ids)
        targets = [p for p in all_prods if p.id in wanted]
        if not targets:
            raise ValueError("None of the requested products belong to this session.")
        with database.write() as db:
            apply_product_mutations(db, session_id, shortlist_ids=[p.id for p in targets])
    else:
        shortlisted = [p for p in all_prods if p.status == "shortlisted"]
        if not shortlisted:
            raise ValueError("Shortlist at least one product before hunting purchase options.")
        if refresh:
            targets = shortlisted
        else:
            unsourced = [p for p in shortlisted if not p.sourced_at]
            targets = unsourced or shortlisted

    domain_mode = spec.domain_mode if spec else "hybrid"
    category = spec.category if spec else ""
    constraints = dict(spec.constraints if spec else {})
    spec_columns = list(spec.spec_columns if spec else [])
    geo_anchor_text = (geo_anchor_override or "").strip() or (spec.geo_anchor if spec else None)
    radius_miles = radius_miles_override if radius_miles_override is not None else (spec.radius_miles if spec else None)

    geo_point: Optional[GeoPoint] = None
    if geo_anchor_text:
        if spec and geo_anchor_text == spec.geo_anchor and spec.geo_lat is not None and spec.geo_lng is not None:
            geo_point = GeoPoint(lat=spec.geo_lat, lng=spec.geo_lng, formatted_address=geo_anchor_text)
        else:
            progress("geo", f"Geocoding {geo_anchor_text}")
            geo_point = geocode(database, geo_anchor_text, allow_network=allow_geo_network)

    with database.write() as db:
        save_spec(
            db,
            session_id,
            turn_position=len(history),
            stage="source",
            domain_mode=domain_mode,
            category=category,
            constraints=constraints,
            spec_columns=spec_columns,
            geo_anchor=geo_anchor_text,
            geo_lat=geo_point.lat if geo_point else None,
            geo_lng=geo_point.lng if geo_point else None,
            radius_miles=radius_miles,
        )

    pages, ran_queries = _execute_per_product_sourcing(
        database=database,
        session_id=session_id,
        targets=targets,
        spec_category=category,
        spec_columns=spec_columns,
        domain_mode=domain_mode,
        constraints=constraints,
        geo_anchor_text=geo_anchor_text,
        geo_point=geo_point,
        radius_miles=radius_miles,
        target_marketplaces=[],
        strong_lm=strong_lm,
        fast_lm=fast_lm,
        provider=provider,
        results_per_query=results_per_query,
        problem=problem,
        progress=progress,
        warn=warn,
        check_stop=check_stop,
        on_update=on_update,
        allow_geo_network=allow_geo_network,
        direct_sniff=direct_sniff,
    )

    target_names = ", ".join(f"{p.brand} {p.model_name}".strip() for p in targets)
    sources = _collect_sources(database, session_id, pages)
    progress("synthesizing", "Writing purchase options report for your shortlist")
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        stage="source",
        is_initial=False,
        user_request=f"Find purchase options, pricing, and availability for shortlisted models: {target_names}",
        sources=sources,
        conversation_tail=history,
    )

    with database.write() as db:
        turn = append_turn(
            db,
            session_id,
            speaker_kind="assistant",
            speaker_name="Product Hunt",
            turn_kind="Purchase Options",
            markdown=markdown,
            job_id=job_id,
            queries=ran_queries,
            phase="source",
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


def run_enrich_specs(
    *,
    database: Database,
    session_id: str,
    product_ids: Optional[List[int]] = None,
    target_coverage: float = TARGET_SPEC_COVERAGE,
    max_rounds: int = MAX_ENRICH_ROUNDS,
    max_extra_pages: int = MAX_ENRICH_PAGES,
    strong_lm,
    fast_lm,
    provider: SearchProvider,
    results_per_query: int = 5,
    job_id: Optional[str] = None,
    problem: Optional[SearchProblem] = None,
    progress: ProgressFn = _noop_progress,
    warn: WarnFn = _noop_warn,
    check_stop: CheckStopFn = _noop_stop,
    on_update: UpdateFn = _noop_update,
    allow_geo_network: bool = True,
    direct_sniff: bool = True,
) -> HuntResult:
    """Explicitly run the coverage-driven spec/benchmark gap-filling loop on the current Choices Table."""
    problem = problem or SearchProblem()
    with database.read() as db:
        spec = db.scalar(select(PhSpec).where(PhSpec.session_id == session_id).order_by(PhSpec.id.desc()).limit(1))
        all_prods = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
        from ..store import read as store_read

        history = [
            {"role": t.participant.name, "text": t.text}
            for t in store_read.conversation_turns(db, session_id)
        ]

    if not all_prods:
        raise ValueError("No products in this session to fill specs for yet.")
    spec_columns = list(spec.spec_columns if spec else [])
    if not spec_columns:
        raise ValueError("No spec columns defined for this session.")

    stage = (spec.stage if spec and spec.stage else "discover")
    category = spec.category if spec else ""
    focus_before = _select_focus_products(all_prods, spec_columns, product_ids=product_ids)
    filled_before, total_before, _ = compute_spec_coverage(focus_before, spec_columns)

    pages, ran_queries = _fill_spec_gaps(
        database=database,
        session_id=session_id,
        spec_category=category,
        spec_columns=spec_columns,
        fast_lm=fast_lm,
        provider=provider,
        results_per_query=results_per_query,
        seen_page_urls=set(),
        problem=problem,
        progress=progress,
        warn=warn,
        check_stop=check_stop,
        on_update=on_update,
        allow_geo_network=allow_geo_network,
        direct_sniff=direct_sniff,
        product_ids=product_ids,
        target_coverage=target_coverage,
        max_rounds=max_rounds,
        max_extra_pages=max_extra_pages,
    )

    with database.read() as db:
        all_after = list(db.scalars(select(PhProduct).where(PhProduct.session_id == session_id)))
    focus_after = _select_focus_products(all_after, spec_columns, product_ids=product_ids)
    filled_after, total_after, cov_after = compute_spec_coverage(focus_after, spec_columns)

    sources = _collect_sources(database, session_id, pages)
    progress("synthesizing", f"Summarizing updated specs ({int(round(cov_after * 100))}% coverage)")
    markdown = _synthesize_markdown(
        strong_lm,
        database,
        session_id,
        stage=stage,
        is_initial=False,
        user_request=(
            f"Filled missing specs & benchmarks across the top {len(focus_after)} models "
            f"(coverage improved from {filled_before}/{total_before} to {filled_after}/{total_after} cells, "
            f"{int(round(cov_after * 100))}%). Briefly summarize the key newly discovered numbers and standouts."
        ),
        sources=sources,
        conversation_tail=history,
    )

    with database.write() as db:
        turn = append_turn(
            db,
            session_id,
            speaker_kind="assistant",
            speaker_name="Product Hunt",
            turn_kind="Spec Enrichment",
            markdown=markdown,
            job_id=job_id,
            queries=ran_queries,
            phase=stage,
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
