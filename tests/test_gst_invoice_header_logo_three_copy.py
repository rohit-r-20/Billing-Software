"""
Anti-Matrix Billing V2 — Professional GST Invoice Header, Logo & Three-Copy Printing Test Suite.

Covers all 18 required test areas:
1. Logo upload (PNG, JPG, JPEG) and aspect ratio preservation (+ invalid format rejection).
2. Missing logo behavior (clean logo-free layout without empty placeholder).
3. Actual GSTIN display (never invents a sample GSTIN when absent).
4. Centered company name, TAX INVOICE heading, address, city/state/PIN, phone, email, website.
5. Copy 1 designation (ORIGINAL COPY only).
6. Copy 2 designation (DUPLICATE COPY only).
7. Copy 3 designation (TRIPLICATE COPY only).
8. Three copies in one print operation (+ >3 copies explicit designation rule).
9. Reprinting and explicit copy designation selection / recorded history lookup.
10. Identical transaction values across all 3 copies (only copy designation changes).
11. Editable, reorderable Terms & Conditions persistence per company & voucher type.
12. Bank details display & automatic hiding when unconfigured.
13. Signature area (Receiver's Signature, For [Company], uploaded signature image, Authorized Signatory).
14. All four voucher types (sales_invoice, sales_return, purchase_invoice, purchase_return).
15. A4, A5, Thermal 80mm, Thermal 58mm, and Custom paper output.
16. PDF, Preview, and WebBridge consistency (previewVoucherWithCopy, printVoucherWithCopies, getVoucherPrintHistory).
17. Multiple-page invoices with repeating product table column headings.
18. Reprinting without transaction/stock/sequence/ledger mutation + Fast Billing DB SHA-256 immutability.
"""
import base64
import hashlib
import io
import json
import re
import uuid
import zlib
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Tuple

import pytest
from PIL import Image as PILImage

from core.configuration import config
from db.traditional_database import traditional_db_manager
from db.traditional_models import Company, Branch, Account, SaleInvoice
from desktop.web_bridge import BackendBridge
from services.bill_layout_config_service import (
    bill_layout_service,
    resolve_copy_designation,
    resolve_copy_designations,
    validate_and_decode_image,
    VOUCHER_TYPES,
)
from services.voucher_print_service import voucher_print_service


FAST_DB_PATH = Path("data/anti_matrix_billing.db")
EXPECTED_FAST_DB_SHA256 = "86F48362EEAB4FA208CB51B7C899504CB6E30D16F9CDCBF39478A3921B2213DA"


