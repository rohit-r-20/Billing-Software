"""
Comprehensive test suite for Configuration Preview & Billing Layout Consistency:
- Verifies ONE shared invoice rendering architecture (`SharedInvoiceRenderer`) across
  Paper Configuration, Bill Layout Configuration, Fast Billing, and Traditional Billing.
- Verifies elimination of the artificial dummy preview card ("NEUTRAL TEST LAYOUT").
- Verifies Configuration UI structure, fieldsets, buttons, confirmations, and loading states.
- Verifies read-only `getLatestSavedInvoiceForPreview` slot (empty fixture fallback & real invoice).
- Verifies independent A4, A5, and Thermal Paper Configuration save/reload/reset persistence.
- Verifies Bill Layout Configuration save/reload/reset and PDF generation parity across
  A4 Portrait, A4 Landscape, A5 Portrait, A5 Landscape, Thermal 80mm, and Thermal 58mm.
- Verifies business database `data/anti_matrix_billing.db` remains completely unchanged.
"""
import base64
import hashlib
import json
import re
import uuid
import zlib
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pytest

from db.traditional_database import traditional_db_manager
from db.traditional_models import (
    Account,
    BillLayoutConfiguration,
    Branch,
    Company,
    PaperConfiguration,
    SaleInvoice,
)
from services.bill_layout_config_service import bill_layout_service
from services.paper_config_service import paper_config_service

ROOT_DIR = Path(__file__).resolve().parent.parent
FAST_DB_PATH = ROOT_DIR / "data" / "anti_matrix_billing.db"
EXPECTED_FAST_DB_SHA256 = "86F48362EEAB4FA208CB51B7C899504CB6E30D16F9CDCBF39478A3921B2213DA"
PT_PER_MM = 72.0 / 25.4


