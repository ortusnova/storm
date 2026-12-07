"""End-to-end tests for two-stage Product Hunt mode: discovery -> shortlist/notes -> per-product sourcing, exports & publish."""

import io
import json
import zipfile

from storm_server import providers, publish, search
from storm_server.product_hunt.fetch import extract_json_ld
from storm_server.product_hunt.geo import expand_states_within_radius, haversine_miles

from . import fake_cloudflare as cf
from .conftest import wait_idle


class FakeHuntSearch(search.SearchProvider):
    id = "keenable"
    label = "FakeKeenable"

    def __init__(self, hits_by_domain="trailer"):
        super().__init__()
        self.kind = hits_by_domain
        self.queries = []

    def available(self) -> bool:
        return True

    def search(self, query: str, k: int):
        self.queries.append(query)
        ql = query.lower()
        if self.kind == "trailer":
            # Stage 1 discovery queries (reviews / guides / manufacturer specs)
            if "atc raven" in ql and ("review" in ql or "spec" in ql or "curb" in ql or "payload" in ql):
                return (
                    [
                        {
                            "url": "https://atctrailers.example.com/raven-6x12-specs",
                            "title": "ATC Raven 6x12 Detailed Spec Sheet",
                            "snippet": "Curb weight 1,220 lbs, payload 1,770 lbs, 2,990 lb GVWR.",
                        }
                    ][:k],
                    [],
                )
            if "stealth titan" in ql and ("review" in ql or "spec" in ql or "axles" in ql or "payload" in ql):
                return (
                    [
                        {
                            "url": "https://stealthtrailers.example.com/titan-6x12-specs",
                            "title": "Stealth Titan 6x12 Spec Sheet",
                            "snippet": "Payload 1,570 lbs, single 3,500 lb leaf spring axle.",
                        }
                    ][:k],
                    [],
                )
            if "review" in ql or "best" in ql or "spec" in ql:
                return (
                    [
                        {
                            "url": "https://trailerreviews.example.com/best-6x12-aluminum",
                            "title": "Best 6x12 Aluminum Enclosed Trailers Reviewed",
                            "snippet": "Comparing Aluma AE612SA, ATC Raven 6x12, and Stealth Titan 6x12.",
                        },
                        {
                            "url": "https://aluma.example.com/ae612sa",
                            "title": "Aluma AE612SA 6x12 Aluminum Enclosed Trailer Specs",
                            "snippet": "All-aluminum 6x12 enclosed trailer, GVWR 2990 lbs, curb weight 1150 lbs.",
                        },
                    ][:k],
                    [],
                )
            # Stage 2 purchase sourcing queries (dealers & inventory)
            if "aluma" in ql or "ae612sa" in ql:
                return (
                    [
                        {
                            "url": "https://frontrangetrailers.example.com/inv/ae612sa",
                            "title": "2026 Aluma AE612SA 6x12 In Stock — Denver, CO",
                            "snippet": "$7,895 in stock at Front Range Trailers, Denver, CO.",
                        },
                        {
                            "url": "https://miamitrailers.example.com/inv/aluma-612",
                            "title": "Aluma 6x12 Cargo — Miami, FL",
                            "snippet": "$7,200 in Miami, FL (far outside 500 mi radius).",
                        },
                    ][:k],
                    [],
                )
            if "atc" in ql or "raven" in ql:
                return (
                    [
                        {
                            "url": "https://cheyennetrailers.example.com/inv/atc-raven-612",
                            "title": "2026 ATC Raven 6x12 Aluminum Cargo — Cheyenne, WY",
                            "snippet": "Call for price, on order in Cheyenne, WY.",
                        }
                    ][:k],
                    [],
                )
            return ([], [])

        return (
            [
                {
                    "url": "https://newegg.example.com/p/ddr5-32gb",
                    "title": "G.SKILL Flare X5 32GB DDR5-6000 CL30",
                    "snippet": "$104.99 + $4.99 shipping, in stock at Newegg.",
                },
                {
                    "url": "https://alibaba.example.com/product/ddr5-bulk",
                    "title": "Wholesale 32GB DDR5-6000 RAM Module MOQ 10",
                    "snippet": "$78.00/unit MOQ 10, $25 shipping from Shenzhen.",
                },
            ][:k],
            [],
        )

    def read(self, urls):
        return {u: f"Detailed product page content for {u}" for u in urls}


