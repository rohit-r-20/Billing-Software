"""
Anti-Matrix Billing V2 — Complete 4-Paper-Format Alignment & Print Quality Test Matrix.

Covers every cell of the required test matrix across:
1. A4 Full Page (Portrait 210x297mm & Landscape 297x210mm)
2. A5 Half Sheet (Portrait 148x210mm & Landscape 210x148mm)
3. Thermal 80mm (Roll 80mm, Printable 72mm, 48-col ESC/POS + native 80mm PDF)
4. Thermal 58mm (Roll 58mm, Printable 48mm, 32-col ESC/POS + native 58mm PDF)

Scenarios verified per format:
- One product, Three products, Many products (25–45 items)
- Long product descriptions (65+ chars wrapping cleanly without overflow)
- GST summary (intra-state CGST/SGST + inter-state IGST, Taxable, Total Tax, Grand Total)
- Three-copy designations (ORIGINAL COPY, DUPLICATE COPY, TRIPLICATE COPY)
- PDF generation verifying actual PDF /MediaBox physical dimensions, page counts, and content
- Paper Configuration printer selection, Preview CSS/JS physical parity, and strict data immutability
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
from db.traditional_models import Company, Branch, Account, SaleInvoice
from services.bill_layout_config_service import bill_layout_service
from services.paper_config_service import paper_config_service
from services.voucher_print_service import voucher_print_service


FAST_DB_PATH = Path("data/anti_matrix_billing.db")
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
    """
    Directly inspects the raw PDF binary:
    - Extracts physical /MediaBox dimensions in mm (width_mm, height_mm)
    - Decodes every page stream's visible text tokens and page count
    """
    raw = pdf_path.read_bytes()
    # Parse /MediaBox [ 0 0 w h ]
    mb_matches = re.findall(rb"/MediaBox\s*\[\s*[-\d.]+\s+[-\d.]+\s+([-\d.]+)\s+([-\d.]+)\s*\]", raw)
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
            decoded = zlib.decompress(base64.a85decode(a85_body, adobe=False)).decode("latin-1", errors="ignore")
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
        text = " ".join(t.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\") for t in tokens)
        pages_text.append(text)

    return {
        "page_count": len(pages_text),
        "pages_text": pages_text,
        "full_text": "\n".join(pages_text),
        "media_boxes_mm": media_boxes_mm,
    }


@pytest.fixture(scope="session", autouse=True)
def init_db():
    traditional_db_manager.run_traditional_migrations()
    traditional_db_manager.ensure_initialized()


@pytest.fixture
def matrix_company():
    cid = f"mtx-comp-{uuid.uuid4().hex[:8]}"
    bid = f"mtx-br-{uuid.uuid4().hex[:8]}"
    aid = f"mtx-acc-{uuid.uuid4().hex[:8]}"
    with traditional_db_manager.session_scope() as session:
        session.add(Company(
            id=cid,
            code=f"MTX_{uuid.uuid4().hex[:4].upper()}",
            name="Apex Precision Instruments Pvt Ltd",
            gstin="33AAACA4455K1Z8",
            state="Tamil Nadu (33)",
            fin_year="2026-2027",
            is_active=True,
        ))
        session.add(Branch(
            id=bid,
            company_id=cid,
            code="BR01",
            name="Main Branch",
            is_active=True,
        ))
        session.add(Account(
            id=aid,
            company_id=cid,
            code=f"CUST_{uuid.uuid4().hex[:5]}",
            name="Southern Industrial Controls",
            account_type="Customer",
            gstin="33BBCS1234M1Z4",
            state="Tamil Nadu (33)",
            address="No. 18, Guindy Industrial Estate, Chennai - 600032",
            is_active=True,
        ))

    # Configure layout with real Bank Details and custom printer per format
    cfg = bill_layout_service.get_default_config("sales_invoice")
    cfg["footer_config"]["bank_name"] = "HDFC Bank"
    cfg["footer_config"]["account_number"] = "50200011223344"
    cfg["footer_config"]["ifsc_code"] = "HDFC0001234"
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg)

    a4_cfg = paper_config_service.get_default_config("a4")
    a4_cfg["default_printer"] = "Office LaserJet A4"
    paper_config_service.save_paper_config(cid, "a4", a4_cfg)

    th_cfg = paper_config_service.get_default_config("thermal", "80mm")
    th_cfg["default_printer"] = "Epson TM-T82 Thermal 80mm"
    paper_config_service.save_paper_config(cid, "thermal", th_cfg)

    yield {"company_id": cid, "branch_id": bid, "account_id": aid}

    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


def _create_matrix_invoice(
    matrix_company: Dict[str, str],
    item_count: int,
    long_descriptions: bool = False,
    interstate_igst: bool = False,
) -> Dict[str, str]:
    cid = matrix_company["company_id"]
    bid = matrix_company["branch_id"]
    aid = matrix_company["account_id"]
    inv_id = str(uuid.uuid4())
    vch_no = f"MTX-{item_count:02d}-{uuid.uuid4().hex[:4].upper()}"

    items = []
    tot_taxable = 0.0
    tot_cgst = 0.0
    tot_sgst = 0.0
    tot_igst = 0.0

    for i in range(1, item_count + 1):
        name = (
            f"Heavy Duty Industrial Ultrasonic Flow Sensor Module Model-UX{i:02d} Stainless Steel IP68"
            if long_descriptions
            else f"Precision Control Module #{i:02d}"
        )
        taxable = 500.0 * i
        if interstate_igst:
            cgst, sgst, igst = 0.0, 0.0, round(taxable * 0.18, 2)
        else:
            cgst, sgst, igst = round(taxable * 0.09, 2), round(taxable * 0.09, 2), 0.0
        tot_taxable += taxable
        tot_cgst += cgst
        tot_sgst += sgst
        tot_igst += igst
        items.append({
            "item_name": name,
            "name": name,
            "hsn": "90261010",
            "qty": float(i),
            "unit": "Pcs.",
            "list_price": 550.0,
            "discount": 50.0,
            "rate": 500.0,
            "price": 500.0,
            "tax_rate": 18.0,
            "taxable_amount": taxable,
            "cgst_amount": cgst,
            "sgst_amount": sgst,
            "igst_amount": igst,
            "line_total": taxable + cgst + sgst + igst,
        })

    grand_total = tot_taxable + tot_cgst + tot_sgst + tot_igst
    with traditional_db_manager.session_scope() as session:
        session.add(SaleInvoice(
            id=inv_id,
            voucher_id=inv_id,
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=300 + item_count,
            voucher_number=vch_no,
            vch_date="18-11-2026",
            party_name="Southern Industrial Controls",
            account_id=aid,
            customer_category="Direct Customer",
            sale_type="I/GST-18%" if interstate_igst else "L/GST-18%",
            payment_method="UPI",
            payment_mode="UPI",
            status="PAID",
            narration="4-format alignment test",
            subtotal=Decimal(f"{tot_taxable:.2f}"),
            taxable_amount=Decimal(f"{tot_taxable:.2f}"),
            cgst_amount=Decimal(f"{tot_cgst:.2f}"),
            sgst_amount=Decimal(f"{tot_sgst:.2f}"),
            igst_amount=Decimal(f"{tot_igst:.2f}"),
            round_off_amount=Decimal("0.00"),
            grand_total=Decimal(f"{grand_total:.2f}"),
            total_amount=Decimal(f"{grand_total:.2f}"),
            items_json=json.dumps(items),
        ))
    return {"voucher_id": inv_id, "vch_no": vch_no, "grand_total": f"{grand_total:.2f}"}


# =============================================================================
# 1. A4 FULL PAGE (Portrait & Landscape, 1/3/45 items, Long Desc, GST, 3 Copies)
# =============================================================================

def test_01_a4_full_matrix(matrix_company):
    cid = matrix_company["company_id"]

    # 1-product & 3-product long descriptions (Portrait + Landscape)
    for count in (1, 3):
        inv = _create_matrix_invoice(matrix_company, count, long_descriptions=True)
        res_p = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="a4", orientation="portrait", copies=3
        )
        assert res_p["success"] is True
        assert res_p["paper_format"] == "a4"
        assert res_p["copy_designations"] == ["ORIGINAL COPY", "DUPLICATE COPY", "TRIPLICATE COPY"]
        assert 0.34 <= res_p["layout_metrics"]["product_table_height_ratio"] <= 0.41

        pdf_info = inspect_pdf_binary(Path(res_p["file_path"]))
        assert pdf_info["page_count"] == 3  # 1 page per copy!
        assert abs(pdf_info["media_boxes_mm"][0][0] - 210.0) < 0.5
        assert abs(pdf_info["media_boxes_mm"][0][1] - 297.0) < 0.5
        assert "ORIGINAL COPY" in pdf_info["pages_text"][0]
        assert "DUPLICATE COPY" in pdf_info["pages_text"][1]
        assert "TRIPLICATE COPY" in pdf_info["pages_text"][2]
        assert "Ultrasonic Flow Sensor Module" in pdf_info["full_text"]
        assert "Taxable Amount:" in pdf_info["full_text"]
        assert "Grand Total:" in pdf_info["full_text"]
        assert "HDFC Bank" in pdf_info["full_text"]

        # Landscape check (297 x 210 mm)
        res_l = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="a4", orientation="landscape"
        )
        pdf_l = inspect_pdf_binary(Path(res_l["file_path"]))
        assert pdf_l["page_count"] == 1
        assert abs(pdf_l["media_boxes_mm"][0][0] - 297.0) < 0.5
        assert abs(pdf_l["media_boxes_mm"][0][1] - 210.0) < 0.5

    # Many products (45 items) — multi-page with repeating header
    inv_many = _create_matrix_invoice(matrix_company, 45)
    res_many = voucher_print_service.export_pdf(cid, "sales_invoice", inv_many["voucher_id"], paper_format="a4")
    pdf_many = inspect_pdf_binary(Path(res_many["file_path"]))
    assert pdf_many["page_count"] >= 2
    assert "Precision Control Module #01" in pdf_many["full_text"]
    assert "Precision Control Module #45" in pdf_many["full_text"]
    assert "Description of Goods" in pdf_many["pages_text"][1]


# =============================================================================
# 2. A5 HALF SHEET (Dedicated Layout — Portrait & Landscape, 1/3/25 items, GST, 3 Copies)
# =============================================================================

def test_02_a5_dedicated_half_sheet_matrix(matrix_company):
    cid = matrix_company["company_id"]

    for count in (1, 3):
        inv = _create_matrix_invoice(matrix_company, count, long_descriptions=True)
        res_p = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="a5", orientation="portrait", copies=3
        )
        assert res_p["success"] is True
        assert res_p["paper_format"] == "a5"
        assert res_p["paper_geometry"]["page_width_mm"] == 148.0
        assert res_p["paper_geometry"]["page_height_mm"] == 210.0
        assert res_p["paper_geometry"]["printable_width_mm"] == 132.0
        assert res_p["paper_geometry"]["printable_height_mm"] == 194.0

        pdf_p = inspect_pdf_binary(Path(res_p["file_path"]))
        assert pdf_p["page_count"] == 3  # Exactly 1 half-sheet per copy!
        assert abs(pdf_p["media_boxes_mm"][0][0] - 148.0) < 0.5
        assert abs(pdf_p["media_boxes_mm"][0][1] - 210.0) < 0.5
        assert "ORIGINAL COPY" in pdf_p["pages_text"][0]
        assert "DUPLICATE COPY" in pdf_p["pages_text"][1]
        assert "TRIPLICATE COPY" in pdf_p["pages_text"][2]
        assert "Ultrasonic Flow Sensor Module" in pdf_p["full_text"]
        assert "Taxable Amount:" in pdf_p["full_text"]
        assert "Grand Total:" in pdf_p["full_text"]

        # A5 Landscape (210 x 148 mm)
        res_l = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="a5", orientation="landscape"
        )
        pdf_l = inspect_pdf_binary(Path(res_l["file_path"]))
        assert abs(pdf_l["media_boxes_mm"][0][0] - 210.0) < 0.5
        assert abs(pdf_l["media_boxes_mm"][0][1] - 148.0) < 0.5
        assert "Grand Total:" in pdf_l["full_text"]

    # Many products (35 items) on A5 Portrait -> natural multi-page with repeating header
    inv_many = _create_matrix_invoice(matrix_company, 35)
    res_many = voucher_print_service.export_pdf(cid, "sales_invoice", inv_many["voucher_id"], paper_format="a5")
    pdf_many = inspect_pdf_binary(Path(res_many["file_path"]))
    assert pdf_many["page_count"] >= 2
    assert "Precision Control Module #01" in pdf_many["full_text"]
    assert "Precision Control Module #35" in pdf_many["full_text"]
    assert "Description of Goods" in pdf_many["pages_text"][1]


# =============================================================================
# 3. THERMAL 80MM (Native 80mm PDF + 48-Col ESC/POS, 1/3/25 items, Long Desc, IGST, 3 Copies)
# =============================================================================

def test_03_thermal_80mm_full_matrix(matrix_company):
    cid = matrix_company["company_id"]

    for count, interstate in ((1, False), (3, True), (25, False)):
        inv = _create_matrix_invoice(matrix_company, count, long_descriptions=True, interstate_igst=interstate)

        # A. Native Thermal 80mm PDF export (NEVER falls back to A4!)
        res_pdf = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="thermal-80", copies=3 if count == 1 else 1
        )
        assert res_pdf["success"] is True
        assert res_pdf["paper_format"] == "thermal-80"
        assert res_pdf["paper_geometry"]["page_width_mm"] == 80.0
        assert res_pdf["paper_geometry"]["printable_width_mm"] == 72.0

        pdf_info = inspect_pdf_binary(Path(res_pdf["file_path"]))
        expected_pages = 3 if count == 1 else 1
        assert pdf_info["page_count"] == expected_pages
        assert abs(pdf_info["media_boxes_mm"][0][0] - 80.0) < 0.5
        assert "APEX PRECISION INSTRUMENTS PVT LTD" in pdf_info["full_text"]
        assert "33AAACA4455K1Z8" in pdf_info["full_text"]
        assert "Ultrasonic Flow Sensor" in pdf_info["full_text"]
        assert "GRAND TOTAL:" in pdf_info["full_text"]
        assert inv["grand_total"] in pdf_info["full_text"]
        if interstate:
            assert "IGST:" in pdf_info["full_text"]
        else:
            assert "CGST:" in pdf_info["full_text"]
            assert "SGST:" in pdf_info["full_text"]
        if count == 1:
            assert "ORIGINAL COPY" in pdf_info["pages_text"][0]
            assert "DUPLICATE COPY" in pdf_info["pages_text"][1]
            assert "TRIPLICATE COPY" in pdf_info["pages_text"][2]

        # B. ESC/POS 80mm plain-text stream (strict <= 48 chars/line, zero overflow)
        prev = voucher_print_service.preview_voucher(
            cid, "sales_invoice", inv["voucher_id"], paper_format="thermal-80", copies=2 if count == 3 else 1
        )
        assert prev["success"] is True
        text = prev["preview_text"]
        for ln_no, line in enumerate(text.splitlines(), start=1):
            assert len(line) <= 48, f"80mm line {ln_no} exceeded 48 chars ({len(line)}): {line!r}"
        assert inv["grand_total"] in text
        assert "Total Tax:" in text
        assert "Paid By: UPI" in text


# =============================================================================
# 4. THERMAL 58MM (Separate Narrow Layout — Native 58mm PDF + 32-Col ESC/POS)
# =============================================================================

def test_04_thermal_58mm_full_matrix(matrix_company):
    cid = matrix_company["company_id"]

    for count, interstate in ((1, False), (3, True), (25, False)):
        inv = _create_matrix_invoice(matrix_company, count, long_descriptions=True, interstate_igst=interstate)

        # A. Native Thermal 58mm PDF export (58mm physical width, 48mm printable width!)
        res_pdf = voucher_print_service.export_pdf(
            cid, "sales_invoice", inv["voucher_id"], paper_format="thermal-58", copies=3 if count == 1 else 1
        )
        assert res_pdf["success"] is True
        assert res_pdf["paper_format"] == "thermal-58"
        assert res_pdf["paper_geometry"]["page_width_mm"] == 58.0
        assert res_pdf["paper_geometry"]["printable_width_mm"] == 48.0

        pdf_info = inspect_pdf_binary(Path(res_pdf["file_path"]))
        expected_pages = 3 if count == 1 else 1
        assert pdf_info["page_count"] == expected_pages
        assert abs(pdf_info["media_boxes_mm"][0][0] - 58.0) < 0.5
        assert "APEX PRECISION INSTRUMENTS PVT LTD" in pdf_info["full_text"]
        assert "33AAACA4455K1Z8" in pdf_info["full_text"]
        assert "Ultrasonic Flow Sensor" in pdf_info["full_text"]
        assert "TOTAL:" in pdf_info["full_text"]
        assert inv["grand_total"] in pdf_info["full_text"]
        if count == 1:
            assert "ORIGINAL COPY" in pdf_info["pages_text"][0]
            assert "DUPLICATE COPY" in pdf_info["pages_text"][1]
            assert "TRIPLICATE COPY" in pdf_info["pages_text"][2]

        # B. ESC/POS 58mm plain-text stream (strict <= 32 chars/line, stacked metadata & items)
        prev = voucher_print_service.preview_voucher(
            cid, "sales_invoice", inv["voucher_id"], paper_format="thermal-58", copies=2 if count == 3 else 1
        )
        assert prev["success"] is True
        text = prev["preview_text"]
        for ln_no, line in enumerate(text.splitlines(), start=1):
            assert len(line) <= 32, f"58mm line {ln_no} exceeded 32 chars ({len(line)}): {line!r}"
        assert f"Bill No: {inv['vch_no']}" in text
        assert inv["grand_total"] in text
        assert "Total Tax:" in text


# =============================================================================
# 5. PRINTER SELECTION, PREVIEW CSS/JS PARITY & STRICT DATA IMMUTABILITY
# =============================================================================

def test_05_printer_selection_preview_parity_and_data_immutability(matrix_company):
    cid = matrix_company["company_id"]
    inv = _create_matrix_invoice(matrix_company, 2)

    with traditional_db_manager.read_session_scope() as session:
        before = session.get(SaleInvoice, inv["voucher_id"])
        before_snap = (before.voucher_number, str(before.grand_total), str(before.cgst_amount), before.sequence_number)

    # Verify configured default printers are respected by print_voucher()
    p_a4 = voucher_print_service.print_voucher(cid, "sales_invoice", inv["voucher_id"], paper_format="a4", copies=1)
    assert p_a4["success"] is True
    assert p_a4["data"]["printer"] == "Office LaserJet A4"

    p_th = voucher_print_service.print_voucher(cid, "sales_invoice", inv["voucher_id"], paper_format="thermal-80", copies=1)
    assert p_th["success"] is True
    assert p_th["data"]["printer"] == "Epson TM-T82 Thermal 80mm"

    # Verify Preview CSS & JS enforce physical mm dimensions across all 4 formats
    css_text = Path("styles.css").read_text(encoding="utf-8")
    js_text = Path("app.js").read_text(encoding="utf-8")
    assert "width: 210mm;" in css_text
    assert "width: 148mm;" in css_text
    assert "width: 80mm;" in css_text
    assert "width: 58mm;" in css_text
    assert ".a4-product-table-region.a4-controlled-table" in css_text
    assert ".a4-product-table-region.a5-controlled-table" in css_text
    assert "thermal-58-layout" in js_text
    assert "thermal-80-layout" in js_text
    assert "a5-controlled-table" in js_text
    assert "exportVoucherPdfWithOptions" in js_text

    # Confirm zero mutation of committed invoice and Fast Billing SQLite DB
    with traditional_db_manager.read_session_scope() as session:
        after = session.get(SaleInvoice, inv["voucher_id"])
        after_snap = (after.voucher_number, str(after.grand_total), str(after.cgst_amount), after.sequence_number)
    assert before_snap == after_snap

    if FAST_DB_PATH.exists():
        assert get_file_sha256(FAST_DB_PATH) == EXPECTED_FAST_DB_SHA256