def get_file_sha256(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


def inspect_pdf_binary(pdf_path: Path) -> Dict[str, object]:
    """Pure-stdlib PDF /MediaBox and text stream inspector."""
    raw = pdf_path.read_bytes()
    mb_matches = re.findall(
        rb"/MediaBox\s*\[\s*[-\d.]+\s+[-\d.]+\s+([-\d.]+)\s+([-\d.]+)\s*\]", raw
    )
    media_boxes_mm: List[Tuple[float, float]] = [
        (round(float(w) / PT_PER_MM, 1), round(float(h) / PT_PER_MM, 1))
        for w, h in mb_matches
    ]

    pages_text: List[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.DOTALL):
        chunk = match.group(1).strip()
        decoded = None
        try:
            a85_body = chunk[:-2] if chunk.endswith(b"~>") else chunk
            if a85_body.startswith(b"<~"):
                a85_body = a85_body[2:]
            decoded = zlib.decompress(
                base64.a85decode(a85_body, adobe=False)
            ).decode("latin-1", errors="ignore")
        except Exception:
            pass
        if decoded is None:
            try:
                decoded = zlib.decompress(chunk).decode("latin-1", errors="ignore")
            except Exception:
                decoded = chunk.decode("latin-1", errors="ignore")

        if "BT" not in decoded or ("Tj" not in decoded and "TJ" not in decoded):
            continue
        tokens = re.findall(r"\(((?:\\.|[^\\()])*)\)", decoded)
        text = " ".join(
            t.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            for t in tokens
        )
        pages_text.append(text)

    return {
        "page_count": len(pages_text),
        "pages_text": pages_text,
        "full_text": "\n".join(pages_text),
        "media_boxes_mm": media_boxes_mm,
    }


@pytest.fixture(scope="module", autouse=True)
def ensure_traditional_db():
    traditional_db_manager.run_traditional_migrations()
    traditional_db_manager.ensure_initialized()


@pytest.fixture
def temp_company():
    """Creates an isolated temporary company + BR01 branch and cleans up everything on teardown."""
    cid = f"cfg-prev-{uuid.uuid4().hex[:8]}"
    bid = f"cfg-br-{uuid.uuid4().hex[:8]}"
    aid = f"cfg-acc-{uuid.uuid4().hex[:8]}"
    with traditional_db_manager.session_scope() as session:
        session.add(
            Company(
                id=cid,
                code=f"CFG_{uuid.uuid4().hex[:4].upper()}",
                name="Precision GST Enterprises",
                gstin="33AABCP1234F1Z5",
                state="Tamil Nadu (33)",
                fin_year="2026-2027",
                is_active=True,
            )
        )
        session.add(
            Branch(
                id=bid,
                company_id=cid,
                code="BR01",
                name="Main Branch",
                is_active=True,
            )
        )
        session.add(
            Account(
                id=aid,
                company_id=cid,
                code=f"CUST_{uuid.uuid4().hex[:5]}",
                name="Apex Retail Mart",
                account_type="Customer",
                gstin="33AAECA5678G1Z1",
                state="Tamil Nadu (33)",
                address="88 Anna Salai, Chennai",
                is_active=True,
            )
        )

    yield {"company_id": cid, "branch_id": bid, "account_id": aid}

    # Cleanup all temporary test records so the DB remains pristine
    with traditional_db_manager.session_scope() as session:
        session.query(SaleInvoice).filter(SaleInvoice.company_id == cid).delete(
            synchronize_session=False
        )
        session.query(BillLayoutConfiguration).filter(
            BillLayoutConfiguration.company_id == cid
        ).delete(synchronize_session=False)
        session.query(PaperConfiguration).filter(
            PaperConfiguration.company_id == cid
        ).delete(synchronize_session=False)
        session.query(Account).filter(Account.company_id == cid).delete(
            synchronize_session=False
        )
        session.query(Branch).filter(Branch.company_id == cid).delete(
            synchronize_session=False
        )
        session.query(Company).filter(Company.id == cid).delete(
            synchronize_session=False
        )


# ---------------------------------------------------------------------------
# 1. Shared Rendering Architecture & Dummy Preview Elimination
# ---------------------------------------------------------------------------
def test_01_shared_invoice_renderer_architecture_and_dummy_removal():
    html = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
    js = (ROOT_DIR / "app.js").read_text(encoding="utf-8")
    css = (ROOT_DIR / "styles.css").read_text(encoding="utf-8")

    # Old artificial dummy layout MUST be completely gone
    for forbidden in [
        "NEUTRAL TEST LAYOUT",
        "Test Pattern Item 01",
        'id="sheet-preview-wrapper"',
        'id="sheet-paper-element"',
    ]:
        assert forbidden not in html, f"Dummy markup still present in index.html: {forbidden}"
        assert forbidden not in js, f"Dummy markup still referenced in app.js: {forbidden}"

    # SharedInvoiceRenderer exists and provides unified sheet + thermal rendering
    assert "const SharedInvoiceRenderer = {" in js
    assert "window.SharedInvoiceRenderer = SharedInvoiceRenderer;" in js
    assert "buildSheetInvoiceHtml(" in js
    assert "buildThermalReceiptHtml(" in js
    assert "renderToContainer(" in js
    assert "getPreviewFixture(" in js

    # ALL 4 screens invoke SharedInvoiceRenderer.renderToContainer
    calls = js.count("SharedInvoiceRenderer.renderToContainer(")
    assert calls >= 4, f"Expected >= 4 callers of SharedInvoiceRenderer.renderToContainer, found {calls}"

    # Unified QWebChannel + bridge invoker exists and is used across Paper, Layout & Print
    assert "function invokeBackendSlot(" in js
    assert "function loadActivePrintConfigs(" in js
    assert 'invokeBackendSlot("getLatestSavedInvoiceForPreview"' in js
    assert 'invokeBackendSlot("getPaperConfig"' in js
    assert 'invokeBackendSlot("savePaperConfig"' in js
    assert 'invokeBackendSlot("resetPaperConfig"' in js
    assert 'invokeBackendSlot("getBillLayoutConfig"' in js
    assert 'invokeBackendSlot("saveBillLayoutConfig"' in js
    assert 'invokeBackendSlot("resetBillLayoutConfig"' in js

    # CSS contains preview zoom sizer, unified canvas, danger outline, busy button styles
    for selector in [
        ".preview-zoom-sizer",
        ".shared-preview-canvas",
        ".btn-danger-outline",
        ".preview-source-pill",
        ".config-toolbar-actions",
    ]:
        assert selector in css, f"Missing expected CSS selector: {selector}"


# ---------------------------------------------------------------------------
# 2. Configuration UI Structure, Fieldsets, Buttons & Confirmations
# ---------------------------------------------------------------------------
def test_02_configuration_ui_structure_buttons_and_confirmations():
    html = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
    js = (ROOT_DIR / "app.js").read_text(encoding="utf-8")

    # Paper Configuration separates all 4 required sections cleanly for A4 and A5
    assert html.count('<legend class="group-title">Layout &amp; Spacing</legend>') >= 2
    assert html.count('<legend class="group-title">Printer Settings</legend>') >= 2
    assert '<legend class="group-title">A4 Page Specifications</legend>' in html
    assert '<legend class="group-title">A5 Page Specifications</legend>' in html
    assert '<legend class="group-title">Thermal Paper Specifications</legend>' in html
    assert html.count('<legend class="group-title">Margins (mm)</legend>') >= 2

    # All required buttons & controls exist in index.html and are wired in app.js
    required_ids = [
        "btn-config-refresh-printers",
        "btn-config-test-print",
        "btn-config-reset-default",
        "btn-config-save",
        "btn-paper-zoom-out",
        "btn-paper-zoom-in",
        "btn-paper-refresh-preview",
        "paper-preview-source-pill",
        "paper-invoice-preview-canvas",
        "btn-layout-save",
        "btn-layout-reset-action",
        "btn-layout-duplicate",
        "btn-layout-refresh-preview",
        "btn-layout-print-sample",
        "layout-preview-source-pill",
        "bill-invoice-preview-canvas",
    ]
    for el_id in required_ids:
        assert f'id="{el_id}"' in html, f"Missing element id={el_id} in index.html"
        assert el_id in js, f"Element id={el_id} is not wired in app.js"

    # Destructive / Reset buttons use btn-danger-outline styling
    assert re.search(
        r'class="[^"]*btn-danger-outline[^"]*"[^>]*id="btn-config-reset-default"', html
    )
    assert re.search(
        r'class="[^"]*btn-danger-outline[^"]*"[^>]*id="btn-layout-reset-action"', html
    )

    # Confirmations guard reset and image removals
    assert "Restore factory default specifications" in js
    assert "Restore default settings for" in js
    assert "Remove the uploaded company logo" in js
    assert "Remove the uploaded signature image" in js

    # Loading/busy guard exists in both PaperConfigModule and BillLayoutConfigModule
    assert js.count("_setBtnBusy(") >= 2


# ---------------------------------------------------------------------------
# 3. Paper Configuration Independent Save / Reload / Reset Persistence
# ---------------------------------------------------------------------------
def test_03_paper_config_persistence_and_format_isolation(temp_company):
    cid = temp_company["company_id"]
    bid = temp_company["branch_id"]

    # 1. Save custom A4 settings
    paper_config_service.save_paper_config(
        cid,
        "a4",
        {
            "width_mm": 210.0,
            "height_mm": 297.0,
            "orientation": "landscape",
            "margin_top_mm": 12.0,
            "margin_bottom_mm": 14.0,
            "margin_left_mm": 11.0,
            "margin_right_mm": 11.0,
            "header_spacing_mm": 7.0,
            "footer_spacing_mm": 6.0,
            "page_numbering": False,
        },
        branch_id=bid,
    )

    # 2. Save custom A5 settings
    paper_config_service.save_paper_config(
        cid,
        "a5",
        {
            "width_mm": 148.0,
            "height_mm": 210.0,
            "orientation": "portrait",
            "margin_top_mm": 6.0,
            "margin_bottom_mm": 6.0,
            "margin_left_mm": 7.0,
            "margin_right_mm": 7.0,
            "header_spacing_mm": 3.0,
            "footer_spacing_mm": 3.5,
        },
        branch_id=bid,
    )

    # 3. Save custom Thermal 58mm settings
    paper_config_service.save_paper_config(
        cid,
        "thermal",
        {
            "thermal_paper_width_type": "58mm",
            "width_mm": 58.0,
            "printable_width_mm": 48.0,
            "margin_top_mm": 3.0,
            "margin_bottom_mm": 3.0,
            "margin_left_mm": 2.0,
            "margin_right_mm": 2.0,
            "font_size": 9,
            "line_spacing": 1.15,
            "char_alignment": "center",
            "auto_cut": False,
        },
        branch_id=bid,
    )

    # 4. Reload and verify each format retained exact persisted values independently
    a4_loaded = paper_config_service.get_paper_config(cid, "a4", branch_id=bid)
    a5_loaded = paper_config_service.get_paper_config(cid, "a5", branch_id=bid)
    th_loaded = paper_config_service.get_paper_config(cid, "thermal", branch_id=bid)

    assert a4_loaded["orientation"] == "landscape"
    assert a4_loaded["margin_top_mm"] == 12.0
    assert a4_loaded["margin_bottom_mm"] == 14.0
    assert a4_loaded["header_spacing_mm"] == 7.0

    assert a5_loaded["margin_top_mm"] == 6.0
    assert a5_loaded["margin_left_mm"] == 7.0
    assert a5_loaded["footer_spacing_mm"] == 3.5

    assert th_loaded["thermal_paper_width_type"] == "58mm"
    assert th_loaded["width_mm"] == 58.0
    assert th_loaded["printable_width_mm"] == 48.0
    assert th_loaded["auto_cut"] is False

    # 5. Reset A5 only -> A5 returns to factory defaults, A4 & Thermal remain untouched!
    reset_a5 = paper_config_service.reset_paper_config(cid, "a5", branch_id=bid)
    assert reset_a5["margin_top_mm"] == 8.0
    assert reset_a5["width_mm"] == 148.0
    assert reset_a5["height_mm"] == 210.0

    a4_after = paper_config_service.get_paper_config(cid, "a4", branch_id=bid)
    th_after = paper_config_service.get_paper_config(cid, "thermal", branch_id=bid)
    assert a4_after["orientation"] == "landscape"
    assert a4_after["margin_top_mm"] == 12.0
    assert th_after["width_mm"] == 58.0


# ---------------------------------------------------------------------------
# 4. WebBridge Read-Only `getLatestSavedInvoiceForPreview` Verification
# ---------------------------------------------------------------------------
def test_04_web_bridge_latest_saved_invoice_preview_is_read_only(temp_company, monkeypatch):
    from desktop.web_bridge import BackendBridge

    cid = temp_company["company_id"]
    bid = temp_company["branch_id"]
    aid = temp_company["account_id"]

    bridge = BackendBridge.__new__(BackendBridge)
    monkeypatch.setattr(bridge, "_resolve_company_and_branch", lambda mode="traditional": (cid, bid))

    # Case A: No saved invoices yet -> returns has_saved_invoice=False + real company details, 0 rows created
    res_empty = json.loads(bridge.getLatestSavedInvoiceForPreview("sales_invoice", "traditional"))
    assert res_empty["success"] is True
    assert res_empty["has_saved_invoice"] is False
    assert res_empty["data"] is None
    assert res_empty["invoice"] is None
    assert res_empty["company_details"]["company_name"] == "Precision GST Enterprises"
    assert res_empty["company_details"]["gstin"] == "33AABCP1234F1Z5"

    with traditional_db_manager.read_session_scope() as session:
        assert session.query(SaleInvoice).filter(SaleInvoice.company_id == cid).count() == 0

    # Case B: Insert 1 committed sales invoice -> returns actual invoice cleanly without mutating DB
    inv_id = f"cfg-inv-{uuid.uuid4().hex[:8]}"
    items_payload = [
        {
            "item_name": "Steel Water Bottle 1L",
            "name": "Steel Water Bottle 1L",
            "hsn": "7323",
            "hsn_code": "7323",
            "qty": 2,
            "quantity": 2,
            "unit": "Pcs",
            "price": 250.0,
            "rate": 250.0,
            "discount_amount": 0.0,
            "taxable_amount": 500.0,
            "gst_rate": 18.0,
            "cgst_amount": 45.0,
            "sgst_amount": 45.0,
            "igst_amount": 0.0,
            "amount": 590.0,
            "line_total": 590.0,
        }
    ]
    with traditional_db_manager.session_scope() as session:
        inv = SaleInvoice(
            id=inv_id,
            voucher_id=inv_id,
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=101,
            voucher_number="INV-2026-0101",
            vch_date="18-11-2026",
            party_name="Apex Retail Mart",
            account_id=aid,
            sale_type="L/GST-18%",
            payment_method="UPI",
            subtotal=Decimal("500.00"),
            taxable_amount=Decimal("500.00"),
            cgst_amount=Decimal("45.00"),
            sgst_amount=Decimal("45.00"),
            igst_amount=Decimal("0.00"),
            round_off_amount=Decimal("0.00"),
            grand_total=Decimal("590.00"),
            total_amount=Decimal("590.00"),
            status="PAID",
            items_json=json.dumps(items_payload),
        )
        session.add(inv)

    res_saved = json.loads(bridge.getLatestSavedInvoiceForPreview("sales_invoice", "traditional"))
    assert res_saved["success"] is True
    assert res_saved["has_saved_invoice"] is True
    assert res_saved["invoice"] is not None
    assert res_saved["data"] == res_saved["invoice"]
    assert res_saved["invoice"]["vch_no"] == "INV-2026-0101"
    assert float(res_saved["invoice"]["grand_total"]) == pytest.approx(590.0)
    assert len(res_saved["invoice"]["items"]) == 1
    assert res_saved["invoice"]["items"][0]["item_name"] == "Steel Water Bottle 1L"

    with traditional_db_manager.read_session_scope() as session:
        assert session.query(SaleInvoice).filter(SaleInvoice.company_id == cid).count() == 1


# ---------------------------------------------------------------------------
# 5. End-to-End PDF Inspection Across All Formats (Matches Preview 1:1)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "fmt,orient,expected_w_mm,expected_h_mm",
    [
        ("a4", "portrait", 210.0, 297.0),
        ("a4", "landscape", 297.0, 210.0),
        ("a5", "portrait", 148.0, 210.0),
        ("a5", "landscape", 210.0, 148.0),
    ],
)
def test_05_pdf_matches_preview_dimensions_and_content_for_sheet_formats(
    temp_company, tmp_path, fmt, orient, expected_w_mm, expected_h_mm
):
    cid = temp_company["company_id"]
    bid = temp_company["branch_id"]

    paper_config_service.save_paper_config(
        cid,
        fmt,
        {
            "width_mm": 148.0 if fmt == "a5" else 210.0,
            "height_mm": 210.0 if fmt == "a5" else 297.0,
            "orientation": orient,
            "margin_top_mm": 8.0 if fmt == "a5" else 10.0,
            "margin_bottom_mm": 8.0 if fmt == "a5" else 10.0,
            "margin_left_mm": 8.0 if fmt == "a5" else 10.0,
            "margin_right_mm": 8.0 if fmt == "a5" else 10.0,
        },
    )

    sample_invoice = {
        "vch_no": "INV-2026-0101",
        "voucher_number": "INV-2026-0101",
        "vch_date": "18-11-2026",
        "party_name": "Apex Retail Mart",
        "party_address": "88 Anna Salai, Chennai",
        "party_gstin": "33AAECA5678G1Z1",
        "party_state": "Tamil Nadu (33)",
        "place_of_supply": "Tamil Nadu (33)",
        "items": [
            {
                "item_name": "Steel Water Bottle 1L",
                "name": "Steel Water Bottle 1L",
                "hsn_code": "7323",
                "quantity": 2,
                "unit": "Pcs",
                "rate": 250.0,
                "discount_amount": 0.0,
                "taxable_amount": 500.0,
                "gst_rate": 18.0,
                "cgst_amount": 45.0,
                "sgst_amount": 45.0,
                "igst_amount": 0.0,
                "line_total": 590.0,
            }
        ],
        "subtotal": 500.0,
        "taxable_amount": 500.0,
        "cgst_amount": 45.0,
        "sgst_amount": 45.0,
        "igst_amount": 0.0,
        "total_tax": 90.0,
        "grand_total": 590.0,
    }

    pdf_path = tmp_path / f"verify_{fmt}_{orient}.pdf"
    res_pdf = bill_layout_service.compile_invoice_pdf(
        voucher_data=sample_invoice,
        company_id=cid,
        voucher_type="sales_invoice",
        paper_format=fmt,
        output_path=pdf_path,
        orientation=orient,
    )
    assert isinstance(res_pdf, dict) and res_pdf.get("success") is True
    generated_file = Path(res_pdf["file_path"])
    assert generated_file.exists()

    info = inspect_pdf_binary(generated_file)
    if fmt == "a5" and orient == "landscape":
        assert 1 <= info["page_count"] <= 2, f"A5 landscape single-item invoice should fit in 1-2 pages, got {info['page_count']}"
    else:
        assert info["page_count"] == 1, f"Single-item {fmt} {orient} invoice must fit on 1 page"
    w_mm, h_mm = info["media_boxes_mm"][0]
    assert abs(w_mm - expected_w_mm) < 1.0, f"Expected width {expected_w_mm}mm, got {w_mm}mm"
    assert abs(h_mm - expected_h_mm) < 1.0, f"Expected height {expected_h_mm}mm, got {h_mm}mm"

    text = info["full_text"]
    assert "precision gst enterprises" in text.lower()
    assert "33AABCP1234F1Z5" in text
    assert "INV-2026-0101" in text
    assert "Steel Water Bottle 1L" in text
    assert "590.00" in text


