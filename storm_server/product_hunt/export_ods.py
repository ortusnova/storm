"""Multi-sheet OpenDocument Spreadsheet (.ods) renderer for Product Hunt sessions."""

import io
import json
from typing import Any, List, Optional

from odf.opendocument import OpenDocumentSpreadsheet
from odf.style import Style, TableCellProperties, TableColumnProperties, TextProperties
from odf.table import Table, TableCell, TableColumn, TableRow
from odf.text import A, P


def _build_styles(doc: OpenDocumentSpreadsheet):
    header_style = Style(name="HeaderCell", family="table-cell")
    header_style.addElement(TableCellProperties(backgroundcolor="#3f5fa8", border="0.5pt solid #c9cfe0", padding="4pt"))
    header_style.addElement(TextProperties(color="#ffffff", fontweight="bold", fontsize="10pt"))
    doc.automaticstyles.addElement(header_style)

    body_style = Style(name="BodyCell", family="table-cell")
    body_style.addElement(TableCellProperties(border="0.5pt solid #e3dfd6", padding="3pt", verticalalign="top"))
    body_style.addElement(TextProperties(fontsize="10pt"))
    doc.automaticstyles.addElement(body_style)

    alt_style = Style(name="AltCell", family="table-cell")
    alt_style.addElement(TableCellProperties(backgroundcolor="#f6f4ef", border="0.5pt solid #e3dfd6", padding="3pt", verticalalign="top"))
    alt_style.addElement(TextProperties(fontsize="10pt"))
    doc.automaticstyles.addElement(alt_style)

    col_narrow = Style(name="ColNarrow", family="table-column")
    col_narrow.addElement(TableColumnProperties(columnwidth="2.8cm"))
    doc.automaticstyles.addElement(col_narrow)

    col_med = Style(name="ColMed", family="table-column")
    col_med.addElement(TableColumnProperties(columnwidth="4.5cm"))
    doc.automaticstyles.addElement(col_med)

    col_wide = Style(name="ColWide", family="table-column")
    col_wide.addElement(TableColumnProperties(columnwidth="7.5cm"))
    doc.automaticstyles.addElement(col_wide)


def _cell_text(value: Any, style_name: str = "BodyCell") -> TableCell:
    cell = TableCell(stylename=style_name, valuetype="string")
    text = "" if value is None else str(value)
    for line in text.splitlines() or [""]:
        cell.addElement(P(text=line))
    return cell


def _cell_number(value: Optional[float], style_name: str = "BodyCell", currency: Optional[str] = None) -> TableCell:
    if value is None:
        return _cell_text("", style_name)
    if currency:
        cell = TableCell(stylename=style_name, valuetype="currency", currency=currency, value=str(value))
        cell.addElement(P(text=f"${value:,.2f}" if currency == "USD" else f"{value:,.2f} {currency}"))
    else:
        cell = TableCell(stylename=style_name, valuetype="float", value=str(value))
        cell.addElement(P(text=f"{value:g}"))
    return cell


def _cell_link(url: Optional[str], label: Optional[str] = None, style_name: str = "BodyCell") -> TableCell:
    if not url or not str(url).startswith(("http://", "https://")):
        return _cell_text(label or "", style_name)
    cell = TableCell(stylename=style_name, valuetype="string")
    p = P()
    p.addElement(A(href=str(url), type="simple", text=str(label or url)))
    cell.addElement(p)
    return cell


def _add_header_row(table: Table, headers: List[str], col_styles: Optional[List[str]] = None):
    for i in range(len(headers)):
        sname = col_styles[i] if col_styles and i < len(col_styles) else "ColMed"
        table.addElement(TableColumn(stylename=sname))
    tr = TableRow()
    for h in headers:
        tr.addElement(_cell_text(h, "HeaderCell"))
    table.addElement(tr)


def _fmt_price_type(pt: Optional[str]) -> str:
    return {
        "fixed": "Fixed",
        "msrp": "MSRP",
        "call_for_price": "Call for Price",
        "auction": "Auction",
        "quote_range": "Quote Range",
    }.get(pt or "", pt or "")


def _fmt_stock(st: Optional[str]) -> str:
    return {
        "in_stock": "In Stock",
        "low_stock": "Low Stock",
        "on_order": "On Order",
        "in_transit": "In Transit",
        "out_of_stock": "Out of Stock",
        "unknown": "Unknown",
    }.get(st or "", st or "")


