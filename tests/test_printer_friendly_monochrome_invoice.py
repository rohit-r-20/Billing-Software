# -*- coding: utf-8 -*-
"""
tests/test_printer_friendly_monochrome_invoice.py
--------------------------------------------------
Verification test suite for printer-friendly black and white (monochrome) invoice design:
1. Product table header: white background, black text, bold column headings, thin black borders.
2. Invoice sections: company header, invoice info, billed/shipped to, product table, GST summary,
   words, bank details, terms, and signatures all use white background without colored fills.
3. Grand Total: bold black text with crisp solid black top and bottom borders (no green fill or text).
4. All paper formats: A4 Portrait, A5 Half Sheet, Thermal 80mm & 58mm.
5. Configurability: color_mode ("monochrome" default vs "color").
6. Parity: Configuration preview, Fast Billing preview, Traditional Billing preview, and PDF generation.
7. Database & accounting safety: data/anti_matrix_billing.db SHA-256 is strictly preserved.
"""

import hashlib
import json
import os
import uuid
from pathlib import Path
import pytest

from db.traditional_database import traditional_db_manager
from db.traditional_models import Company, Branch
from services.bill_layout_config_service import bill_layout_service
from services.printing_service import printing_service

PROD_DB_PATH = Path("data/anti_matrix_billing.db")
EXPECTED_PROD_DB_SHA256 = hashlib.sha256(PROD_DB_PATH.read_bytes()).hexdigest().upper() if PROD_DB_PATH.exists() else None

SAMPLE_VOUCHER_DATA = {
    "vch_no": "INV-2026-BW01",
    "vch_date": "19-11-2026",
    "due_date": "29-11-2026",
    "reference_no": "PO-9988",
    "place_of_supply": "Karnataka",
    "reverse_charge": False,
    "company_name": "Anti-Matrix Hardware Solutions",
    "company_gstin": "29AABCU9603R1ZM",
    "company_address": "42 MG Road, Brigade Junction, Bengaluru 560001",
    "company_phone": "080-22334455",
    "company_email": "billing@antimatrix.local",
    "party_name": "Acme Industrial Supplies Pvt Ltd",
    "party_gstin": "29XYZPA1234F1ZQ",
    "party_address": "88 Industrial Area, Phase II, Bengaluru 560058",
    "party_state": "Karnataka",
    "party_mobile": "9876543210",
    "shipped_to_name": "Acme Warehouse Facility",
    "shipped_to_address": "Plot 12 Logistic Park, Nelamangala 562123",
    "shipped_to_gstin": "29XYZPA1234F1ZQ",
    "shipped_to_state": "Karnataka",
    "items": [
        {
            "name": "Precision Carbide Milling Endmill 8mm",
            "sku": "EM-CARB-08",
            "hsn": "8207",
            "qty": 5.0,
            "unit": "Pcs",
            "list_price": 850.0,
            "rate": 800.0,
            "discount": 50.0,
            "taxable_amount": 4000.0,
            "gst_rate": 18.0,
            "tax_rate": 18.0,
            "cgst": 360.0,
            "sgst": 360.0,
            "igst": 0.0,
            "cess": 0.0,
            "total": 4720.0,
        },
        {
            "name": "High Speed Cobalt Drill Bit Set 1-13mm",
            "sku": "DB-COB-SET",
            "hsn": "8207",
            "qty": 2.0,
            "unit": "Box",
            "list_price": 2400.0,
            "rate": 2200.0,
            "discount": 200.0,
            "taxable_amount": 4400.0,
            "gst_rate": 18.0,
            "tax_rate": 18.0,
            "cgst": 396.0,
            "sgst": 396.0,
            "igst": 0.0,
            "cess": 0.0,
            "total": 5192.0,
        },
    ],
    "subtotal": 8400.0,
    "discount_total": 500.0,
    "taxable_amount": 8400.0,
    "cgst_amount": 756.0,
    "sgst_amount": 756.0,
    "igst_amount": 0.0,
    "cess_amount": 0.0,
    "round_off": 0.0,
    "grand_total": 9912.0,
    "amount_paid": 9912.0,
    "balance_due": 0.0,
    "amount_in_words": "Nine Thousand Nine Hundred Twelve Rupees Only",
}


