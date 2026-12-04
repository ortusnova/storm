"""End-to-end tests for Product Hunt mode: physical/local goods, e-commerce, multi-turn, .ods, HTML & Cloudflare publish."""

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
        if self.kind == "trailer":
            return (
                [
                    {
                        "url": "https://aluma.example.com/ae612sa",
                        "title": "Aluma AE612SA 6x12 Aluminum Enclosed Trailer Specs",
                        "snippet": "All-aluminum 6x12 enclosed trailer, GVWR 2990 lbs, curb weight 1150 lbs.",
                    },
                    {
                        "url": "https://frontrangetrailers.example.com/inv/ae612sa",
                        "title": "2026 Aluma AE612SA 6x12 In Stock — Denver, CO",
                        "snippet": "$7,895 in stock at Front Range Trailers, Denver, CO.",
                    },
                    {
                        "url": "https://cheyennetrailers.example.com/inv/atc-raven-612",
                        "title": "2026 ATC Raven 6x12 Aluminum Cargo — Cheyenne, WY",
                        "snippet": "Call for price, on order in Cheyenne, WY.",
                    },
                    {
                        "url": "https://miamitrailers.example.com/inv/aluma-612",
                        "title": "Aluma 6x12 Cargo — Miami, FL",
                        "snippet": "$7,200 in Miami, FL (far outside 500 mi radius).",
                    },
                ][:k],
                [],
            )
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
    """Deterministic fake LM handling Planner, Extractor, FollowUpPlan, and Markdown Synthesis prompts."""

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
        self.calls.append((sys_text[:60], user_text[:120]))

        # 1. Planner
        if "product research planner" in sys_text.lower():
            if self.scenario == "trailer":
                return [
                    json.dumps(
                        {
                            "domain_mode": "local_physical",
                            "category": "6x12 aluminum cargo trailer",
                            "constraints": {"size": "6x12", "material": "aluminum"},
                            "spec_columns": ["GVWR", "Curb Weight", "Payload", "Axles", "Rear Door"],
                            "geo_anchor": "Colorado",
                            "radius_miles": 500,
                            "manufacturer_queries": ["6x12 aluminum enclosed cargo trailer specs"],
                            "listing_queries": ["6x12 aluminum cargo trailer for sale Colorado"],
                            "target_marketplaces": [],
                        }
                    )
                ]
            return [
                json.dumps(
                    {
                        "domain_mode": "ecommerce",
                        "category": "32GB DDR5-6000 RAM",
                        "constraints": {"capacity": "32GB", "speed": "DDR5-6000"},
                        "spec_columns": ["Capacity", "Speed", "CAS Latency", "Height"],
                        "geo_anchor": None,
                        "radius_miles": None,
                        "manufacturer_queries": ["32GB DDR5 6000 CL30 low profile specs"],
                        "listing_queries": ["32GB DDR5 6000 Newegg Amazon Alibaba"],
                        "target_marketplaces": ["Amazon", "Newegg", "Alibaba"],
                    }
                )
            ]

        # 2. Extractor
        if "product data extractor" in sys_text.lower():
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
                            "products": [
                                {
                                    "brand": "ATC",
                                    "model_name": "Raven 6x12",
                                    "mpn": "RVN612",
                                    "msrp": 8900,
                                    "specs": {"GVWR": "2,990 lbs", "Axles": "Single torsion", "Rear Door": "Ramp"},
                                    "source_url": "https://cheyennetrailers.example.com/inv/atc-raven-612",
                                }
                            ],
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

        # 3. Follow-up router
        if "multi-turn product hunt" in sys_text.lower():
            if "albuquerque" in user_text.lower() or "expand" in user_text.lower():
                return [
                    json.dumps(
                        {
                            "action": "expand_search",
                            "reasoning": "User requested an additional city.",
                            "listing_queries": ["6x12 aluminum cargo trailer Albuquerque NM"],
                        }
                    )
                ]
            return [json.dumps({"action": "answer_from_data", "reasoning": "Can filter stored results."})]

        # 4. Markdown Synthesis
        return [
            "# Product Comparison\n\n"
            "## Executive Summary\n\n"
            "- **Top Pick**: Best match based on stored pricing and specs [1].\n\n"
            "| Model | Price | Stock | Source |\n"
            "|---|---|---|---|\n"
            "| Aluma AE612SA | $7,895 | In Stock | [2] |\n"
        ]


def test_geo_state_expansion_and_json_ld():
    # Colorado centroid -> 500 mi should include Colorado, Wyoming, New Mexico, Utah, Kansas, Nebraska; exclude Florida.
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