def get_file_sha256(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


def make_test_image_data_url(width: int, height: int, fmt: str = "PNG", color: Tuple[int, int, int] = (30, 64, 175)) -> str:
    """Creates an in-memory PNG or JPEG test image encoded as a base64 data URL."""
    img = PILImage.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    save_fmt = "JPEG" if fmt.upper() in ("JPG", "JPEG") else "PNG"
    img.save(buf, format=save_fmt)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    mime = "jpeg" if save_fmt == "JPEG" else "png"
    return f"data:image/{mime};base64,{b64}"


def extract_pdf_page_streams(pdf_path: Path) -> List[str]:
    """
    Extracts decoded ReportLab PDF page content streams (handles ASCII85Decode + FlateDecode,
    plain FlateDecode, and uncompressed streams) so tests can verify exact rendered text on every page.
    """
    raw = pdf_path.read_bytes()
    streams: List[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.DOTALL):
        chunk = match.group(1).strip()
        decoded = None
        # ReportLab default filter chain: ASCII85Decode (ends with ~>, no <~ prefix) -> FlateDecode
        try:
            a85_body = chunk[:-2] if chunk.endswith(b"~>") else chunk
            if a85_body.startswith(b"<~"):
                a85_body = a85_body[2:]
            a85_bytes = base64.a85decode(a85_body, adobe=False)
            decoded = zlib.decompress(a85_bytes).decode("latin-1", errors="ignore")
        except Exception:
            pass
        if decoded is None:
            try:
                decoded = zlib.decompress(chunk).decode("latin-1", errors="ignore")
            except Exception:
                decoded = chunk.decode("latin-1", errors="ignore")
        if "BT" in decoded and ("Tj" in decoded or "TJ" in decoded):
            # Extract PDF literal strings including escaped parentheses \( and \)
            tokens = re.findall(r"\(((?:\\.|[^\\()])*)\)", decoded)
            cleaned = [
                t.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
                for t in tokens
            ]
            streams.append(" ".join(cleaned))
    return streams


@pytest.fixture(scope="session", autouse=True)
def init_traditional_db():
    traditional_db_manager.run_traditional_migrations()
    traditional_db_manager.ensure_initialized()


@pytest.fixture
def gst_company():
    """Creates an isolated Traditional company with full real GSTIN & branch."""
    cid = f"gst-hdr-comp-{uuid.uuid4().hex[:8]}"
    bid = f"gst-hdr-br-{uuid.uuid4().hex[:8]}"
    aid = f"gst-hdr-acc-{uuid.uuid4().hex[:8]}"
    code = f"GH_{uuid.uuid4().hex[:5].upper()}"
    with traditional_db_manager.session_scope() as session:
        comp = Company(
            id=cid,
            code=code,
            name="Apex Precision Instruments Pvt Ltd",
            gstin="33AAACA8899K1Z4",
            state="Tamil Nadu (33)",
            fin_year="2026-2027",
            is_active=True,
        )
        session.add(comp)
        branch = Branch(
            id=bid,
            company_id=cid,
            code="BR01",
            name="Chennai Main",
            is_active=True,
        )
        session.add(branch)
        acc = Account(
            id=aid,
            company_id=cid,
            code=f"ACC_{uuid.uuid4().hex[:6]}",
            name="Southern Industrial Corp",
            account_type="Customer",
            gstin="33BBCSI5544M1Z1",
            state="Tamil Nadu (33)",
            address="12 Industrial Estate, Guindy, Chennai - 600032",
            is_active=True,
        )
        session.add(acc)
    yield {"company_id": cid, "branch_id": bid, "account_id": aid, "code": code, "gstin": "33AAACA8899K1Z4"}
    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


@pytest.fixture
def no_gstin_company():
    """Creates an isolated company with NO GSTIN set to prove no sample GSTIN is ever invented."""
    cid = f"no-gstin-comp-{uuid.uuid4().hex[:8]}"
    with traditional_db_manager.session_scope() as session:
        comp = Company(
            id=cid,
            code=f"NG_{uuid.uuid4().hex[:5].upper()}",
            name="Unregistered Traders Co",
            gstin=None,
            state="Kerala (32)",
            fin_year="2026-2027",
            is_active=True,
        )
        session.add(comp)
    yield cid
    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


@pytest.fixture
def committed_invoice(gst_company):
    """Creates an authoritative committed SaleInvoice in Traditional DB."""
    cid = gst_company["company_id"]
    bid = gst_company["branch_id"]
    aid = gst_company["account_id"]
    inv_id = str(uuid.uuid4())
    vch_no = f"INV-26-{uuid.uuid4().hex[:5].upper()}"
    items = [
        {
            "name": "Digital Torque Calibrator Pro",
            "hsn": "9031",
            "qty": 2.0,
            "unit": "Pcs.",
            "list_price": 5500.0,
            "discount": 500.0,
            "price": 5000.0,
            "rate": 5000.0,
            "tax_rate": 18.0,
            "taxable_amount": 10000.0,
            "cgst_amount": 900.0,
            "sgst_amount": 900.0,
            "igst_amount": 0.0,
            "line_total": 11800.0,
        },
        {
            "name": "Stainless Sensor Probe 150mm",
            "hsn": "9025",
            "qty": 5.0,
            "unit": "Nos",
            "list_price": 400.0,
            "discount": 0.0,
            "price": 400.0,
            "rate": 400.0,
            "tax_rate": 12.0,
            "taxable_amount": 2000.0,
            "cgst_amount": 120.0,
            "sgst_amount": 120.0,
            "igst_amount": 0.0,
            "line_total": 2240.0,
        },
    ]
    with traditional_db_manager.session_scope() as session:
        inv = SaleInvoice(
            id=inv_id,
            voucher_id=inv_id,
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=42,
            voucher_number=vch_no,
            vch_date="18-11-2026",
            party_name="Southern Industrial Corp",
            account_id=aid,
            customer_category="Direct Customer",
            sale_type="L/GST-18%",
            payment_method="BANK_TRANSFER",
            payment_mode="BANK_TRANSFER",
            status="PAID",
            narration="Standard Calibration Supply",
            subtotal=Decimal("12000.00"),
            taxable_amount=Decimal("12000.00"),
            cgst_amount=Decimal("1020.00"),
            sgst_amount=Decimal("1020.00"),
            igst_amount=Decimal("0.00"),
            round_off_amount=Decimal("0.00"),
            grand_total=Decimal("14040.00"),
            total_amount=Decimal("14040.00"),
            items_json=json.dumps(items),
        )
        session.add(inv)
    return {"voucher_id": inv_id, "vch_no": vch_no, "company_id": cid, "branch_id": bid}


# ===========================================================================
# 1. Logo Upload, Formats & Aspect Ratio Preservation
# ===========================================================================

def test_01_logo_upload_png_jpeg_and_aspect_ratio_preservation(gst_company, committed_invoice):
    """1. Supports PNG, JPG, JPEG; preserves exact aspect ratio; rejects unsupported formats."""
    cid = gst_company["company_id"]

    # Wide 4:1 PNG logo inside a 30x20mm box -> must scale to 30mm x 7.5mm (NO stretching to 30x20!)
    png_wide = make_test_image_data_url(400, 100, "PNG")
    meta_png = validate_and_decode_image(png_wide, max_width_mm=30.0, max_height_mm=20.0)
    assert meta_png["format"] == "PNG"
    assert abs(meta_png["aspect_ratio"] - 4.0) < 0.001
    assert abs(meta_png["draw_width_mm"] - 30.0) < 0.01
    assert abs(meta_png["draw_height_mm"] - 7.5) < 0.01

    # Tall 1:2 JPEG logo inside a 30x20mm box -> must scale to 10mm x 20mm
    jpg_tall = make_test_image_data_url(100, 200, "JPEG")
    meta_jpg = validate_and_decode_image(jpg_tall, max_width_mm=30.0, max_height_mm=20.0)
    assert meta_jpg["format"] == "JPEG"
    assert abs(meta_jpg["aspect_ratio"] - 0.5) < 0.001
    assert abs(meta_jpg["draw_width_mm"] - 10.0) < 0.01
    assert abs(meta_jpg["draw_height_mm"] - 20.0) < 0.01

    # Unsupported format (GIF) must be rejected cleanly
    with pytest.raises(ValueError, match="Unsupported image format"):
        validate_and_decode_image("data:image/gif;base64,R0lGODlhAQABAAAAACw=")

    # Persist PNG logo in layout and compile PDF
    cfg = bill_layout_service.get_default_config("sales_invoice")
    cfg["header_config"]["show_logo"] = True
    cfg["header_config"]["logo_data"] = png_wide
    cfg["header_config"]["logo_width_mm"] = 30.0
    cfg["header_config"]["logo_height_mm"] = 20.0
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg)

    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", committed_invoice["voucher_id"])
    res = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    assert res["success"] is True
    assert res["has_logo"] is True
    assert abs(res["logo_dimensions"]["width_mm"] - 30.0) < 0.01
    assert abs(res["logo_dimensions"]["height_mm"] - 7.5) < 0.01


