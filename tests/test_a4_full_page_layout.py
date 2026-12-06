"""
Anti-Matrix Billing V2 — A4 Portrait Full-Page Height & Table Alignment Test Suite.

Directly inspects generated PDF geometry (page counts, exact Y-coordinates of drawn borders
in decoded PDF streams, allocated product-table vertical filler height, and multi-page
table header repetition) across:
A. One-product A4 Portrait invoice
B. Two-product A4 Portrait invoice
C. Three-product A4 Portrait invoice
D. Many-product (45 items) paginated A4 Portrait invoice
E. Preview/CSS consistency, A5/Thermal non-regression, and strict data/accounting immutability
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


def decode_pdf_pages(pdf_path: Path) -> List[Dict[str, object]]:
    """
    Decodes every ReportLab PDF page stream and returns both:
    - 'text': extracted visible text tokens
    - 'min_y': lowest drawn vertical coordinate on the page (PDF origin 0 is bottom edge of page!)
    - 'max_y': highest drawn vertical coordinate on the page
    - 'vertical_lines': list of (x, y_low, y_high) vertical line segments drawn on the page
    """
    raw = pdf_path.read_bytes()
    pages: List[Dict[str, object]] = []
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

        # Parse drawn moveto/lineto segments across lines:
        # ReportLab emits "x1 y1 m" and "x2 y2 l" on separate lines (and "x y w h re")
        ys: List[float] = []
        vertical_lines: List[Tuple[float, float, float]] = []
        tx, ty = 0.0, 0.0
        cur_pt: Optional[Tuple[float, float]] = None
        stack: List[Tuple[float, float]] = []
        for line in decoded.splitlines():
            s = line.strip()
            if s == "q":
                stack.append((tx, ty))
            elif s == "Q" and stack:
                tx, ty = stack.pop()
                cur_pt = None
            elif s.endswith(" cm"):
                parts = s.split()
                if len(parts) == 7:
                    try:
                        a, b, c, d, dx, dy = [float(p) for p in parts[:6]]
                        if abs(a - 1.0) < 1e-3 and abs(d - 1.0) < 1e-3:
                            tx += dx
                            ty += dy
                    except ValueError:
                        pass
            else:
                ml = re.match(r"^(?:n\s+)?([-\d.]+)\s+([-\d.]+)\s+m\s+([-\d.]+)\s+([-\d.]+)\s+l", s)
                if ml:
                    x1, y1, x2, y2 = [float(g) for g in ml.groups()]
                    ax1, ay1 = x1 + tx, y1 + ty
                    ax2, ay2 = x2 + tx, y2 + ty
                    ys.extend([ay1, ay2])
                    if abs(ax1 - ax2) < 0.5 and abs(ay1 - ay2) > 5.0:
                        vertical_lines.append((round(ax1, 1), min(ay1, ay2), max(ay1, ay2)))

        pages.append({
            "text": text,
            "min_y": min(ys) if ys else 9999.0,
            "max_y": max(ys) if ys else 0.0,
            "vertical_lines": vertical_lines,
        })
    return pages


@pytest.fixture(scope="session", autouse=True)
def init_db():
    traditional_db_manager.run_traditional_migrations()
    traditional_db_manager.ensure_initialized()


@pytest.fixture
def a4_company():
    cid = f"a4-fp-comp-{uuid.uuid4().hex[:8]}"
    bid = f"a4-fp-br-{uuid.uuid4().hex[:8]}"
    aid = f"a4-fp-acc-{uuid.uuid4().hex[:8]}"
    with traditional_db_manager.session_scope() as session:
        session.add(Company(
            id=cid,
            code=f"A4_{uuid.uuid4().hex[:5].upper()}",
            name="Precision Engineering & Controls Pvt Ltd",
            gstin="33AAACP7788L1Z9",
            state="Tamil Nadu (33)",
            fin_year="2026-2027",
            is_active=True,
        ))
        session.add(Branch(
            id=bid,
            company_id=cid,
            code="BR01",
            name="Head Office",
            is_active=True,
        ))
        session.add(Account(
            id=aid,
            company_id=cid,
            code=f"CUST_{uuid.uuid4().hex[:5]}",
            name="Deccan Automation Systems",
            account_type="Customer",
            gstin="33BBCD9988E1Z2",
            state="Tamil Nadu (33)",
            address="Plot 42, Ambattur Industrial Estate, Chennai - 600058",
            is_active=True,
        ))

    # Configure real bank details and terms for full visual structure
    cfg = bill_layout_service.get_default_config("sales_invoice")
    cfg["footer_config"]["bank_name"] = "State Bank of India"
    cfg["footer_config"]["account_holder_name"] = "Precision Engineering & Controls Pvt Ltd"
    cfg["footer_config"]["account_number"] = "30129876543"
    cfg["footer_config"]["ifsc_code"] = "SBIN0004321"
    cfg["footer_config"]["bank_branch"] = "Ambattur Industrial Estate"
    bill_layout_service.save_layout_config(cid, "sales_invoice", cfg)

    yield {"company_id": cid, "branch_id": bid, "account_id": aid}

    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


def _create_saved_invoice(a4_company: Dict[str, str], item_count: int) -> Dict[str, str]:
    cid = a4_company["company_id"]
    bid = a4_company["branch_id"]
    aid = a4_company["account_id"]
    inv_id = str(uuid.uuid4())
    vch_no = f"A4-INV-{item_count:02d}-{uuid.uuid4().hex[:4].upper()}"

    items = []
    tot_taxable = 0.0
    tot_cgst = 0.0
    tot_sgst = 0.0
    for i in range(1, item_count + 1):
        taxable = 1000.0 * i
        cgst = round(taxable * 0.09, 2)
        sgst = round(taxable * 0.09, 2)
        tot_taxable += taxable
        tot_cgst += cgst
        tot_sgst += sgst
        items.append({
            "name": f"Industrial Control Valve Series #{i:02d}",
            "hsn": "8481",
            "qty": float(i),
            "unit": "Pcs.",
            "list_price": 1100.0,
            "discount": 100.0,
            "rate": 1000.0,
            "price": 1000.0,
            "tax_rate": 18.0,
            "taxable_amount": taxable,
            "cgst_amount": cgst,
            "sgst_amount": sgst,
            "igst_amount": 0.0,
            "line_total": taxable + cgst + sgst,
        })

    grand_total = tot_taxable + tot_cgst + tot_sgst
    with traditional_db_manager.session_scope() as session:
        session.add(SaleInvoice(
            id=inv_id,
            voucher_id=inv_id,
            company_id=cid,
            branch_id=bid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=100 + item_count,
            voucher_number=vch_no,
            vch_date="18-11-2026",
            party_name="Deccan Automation Systems",
            account_id=aid,
            customer_category="Direct Customer",
            sale_type="L/GST-18%",
            payment_method="BANK_TRANSFER",
            payment_mode="BANK_TRANSFER",
            status="PAID",
            narration=f"A4 full-page layout test ({item_count} items)",
            subtotal=Decimal(f"{tot_taxable:.2f}"),
            taxable_amount=Decimal(f"{tot_taxable:.2f}"),
            cgst_amount=Decimal(f"{tot_cgst:.2f}"),
            sgst_amount=Decimal(f"{tot_sgst:.2f}"),
            igst_amount=Decimal("0.00"),
            round_off_amount=Decimal("0.00"),
            grand_total=Decimal(f"{grand_total:.2f}"),
            total_amount=Decimal(f"{grand_total:.2f}"),
            items_json=json.dumps(items),
        ))
    return {"voucher_id": inv_id, "vch_no": vch_no, "grand_total": f"{grand_total:.2f}"}


# ===========================================================================
# A, B, C. Single-Page A4 Portrait Invoices (1, 2, and 3 Products)
# ===========================================================================

def test_01_a4_portrait_one_two_three_products_controlled_height(a4_company):
    """
    Verifies 1-product, 2-product, and 3-product A4 Portrait PDFs:
    - Each renders on exactly 1 page (zero overflow onto page 2).
    - Product table uses a controlled, proportionate height (~35-40% of printable A4 height),
      NOT stretched to consume all remaining printable page height.
    - Vertical column borders extend cleanly from the table header down to the bottom border.
    - Filler height shrinks cleanly as product count increases (filler_1 > filler_2 > filler_3 > 100pt).
    - GST summary connects immediately below the product table bottom border (0pt spacer).
    - Footer sits naturally in the lower portion of the page without clipping.
    """
    cid = a4_company["company_id"]
    filler_heights: Dict[int, float] = {}

    for count in (1, 2, 3):
        inv = _create_saved_invoice(a4_company, count)
        vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", inv["voucher_id"])
        res = bill_layout_service.compile_invoice_pdf(
            voucher_data=vch,
            company_id=cid,
            voucher_type="sales_invoice",
            paper_format="a4",
            orientation="portrait",
        )
        assert res["success"] is True
        metrics = res["layout_metrics"]
        assert metrics["a4_full_page_expanded"] is True
        assert metrics["allocated_table_filler_pt"] > 100.0
        assert 0.34 <= metrics["product_table_height_ratio"] <= 0.41, (
            f"Product table height ratio {metrics['product_table_height_ratio']:.3f} outside 34%-41% target!"
        )
        filler_heights[count] = metrics["allocated_table_filler_pt"]

        # Inspect generated PDF binary directly
        pages = decode_pdf_pages(Path(res["file_path"]))
        assert len(pages) == 1, f"{count}-product A4 Portrait invoice spilled onto {len(pages)} pages!"

        p0 = pages[0]
        # Every product row is present
        for i in range(1, count + 1):
            assert f"Industrial Control Valve Series #{i:02d}" in p0["text"]
        assert "Taxable Amount:" in p0["text"]
        assert "Total Tax:" in p0["text"]
        assert "Grand Total:" in p0["text"]
        assert "Bank Details:" in p0["text"]
        assert "State Bank of India" in p0["text"]
        assert "Terms & Conditions:" in p0["text"]
        assert "Authorized Signatory" in p0["text"]
        assert "Receiver's Signature" in p0["text"]

        # Footer sits cleanly near the bottom printable margin (10mm=28.35pt + 6pt Frame padding = 34.35pt)
        # proving BOTH full-page utilization (no large blank space below footer) AND controlled table height!
        assert 28.0 <= p0["min_y"] <= 55.0, (
            f"Footer for {count}-product A4 invoice not anchored near bottom margin (min_y={p0['min_y']:.1f}pt)!"
        )

        # Verify vertical table column lines span the controlled table filler region cleanly
        tall_vlines = [vl for vl in p0["vertical_lines"] if (vl[2] - vl[1]) >= (filler_heights[count] - 5.0)]
        assert len(tall_vlines) >= 6, (
            f"Expected continuous vertical column borders down product table, found {len(tall_vlines)}"
        )

    # As real product rows are added, filler shrinks proportionally without distorting rows
    assert filler_heights[1] > filler_heights[2] > filler_heights[3]


# ===========================================================================
# D. Multi-Page A4 Portrait Invoice (45 Products)
# ===========================================================================

def test_02_a4_portrait_many_products_paginates_safely_with_repeating_headers(a4_company):
    """
    Verifies a 45-product A4 Portrait invoice:
    - Does NOT add artificial vertical filler (a4_full_page_expanded is False, filler == 0).
    - Paginates naturally across >= 2 pages.
    - No rows clipped (first and last product both rendered).
    - Repeats table header ('Description of Goods') on subsequent pages.
    - Footer and Totals appear cleanly on the final page.
    """
    cid = a4_company["company_id"]
    inv = _create_saved_invoice(a4_company, 45)
    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", inv["voucher_id"])
    res = bill_layout_service.compile_invoice_pdf(
        voucher_data=vch,
        company_id=cid,
        voucher_type="sales_invoice",
        paper_format="a4",
        orientation="portrait",
    )
    assert res["success"] is True
    metrics = res["layout_metrics"]
    assert metrics["a4_full_page_expanded"] is False
    assert metrics["allocated_table_filler_pt"] == 0.0

    pages = decode_pdf_pages(Path(res["file_path"]))
    assert len(pages) >= 2, f"Expected >=2 pages for 45-item invoice, got {len(pages)}"

    full_text = "\n".join(p["text"] for p in pages)
    assert "Industrial Control Valve Series #01" in full_text
    assert "Industrial Control Valve Series #45" in full_text

    # Repeating column headings on every page containing product rows
    for idx, p in enumerate(pages):
        if "Industrial Control Valve Series #" in p["text"]:
            assert "Description of Goods" in p["text"], f"Table header missing on page {idx + 1}!"

    # Totals and footer appear cleanly on the final page
    assert "Grand Total:" in pages[-1]["text"]
    assert "Authorized Signatory" in pages[-1]["text"]


# ===========================================================================
# E. Output Consistency, Non-A4 Preservation & Zero Data Mutation
# ===========================================================================

def test_03_preview_css_consistency_and_non_a4_preservation(a4_company):
    """
    Verifies:
    - A5 Portrait & Thermal 80mm keep existing non-expanded behavior untouched.
    - styles.css and app.js implement matching A4 Portrait 210mm x 297mm flex + vertical filler rules.
    - Saved invoice and Fast Billing SQLite DB remain 100% unchanged.
    """
    cid = a4_company["company_id"]
    inv = _create_saved_invoice(a4_company, 1)

    with traditional_db_manager.read_session_scope() as session:
        before = session.get(SaleInvoice, inv["voucher_id"])
        before_snap = (before.voucher_number, str(before.grand_total), str(before.cgst_amount), before.sequence_number)

    vch = voucher_print_service.get_voucher_record(cid, "sales_invoice", inv["voucher_id"])

    # A5 preserved (does not apply A4 expansion flag, anchors cleanly near A5 8mm bottom margin!)
    res_a5 = bill_layout_service.compile_invoice_pdf(vch, cid, "sales_invoice", paper_format="a5", orientation="portrait")
    assert res_a5["success"] is True
    assert res_a5["layout_metrics"]["a4_full_page_expanded"] is False
    a5_pages = decode_pdf_pages(Path(res_a5["file_path"]))
    assert len(a5_pages) == 1
    assert 24.0 <= a5_pages[0]["min_y"] <= 52.0, (
        f"A5 single-page footer not anchored near 8mm bottom margin (min_y={a5_pages[0]['min_y']:.1f}pt)!"
    )

    # Thermal preserved
    thermal = bill_layout_service.format_invoice_thermal(vch, cid, "sales_invoice", paper_format="thermal-80")
    assert "PRECISION ENGINEERING" in thermal.upper()
    assert inv["vch_no"] in thermal

    # Preview CSS & JS parity check: balanced 3-band A4 (105mm) & A5 (62mm) + zoom sizer + footer anchor
    css_text = Path("styles.css").read_text(encoding="utf-8")
    js_text = Path("app.js").read_text(encoding="utf-8")
    assert "min-height: 297mm" in css_text
    assert "min-height: 210mm" in css_text
    assert ".a4-product-table-region.a4-controlled-table" in css_text
    assert "min-height: 105mm" in css_text
    assert ".a4-product-table-region.a5-controlled-table" in css_text
    assert "min-height: 62mm" in css_text
    assert ".a4-footer-anchored" in css_text
    assert ".preview-zoom-sizer" in css_text
    assert ".a4-col-guides" in css_text
    assert ".a4-bottom-region" in css_text
    assert ".a4-table-filler-box" not in css_text
    assert "a4-table-filler-box" not in js_text
    assert "a4-controlled-table" in js_text
    assert "a5-controlled-table" in js_text
    assert "a4-footer-anchored" in js_text
    assert "preview-zoom-sizer" in js_text

    # Saved invoice record unchanged
    with traditional_db_manager.read_session_scope() as session:
        after = session.get(SaleInvoice, inv["voucher_id"])
        after_snap = (after.voucher_number, str(after.grand_total), str(after.cgst_amount), after.sequence_number)
    assert before_snap == after_snap

    # Fast Billing DB strictly untouched
    if FAST_DB_PATH.exists():
        assert get_file_sha256(FAST_DB_PATH) == EXPECTED_FAST_DB_SHA256