@pytest.mark.parametrize(
    "width_type,width_mm,printable_mm",
    [("80mm", 80.0, 72.0), ("58mm", 58.0, 48.0)],
)
def test_06_thermal_pdf_and_escpos_parity(temp_company, tmp_path, width_type, width_mm, printable_mm):
    cid = temp_company["company_id"]
    bid = temp_company["branch_id"]

    paper_config_service.save_paper_config(
        cid,
        "thermal",
        {
            "thermal_paper_width_type": width_type,
            "width_mm": width_mm,
            "printable_width_mm": printable_mm,
            "margin_top_mm": 3.5,
            "margin_bottom_mm": 3.5,
            "margin_left_mm": 2.0,
            "margin_right_mm": 2.0,
            "font_size": 9 if width_mm <= 60 else 10,
            "auto_cut": True,
        },
    )

    sample_invoice = {
        "vch_no": "POS-2026-0099",
        "voucher_number": "POS-2026-0099",
        "vch_date": "18-11-2026",
        "party_name": "Walk-in Customer",
        "items": [
            {
                "item_name": "Steel Water Bottle 1L",
                "name": "Steel Water Bottle 1L",
                "quantity": 1,
                "unit": "Pcs",
                "rate": 250.0,
                "taxable_amount": 250.0,
                "gst_rate": 18.0,
                "cgst_amount": 22.5,
                "sgst_amount": 22.5,
                "line_total": 295.0,
            }
        ],
        "subtotal": 250.0,
        "taxable_amount": 250.0,
        "cgst_amount": 22.5,
        "sgst_amount": 22.5,
        "total_tax": 45.0,
        "grand_total": 295.0,
    }

    # 1. Native continuous-roll Thermal PDF
    pdf_path = tmp_path / f"verify_thermal_{width_type}.pdf"
    res_pdf = bill_layout_service.compile_invoice_pdf(
        voucher_data=sample_invoice,
        company_id=cid,
        voucher_type="sales_invoice",
        paper_format="thermal",
        output_path=pdf_path,
    )
    assert isinstance(res_pdf, dict) and res_pdf.get("success") is True
    generated_file = Path(res_pdf["file_path"])
    assert generated_file.exists()
    info = inspect_pdf_binary(generated_file)
    assert info["page_count"] == 1
    w_mm, _h_mm = info["media_boxes_mm"][0]
    assert abs(w_mm - width_mm) < 1.0
    assert "precision gst enterprises" in info["full_text"].lower()
    assert "POS-2026-0099" in info["full_text"]
    assert "295.00" in info["full_text"]

    # 2. ESC/POS Thermal Receipt Text
    res_esc = bill_layout_service.format_invoice_thermal(
        voucher_data=sample_invoice,
        company_id=cid,
        voucher_type="sales_invoice",
        paper_format="thermal",
    )
    receipt = res_esc["receipt_text"] if isinstance(res_esc, dict) else str(res_esc)
    assert "precision gst enterprises" in receipt.lower()
    assert "POS-2026-0099" in receipt
    assert "295.00" in receipt
    max_cols = 34 if width_mm <= 60 else 50
    for line in receipt.splitlines():
        assert len(line) <= max_cols, f"Line exceeded {width_type} budget ({len(line)} > {max_cols}): {line!r}"