class FakeHuntLM:
    """Deterministic fake LM handling Planner, Discovery/Sourcing Extractors, FollowUpPlan, SourcingPlan & Synthesis."""

    def __init__(self, scenario="trailer"):
        self.scenario = scenario
        self.calls = []

    def log_usage(self, usage):
        pass

    def __call__(self, prompt=None, messages=None, **kwargs):
        self.log_usage({"input_tokens": 80, "output_tokens": 40})
        sys_text = ""
        user_text = prompt or ""
        if messages:
            for m in messages:
                if m.get("role") == "system":
                    sys_text += m.get("content", "")
                elif m.get("role") == "user":
                    user_text = m.get("content", "")
        self.calls.append((sys_text[:80], user_text))

        sys_low = sys_text.lower()

        # 1. Initial Planner
        if "product research planner" in sys_low:
            if self.scenario == "trailer":
                return [
                    json.dumps(
                        {
                            "initial_stage": "discover",
                            "domain_mode": "local_physical",
                            "category": "6x12 aluminum cargo trailer",
                            "constraints": {"size": "6x12", "material": "aluminum"},
                            "spec_columns": ["GVWR", "Curb Weight", "Payload", "Axles", "Rear Door"],
                            "geo_anchor": "Colorado",
                            "radius_miles": 500,
                            "review_queries": ["best 6x12 aluminum enclosed trailer review comparison"],
                            "manufacturer_queries": ["6x12 aluminum enclosed cargo trailer specs"],
                            "listing_queries": [],
                            "target_marketplaces": [],
                        }
                    )
                ]
            return [
                json.dumps(
                    {
                        "initial_stage": "source",
                        "domain_mode": "ecommerce",
                        "category": "32GB DDR5-6000 RAM",
                        "constraints": {"capacity": "32GB", "speed": "DDR5-6000"},
                        "spec_columns": ["Capacity", "Speed", "CAS Latency", "Height"],
                        "geo_anchor": None,
                        "radius_miles": None,
                        "review_queries": [],
                        "manufacturer_queries": ["32GB DDR5 6000 CL30 low profile specs"],
                        "listing_queries": ["32GB DDR5 6000 Newegg Amazon Alibaba"],
                        "target_marketplaces": ["Amazon", "Newegg", "Alibaba"],
                    }
                )
            ]

        # 2. Stage 2 Per-Product Sourcing Planner
        if "stage 2 purchase-sourcing query planner" in sys_low:
            queries_by_product = {}
            if "AE612SA" in user_text:
                # Pull numeric IDs dynamically from the JSON payload
                start = user_text.find("[")
                if start != -1:
                    for item in json.loads(user_text[start:]):
                        pid = str(item["id"])
                        queries_by_product[pid] = [f"{item['brand']} {item['modelName']} for sale Colorado"]
            return [json.dumps({"queries_by_product": queries_by_product, "extra_queries": []})]

        # 2b. Enrichment Query Planner & Single-Product Enrichment Extractor
        if "targeted spec-and-benchmark research planner" in sys_low:
            queries_by_product = {}
            start = user_text.find("[")
            if start != -1:
                for item in json.loads(user_text[start:]):
                    queries_by_product[str(item["id"])] = [f"{item['product']} review {' '.join(item['missingColumns'][:3])}"]
            return [json.dumps({"queries_by_product": queries_by_product})]

        if "focused on one specific target product" in sys_low:
            if "atctrailers.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "specs": {"Curb Weight": "1,220 lbs", "Payload": "1,770 lbs"},
                            "pros": ["All-tube aluminum construction"],
                        }
                    )
                ]
            if "stealthtrailers.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "specs": {"Payload": "1,570 lbs", "Axles": "Single 3500 lb leaf spring"},
                        }
                    )
                ]
            return [json.dumps({"specs": {}})]

        # 3. Extractors (Discovery & Sourcing)
        if "product research extractor" in sys_low or "product data extractor" in sys_low:
            if "trailerreviews.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [
                                {
                                    "brand": "ATC",
                                    "model_name": "Raven 6x12",
                                    "mpn": "RVN612",
                                    "msrp": 8900,
                                    "specs": {"GVWR": "2,990 lbs", "Axles": "Single torsion", "Rear Door": "Ramp"},
                                    "pros": ["High build quality", "Lightweight welded aluminum frame"],
                                    "cons": ["Higher MSRP", "Often order-only"],
                                    "summary": "Premium lightweight aluminum cargo trailer.",
                                    "source_url": "https://trailerreviews.example.com/best-6x12-aluminum",
                                },
                                {
                                    "brand": "Stealth",
                                    "model_name": "Titan 6x12",
                                    "mpn": "ST612",
                                    "msrp": 6800,
                                    "specs": {"GVWR": "2,990 lbs", "Curb Weight": "1,420 lbs", "Rear Door": "Barn"},
                                    "pros": ["Lower upfront price"],
                                    "cons": ["Heavier curb weight", "Mixed finish reviews on forums"],
                                    "summary": "Budget aluminum cargo option.",
                                    "source_url": "https://trailerreviews.example.com/best-6x12-aluminum",
                                },
                            ],
                            "listings": [],
                        }
                    )
                ]
            if "aluma.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [
                                {
                                    "brand": "Aluma",
                                    "model_name": "AE612SA",
                                    "model_number": "AE612SA",
                                    "mpn": "AE612SA",
                                    "msrp": 8200,
                                    "specs": {
                                        "GVWR": "2,990 lbs",
                                        "Curb Weight": "1,150 lbs",
                                        "Payload": "1,840 lbs",
                                        "Axles": "Single 3500 lb torsion",
                                        "Rear Door": "Ramp",
                                    },
                                    "pros": ["5-year warranty", "Very low 1,150 lb curb weight"],
                                    "cons": ["Fewer custom interior packages"],
                                    "summary": "Lightweight all-aluminum 6x12 enclosed trailer.",
                                    "source_url": "https://aluma.example.com/ae612sa",
                                }
                            ],
                            "listings": [],
                        }
                    )
                ]
            if "frontrangetrailers.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [],
                            "listings": [
                                {
                                    "raw_title": "2026 Aluma AE612SA 6x12 Aluminum Enclosed",
                                    "url": "https://frontrangetrailers.example.com/inv/ae612sa",
                                    "brand": "Aluma",
                                    "model_hint": "AE612SA",
                                    "listed_price": 7895,
                                    "price_type": "fixed",
                                    "stock_status": "in_stock",
                                    "condition": "new",
                                    "fulfillment": "local_pickup",
                                    "vin_or_sku": "AE612SA",
                                    "vendor": {
                                        "name": "Front Range Trailers",
                                        "vendor_type": "local_dealer",
                                        "website": "https://frontrangetrailers.example.com",
                                        "phone": "303-555-0100",
                                        "city": "Denver",
                                        "state": "CO",
                                    },
                                }
                            ],
                        }
                    )
                ]
            if "cheyennetrailers.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [],
                            "listings": [
                                {
                                    "raw_title": "2026 ATC Raven 6x12 Cargo Trailer",
                                    "url": "https://cheyennetrailers.example.com/inv/atc-raven-612",
                                    "brand": "ATC",
                                    "model_hint": "Raven 6x12",
                                    "listed_price": None,
                                    "price_type": "call_for_price",
                                    "stock_status": "on_order",
                                    "condition": "new",
                                    "fulfillment": "local_pickup",
                                    "vendor": {
                                        "name": "Cheyenne Trailer Depot",
                                        "vendor_type": "local_dealer",
                                        "website": "https://cheyennetrailers.example.com",
                                        "city": "Cheyenne",
                                        "state": "WY",
                                    },
                                }
                            ],
                        }
                    )
                ]
            if "miamitrailers.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [],
                            "listings": [
                                {
                                    "raw_title": "Aluma AE612SA Miami Special",
                                    "url": "https://miamitrailers.example.com/inv/aluma-612",
                                    "brand": "Aluma",
                                    "model_hint": "AE612SA",
                                    "listed_price": 7200,
                                    "price_type": "fixed",
                                    "stock_status": "in_stock",
                                    "vendor": {
                                        "name": "Miami Trailers",
                                        "vendor_type": "local_dealer",
                                        "city": "Miami",
                                        "state": "FL",
                                    },
                                }
                            ],
                        }
                    )
                ]
            if "newegg.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [
                                {
                                    "brand": "G.SKILL",
                                    "model_name": "Flare X5 32GB DDR5-6000",
                                    "mpn": "F5-6000J3038F16GX2-FX5",
                                    "specs": {"Capacity": "32GB", "Speed": "6000 MT/s", "CAS Latency": "CL30", "Height": "33mm"},
                                    "source_url": "https://newegg.example.com/p/ddr5-32gb",
                                }
                            ],
                            "listings": [
                                {
                                    "raw_title": "G.SKILL Flare X5 32GB DDR5-6000 CL30",
                                    "url": "https://newegg.example.com/p/ddr5-32gb",
                                    "brand": "G.SKILL",
                                    "model_hint": "Flare X5 32GB DDR5-6000",
                                    "listed_price": 104.99,
                                    "shipping_cost": 4.99,
                                    "price_type": "fixed",
                                    "stock_status": "in_stock",
                                    "condition": "new",
                                    "fulfillment": "shipped",
                                    "vendor": {"name": "Newegg", "vendor_type": "online_retailer", "website": "https://newegg.example.com"},
                                }
                            ],
                        }
                    )
                ]
            if "alibaba.example.com" in user_text:
                return [
                    json.dumps(
                        {
                            "products": [],
                            "listings": [
                                {
                                    "raw_title": "OEM 32GB DDR5-6000 Low Profile Bulk",
                                    "url": "https://alibaba.example.com/product/ddr5-bulk",
                                    "brand": "OEM",
                                    "model_hint": "DDR5-6000 32GB",
                                    "listed_price": 78.0,
                                    "shipping_cost": 25.0,
                                    "moq": 10,
                                    "price_type": "quote_range",
                                    "stock_status": "in_stock",
                                    "fulfillment": "wholesale",
                                    "vendor": {"name": "Shenzhen Memory Co", "vendor_type": "wholesale_supplier"},
                                }
                            ],
                        }
                    )
                ]
            return [json.dumps({"products": [], "listings": []})]

        # 4. Follow-up router
        if "two-stage multi-turn product hunt" in sys_low:
            if "also shortlist" in user_text.lower():
                # Find ATC Raven's ID from the live choices table text
                atc_ids = []
                for line in user_text.splitlines():
                    if "ATC Raven" in line and "[ID " in line:
                        atc_ids.append(int(line.split("[ID ", 1)[1].split("]", 1)[0]))
                return [
                    json.dumps(
                        {
                            "action": "compare_and_advise",
                            "reasoning": "Adding ATC Raven to shortlist and comparing against Aluma using stored specs.",
                            "shortlist_ids": atc_ids,
                        }
                    )
                ]
            return [json.dumps({"action": "compare_and_advise", "reasoning": "Can answer from stored discovery data."})]

        # 5. Synthesis
        if "stage 1 (discovery" in sys_low:
            return [
                "## What to Think About\n\n"
                "- **Weight vs. Build**: Aluminum frames keep curb weight low [1].\n\n"
                "## Initial Candidates\n\n"
                "- **Aluma AE612SA** (~$8,200 MSRP): 1,150 lb curb weight, 5-year warranty [2].\n"
                "- **ATC Raven 6x12** (~$8,900 MSRP): Welded frame, ramp door [1].\n\n"
                "## Clarifying Questions\n\n"
                "1. What is your tow vehicle's towing capacity?\n"
                "2. Do you need a rear ramp door or barn doors?\n"
            ]

        return [
            "# Product Comparison\n\n"
            "## Executive Summary\n\n"
            "- **Top Pick**: Best match based on stored pricing and specs [1].\n\n"
            "| Model | Price | Stock | Source |\n"
            "|---|---|---|---|\n"
            "| Aluma AE612SA | $7,895 | In Stock | [2] |\n"
        ]


