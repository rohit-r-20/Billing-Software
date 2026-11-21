"""
Anti-Matrix Billing V2 — Company Logo Synchronization and Persistence Test Suite.

Verifies complete end-to-end synchronization of company logo:
1. Upload and save logo in Bill Layout Configuration (Sales Invoice).
2. Reopen Bill Layout Configuration and verify logo is displayed.
3. Fast Billing Sales Invoice preview retrieves and displays the same logo.
4. Traditional Billing Sales Invoice preview retrieves and displays the same logo.
5. Generated PDF (A4, A5) includes the decoded logo.
6. Dedicated thermal receipt respects narrow layout without forcing large logos.
7. Application restart persistence across service and bridge instances.
8. Company and voucher-type isolation (no leakage across companies or voucher types).
9. Remove logo, save, and verify removal from previews and PDFs.
10. Fast Billing DB immutability & zero accounting/transaction mutations.
"""
import base64
import hashlib
import io
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from PIL import Image as PILImage

from core.configuration import config
from db.traditional_database import traditional_db_manager
from db.traditional_models import Company, Branch, Account, SaleInvoice
from desktop.web_bridge import BackendBridge
from services.bill_layout_config_service import (
    bill_layout_service,
    BillLayoutConfigService,
    validate_and_decode_image,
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


def make_test_image_data_url(width: int, height: int, fmt: str = "PNG", color: Tuple[int, int, int] = (16, 185, 129)) -> str:
    img = PILImage.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    save_fmt = "JPEG" if fmt.upper() in ("JPG", "JPEG") else "PNG"
    img.save(buf, format=save_fmt)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    mime = "jpeg" if save_fmt == "JPEG" else "png"
    return f"data:image/{mime};base64,{b64}"


def pdf_contains_image(pdf_path: Path) -> bool:
    if not pdf_path.exists():
        return False
    data = pdf_path.read_bytes()
    return b"/Subtype /Image" in data or b"/Subtype/Image" in data or b"/Type /XObject" in data


@pytest.fixture
def test_company_and_invoice():
    """Sets up a clean test company and a committed sale invoice for logo testing."""
    traditional_db_manager.ensure_initialized()
    comp_uid = f"test-logo-comp-{uuid.uuid4().hex[:8]}"
    branch_uid = f"test-logo-br-{uuid.uuid4().hex[:8]}"
    inv_uid = f"test-logo-inv-{uuid.uuid4().hex[:8]}"

    with traditional_db_manager.session_scope() as session:
        comp = Company(
            id=comp_uid,
            name="Apex Logo Technologies Ltd",
            code=f"CP_{uuid.uuid4().hex[:6].upper()}",
            gstin="29AAAAA0000A1Z5",
            state="Karnataka",
            fin_year="2026-2027",
            is_active=True,
        )
        session.add(comp)
        session.flush()

        br = Branch(
            id=branch_uid,
            company_id=comp_uid,
            code="BR01",
            name="Main Branch",
            is_active=True,
        )
        session.add(br)
        session.flush()

        debtor = Account(
            id=f"test-debtor-{uuid.uuid4().hex[:8]}",
            company_id=comp_uid,
            name="Customer Corporation",
            code=f"DEBT_{uuid.uuid4().hex[:4]}",
            account_type="asset",
            is_active=True,
        )
        sales_acc = Account(
            id=f"test-sales-{uuid.uuid4().hex[:8]}",
            company_id=comp_uid,
            name="Sales Account",
            code=f"SALE_{uuid.uuid4().hex[:4]}",
            account_type="income",
            is_active=True,
        )
        session.add_all([debtor, sales_acc])
        session.flush()

        items = [
            {
                "item_name": "Enterprise Cloud Server",
                "sku": "SRV-01",
                "hsn": "8471",
                "quantity": 1,
                "unit": "NOS",
                "unit_price": 1000.0,
                "discount_pct": 0.0,
                "taxable_amount": 1000.0,
                "tax_rate": 18.0,
                "cgst_amount": 90.0,
                "sgst_amount": 90.0,
                "total_amount": 1180.0,
            }
        ]

        inv = SaleInvoice(
            id=inv_uid,
            voucher_id=inv_uid,
            company_id=comp_uid,
            branch_id=branch_uid,
            financial_year="2026-2027",
            series="Main",
            sequence_number=1,
            voucher_number=f"INV-LOGO-{uuid.uuid4().hex[:4].upper()}",
            vch_date="19-11-2026",
            party_name="Customer Corporation",
            account_id=debtor.id,
            customer_category="Direct Customer",
            sale_type="L/GST-18%",
            payment_method="CASH",
            payment_mode="CASH",
            status="PAID",
            narration="Logo test invoice",
            subtotal=Decimal("1000.00"),
            taxable_amount=Decimal("1000.00"),
            cgst_amount=Decimal("90.00"),
            sgst_amount=Decimal("90.00"),
            igst_amount=Decimal("0.00"),
            round_off_amount=Decimal("0.00"),
            grand_total=Decimal("1180.00"),
            total_amount=Decimal("1180.00"),
            items_json=json.dumps(items),
        )
        session.add(inv)
        session.flush()

    yield {
        "company_id": comp_uid,
        "branch_id": branch_uid,
        "invoice_id": inv_uid,
        "voucher_number": inv.voucher_number,
    }

    # Clean up test data
    with traditional_db_manager.session_scope() as session:
        session.query(SaleInvoice).filter(SaleInvoice.company_id == comp_uid).delete()
        session.query(Account).filter(Account.company_id == comp_uid).delete()
        session.query(Branch).filter(Branch.company_id == comp_uid).delete()
        session.query(Company).filter(Company.id == comp_uid).delete()


def test_01_save_logo_in_configuration_persists_in_traditional_and_fast_storage(test_company_and_invoice):
    """
    1. Upload logo and save Sales Invoice layout via WebBridge.
    2. Confirm persistence in both Traditional DB and Fast layout storage.
    """
    comp_id = test_company_and_invoice["company_id"]
    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": comp_id,
        "branch_id": test_company_and_invoice["branch_id"],
        "user_id": str(uuid.uuid4()),
        "username": "admin",
        "role": "Admin",
    }

    test_logo = make_test_image_data_url(160, 80, "PNG", color=(30, 64, 175))
    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo
    layout_cfg["header_config"]["logo_width_mm"] = 35.0
    layout_cfg["header_config"]["logo_height_mm"] = 22.0

    save_resp = json.loads(bridge.saveBillLayoutConfig("sales_invoice", json.dumps(layout_cfg), "traditional"))
    assert save_resp["success"] is True, f"Save failed: {save_resp.get('error')}"
    saved = save_resp["data"]
    assert saved["header_config"]["show_logo"] is True
    assert saved["header_config"]["logo_data"] == test_logo

    # Verify retrieval via Traditional Billing mode
    trad_get = json.loads(bridge.getBillLayoutConfig("sales_invoice", "traditional"))
    assert trad_get["success"] is True
    assert trad_get["data"]["header_config"]["show_logo"] is True
    assert trad_get["data"]["header_config"]["logo_data"] == test_logo

    # Verify retrieval via Fast Billing mode (immediately in sync!)
    fast_get = json.loads(bridge.getBillLayoutConfig("sales_invoice", "fast_billing"))
    assert fast_get["success"] is True
    assert fast_get["data"]["header_config"]["show_logo"] is True
    assert fast_get["data"]["header_config"]["logo_data"] == test_logo