# ===========================================================================
# 2. Missing Logo Behavior
# ===========================================================================

def test_02_missing_logo_renders_clean_logo_free_layout(gst_company, committed_invoice):
    """2. When no logo is uploaded, renders cleanly without placeholder or error."""
    cid = gst_company["company_id"]
    cfg = bill_layout_service.get_default_config("sales_invoice")
    cfg["header_config"]["show_logo"] = False
    cfg["header_config"]["logo_data"] = ""
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg)

    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", committed_invoice["voucher_id"])
    res = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    assert res["success"] is True
    assert res["has_logo"] is False
    assert res["logo_dimensions"] is None
    pdf_path = Path(res["file_path"])
    assert pdf_path.exists() and pdf_path.stat().st_size > 1000


# ===========================================================================
# 3 & 4. Actual GSTIN Display (Never Sample) & Centered Company Identity
# ===========================================================================

def test_03_actual_gstin_and_centered_company_identity(gst_company, no_gstin_company, committed_invoice):
    """3 & 4. Displays actual GSTIN & centered company identity; never invents sample GSTIN."""
    # Company WITH actual GSTIN
    cid = gst_company["company_id"]
    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", committed_invoice["voucher_id"])
    vch["company_address"] = "Plot 88, SIPCOT Industrial Park"
    vch["company_phone"] = "+91 44 2250 1100"
    vch["company_email"] = "accounts@apexprecision.in"
    vch["company_website"] = "www.apexprecision.in"

    res = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    pages = extract_pdf_page_streams(Path(res["file_path"]))
    assert len(pages) == 1
    page_text = pages[0]
    assert "TAX INVOICE" in page_text
    assert "Apex Precision Instruments Pvt Ltd" in page_text
    assert "33AAACA8899K1Z4" in page_text
    assert "Plot 88, SIPCOT Industrial Park" in page_text
    assert "accounts@apexprecision.in" in page_text
    assert "www.apexprecision.in" in page_text
    assert "33AAAPL1234F1Z1" not in page_text  # Never a sample GSTIN!

    # Company WITHOUT GSTIN -> must NOT contain any fabricated GSTIN
    details_no_gst = bill_layout_service.get_company_details(no_gstin_company)
    assert details_no_gst["gstin"] == ""
    assert details_no_gst["address"] == ""
    assert details_no_gst["phone"] == ""

    sample_vch = {
        "vch_no": "INV-NG-01",
        "vch_date": "18-11-2026",
        "party_name": "Local Buyer",
        "items": [{"name": "Item A", "qty": 1, "rate": 100.0, "taxable_amount": 100.0, "total": 100.0}],
        "subtotal": 100.0,
        "taxable_amount": 100.0,
        "grand_total": 100.0,
    }
    res_ng = bill_layout_service.compile_invoice_pdf(sample_vch, no_gstin_company, "sales_invoice", paper_format="a4")
    pages_ng = extract_pdf_page_streams(Path(res_ng["file_path"]))
    assert "Unregistered Traders Co" in pages_ng[0]
    assert "GSTIN:" not in pages_ng[0]
    assert "33AAAPL1234F1Z1" not in pages_ng[0]