def test_geo_state_expansion_and_json_ld():
    states = expand_states_within_radius(39.0598, -105.3111, 500)
    assert "Colorado" in states and "Wyoming" in states and "New Mexico" in states and "Utah" in states
    assert "Florida" not in states
    assert haversine_miles(39.7392, -104.9903, 41.1400, -104.8202) < 110  # Denver -> Cheyenne

    html = """
    <html><head><script type="application/ld+json">
    {"@type": "Product", "name": "Aluma AE612SA", "brand": {"name": "Aluma"}, "sku": "AE612SA",
     "offers": {"@type": "Offer", "price": "7995.00", "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
                "seller": {"name": "Rocky Mountain Trailers", "address": {"addressLocality": "Denver", "addressRegion": "CO"}}}}
    </script></head><body></body></html>
    """
    prods, listings = extract_json_ld(html, "https://dealer.example.com/ae612sa")
    assert len(prods) == 1 and prods[0].brand == "Aluma"
    assert len(listings) == 1 and listings[0].listed_price == 7995.0 and listings[0].stock_status == "in_stock"
    assert listings[0].vendor.city == "Denver" and listings[0].vendor.state == "CO"


def test_product_hunt_two_stage_discovery_shortlist_sourcing_and_exports(client, monkeypatch):
    fake_search = FakeHuntSearch("trailer")
    fake_lm = FakeHuntLM("trailer")

    monkeypatch.setattr(providers.AgyAcpProvider, "make_lm", lambda self, model, max_tokens: fake_lm)
    monkeypatch.setattr(search, "search_provider", lambda _id=None: fake_search)
    import storm_server.product_hunt.pipeline as ph_pipe

    orig_init = ph_pipe.run_initial_hunt
    orig_follow = ph_pipe.run_followup_turn
    orig_source = ph_pipe.run_source_shortlist
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_initial_hunt",
        lambda **kw: orig_init(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_followup_turn",
        lambda **kw: orig_follow(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_source_shortlist",
        lambda **kw: orig_source(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )

    # 1. Turn 1: Stage 1 Discovery (quick research + clarifying questions; NO dealer listings yet)
    r = client.post(
        "/api/sessions",
        json={
            "mode": "product_hunt",
            "topic": "6x12 aluminum cargo trailers within 500 miles of Colorado",
            "options": {"domainMode": "auto"},
        },
    )
    assert r.status_code == 201
    sid = r.json()["id"]
    snap = wait_idle(client, sid)

    assert snap["mode"] == "product_hunt"
    assert snap["status"] == "idle"
    assert snap["spec"]["stage"] == "discover"
    assert snap["spec"]["domainMode"] == "local_physical"
    assert snap["spec"]["geoAnchor"] == "Colorado"
    assert len(snap["products"]) == 3  # Aluma AE612SA, ATC Raven 6x12, Stealth Titan 6x12
    assert len(snap["listings"]) == 0  # Stage 1 did NOT waste budget scraping listings
    assert "Clarifying Questions" in snap["report"]["markdown"]

    by_brand = {p["brand"]: p for p in snap["products"]}
    assert "5-year warranty" in by_brand["Aluma"]["pros"]
    assert by_brand["Aluma"]["status"] == "candidate"
    # Coverage-driven gap-filling loop should have filled missing specs on ATC & Stealth automatically (>=80%)
    assert by_brand["ATC"]["specs"].get("Curb Weight") == "1,220 lbs"
    assert by_brand["ATC"]["specs"].get("Payload") == "1,770 lbs"
    assert by_brand["Stealth"]["specs"].get("Payload") == "1,570 lbs"
    assert by_brand["Stealth"]["specs"].get("Axles") == "Single 3500 lb leaf spring"

    # Trying to source before shortlisting anything should fail cleanly with 400
    bad_src = client.post(f"/api/sessions/{sid}/source", json={})
    assert bad_src.status_code == 400

    # 2. User annotates the Choices Table: check Aluma + add inline comment, dismiss Stealth
    p_aluma = client.patch(
        f"/api/sessions/{sid}/products/{by_brand['Aluma']['id']}",
        json={"status": "shortlisted", "userNotes": "Love the 1,150 lb weight and ramp door"},
    )
    assert p_aluma.status_code == 200
    assert p_aluma.json()["status"] == "shortlisted"
    assert p_aluma.json()["userNotes"] == "Love the 1,150 lb weight and ramp door"

    p_stealth = client.patch(
        f"/api/sessions/{sid}/products/{by_brand['Stealth']['id']}",
        json={"status": "eliminated", "userNotes": "Too heavy and barn doors"},
    )
    assert p_stealth.status_code == 200 and p_stealth.json()["status"] == "eliminated"

    # 3. Multi-turn discovery follow-up: LLM sees user notes & mutates shortlist (adds ATC Raven) without extra searches
    queries_before = len(fake_search.queries)
    r2 = client.post(
        f"/api/sessions/{sid}/messages",
        json={"text": "Also shortlist ATC Raven and compare it with Aluma based on my notes."},
    )
    assert r2.status_code == 202
    snap2 = wait_idle(client, sid)
    assert len(snap2["turns"]) == 3
    assert len(fake_search.queries) == queries_before
    # Verify the follow-up router prompt saw the user's inline comment from the choices table
    assert any("Love the 1,150 lb weight" in user_txt for _, user_txt in fake_lm.calls)
    by_brand2 = {p["brand"]: p for p in snap2["products"]}
    assert by_brand2["Aluma"]["status"] == "shortlisted"
    assert by_brand2["ATC"]["status"] == "shortlisted"
    assert by_brand2["Stealth"]["status"] == "eliminated"
    # Shortlisted items sort ahead of eliminated items
    assert snap2["products"][-1]["brand"] == "Stealth"

    # 4. Stage 2: Explicit per-product purchase sourcing for the 2 shortlisted models
    src_res = client.post(f"/api/sessions/{sid}/source", json={})
    assert src_res.status_code == 202
    snap3 = wait_idle(client, sid)

    assert snap3["spec"]["stage"] == "source"
    # Miami, FL (~1700 mi) must be geo-filtered out; Denver CO & Cheyenne WY remain.
    vendor_names = {v["name"] for v in snap3["vendors"]}
    assert "Front Range Trailers" in vendor_names
    assert "Cheyenne Trailer Depot" in vendor_names
    assert "Miami Trailers" not in vendor_names
    assert any(l["priceType"] == "call_for_price" for l in snap3["listings"])
    assert any(l["listedPrice"] == 7895 and l["stockStatus"] == "in_stock" for l in snap3["listings"])
    by_brand3 = {p["brand"]: p for p in snap3["products"]}
    assert by_brand3["Aluma"]["sourcedAt"] is not None
    assert by_brand3["Aluma"]["listingCount"] == 1
    assert by_brand3["Aluma"]["bestPrice"] == 7895
    assert by_brand3["ATC"]["sourcedAt"] is not None
    assert by_brand3["Stealth"]["sourcedAt"] is None  # Eliminated model was NOT sourced
    assert snap3["report"] is not None and "Product Comparison" in snap3["report"]["markdown"]

    # 5. Export .ods spreadsheet and verify ODF XML includes shortlist status, pros/cons, notes, and listings
    ods_res = client.get(f"/api/sessions/{sid}/export.ods")
    assert ods_res.status_code == 200
    assert "opendocument.spreadsheet" in ods_res.headers["content-type"]
    with zipfile.ZipFile(io.BytesIO(ods_res.content)) as zf:
        xml = zf.read("content.xml").decode("utf-8")
        assert "Spec Comparison" in xml
        assert "Listings &amp; Inventory" in xml
        assert "Shortlisted" in xml
        assert "Love the 1,150 lb weight" in xml
        assert "Aluma" in xml and "7895" in xml and "Front Range Trailers" in xml

    # 6. Visual preview & standalone HTML export (CSP-safe)
    html_res = client.get(f"/api/sessions/{sid}/export.html")
    assert html_res.status_code == 200
    assert "Content-Security-Policy" in html_res.text
    assert 'id="data"' in html_res.text and "Front Range Trailers" in html_res.text

    prev_res = client.get(f"/api/sessions/{sid}/publish-preview")
    assert prev_res.status_code == 200 and 'id="data"' in prev_res.text

    # 7. Optional Cloudflare Pages publish & unpublish
    fake_cf = cf.FakeCloudflare()
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", cf.ACCOUNT)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", cf.TOKEN)
    monkeypatch.delenv("STORM_PAGES_PROJECT", raising=False)
    monkeypatch.delenv("STORM_PUBLISH_BASE_URL", raising=False)
    monkeypatch.setattr(
        publish,
        "make_client",
        lambda: publish.CloudflarePages(publish.PagesConfig.from_env(), http=fake_cf, sleep=lambda s: None),
    )

    pub_res = client.post(f"/api/sessions/{sid}/publish", json={"title": "Colorado 6x12 Trailers", "showQuestion": True})
    assert pub_res.status_code == 202
    snap_pub = wait_idle(client, sid)
    assert snap_pub["published"] is True
    assert snap_pub["report"]["publication"]["url"].startswith("https://")

    unpub_res = client.delete(f"/api/sessions/{sid}/publish")
    assert unpub_res.status_code == 202
    snap_unpub = wait_idle(client, sid)
    assert snap_unpub["published"] is False


def test_product_hunt_direct_source_ecommerce_landed_cost_and_moq(client, monkeypatch):
    fake_search = FakeHuntSearch("ecommerce")
    fake_lm = FakeHuntLM("ecommerce")

    monkeypatch.setattr(providers.AgyAcpProvider, "make_lm", lambda self, model, max_tokens: fake_lm)
    monkeypatch.setattr(search, "search_provider", lambda _id=None: fake_search)
    import storm_server.product_hunt.pipeline as ph_pipe

    orig_init = ph_pipe.run_initial_hunt
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_initial_hunt",
        lambda **kw: orig_init(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )

    r = client.post(
        "/api/sessions",
        json={
            "mode": "product_hunt",
            "topic": "Find G.SKILL Flare X5 32GB DDR5-6000 CL30 on Newegg and Alibaba",
            "options": {"startStage": "source"},
        },
    )
    assert r.status_code == 201
    sid = r.json()["id"]
    snap = wait_idle(client, sid)

    assert snap["spec"]["stage"] == "source"
    assert snap["spec"]["domainMode"] == "ecommerce"
    by_vendor = {l["vendorName"]: l for l in snap["listings"]}
    assert by_vendor["Newegg"]["landedPrice"] == 109.98  # 104.99 + 4.99
    assert by_vendor["Shenzhen Memory Co"]["moq"] == 10
    assert by_vendor["Shenzhen Memory Co"]["landedPrice"] == 103.0  # 78 + 25


def test_spec_normalization_and_enrich_endpoint(client, monkeypatch):
    from storm_server.product_hunt.store_ops import normalize_spec_dict

    cols = ["Seq Read / Write", "4K Random QD1", "Endurance (TBW)"]
    cleaned = normalize_spec_dict(
        {
            "Sequential Read/Write": "14,700 / 13,400 MB/s",
            "4K Random QD1": "TBD",
            "Endurance TBW": "1,200 TBW",
            "Warranty": "N/A",
        },
        cols,
    )
    assert cleaned["Seq Read / Write"] == "14,700 / 13,400 MB/s"
    assert cleaned["Endurance (TBW)"] == "1,200 TBW"
    assert "4K Random QD1" not in cleaned
    assert "Warranty" not in cleaned

    # Also verify POST /enrich endpoint runs cleanly on a session
    fake_search = FakeHuntSearch("trailer")
    fake_lm = FakeHuntLM("trailer")
    monkeypatch.setattr(providers.AgyAcpProvider, "make_lm", lambda self, model, max_tokens: fake_lm)
    monkeypatch.setattr(search, "search_provider", lambda _id=None: fake_search)
    import storm_server.product_hunt.pipeline as ph_pipe

    orig_init = ph_pipe.run_initial_hunt
    orig_enrich = ph_pipe.run_enrich_specs
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_initial_hunt",
        lambda **kw: orig_init(**{**kw, "allow_geo_network": False, "direct_sniff": False, "max_enrich_rounds": 0}),
    )
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_enrich_specs",
        lambda **kw: orig_enrich(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )

    r = client.post("/api/sessions", json={"mode": "product_hunt", "topic": "6x12 aluminum cargo trailers"})
    sid = r.json()["id"]
    snap = wait_idle(client, sid)
    by_brand = {p["brand"]: p for p in snap["products"]}
    assert "Curb Weight" not in by_brand["ATC"]["specs"]

    enr_res = client.post(f"/api/sessions/{sid}/enrich", json={"targetCoverage": 0.8})
    assert enr_res.status_code == 202
    snap2 = wait_idle(client, sid)
    by_brand2 = {p["brand"]: p for p in snap2["products"]}
    assert by_brand2["ATC"]["specs"]["Curb Weight"] == "1,220 lbs"
    assert by_brand2["ATC"]["specs"]["Payload"] == "1,770 lbs"
