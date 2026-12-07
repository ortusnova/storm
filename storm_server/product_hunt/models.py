"""Pydantic domain schemas for two-stage Product Hunt planning, extraction, shortlist mutations, and sourcing."""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

DomainMode = Literal["local_physical", "ecommerce", "hybrid"]
HuntStage = Literal["discover", "source"]
ProductStatus = Literal["candidate", "shortlisted", "eliminated"]
PriceType = Literal["fixed", "msrp", "call_for_price", "auction", "quote_range"]
StockStatus = Literal["in_stock", "low_stock", "on_order", "in_transit", "out_of_stock", "unknown"]
ConditionType = Literal["new", "used", "refurbished", "open_box", "unknown"]
VendorType = Literal["manufacturer", "local_dealer", "online_retailer", "marketplace_seller", "wholesale_supplier"]


class SearchPlan(BaseModel):
    initial_stage: HuntStage = "discover"
    domain_mode: DomainMode = "hybrid"
    category: str = ""
    constraints: Dict[str, Any] = Field(default_factory=dict)
    spec_columns: List[str] = Field(default_factory=list)
    geo_anchor: Optional[str] = None
    radius_miles: Optional[float] = None
    review_queries: List[str] = Field(default_factory=list)
    manufacturer_queries: List[str] = Field(default_factory=list)
    listing_queries: List[str] = Field(default_factory=list)
    target_marketplaces: List[str] = Field(default_factory=list)


class ExtractedVendor(BaseModel):
    name: str
    vendor_type: VendorType = "online_retailer"
    website: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    rating: Optional[float] = None
    review_count: Optional[int] = None


class ExtractedProduct(BaseModel):
    brand: str = ""
    model_name: str
    model_number: Optional[str] = None
    mpn: Optional[str] = None
    upc_ean: Optional[str] = None
    category: Optional[str] = None
    msrp: Optional[float] = None
    currency: str = "USD"
    specs: Dict[str, Any] = Field(default_factory=dict)
    pros: List[str] = Field(default_factory=list)
    cons: List[str] = Field(default_factory=list)
    summary: Optional[str] = None
    source_url: Optional[str] = None


class ExtractedListing(BaseModel):
    raw_title: str
    url: str = ""
    brand: Optional[str] = None
    model_hint: Optional[str] = None
    listed_price: Optional[float] = None
    price_type: PriceType = "fixed"
    shipping_cost: Optional[float] = None
    currency: str = "USD"
    moq: Optional[int] = None
    stock_status: StockStatus = "unknown"
    condition: ConditionType = "new"
    fulfillment: Optional[str] = None
    vin_or_sku: Optional[str] = None
    vendor: Optional[ExtractedVendor] = None
    specs: Dict[str, Any] = Field(default_factory=dict)
    notes: Optional[str] = None
    extraction_method: str = "llm_markdown"


class PageExtraction(BaseModel):
    products: List[ExtractedProduct] = Field(default_factory=list)
    listings: List[ExtractedListing] = Field(default_factory=list)


class FollowUpPlan(BaseModel):
    action: Literal[
        "compare_and_advise",
        "discover_more",
        "source_shortlist",
        "expand_sourcing",
        "answer_from_data",
        "expand_search",
    ] = "compare_and_advise"
    reasoning: str = ""
    updated_constraints: Dict[str, Any] = Field(default_factory=dict)
    new_spec_columns: List[str] = Field(default_factory=list)
    new_geo_anchor: Optional[str] = None
    new_radius_miles: Optional[float] = None
    shortlist_ids: List[int] = Field(default_factory=list)
    eliminate_ids: List[int] = Field(default_factory=list)
    restore_ids: List[int] = Field(default_factory=list)
    target_product_ids: List[int] = Field(default_factory=list)
    review_queries: List[str] = Field(default_factory=list)
    manufacturer_queries: List[str] = Field(default_factory=list)
    listing_queries: List[str] = Field(default_factory=list)


class ProductSourcingPlan(BaseModel):
    queries_by_product: Dict[str, List[str]] = Field(default_factory=dict)
    extra_queries: List[str] = Field(default_factory=list)


class ProductEnrichment(BaseModel):
    """Focused extraction of missing specs/benchmarks/price/pros/cons for ONE specific target product."""

    msrp: Optional[float] = None
    currency: str = "USD"
    model_number: Optional[str] = None
    mpn: Optional[str] = None
    upc_ean: Optional[str] = None
    specs: Dict[str, Any] = Field(default_factory=dict)
    pros: List[str] = Field(default_factory=list)
    cons: List[str] = Field(default_factory=list)
    summary: Optional[str] = None


class EnrichQueryPlan(BaseModel):
    queries_by_product: Dict[str, List[str]] = Field(default_factory=dict)