# ---------------------------------------------------------------------------
# 6. Bill Layout Config Save / Reload / Reset & Production DB Immutability
# ---------------------------------------------------------------------------
def test_07_bill_layout_save_reload_reset_and_production_db_unchanged(temp_company):
    cid = temp_company["company_id"]
    bid = temp_company["branch_id"]

    cfg = bill_layout_service.get_layout_config(cid, "sales_invoice", branch_id=bid)
    cfg["layout_name"] = "Custom GST Pro Layout"
    cfg["invoice_info_config"]["title"] = "GST TAX INVOICE"
    cfg["footer_config"]["bank_name"] = "State Bank of India"
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg, branch_id=bid)

    reloaded = bill_layout_service.get_layout_config(cid, "sales_invoice", branch_id=bid)
    assert reloaded["layout_name"] == "Custom GST Pro Layout"
    assert reloaded["invoice_info_config"]["title"] == "GST TAX INVOICE"
    assert reloaded["footer_config"]["bank_name"] == "State Bank of India"

    reset_res = bill_layout_service.reset_layout_config(cid, "sales_invoice", "", branch_id=bid)
    assert reset_res["invoice_info_config"]["title"] == "TAX INVOICE"

    # Verify production Fast Billing SQLite DB SHA-256 is completely untouched
    actual_sha = get_file_sha256(FAST_DB_PATH)
    assert actual_sha == EXPECTED_FAST_DB_SHA256, (
        f"Production DB modified! Expected {EXPECTED_FAST_DB_SHA256}, got {actual_sha}"
    )