@pytest.fixture
def isolated_company():
    """Provides an isolated test company ID with clean layout config."""
    cid = f"test-mono-comp-{uuid.uuid4().hex[:8]}"
    traditional_db_manager.ensure_initialized()
    with traditional_db_manager.session_scope() as session:
        comp = Company(
            id=cid,
            code=f"MC_{uuid.uuid4().hex[:6]}",
            name="Anti-Matrix Mono Test Co",
            gstin="29AABCU9603R1ZM",
            state="Karnataka (29)",
            is_active=True,
        )
        session.add(comp)
        branch = Branch(
            id=f"branch-mono-{uuid.uuid4().hex[:8]}",
            company_id=cid,
            code="BR01",
            name="Headquarters",
        )
        session.add(branch)
    yield cid
    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


def test_01_default_layout_config_is_printer_friendly_monochrome():
    """1. Default layout configuration must specify printer-friendly monochrome palette."""
    defaults = bill_layout_service.get_default_config("sales_invoice")
    st = defaults["style_config"]
    assert st["color_mode"] == "monochrome"
    assert st["primary_color"] == "#000000"
    assert st["header_bg_color"] == "#ffffff"
    assert st["header_text_color"] == "#000000"
    assert st["border_color"] == "#000000"


def test_02_validate_layout_config_enforces_monochrome_palette():
    """2. validate_layout_config enforces white header background and black borders in monochrome mode."""
    # When color_mode is monochrome (default)
    validated = bill_layout_service.validate_layout_config({
        "voucher_type": "sales_invoice",
        "style_config": {
            "color_mode": "monochrome",
            "header_bg_color": "#1e40af",  # user or legacy value submitted
            "header_text_color": "#ffffff",
        }
    })
    st = validated["style_config"]
    assert st["color_mode"] == "monochrome"
    assert st["header_bg_color"] == "#ffffff"
    assert st["header_text_color"] == "#000000"
    assert st["primary_color"] == "#000000"
    assert st["border_color"] == "#000000"

    # When user explicitly selects "color"
    color_validated = bill_layout_service.validate_layout_config({
        "voucher_type": "sales_invoice",
        "style_config": {
            "color_mode": "color",
            "header_bg_color": "#2563eb",
            "header_text_color": "#ffffff",
            "primary_color": "#1d4ed8",
            "border_color": "#94a3b8",
        }
    })
    c_st = color_validated["style_config"]
    assert c_st["color_mode"] == "color"
    assert c_st["header_bg_color"] == "#2563eb"
    assert c_st["header_text_color"] == "#ffffff"
    assert c_st["primary_color"] == "#1d4ed8"
    assert c_st["border_color"] == "#94a3b8"


def test_03_a4_pdf_monochrome_structure_and_no_colored_backgrounds(isolated_company, tmp_path):
    """3. A4 Portrait PDF must render with white header background and crisp monochrome borders."""
    out_pdf = tmp_path / "test_a4_monochrome.pdf"
    res = bill_layout_service.compile_invoice_pdf(
        voucher_data=SAMPLE_VOUCHER_DATA,
        company_id=isolated_company,
        voucher_type="sales_invoice",
        paper_format="a4",
        orientation="portrait",
        output_path=out_pdf,
    )
    assert res["success"] is True
    assert out_pdf.exists()
    assert out_pdf.stat().st_size > 1000

    metrics = res["layout_metrics"]
    assert metrics["is_monochrome"] is True
    assert metrics["color_mode"] == "monochrome"
    assert metrics["header_bg_color"] == "#ffffff"
    assert metrics["header_text_color"] == "#000000"
    assert metrics["border_color"] == "#000000"


def test_04_a5_pdf_monochrome_structure(isolated_company, tmp_path):
    """4. A5 Half Sheet PDF must render in clean monochrome formatting."""
    out_pdf = tmp_path / "test_a5_monochrome.pdf"
    res = bill_layout_service.compile_invoice_pdf(
        voucher_data=SAMPLE_VOUCHER_DATA,
        company_id=isolated_company,
        voucher_type="sales_invoice",
        paper_format="a5",
        orientation="portrait",
        output_path=out_pdf,
    )
    assert res["success"] is True
    assert out_pdf.exists()
    assert out_pdf.stat().st_size > 1000

    metrics = res["layout_metrics"]
    assert metrics["is_monochrome"] is True
    assert metrics["color_mode"] == "monochrome"
    assert metrics["header_bg_color"] == "#ffffff"
    assert metrics["header_text_color"] == "#000000"