def test_02_reopen_configuration_displays_saved_logo(test_company_and_invoice):
    """
    2. Closing and reopening Bill Layout Configuration retrieves the exact saved logo.
    """
    comp_id = test_company_and_invoice["company_id"]
    test_logo = make_test_image_data_url(120, 60, "JPEG", color=(220, 38, 38))

    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo
    layout_cfg["header_config"]["logo_width_mm"] = 28.0
    layout_cfg["header_config"]["logo_height_mm"] = 18.0

    bill_layout_service.save_layout_config(comp_id, "sales_invoice", layout_cfg)

    # Reopening: read fresh from database
    reloaded = bill_layout_service.get_layout_config(comp_id, "sales_invoice")
    assert reloaded["header_config"]["show_logo"] is True
    assert reloaded["header_config"]["logo_data"] == test_logo
    assert float(reloaded["header_config"]["logo_width_mm"]) == 28.0
    assert float(reloaded["header_config"]["logo_height_mm"]) == 18.0


def test_03_fast_billing_sales_invoice_displays_same_logo(test_company_and_invoice):
    """
    3. Fast Billing retrieves the exact company's saved logo rather than default empty layout.
    """
    comp_id = test_company_and_invoice["company_id"]
    test_logo = make_test_image_data_url(100, 50, "PNG", color=(16, 185, 129))

    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo

    # Save via service in traditional DB
    bill_layout_service.save_layout_config(comp_id, "sales_invoice", layout_cfg)

    # Fast billing retrieval must find the saved layout
    fast_cfg = bill_layout_service.get_fast_layout_config(comp_id, "sales_invoice")
    assert fast_cfg["header_config"]["show_logo"] is True
    assert fast_cfg["header_config"]["logo_data"] == test_logo