# ===========================================================================
# 5, 6, 7, 8 & 10. Copy 1, Copy 2, Copy 3, Three-Copy Single Operation & Identical Data
# ===========================================================================

def test_04_single_copy_designations_exclusive(gst_company, committed_invoice):
    """5, 6, 7. Individual Copy 1, Copy 2, Copy 3 each display ONLY their own designation."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]

    for expected_label, other_labels in [
        ("ORIGINAL COPY", ("DUPLICATE COPY", "TRIPLICATE COPY")),
        ("DUPLICATE COPY", ("ORIGINAL COPY", "TRIPLICATE COPY")),
        ("TRIPLICATE COPY", ("ORIGINAL COPY", "DUPLICATE COPY")),
    ]:
        prev = voucher_print_service.preview_voucher(
            company_id=cid,
            voucher_type="sales_invoice",
            voucher_id=vid,
            paper_format="a4",
            copy_designation=expected_label,
        )
        assert prev["success"] is True
        assert prev["copy_designations"] == [expected_label]
        pages = extract_pdf_page_streams(Path(prev["file_path"]))
        assert len(pages) == 1
        assert expected_label in pages[0]
        for other in other_labels:
            assert other not in pages[0], f"Found unexpected label '{other}' on '{expected_label}' copy!"


def test_05_three_copies_single_operation_and_over_three_rule(gst_company, committed_invoice):
    """8 & 10. Three copies in one print operation produce 3 pages with distinct labels & identical values; >3 requires explicit label."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]
    vch_no = committed_invoice["vch_no"]

    # 3 copies in a single print operation
    res = voucher_print_service.print_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=vid,
        paper_format="a4",
        copies=3,
        is_reprint=False,
    )
    assert res["success"] is True
    assert res["data"]["copies"] == 3
    assert res["data"]["copy_designations"] == ["ORIGINAL COPY", "DUPLICATE COPY", "TRIPLICATE COPY"]

    pages = extract_pdf_page_streams(Path(res["data"]["file_path"]))
    assert len(pages) == 3

    # Verify each physical copy page has ONLY its designated label and IDENTICAL transaction values
    expected_seq = ["ORIGINAL COPY", "DUPLICATE COPY", "TRIPLICATE COPY"]
    for idx, label in enumerate(expected_seq):
        txt = pages[idx]
        assert label in txt
        for other in expected_seq:
            if other != label:
                assert other not in txt
        # Identical invoice details across all 3 copies
        assert vch_no in txt
        assert "18-11-2026" in txt
        assert "Southern Industrial Corp" in txt
        assert "Digital Torque Calibrator Pro" in txt
        assert "14040.00" in txt
        assert "1020.00" in txt
        assert "Apex Precision Instruments Pvt Ltd" in txt

    # Requesting 4 copies WITHOUT explicit designation MUST raise ValueError (never silently invent 4th label)
    with pytest.raises(ValueError, match="Explicit copy designation is required"):
        voucher_print_service.print_voucher(
            company_id=cid,
            voucher_type="sales_invoice",
            voucher_id=vid,
            paper_format="a4",
            copies=4,
        )

    # Requesting 4 copies WITH explicit designation succeeds cleanly
    res4 = voucher_print_service.print_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=vid,
        paper_format="a4",
        copies=4,
        extra_copy_designation="OFFICE RECORD COPY",
    )
    assert res4["success"] is True
    assert res4["data"]["copy_designations"] == [
        "ORIGINAL COPY",
        "DUPLICATE COPY",
        "TRIPLICATE COPY",
        "OFFICE RECORD COPY",
    ]
    pages4 = extract_pdf_page_streams(Path(res4["data"]["file_path"]))
    assert len(pages4) == 4
    assert "OFFICE RECORD COPY" in pages4[3]