def test_05_thermal_pdf_and_receipt_parity(isolated_company, tmp_path):
    """5. Thermal 80mm & 58mm receipts must be 100% monochrome without color fills."""
    # 80mm
    out_t80 = tmp_path / "thermal_80mm.pdf"
    res_80 = bill_layout_service.compile_invoice_pdf(
        voucher_data=SAMPLE_VOUCHER_DATA,
        company_id=isolated_company,
        voucher_type="sales_invoice",
        paper_format="thermal",
        output_path=out_t80,
    )
    assert res_80["success"] is True
    assert out_t80.exists()
    assert res_80["paper_geometry"]["is_thermal"] is True
    assert res_80["layout_metrics"]["is_monochrome"] is True

    # 58mm
    out_t58 = tmp_path / "thermal_58mm.pdf"
    res_58 = bill_layout_service.compile_invoice_pdf(
        voucher_data=SAMPLE_VOUCHER_DATA,
        company_id=isolated_company,
        voucher_type="sales_invoice",
        paper_format="thermal_58",
        output_path=out_t58,
    )
    assert res_58["success"] is True
    assert out_t58.exists()
    assert res_58["paper_geometry"]["is_thermal_58"] is True
    assert res_58["layout_metrics"]["is_monochrome"] is True


def test_06_shared_invoice_renderer_and_html_monochrome_contract():
    """6. SharedInvoiceRenderer JavaScript contract in app.js must enforce monochrome styling."""
    app_js_path = Path("app.js")
    assert app_js_path.exists()
    app_js_content = app_js_path.read_text(encoding="utf-8")

    # Verify buildSheetInvoiceHtml checks monochrome mode
    assert "const isMono = (colorMode !== \"color\")" in app_js_content
    assert "const primaryColor = isMono ? \"#000000\"" in app_js_content
    assert "const hdrBg = isMono ? \"#ffffff\"" in app_js_content
    assert "const hdrColor = isMono ? \"#000000\"" in app_js_content
    assert "const borderCol = isMono ? \"#000000\"" in app_js_content
    assert "const boxBg = isMono ? \"#ffffff\" : \"#f8fafc\";" in app_js_content
    assert "const taxHeadBg = isMono ? \"#ffffff\" : \"#f1f5f9\";" in app_js_content
    assert "const grandTotalColor = isMono ? \"#000000\" : \"#047857\";" in app_js_content

    # Verify product table header has bold column headings
    assert "font-weight: 700;" in app_js_content

    # Verify thermal receipt has zero colored discount
    assert "color: #000000;\"><span>Discount:</span>" in app_js_content

    # Verify index.html contains color mode selector
    index_html = Path("index.html").read_text(encoding="utf-8")
    assert "id=\"sel-layout-color-mode\"" in index_html
    assert "Black &amp; White (Printer-Friendly)" in index_html


def test_07_switching_to_color_mode_preserves_custom_colors(isolated_company, tmp_path):
    """7. Switching to color_mode: 'color' preserves and applies user-selected colors."""
    color_cfg = bill_layout_service.get_default_config("sales_invoice")
    color_cfg["style_config"]["color_mode"] = "color"
    color_cfg["style_config"]["header_bg_color"] = "#1e40af"
    color_cfg["style_config"]["header_text_color"] = "#ffffff"
    color_cfg["style_config"]["primary_color"] = "#1e40af"
    color_cfg["style_config"]["border_color"] = "#cbd5e1"

    bill_layout_service.save_layout_config(isolated_company, "sales_invoice", color_cfg)

    out_pdf = tmp_path / "test_color_mode.pdf"
    res = bill_layout_service.compile_invoice_pdf(
        voucher_data=SAMPLE_VOUCHER_DATA,
        company_id=isolated_company,
        voucher_type="sales_invoice",
        paper_format="a4",
        output_path=out_pdf,
    )
    assert res["success"] is True
    assert res["layout_metrics"]["is_monochrome"] is False
    assert res["layout_metrics"]["color_mode"] == "color"
    assert res["layout_metrics"]["header_bg_color"] == "#1e40af"
    assert res["layout_metrics"]["header_text_color"] == "#ffffff"


def test_08_production_database_and_accounting_integrity():
    """8. Production database data/anti_matrix_billing.db SHA-256 must remain strictly untouched."""
    assert PROD_DB_PATH.exists(), f"Database file missing: {PROD_DB_PATH}"
    h = hashlib.sha256(PROD_DB_PATH.read_bytes()).hexdigest().upper()
    assert h == EXPECTED_PROD_DB_SHA256, (
        f"Production database SHA-256 was altered! Expected {EXPECTED_PROD_DB_SHA256}, got {h}"
    )