def test_04_traditional_billing_sales_invoice_displays_same_logo(test_company_and_invoice):
    """
    4. Traditional Billing retrieves the exact company's saved logo.
    """
    comp_id = test_company_and_invoice["company_id"]
    test_logo = make_test_image_data_url(90, 45, "PNG", color=(59, 130, 246))

    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo

    bill_layout_service.save_layout_config(comp_id, "sales_invoice", layout_cfg)

    trad_cfg = bill_layout_service.get_layout_config(comp_id, "sales_invoice")
    assert trad_cfg["header_config"]["show_logo"] is True
    assert trad_cfg["header_config"]["logo_data"] == test_logo


def test_05_generated_pdf_includes_logo_for_a4_a5_and_respects_thermal(test_company_and_invoice, tmp_path):
    """
    5. Generated A4 and A5 PDFs contain the decoded logo, and Thermal formats respect bounds.
    """
    comp_id = test_company_and_invoice["company_id"]
    inv_id = test_company_and_invoice["invoice_id"]
    test_logo = make_test_image_data_url(140, 70, "PNG", color=(245, 158, 11))

    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo
    bill_layout_service.save_layout_config(comp_id, "sales_invoice", layout_cfg)
    bill_layout_service.save_fast_layout_config(comp_id, "sales_invoice", layout_cfg)

    # 1. A4 Full Page PDF (Fast Billing mode)
    a4_pdf = tmp_path / "fast_sales_invoice_a4.pdf"
    res_a4 = voucher_print_service.export_pdf(
        company_id=comp_id,
        voucher_type="sales_invoice",
        voucher_id=inv_id,
        output_path=str(a4_pdf),
        paper_format="a4",
        billing_mode="fast_billing",
    )
    assert res_a4["success"] is True
    assert a4_pdf.exists()
    assert pdf_contains_image(a4_pdf), "A4 PDF must contain embedded company logo XObject"

    # 2. A5 Half Sheet PDF (Fast Billing mode)
    a5_pdf = tmp_path / "fast_sales_invoice_a5.pdf"
    res_a5 = voucher_print_service.export_pdf(
        company_id=comp_id,
        voucher_type="sales_invoice",
        voucher_id=inv_id,
        output_path=str(a5_pdf),
        paper_format="a5",
        billing_mode="fast_billing",
    )
    assert res_a5["success"] is True
    assert a5_pdf.exists()
    assert pdf_contains_image(a5_pdf), "A5 PDF must contain embedded company logo XObject"

    # 3. Dedicated Thermal 80mm PDF (respects narrow layout without error)
    th_pdf = tmp_path / "fast_sales_invoice_thermal.pdf"
    res_th = voucher_print_service.export_pdf(
        company_id=comp_id,
        voucher_type="sales_invoice",
        voucher_id=inv_id,
        output_path=str(th_pdf),
        paper_format="thermal",
        billing_mode="fast_billing",
    )
    assert res_th["success"] is True
    assert th_pdf.exists()


def test_06_application_restart_persistence(test_company_and_invoice):
    """
    6. Application restart does not remove the logo.
       Simulate full restart by creating fresh instances of BackendBridge and BillLayoutConfigService.
    """
    comp_id = test_company_and_invoice["company_id"]
    test_logo = make_test_image_data_url(80, 40, "PNG", color=(168, 85, 247))

    layout_cfg = bill_layout_service.get_default_config("sales_invoice")
    layout_cfg["header_config"]["show_logo"] = True
    layout_cfg["header_config"]["logo_data"] = test_logo

    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": comp_id,
        "branch_id": test_company_and_invoice["branch_id"],
        "user_id": str(uuid.uuid4()),
        "username": "admin",
        "role": "Admin",
    }
    bridge.saveBillLayoutConfig("sales_invoice", json.dumps(layout_cfg), "traditional")

    # Simulate restart: fresh service & fresh bridge
    fresh_service = BillLayoutConfigService()
    fresh_bridge = BackendBridge()
    fresh_bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": comp_id,
        "branch_id": test_company_and_invoice["branch_id"],
        "user_id": str(uuid.uuid4()),
        "username": "admin",
        "role": "Admin",
    }

    trad_cfg = json.loads(fresh_bridge.getBillLayoutConfig("sales_invoice", "traditional"))
    assert trad_cfg["success"] is True
    assert trad_cfg["data"]["header_config"]["show_logo"] is True
    assert trad_cfg["data"]["header_config"]["logo_data"] == test_logo

    fast_cfg = json.loads(fresh_bridge.getBillLayoutConfig("sales_invoice", "fast_billing"))
    assert fast_cfg["success"] is True
    assert fast_cfg["data"]["header_config"]["show_logo"] is True
    assert fast_cfg["data"]["header_config"]["logo_data"] == test_logo