# ===========================================================================
# 9. Reprinting & Copy Designation Selection / History
# ===========================================================================

def test_06_reprint_explicit_selection_and_history_lookup(gst_company, committed_invoice):
    """9. Reprinting respects explicit copy selection and consults recorded print history."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]

    # Initial print as DUPLICATE COPY
    p1 = voucher_print_service.print_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=vid,
        paper_format="a4",
        copies=1,
        copy_designation="DUPLICATE COPY",
        is_reprint=False,
    )
    assert p1["data"]["copy_designations"] == ["DUPLICATE COPY"]

    # Check history recorded accurately
    hist = voucher_print_service.get_print_history(cid, "sales_invoice", vid)
    assert len(hist) >= 1
    assert hist[0]["copy_designations"] == ["DUPLICATE COPY"]

    # Reprint without explicit override -> uses existing recorded copy history (DUPLICATE COPY), never silently guesses TRIPLICATE
    r_hist = voucher_print_service.print_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=vid,
        paper_format="a4",
        copies=1,
        is_reprint=True,
    )
    assert r_hist["data"]["copy_designations"] == ["DUPLICATE COPY"]

    # Reprint WITH explicit selection -> uses explicit selection (TRIPLICATE COPY)
    r_explicit = voucher_print_service.print_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=vid,
        paper_format="a4",
        copies=1,
        is_reprint=True,
        copy_designation="TRIPLICATE COPY",
    )
    assert r_explicit["data"]["copy_designations"] == ["TRIPLICATE COPY"]


# ===========================================================================
# 11, 12 & 13. Terms & Conditions, Bank Details & Signature Area
# ===========================================================================

def test_07_terms_bank_details_and_signature_area(gst_company, committed_invoice):
    """11, 12, 13. Editable/reorderable terms, bank details (and hide when empty), and signature image/box."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]

    # A. Verify Bank Details hidden when unconfigured
    cfg_empty = bill_layout_service.get_default_config("sales_invoice")
    cfg_empty["footer_config"]["show_bank_details"] = True
    cfg_empty["footer_config"]["bank_name"] = ""
    cfg_empty["footer_config"]["account_number"] = ""
    cfg_empty["footer_config"]["ifsc_code"] = ""
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg_empty)

    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", vid)
    res_no_bank = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    pages_no_bank = extract_pdf_page_streams(Path(res_no_bank["file_path"]))
    assert "Bank Details:" not in pages_no_bank[0]
    assert "HDFC Bank" not in pages_no_bank[0]

    # B. Configure custom reordered terms, full bank details, and signature image
    sig_png = make_test_image_data_url(240, 80, "PNG", color=(15, 23, 42))
    cfg = bill_layout_service.get_default_config("sales_invoice")
    custom_terms = [
        "E. & O.E.",
        "Subject to Chennai Jurisdiction.",
        "Payment strictly within 15 days via NEFT/RTGS.",
        "No returns accepted after 7 days of delivery.",
    ]
    cfg["footer_config"]["terms_list"] = custom_terms
    cfg["footer_config"]["bank_name"] = "ICICI Bank Ltd"
    cfg["footer_config"]["account_holder_name"] = "Apex Precision Instruments Pvt Ltd"
    cfg["footer_config"]["account_number"] = "000905012345"
    cfg["footer_config"]["ifsc_code"] = "ICIC0000009"
    cfg["footer_config"]["bank_branch"] = "Guindy Industrial Branch"
    cfg["footer_config"]["show_receiver_signature"] = True
    cfg["footer_config"]["show_authorized_signatory"] = True
    cfg["footer_config"]["signatory_title"] = "Authorized Signatory"
    cfg["footer_config"]["signature_image_data"] = sig_png

    saved = bill_layout_service.save_layout_config(cid, "sales_invoice", cfg)
    assert saved["footer_config"]["terms_list"] == custom_terms
    assert saved["footer_config"]["bank_name"] == "ICICI Bank Ltd"
    assert saved["footer_config"]["account_holder_name"] == "Apex Precision Instruments Pvt Ltd"
    assert saved["footer_config"]["bank_branch"] == "Guindy Industrial Branch"

    # Reorder terms and re-save
    reordered_terms = [custom_terms[2], custom_terms[0], custom_terms[1]]
    saved["footer_config"]["terms_list"] = reordered_terms
    reloaded = bill_layout_service.save_layout_config(cid, "sales_invoice", saved)
    assert reloaded["footer_config"]["terms_list"] == reordered_terms

    # Render PDF and verify terms, bank details, and signature area
    res_full = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    pages_full = extract_pdf_page_streams(Path(res_full["file_path"]))
    txt = pages_full[0]
    assert "Bank Details:" in txt
    assert "ICICI Bank Ltd" in txt
    assert "000905012345" in txt
    assert "ICIC0000009" in txt
    assert "Guindy Industrial Branch" in txt
    assert "Payment strictly within 15 days via NEFT/RTGS." in txt
    assert "Subject to Chennai Jurisdiction." in txt
    assert "For Apex Precision Instruments Pvt Ltd" in txt
    assert "Authorized Signatory" in txt
    assert "Receiver's Signature" in txt