def render_ods(snapshot: dict) -> bytes:
    """Build a multi-sheet .ods workbook from a ProductHuntSnapshot dict."""
    doc = OpenDocumentSpreadsheet()
    _build_styles(doc)

    spec = snapshot.get("spec") or {}
    products = snapshot.get("products") or []
    listings = snapshot.get("listings") or []
    vendors = snapshot.get("vendors") or []
    sources = snapshot.get("sources") or {}
    report = snapshot.get("report") or {}

    # ------------------------------------------------------------------ Sheet 1: Summary
    t_sum = Table(name="Summary")
    _add_header_row(t_sum, ["Field", "Value"], ["ColMed", "ColWide"])
    shortlisted_count = sum(1 for p in products if p.get("status") == "shortlisted")
    summary_rows = [
        ("Query", snapshot.get("topic") or ""),
        ("Stage", "Stage 2: Purchase Sourcing" if spec.get("stage") == "source" else "Stage 1: Discovery & Narrowing"),
        ("Domain Mode", spec.get("domainMode") or snapshot.get("domainMode") or "auto"),
        ("Category", spec.get("category") or ""),
        ("Location Anchor", spec.get("geoAnchor") or "None (online / global)"),
        ("Search Radius (mi)", spec.get("radiusMiles") if spec.get("radiusMiles") is not None else ""),
        ("Constraints", json.dumps(spec.get("constraints") or {}, ensure_ascii=False) if spec.get("constraints") else ""),
        ("Shortlisted Products", shortlisted_count),
        ("Total Products", len(products)),
        ("Listings Found", len(listings)),
        ("Vendors Found", len(vendors)),
        ("Report Updated", report.get("created") or snapshot.get("updated") or ""),
    ]
    for idx, (k, v) in enumerate(summary_rows):
        style = "AltCell" if idx % 2 else "BodyCell"
        tr = TableRow()
        tr.addElement(_cell_text(k, style))
        tr.addElement(_cell_number(v, style) if isinstance(v, (int, float)) else _cell_text(v, style))
        t_sum.addElement(tr)

    if report.get("markdown"):
        tr = TableRow()
        tr.addElement(_cell_text("Latest Synthesis (Markdown)", "BodyCell"))
        tr.addElement(_cell_text(report["markdown"][:12000], "BodyCell"))
        t_sum.addElement(tr)
    doc.spreadsheet.addElement(t_sum)

    # ------------------------------------------------------------------ Sheet 2: Spec Comparison
    t_specs = Table(name="Spec Comparison")
    spec_cols: List[str] = list(spec.get("specColumns") or [])
    for p in products:
        for k in (p.get("specs") or {}).keys():
            if k not in spec_cols:
                spec_cols.append(k)

    spec_headers = [
        "Status",
        "Brand",
        "Model",
        "Model # / MPN",
        "MSRP",
        *spec_cols,
        "Pros",
        "Cons",
        "Your Notes",
        "Summary",
        "Spec Link",
    ]
    spec_col_styles = [
        "ColNarrow",
        "ColMed",
        "ColWide",
        "ColMed",
        "ColNarrow",
        *["ColMed" for _ in spec_cols],
        "ColWide",
        "ColWide",
        "ColWide",
        "ColWide",
        "ColWide",
    ]
    _add_header_row(t_specs, spec_headers, spec_col_styles)

    status_labels = {"shortlisted": "Shortlisted", "candidate": "Candidate", "eliminated": "Eliminated"}
    for idx, p in enumerate(products):
        style = "AltCell" if idx % 2 else "BodyCell"
        tr = TableRow()
        tr.addElement(_cell_text(status_labels.get(p.get("status") or "candidate", p.get("status")), style))
        tr.addElement(_cell_text(p.get("brand"), style))
        tr.addElement(_cell_text(p.get("modelName"), style))
        tr.addElement(_cell_text(p.get("mpn") or p.get("modelNumber") or p.get("upcEan"), style))
        tr.addElement(_cell_number(p.get("msrp"), style, currency=p.get("currency") or "USD"))
        p_specs = p.get("specs") or {}
        for col in spec_cols:
            val = p_specs.get(col)
            tr.addElement(_cell_text(val if val is not None else "", style))
        tr.addElement(_cell_text("; ".join(p.get("pros") or []), style))
        tr.addElement(_cell_text("; ".join(p.get("cons") or []), style))
        tr.addElement(_cell_text(p.get("userNotes") or "", style))
        tr.addElement(_cell_text(p.get("summary"), style))
        tr.addElement(_cell_link(p.get("specUrl"), "Spec Sheet", style))
        t_specs.addElement(tr)
    doc.spreadsheet.addElement(t_specs)

    # ------------------------------------------------------------------ Sheet 3: Listings & Inventory
    t_list = Table(name="Listings & Inventory")
    list_headers = [
        "Matched Product",
        "Listing Title",
        "Listed Price",
        "Price Type",
        "Shipping",
        "Landed Price",
        "MOQ",
        "Stock Status",
        "Condition",
        "Fulfillment",
        "Vendor",
        "Location",
        "Distance (mi)",
        "VIN / SKU",
        "Listing Link",
        "Scraped At",
        "Notes",
    ]
    list_col_styles = [
        "ColMed", "ColWide", "ColNarrow", "ColNarrow", "ColNarrow", "ColNarrow",
        "ColNarrow", "ColNarrow", "ColNarrow", "ColMed", "ColMed", "ColMed",
        "ColNarrow", "ColMed", "ColWide", "ColMed", "ColWide",
    ]
    _add_header_row(t_list, list_headers, list_col_styles)

    for idx, item in enumerate(listings):
        style = "AltCell" if idx % 2 else "BodyCell"
        cur = item.get("currency") or "USD"
        tr = TableRow()
        tr.addElement(_cell_text(item.get("productName"), style))
        tr.addElement(_cell_text(item.get("rawTitle"), style))
        tr.addElement(_cell_number(item.get("listedPrice"), style, currency=cur))
        tr.addElement(_cell_text(_fmt_price_type(item.get("priceType")), style))
        tr.addElement(_cell_number(item.get("shippingCost"), style, currency=cur))
        tr.addElement(_cell_number(item.get("landedPrice"), style, currency=cur))
        tr.addElement(_cell_number(item.get("moq"), style))
        tr.addElement(_cell_text(_fmt_stock(item.get("stockStatus")), style))
        tr.addElement(_cell_text(item.get("condition"), style))
        tr.addElement(_cell_text(item.get("fulfillment"), style))
        tr.addElement(_cell_text(item.get("vendorName"), style))
        tr.addElement(_cell_text(item.get("vendorLocation"), style))
        tr.addElement(_cell_number(item.get("distanceMiles"), style))
        tr.addElement(_cell_text(item.get("vinOrSku"), style))
        tr.addElement(_cell_link(item.get("url"), "View Listing", style))
        tr.addElement(_cell_text(item.get("scrapedAt"), style))
        tr.addElement(_cell_text(item.get("notes"), style))
        t_list.addElement(tr)
    doc.spreadsheet.addElement(t_list)

    # ------------------------------------------------------------------ Sheet 4: Vendors & Sources
    t_vend = Table(name="Vendors & Sources")
    vend_headers = ["Name", "Type", "City", "State", "Address", "Phone", "Rating", "Reviews", "Website"]
    vend_col_styles = ["ColMed", "ColNarrow", "ColNarrow", "ColNarrow", "ColWide", "ColMed", "ColNarrow", "ColNarrow", "ColWide"]
    _add_header_row(t_vend, vend_headers, vend_col_styles)

    for idx, v in enumerate(vendors):
        style = "AltCell" if idx % 2 else "BodyCell"
        tr = TableRow()
        tr.addElement(_cell_text(v.get("name"), style))
        tr.addElement(_cell_text(v.get("vendorType"), style))
        tr.addElement(_cell_text(v.get("city"), style))
        tr.addElement(_cell_text(v.get("state"), style))
        tr.addElement(_cell_text(v.get("address"), style))
        tr.addElement(_cell_text(v.get("phone"), style))
        tr.addElement(_cell_number(v.get("rating"), style))
        tr.addElement(_cell_number(v.get("reviewCount"), style))
        tr.addElement(_cell_link(v.get("website"), v.get("website"), style))
        t_vend.addElement(tr)

    if sources:
        t_vend.addElement(TableRow())
        tr_hdr = TableRow()
        tr_hdr.addElement(_cell_text("Citation #", "HeaderCell"))
        tr_hdr.addElement(_cell_text("Source Title", "HeaderCell"))
        tr_hdr.addElement(_cell_text("URL", "HeaderCell"))
        t_vend.addElement(tr_hdr)
        for num in sorted(sources, key=lambda k: int(k)):
            s = sources[num]
            tr = TableRow()
            tr.addElement(_cell_text(f"[{num}]", "BodyCell"))
            tr.addElement(_cell_text(s.get("title"), "BodyCell"))
            tr.addElement(_cell_link(s.get("url"), s.get("url"), "BodyCell"))
            t_vend.addElement(tr)

    doc.spreadsheet.addElement(t_vend)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