def test_product_hunt_physical_multiturn_exports_and_publish(client, monkeypatch):
    fake_search = FakeHuntSearch("trailer")
    fake_lm = FakeHuntLM("trailer")

    monkeypatch.setattr(providers.AnthropicSubscription, "make_lm", lambda self, model, max_tokens: fake_lm)
    monkeypatch.setattr(search, "search_provider", lambda _id=None: fake_search)
    # Disable live Nominatim / direct HTTP sniffing in unit tests; state centroids still resolve CO/WY/FL.
    import storm_server.product_hunt.pipeline as ph_pipe

    orig_init = ph_pipe.run_initial_hunt
    orig_follow = ph_pipe.run_followup_turn
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_initial_hunt",
        lambda **kw: orig_init(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_followup_turn",
        lambda **kw: orig_follow(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )

    # 1. Start Product Hunt session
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
    assert snap["spec"]["domainMode"] == "local_physical"
    assert snap["spec"]["geoAnchor"] == "Colorado"
    assert len(snap["products"]) == 2  # Aluma AE612SA & ATC Raven 6x12
    # Miami, FL (~1700 mi) must be filtered out; Denver CO & Cheyenne WY remain.
    vendor_names = {v["name"] for v in snap["vendors"]}
    assert "Front Range Trailers" in vendor_names
    assert "Cheyenne Trailer Depot" in vendor_names
    assert "Miami Trailers" not in vendor_names
    assert any(l["priceType"] == "call_for_price" for l in snap["listings"])
    assert any(l["listedPrice"] == 7895 and l["stockStatus"] == "in_stock" for l in snap["listings"])
    assert snap["report"] is not None and "Product Comparison" in snap["report"]["markdown"]

    # 2. Multi-turn follow-up (data-only: should not invoke search again)
    queries_before = len(fake_search.queries)
    r2 = client.post(f"/api/sessions/{sid}/messages", json={"text": "Which ones are under $8,000 and in stock?"})
    assert r2.status_code == 202
    snap2 = wait_idle(client, sid)
    assert len(snap2["turns"]) == 3  # Initial report + User follow-up + Follow-up report
    assert len(fake_search.queries) == queries_before

    # 3. Export .ods spreadsheet and verify ODF XML content
    ods_res = client.get(f"/api/sessions/{sid}/export.ods")
    assert ods_res.status_code == 200
    assert "opendocument.spreadsheet" in ods_res.headers["content-type"]
    with zipfile.ZipFile(io.BytesIO(ods_res.content)) as zf:
        xml = zf.read("content.xml").decode("utf-8")
        assert "Spec Comparison" in xml
        assert "Listings &amp; Inventory" in xml
        assert "Aluma" in xml and "7895" in xml and "Front Range Trailers" in xml

    # 4. Visual preview & standalone HTML export (CSP-safe)
    html_res = client.get(f"/api/sessions/{sid}/export.html")
    assert html_res.status_code == 200
    assert "Content-Security-Policy" in html_res.text
    assert 'id="data"' in html_res.text and "Front Range Trailers" in html_res.text

    prev_res = client.get(f"/api/sessions/{sid}/publish-preview")
    assert prev_res.status_code == 200 and 'id="data"' in prev_res.text

    # 5. Optional Cloudflare Pages publish & unpublish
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


def test_product_hunt_ecommerce_landed_cost_and_moq(client, monkeypatch):
    fake_search = FakeHuntSearch("ecommerce")
    fake_lm = FakeHuntLM("ecommerce")

    monkeypatch.setattr(providers.AnthropicSubscription, "make_lm", lambda self, model, max_tokens: fake_lm)
    monkeypatch.setattr(search, "search_provider", lambda _id=None: fake_search)
    import storm_server.product_hunt.pipeline as ph_pipe

    orig_init = ph_pipe.run_initial_hunt
    monkeypatch.setattr(
        "storm_server.product_hunt.session.run_initial_hunt",
        lambda **kw: orig_init(**{**kw, "allow_geo_network": False, "direct_sniff": False}),
    )

    r = client.post(
        "/api/sessions",
        json={"mode": "product_hunt", "topic": "Compare 32GB DDR5-6000 RAM on Newegg and Alibaba"},
    )
    assert r.status_code == 201
    sid = r.json()["id"]
    snap = wait_idle(client, sid)

    assert snap["spec"]["domainMode"] == "ecommerce"
    by_vendor = {l["vendorName"]: l for l in snap["listings"]}
    assert by_vendor["Newegg"]["landedPrice"] == 109.98  # 104.99 + 4.99
    assert by_vendor["Shenzhen Memory Co"]["moq"] == 10
    assert by_vendor["Shenzhen Memory Co"]["landedPrice"] == 103.0  # 78 + 25