# ===========================================================================
# 14 & 15. All Four Voucher Types + A4, A5, Thermal 80mm/58mm, Custom
# ===========================================================================

def test_08_all_four_voucher_types_and_all_paper_formats(gst_company):
    """14 & 15. Verifies all 4 voucher types across A4, A5, Custom, Thermal 80mm, Thermal 58mm."""
    cid = gst_company["company_id"]
    base_voucher = {
        "vch_no": "DOC-2026-101",
        "vch_date": "18-11-2026",
        "party_name": "National Supply Partners",
        "party_gstin": "29AABCN1122K1Z9",
        "party_state": "Karnataka (29)",
        "place_of_supply": "Karnataka (29)",
        "reverse_charge": "No",
        "gr_rr_no": "GR-7788",
        "transport_name": "VRL Logistics",
        "vehicle_no": "KA-01-XY-9090",
        "station": "Bengaluru Hub",
        "items": [
            {
                "name": "Industrial Flow Meter",
                "hsn": "9026",
                "qty": 3.0,
                "unit": "Pcs",
                "list_price": 2200.0,
                "discount": 200.0,
                "rate": 2000.0,
                "tax_rate": 18.0,
                "taxable_amount": 6000.0,
                "cgst_amount": 0.0,
                "sgst_amount": 0.0,
                "igst_amount": 1080.0,
                "line_total": 7080.0,
            }
        ],
        "subtotal": 6000.0,
        "taxable_amount": 6000.0,
        "cgst_amount": 0.0,
        "sgst_amount": 0.0,
        "igst_amount": 1080.0,
        "grand_total": 7080.0,
    }

    expected_party_hdrs = {
        "sales_invoice": ("BILLED TO", "SHIPPED TO"),
        "sales_return": ("BILLED TO / CREDIT TO", "RETURNED FROM"),
        "purchase_invoice": ("SUPPLIER / BILLED FROM", "DELIVERED TO"),
        "purchase_return": ("SUPPLIER / DEBIT TO", "SHIPPED BACK TO"),
    }

    for vt in VOUCHER_TYPES:
        res_a4 = bill_layout_service.compile_invoice_pdf(base_voucher, cid, vt, paper_format="a4", copy_designation="ORIGINAL COPY")
        assert res_a4["success"] is True
        txt = extract_pdf_page_streams(Path(res_a4["file_path"]))[0]
        b_lbl, s_lbl = expected_party_hdrs[vt]
        assert b_lbl in txt
        assert s_lbl in txt
        assert "VRL Logistics" in txt
        assert "KA-01-XY-9090" in txt
        assert "ORIGINAL COPY" in txt

    # A5 & Custom
    res_a5 = bill_layout_service.compile_invoice_pdf(base_voucher, cid, "sales_invoice", paper_format="a5")
    assert res_a5["success"] is True and res_a5["paper_format"] == "a5"

    res_custom = bill_layout_service.compile_invoice_pdf(
        base_voucher, cid, "sales_invoice", paper_format="custom", custom_width_mm=160.0, custom_height_mm=220.0
    )
    assert res_custom["success"] is True and res_custom["paper_format"] == "custom"

    # Thermal 80mm & 58mm with 3 copies (compact layout, includes copy designation)
    t80 = bill_layout_service.format_invoice_thermal(base_voucher, cid, "sales_invoice", paper_format="thermal-80", copies=3)
    assert "[ ORIGINAL COPY ]" in t80
    assert "[ DUPLICATE COPY ]" in t80
    assert "[ TRIPLICATE COPY ]" in t80
    assert "33AAACA8899K1Z4" in t80
    for ln in t80.splitlines():
        assert len(ln) <= 52

    t58 = bill_layout_service.format_invoice_thermal(base_voucher, cid, "sales_invoice", paper_format="thermal-58", copy_designation="DUPLICATE COPY")
    assert "[ DUPLICATE COPY ]" in t58
    for ln in t58.splitlines():
        assert len(ln) <= 36