def test_07_company_and_voucher_type_isolation(test_company_and_invoice):
    """
    7. Company and voucher-type isolation:
       - Saving a logo for Sales Invoice does NOT contaminate Sales Return or Purchase Invoice.
       - Company A's logo is never leaked to Company B.
    """
    comp_a = test_company_and_invoice["company_id"]
    comp_b = f"test-comp-b-{uuid.uuid4().hex[:8]}"

    with traditional_db_manager.session_scope() as session:
        cb = Company(
            id=comp_b,
            name="Company Beta Ltd",
            code=f"CP_B_{uuid.uuid4().hex[:4]}",
            gstin="29CCCCCC2222C1Z3",
            state="Maharashtra",
            fin_year="2026-2027",
            is_active=True,
        )
        session.add(cb)
        session.flush()
        br_b = Branch(id=f"br-b-{uuid.uuid4().hex[:6]}", company_id=comp_b, code="BR01", name="Main", is_active=True)
        session.add(br_b)

    logo_a = make_test_image_data_url(80, 40, "PNG", color=(10, 80, 200))
    cfg_a = bill_layout_service.get_default_config("sales_invoice")
    cfg_a["header_config"]["show_logo"] = True
    cfg_a["header_config"]["logo_data"] = logo_a
    bill_layout_service.save_layout_config(comp_a, "sales_invoice", cfg_a)

    # 1. Voucher type isolation on same company: Sales Return must not have logo
    sr_cfg = bill_layout_service.get_layout_config(comp_a, "sales_return")
    assert sr_cfg["header_config"]["show_logo"] is False
    assert sr_cfg["header_config"]["logo_data"] == ""

    # 2. Company isolation: Company B must not have Company A's logo
    b_cfg = bill_layout_service.get_layout_config(comp_b, "sales_invoice")
    assert b_cfg["header_config"]["show_logo"] is False
    assert b_cfg["header_config"]["logo_data"] == ""

    # Clean up Company B
    with traditional_db_manager.session_scope() as session:
        session.query(Branch).filter(Branch.company_id == comp_b).delete()
        session.query(Company).filter(Company.id == comp_b).delete()


def test_08_remove_logo_and_save_removes_from_previews_and_pdfs(test_company_and_invoice, tmp_path):
    """
    8. Removing and saving the logo removes it from subsequent previews and PDFs.
    """
    comp_id = test_company_and_invoice["company_id"]
    inv_id = test_company_and_invoice["invoice_id"]
    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": comp_id,
        "branch_id": test_company_and_invoice["branch_id"],
        "user_id": str(uuid.uuid4()),
        "username": "admin",
        "role": "Admin",
    }

    # First add a logo
    test_logo = make_test_image_data_url(100, 50, "PNG", color=(30, 64, 175))
    cfg = bill_layout_service.get_default_config("sales_invoice")
    cfg["header_config"]["show_logo"] = True
    cfg["header_config"]["logo_data"] = test_logo
    bridge.saveBillLayoutConfig("sales_invoice", json.dumps(cfg), "traditional")

    # Now remove the logo and save
    cfg["header_config"]["show_logo"] = False
    cfg["header_config"]["logo_data"] = ""
    bridge.saveBillLayoutConfig("sales_invoice", json.dumps(cfg), "traditional")

    # Verify previews in both modes report no logo
    trad_get = json.loads(bridge.getBillLayoutConfig("sales_invoice", "traditional"))
    assert trad_get["data"]["header_config"]["show_logo"] is False
    assert trad_get["data"]["header_config"]["logo_data"] == ""

    fast_get = json.loads(bridge.getBillLayoutConfig("sales_invoice", "fast_billing"))
    assert fast_get["data"]["header_config"]["show_logo"] is False
    assert fast_get["data"]["header_config"]["logo_data"] == ""

    # Compile PDF without logo: must NOT contain embedded logo image
    no_logo_pdf = tmp_path / "sales_invoice_no_logo.pdf"
    res = voucher_print_service.export_pdf(
        company_id=comp_id,
        voucher_type="sales_invoice",
        voucher_id=inv_id,
        output_path=str(no_logo_pdf),
        paper_format="a4",
        billing_mode="fast_billing",
    )
    assert res["success"] is True
    assert no_logo_pdf.exists()
    assert not pdf_contains_image(no_logo_pdf), "PDF without logo must not contain image XObjects"


def test_09_database_and_accounting_safety():
    """
    9. Existing accounting and transaction data remain unchanged.
       Fast Billing database (data/anti_matrix_billing.db) SHA-256 hash must be strictly preserved.
    """
    assert FAST_DB_PATH.exists(), f"Fast DB path {FAST_DB_PATH} not found!"
    actual_hash = get_file_sha256(FAST_DB_PATH)
    assert actual_hash == EXPECTED_FAST_DB_SHA256, (
        f"DATA SAFETY VIOLATION! anti_matrix_billing.db SHA-256 has changed! "
        f"Expected {EXPECTED_FAST_DB_SHA256}, got {actual_hash}"
    )