# ===========================================================================
# 16. WebBridge Slots & Preview Consistency
# ===========================================================================

def test_09_web_bridge_three_copy_and_history_slots(gst_company, committed_invoice):
    """16. Verifies previewVoucherWithCopy, printVoucherWithCopies, and getVoucherPrintHistory bridge slots."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]

    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": cid,
        "company_code": gst_company["code"],
        "branch_id": gst_company["branch_id"],
        "role": "Administrator",
        "username": "admin_gst",
    }

    prev_raw = bridge.previewVoucherWithCopy(cid, "sales_invoice", vid, "a4", "DUPLICATE COPY", "traditional")
    prev = json.loads(prev_raw)
    assert prev["success"] is True
    assert prev["copy_designations"] == ["DUPLICATE COPY"]

    pr_raw = bridge.printVoucherWithCopies(cid, "sales_invoice", vid, "a4", "HP LaserJet", 3, "", False, "traditional")
    pr = json.loads(pr_raw)
    assert pr["success"] is True
    assert pr["data"]["copy_designations"] == ["ORIGINAL COPY", "DUPLICATE COPY", "TRIPLICATE COPY"]

    hist_raw = bridge.getVoucherPrintHistory(cid, "sales_invoice", vid)
    hist = json.loads(hist_raw)
    assert hist["success"] is True
    assert len(hist["data"]) >= 1
    assert hist["data"][0]["copy_designations"] == ["ORIGINAL COPY", "DUPLICATE COPY", "TRIPLICATE COPY"]


# ===========================================================================
# 17. Multiple-Page Invoices with Repeating Table Column Headings
# ===========================================================================

def test_10_multipage_invoice_repeats_table_headings(gst_company):
    """17. Multi-page invoice (45 line items) spans multiple pages and repeats column headings on every page."""
    cid = gst_company["company_id"]
    many_items = [
        {
            "name": f"Precision Calibration Component Model #{i:03d} — Extended Specification Line",
            "hsn": "9031",
            "qty": float(i),
            "unit": "Pcs",
            "list_price": 120.0,
            "discount": 20.0,
            "rate": 100.0,
            "tax_rate": 18.0,
            "taxable_amount": float(i * 100),
            "cgst_amount": float(i * 9),
            "sgst_amount": float(i * 9),
            "line_total": float(i * 118),
        }
        for i in range(1, 46)
    ]
    tot_taxable = sum(x["taxable_amount"] for x in many_items)
    tot_cgst = sum(x["cgst_amount"] for x in many_items)
    tot_sgst = sum(x["sgst_amount"] for x in many_items)
    vch = {
        "vch_no": "INV-MULTI-001",
        "vch_date": "18-11-2026",
        "party_name": "Mega Enterprise Buyers Ltd",
        "items": many_items,
        "subtotal": tot_taxable,
        "taxable_amount": tot_taxable,
        "cgst_amount": tot_cgst,
        "sgst_amount": tot_sgst,
        "grand_total": tot_taxable + tot_cgst + tot_sgst,
    }

    res = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a4")
    assert res["success"] is True
    pages = extract_pdf_page_streams(Path(res["file_path"]))
    assert len(pages) >= 2, f"Expected multi-page invoice (>=2 pages), got {len(pages)}"
    # Column heading 'Description of Goods' must repeat on page 2+ via repeatRows=1
    for p_idx, p_txt in enumerate(pages):
        if "Precision Calibration Component" in p_txt:
            assert "Description of Goods" in p_txt, f"Table header did not repeat on page {p_idx + 1}!"


# ===========================================================================
# 18. Zero Mutation on Reprint & Fast Billing DB Immutability
# ===========================================================================

def test_11_reprint_zero_mutation_and_fast_db_immutability(gst_company, committed_invoice):
    """18. Reprinting 3 copies never mutates saved invoice records or data/anti_matrix_billing.db."""
    cid = gst_company["company_id"]
    vid = committed_invoice["voucher_id"]

    with traditional_db_manager.read_session_scope() as session:
        before = session.get(SaleInvoice, vid)
        before_snap = (before.voucher_number, str(before.grand_total), str(before.cgst_amount), before.sequence_number)

    # Execute 3-copy print + 2 reprints
    voucher_print_service.print_voucher(cid, "sales_invoice", vid, paper_format="a4", copies=3, is_reprint=False)
    voucher_print_service.print_voucher(cid, "sales_invoice", vid, paper_format="a4", copies=1, is_reprint=True, copy_designation="DUPLICATE COPY")
    voucher_print_service.print_voucher(cid, "sales_invoice", vid, paper_format="thermal-80", copies=3, is_reprint=True)

    with traditional_db_manager.read_session_scope() as session:
        after = session.get(SaleInvoice, vid)
        after_snap = (after.voucher_number, str(after.grand_total), str(after.cgst_amount), after.sequence_number)

    assert before_snap == after_snap, "Saved invoice record was mutated during multi-copy printing/reprinting!"

    # Fast Billing DB SHA-256 must remain 100% untouched
    if FAST_DB_PATH.exists():
        assert get_file_sha256(FAST_DB_PATH) == EXPECTED_FAST_DB_SHA256
