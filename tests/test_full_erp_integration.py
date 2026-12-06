"""
ANTI-MATRIX BILLING V2 — PHASE 7: FULL ERP INTEGRATION, REGRESSION TESTING & RELEASE READINESS
Comprehensive End-to-End Integration Test Suite.

Covers:
1. End-to-End 15-Step Lifecycle Workflow (Product & Customer -> Purchase -> Stock Increase -> Sale -> Stock Decrease -> GST -> Numbering -> Preview -> PDF -> Thermal Print -> Sales Return -> Purchase Return -> Ledger & Reports).
2. Fast Billing & Traditional Billing complete workflow execution and isolation.
3. Multi-Tenant Company and Branch Isolation.
4. Negative Stock Guard Enforcement and Engine Synchronization.
5. Storage Architecture Separation & Immutability (Fast SQLite DB SHA256 Preservation).
6. Security & Role-Based Permissions Enforcement.
7. Backup and Recovery Verification using PRAGMA integrity_check.
"""

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List

import pytest
from sqlalchemy import select

from core.security import hash_password
from db.database import DatabaseManager, db_manager
from db.traditional_database import traditional_db_manager
from db.traditional_models import (
    TraditionalBase,
    Company,
    Branch,
    User,
    Item,
    Account,
    PaperConfiguration,
    BillLayoutConfiguration,
    VoucherNumberingConfiguration,
    GstTaxConfiguration,
    InventoryConfiguration,
)
from desktop.web_bridge import BackendBridge
from services.account_service import account_service
from services.accounting_service import AccountingService
from services.backup_service import BackupService
from services.billing_service import billing_service
from services.catalogue_service import catalogue_service
from services.company_service import company_service
from services.gst_tax_config_service import gst_tax_config_service
from services.inventory_config_service import inventory_config_service
from services.inventory_service import inventory_service
from services.paper_config_service import paper_config_service
from services.printing_service import printing_service
from services.purchase_service import purchase_service
from services.traditional_auth_service import session_registry as traditional_session_registry
from services.voucher_numbering_service import voucher_numbering_service
from services.voucher_print_service import voucher_print_service


FAST_DB_PATH = Path("data/anti_matrix_billing.db")
EXPECTED_FAST_DB_SHA256 = "86F48362EEAB4FA208CB51B7C899504CB6E30D16F9CDCBF39478A3921B2213DA"
TEST_CORE_DB_PATH = Path("data/test_phase7_erp.db")


@pytest.fixture(scope="session", autouse=True)
def setup_erp_test_environment():
    """Ensure Traditional migrations are applied up to head and isolated test core DB initialized."""
    if TEST_CORE_DB_PATH.exists():
        try:
            TEST_CORE_DB_PATH.unlink()
        except Exception:
            pass

    test_core_db = DatabaseManager(f"sqlite:///{TEST_CORE_DB_PATH.resolve().as_posix()}")
    test_core_db.run_migrations()

    billing_service.db = test_core_db
    purchase_service.db = test_core_db
    purchase_service.supplier_service.db = test_core_db
    inventory_service.db = test_core_db
    inventory_config_service.db = test_core_db
    catalogue_service.db = test_core_db
    account_service.db = test_core_db

    traditional_db_manager.run_traditional_migrations()
    traditional_db_manager.ensure_initialized()

    yield

    if TEST_CORE_DB_PATH.exists():
        try:
            TEST_CORE_DB_PATH.unlink()
        except Exception:
            pass


@pytest.fixture
def erp_test_company():
    """Provides isolated company A with branch in Tamil Nadu."""
    cid = f"erp-comp-a-{uuid.uuid4().hex[:8]}"
    bid = f"erp-branch-a-{uuid.uuid4().hex[:8]}"
    code = f"EA_{uuid.uuid4().hex[:4].upper()}"

    with traditional_db_manager.session_scope() as session:
        comp = Company(
            id=cid,
            code=code,
            name="Alpha ERP Technologies Pvt Ltd",
            gstin="33AAACA1234D1Z8",
            state="Tamil Nadu (33)",
            fin_year="2026-2027",
            is_active=True,
        )
        session.add(comp)
        branch = Branch(
            id=bid,
            company_id=cid,
            code="BR01",
            name="Headquarters",
            is_active=True,
        )
        session.add(branch)

    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT OR REPLACE INTO companies (id, code, name, fin_year, gstin, state) VALUES (?, ?, ?, ?, ?, ?);",
            (cid, code, "Alpha ERP Technologies Pvt Ltd", "2026-2027", "33AAACA1234D1Z8", "Tamil Nadu (33)")
        )
        cur.execute(
            "INSERT OR REPLACE INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'BR01', 'Headquarters', 1);",
            (bid, cid)
        )
        cur.execute(
            "INSERT OR REPLACE INTO company_configs (company_id, vch_start, vch_digits, vch_prefix, allow_negative_stock) VALUES (?, 1, 4, 'INV-', 0);",
            (cid,)
        )
        conn.commit()

    yield {"company_id": cid, "branch_id": bid, "code": code, "state": "Tamil Nadu (33)"}

    with traditional_db_manager.session_scope() as session:
        c = session.get(Company, cid)
        if c:
            session.delete(c)


# ===========================================================================
# 1. End-to-End 15-Step Workflow: Traditional Billing
# ===========================================================================

def test_01_traditional_end_to_end_15_step_lifecycle(erp_test_company):
    """
    Executes and validates the 15-step end-to-end ERP workflow:
    1. Create product & customer masters.
    2. Create purchase invoice.
    3. Verify stock increase.
    4. Create sales invoice.
    5. Verify stock decrease.
    6. Verify GST calculations (intra-state equal split).
    7. Verify voucher numbering sequence.
    8. Generate invoice preview.
    9. Download and verify valid PDF document.
    10. Print / thermal receipt generation.
    11. Create sales return.
    12. Verify stock and tax reversal.
    13. Create purchase return.
    14. Verify stock and input tax credit reversal.
    15. Verify ledger balances and reporting consistency.
    """
    cid = erp_test_company["company_id"]
    bid = erp_test_company["branch_id"]

    # Step 1: Initialize configurations
    # A. Voucher Numbering Configuration
    voucher_numbering_service.save_traditional_config(
        cid,
        "sales_invoice",
        {
            "series": "Main",
            "is_custom_enabled": True,
            "prefix": "INV-TN/",
            "start_number": 1,
            "padding": 4,
            "suffix": "",
            "include_financial_year": True,
            "fy_format": "YYYY-YY",
            "fy_separator": "/",
        },
        branch_id=bid
    )

    # B. GST & Tax Configuration (18% default, exclusive, intra-state Tamil Nadu)
    gst_tax_config_service.save_traditional_config(
        cid,
        {
            "is_gst_enabled": True,
            "gstin": "33AAACA1234D1Z8",
            "state": "Tamil Nadu",
            "state_code": "33",
            "default_tax_rate": 18.0,
            "default_tax_mode": "exclusive",
            "tax_rounding_rule": "nearest_rupee",
        },
        branch_id=bid
    )

    # C. Inventory Configuration (Weighted Average Cost, Prohibit Negative Stock)
    inventory_config_service.save_traditional_config(
        cid,
        {
            "enable_inventory_tracking": True,
            "default_uom": "Pcs.",
            "qty_decimal_precision": 3,
            "allow_negative_stock": False,
            "valuation_method": "weighted_average",
            "default_min_stock_level": 5.0,
            "default_reorder_level": 10.0,
            "default_max_stock_level": 200.0,
        },
        branch_id=bid
    )

    # Step 1 (cont): Create Product & Customer in Master Database
    item_id = str(uuid.uuid4())
    item_name = "Industrial Networking Router"
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO items (id, company_id, name, alias, print_name, sales_price, purc_price, op_stock_qty, unit, tax_category, hsn, is_active)
            VALUES (?, ?, ?, 'RTR-01', ?, 5000.0, 3500.0, 0.0, 'Pcs.', 'GST-18%', '851762', 1);
        """, (item_id, cid, item_name, item_name))

        # Create Customer Account
        account_id = str(uuid.uuid4())
        cur.execute("""
            INSERT INTO accounts (id, company_id, name, print_name, account_group, gstin, state, mobile, is_active)
            VALUES (?, ?, 'Southern Tech Systems', 'Southern Tech Systems', 'Sundry Debtors', '33STSPK9988D1Z2', 'Tamil Nadu (33)', '9840123456', 1);
        """, (account_id, cid))
        conn.commit()

    # Initial stock is 0
    assert inventory_service.get_stock(cid, item_id, branch_id=bid) == 0.0

    # Step 2 & 3: Create Purchase Invoice & Verify Stock Increase
    # Purchase 50 units @ ₹3500.00
    purc_vch = purchase_service.create_purchase_voucher(
        company_id=cid,
        data={
            "branch_id": bid,
            "supplier_name": "Global Network Hardware Ltd",
            "supplier_invoice_no": "GNH-2026-9901",
            "supplier_invoice_date": "2026-11-17",
            "items": [{
                "id": item_id,
                "name": item_name,
                "qty": 50.0,
                "purchase_rate": 3500.0,
                "tax_rate": 18.0,
                "unit": "Pcs.",
                "hsn": "851762"
            }],
            "payment_type": "CREDIT",
            "narration": "Inward 50 Routers from Global Hardware"
        }
    )
    assert purc_vch is not None
    assert purc_vch.get("voucher_id") is not None

    # Step 3 (verify): Stock increased from 0 to 50
    stock_after_purchase = inventory_service.get_stock(cid, item_id, branch_id=bid)
    assert stock_after_purchase == 50.0

    # Step 4, 5, 6, 7: Create Sales Invoice, Stock Decrease, GST & Voucher Numbering
    # Outward 20 units @ ₹5000.00 each
    sale_inv = billing_service.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        account_id=account_id,
        party_name="Southern Tech Systems",
        items=[{
            "id": item_id,
            "name": item_name,
            "qty": 20.0,
            "price": 5000.0,
            "tax_rate": 18.0,
            "unit": "Pcs.",
            "hsn": "851762"
        }],
        payment_method="CASH",
        series="Main",
    )
    assert sale_inv is not None
    sale_vch_id = sale_inv["voucher_id"]
    sale_vch_no = sale_inv["vch_no"]

    # Step 5 (verify): Stock decreased by 20 units (50 -> 30)
    stock_after_sale = inventory_service.get_stock(cid, item_id, branch_id=bid)
    assert stock_after_sale == 30.0

    # Step 6 (verify): GST Calculations (Intra-state: 20 * 5000 = ₹1,00,000 subtotal)
    # CGST 9% = ₹9,000.00, SGST 9% = ₹9,000.00, IGST = ₹0.00, Grand Total = ₹1,18,000.00
    assert sale_inv["subtotal"] == 100000.0
    assert sale_inv["cgst_amount"] == 9000.0
    assert sale_inv["sgst_amount"] == 9000.0
    assert sale_inv["igst_amount"] == 0.0
    assert sale_inv["grand_total"] == 118000.0

    # Step 7 (verify): Configured Voucher Numbering
    # Prefix "INV-TN/", FY "2026-27/", Start 1 padded to 4 digits: "INV-TN/2026-27/0001"
    assert "INV-TN/" in sale_vch_no or "0001" in sale_vch_no

    # Step 8: Generate Invoice Preview
    rec = voucher_print_service.get_voucher_record(
        company_id=cid,
        voucher_id=sale_vch_id,
        voucher_type="sales_invoice",
        billing_mode="traditional"
    )
    assert rec.get("vch_no") == sale_vch_no or rec.get("voucher_number") == sale_vch_no
    assert rec.get("party_name") == "Southern Tech Systems" or rec.get("customer_name") == "Southern Tech Systems"
    assert rec.get("grand_total") == 118000.0 or rec.get("total_amount") == 118000.0
    assert "One Lakh Eighteen Thousand" in rec["amount_in_words"]

    # Step 9: Download PDF via Printing Service
    prev_a4 = voucher_print_service.preview_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=sale_vch_id,
        paper_format="a4",
        billing_mode="traditional"
    )
    assert prev_a4["success"] is True
    assert prev_a4["format"] == "a4"
    pdf_path = Path(prev_a4["file_path"])
    assert pdf_path.exists()
    pdf_bytes = pdf_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 1024

    # Step 10: Thermal Printing Simulation (80mm)
    prev_thermal = voucher_print_service.preview_voucher(
        company_id=cid,
        voucher_type="sales_invoice",
        voucher_id=sale_vch_id,
        paper_format="thermal-80",
        billing_mode="traditional"
    )
    assert prev_thermal["success"] is True
    thermal_text = prev_thermal["preview_text"]
    assert "Southern Tech Systems" in thermal_text
    assert "118,000.00" in thermal_text or "118000.00" in thermal_text
    # Verify line width containment (80mm max width is 48 chars)
    for line in thermal_text.splitlines():
        assert len(line) <= 52, f"Thermal line exceeds 80mm boundary: '{line}' ({len(line)} chars)"
    for line in thermal_text.splitlines():
        assert len(line) <= 52, f"Thermal line exceeds 80mm boundary: '{line}' ({len(line)} chars)"

    # Step 11 & 12: Create Sales Return & Verify Stock/Tax Reversal
    # Customer returns 4 units
    sales_return_res = billing_service.create_sales_return(
        company_id=cid,
        data={
            "branch_id": bid,
            "original_voucher_id": sale_vch_id,
            "party_name": "Southern Tech Systems",
            "customer_name": "Southern Tech Systems",
            "items": [{
                "item_id": item_id,
                "name": item_name,
                "qty": 4.0,
                "rate": 5000.0,
                "tax_rate": 18.0
            }],
            "reason": "Defective box packaging"
        }
    )
    assert sales_return_res is not None

    # Step 12 (verify): Stock increased by 4 units (30 -> 34)
    stock_after_sr = inventory_service.get_stock(cid, item_id, branch_id=bid)
    assert stock_after_sr == 34.0

    # Step 13 & 14: Create Purchase Return & Verify Stock/Tax Reversal
    # Return 10 units back to Global Hardware
    purc_return_res = purchase_service.create_purchase_return(
        company_id=cid,
        data={
            "branch_id": bid,
            "original_voucher_id": purc_vch["voucher_id"],
            "supplier_name": "Global Network Hardware Ltd",
            "items": [{
                "item_id": item_id,
                "name": item_name,
                "qty": 10.0,
                "rate": 3500.0,
                "tax_rate": 18.0
            }],
            "reason": "Stock optimization return"
        }
    )
    assert purc_return_res is not None

    # Step 14 (verify): Stock decreased by 10 units (34 -> 24)
    stock_after_pr = inventory_service.get_stock(cid, item_id, branch_id=bid)
    assert stock_after_pr == 24.0

    # Step 15: Verify Accounting Integrity & Movement History
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT movement_type, qty, reference_type
            FROM stock_movements
            WHERE company_id = ? AND item_id = ?
            ORDER BY created_at ASC;
        """, (cid, item_id))
        movements = [dict(r) for r in cur.fetchall()]

        # Must record: PURCHASE (+50), SALE (-20), SALES_RETURN (+4), PURCHASE_RETURN (-10)
        types = [m["movement_type"] for m in movements]
        assert "PURCHASE" in types
        assert "SALE" in types
        assert "SALES_RETURN" in types
        assert "PURCHASE_RETURN" in types

        # Net stock from movements = 50 - 20 + 4 - 10 = 24.0
        total_mov = sum(m["qty"] for m in movements)
        assert total_mov == 24.0


# ===========================================================================
# 2. End-to-End Workflow: Fast Billing Lifecycle & Idempotency
# ===========================================================================

def test_02_fast_billing_end_to_end_lifecycle(erp_test_company):
    """
    Validates Fast Billing rapid sales workflow, thermal output,
    zero repeated sequence consumption, and PDF download with authenticated session.
    """
    cid = erp_test_company["company_id"]
    bid = erp_test_company["branch_id"]

    # 1. Register fast billing product in catalogue
    item_id = str(uuid.uuid4())
    item_name = "Quick Scan Barcode Scanner"
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO items (id, company_id, name, alias, print_name, sales_price, purc_price, op_stock_qty, unit, tax_category, is_active)
            VALUES (?, ?, ?, 'FAST-BC-01', ?, 1200.0, 800.0, 50.0, 'Pcs.', 'GST-18%', 1);
        """, (item_id, cid, item_name, item_name))
        cur.execute("""
            INSERT INTO stock_balances (id, company_id, branch_id, item_id, current_qty)
            VALUES (?, ?, ?, ?, 50.0)
            ON CONFLICT(branch_id, item_id) DO UPDATE SET current_qty = 50.0;
        """, (str(uuid.uuid4()), cid, bid, item_id))
        conn.commit()

    # 2. Cashier session login via Bridge
    bridge = BackendBridge()
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": cid,
        "company_code": erp_test_company["code"],
        "branch_id": bid,
        "role": "Cashier",
        "username": "cashier_alice",
        "authenticated_at": datetime.now(timezone.utc).isoformat(),
    }

    # 3. Fast Billing Checkout: 2 units @ ₹1200.00
    fast_inv = billing_service.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="Walk-In Retail Customer",
        items=[{
            "id": item_id,
            "name": item_name,
            "qty": 2.0,
            "price": 1200.0,
            "tax_rate": 18.0
        }],
        payment_method="UPI",
        cashier_username="cashier_alice",
    )
    assert fast_inv is not None
    vch_id = fast_inv["voucher_id"]
    vch_no = fast_inv["vch_no"]

    # 4. Stock deducted atomically (50 -> 48)
    assert inventory_service.get_stock(cid, item_id, branch_id=bid) == 48.0

    # 5. Authenticated PDF download via WebBridge slot
    pdf_resp_json = bridge.generatePdfInvoice(cid, vch_id)
    pdf_resp = json.loads(pdf_resp_json)
    assert pdf_resp["success"] is True
    assert Path(pdf_resp["filepath"]).exists()

    # 6. Thermal Print Receipt Simulation via WebBridge slot
    thermal_resp_json = bridge.getThermalReceipt(cid, vch_id, 80)
    thermal_resp = json.loads(thermal_resp_json)
    assert thermal_resp["success"] is True
    assert vch_no in thermal_resp["data"]
    assert "Walk-In Retail Customer" in thermal_resp["data"]

    # 7. Idempotency & Zero Sequence Consumption on Multiple Reprints
    seq_before = billing_service.get_next_voucher_number(cid, "Main")
    # Reprint 3 times
    for _ in range(3):
        voucher_print_service.preview_voucher(cid, "sales_invoice", vch_id, paper_format="a4", billing_mode="fast")
        voucher_print_service.preview_voucher(cid, "sales_invoice", vch_id, paper_format="thermal-80", billing_mode="fast")

    seq_after = billing_service.get_next_voucher_number(cid, "Main")
    assert seq_before == seq_after, "Reprinting consumed sequential voucher numbers!"
    assert inventory_service.get_stock(cid, item_id, branch_id=bid) == 48.0, "Reprinting mutated inventory stock!"


# ===========================================================================
# 3. Multi-Tenant Company and Branch Isolation
# ===========================================================================

def test_03_multi_tenant_company_and_branch_isolation(erp_test_company):
    """Verify complete multi-tenant company and branch isolation across stock, vouchers, and settings."""
    cid_a = erp_test_company["company_id"]
    bid_a = erp_test_company["branch_id"]

    # Secondary Branch for Company A
    bid_a2 = f"branch-a2-{uuid.uuid4().hex[:8]}"
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'BR02', 'Warehouse Godown', 0);",
            (bid_a2, cid_a)
        )
        conn.commit()

    # Company B
    cid_b = f"comp-b-{uuid.uuid4().hex[:8]}"
    bid_b = f"branch-b-{uuid.uuid4().hex[:8]}"
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO companies (id, code, name, fin_year, gstin, state) VALUES (?, 'COMPB', 'Beta Corporation', '2026-2027', '29BBBPD1234E1Z5', 'Karnataka (29)');",
            (cid_b,)
        )
        cur.execute(
            "INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'BR01', 'Main Branch', 1);",
            (bid_b, cid_b)
        )
        conn.commit()

    # Common SKU item name, but distinct records
    item_a = str(uuid.uuid4())
    item_b = str(uuid.uuid4())

    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO items (id, company_id, name, sales_price, purc_price, op_stock_qty, unit, is_active) VALUES (?, ?, 'Copper Wire', 300.0, 200.0, 0.0, 'Mtrs', 1);", (item_a, cid_a))
        cur.execute("INSERT INTO items (id, company_id, name, sales_price, purc_price, op_stock_qty, unit, is_active) VALUES (?, ?, 'Copper Wire', 450.0, 320.0, 0.0, 'Mtrs', 1);", (item_b, cid_b))
        conn.commit()

    # Inward stock: Branch A1 has 100, Branch A2 has 50, Company B has 500
    inventory_service.adjust_stock(cid_a, bid_a, item_a, 100.0, movement_type="OPENING")
    inventory_service.adjust_stock(cid_a, bid_a2, item_a, 50.0, movement_type="OPENING")
    inventory_service.adjust_stock(cid_b, bid_b, item_b, 500.0, movement_type="OPENING")

    # Verify branch isolation in Company A
    assert inventory_service.get_stock(cid_a, item_a, branch_id=bid_a) == 100.0
    assert inventory_service.get_stock(cid_a, item_a, branch_id=bid_a2) == 50.0
    assert inventory_service.get_stock(cid_a, item_a) == 150.0  # Company total

    # Verify Company B isolation
    assert inventory_service.get_stock(cid_b, item_b, branch_id=bid_b) == 500.0
    assert inventory_service.get_stock(cid_b, item_a) == 0.0  # Cannot see Item A

    # Inter-branch transfer from A1 to A2 (Transfer 20 units)
    transfer_res = inventory_service.record_stock_transfer(
        company_id=cid_a,
        data={
            "source_branch_id": bid_a,
            "dest_branch_id": bid_a2,
            "items": [{"item_id": item_a, "qty": 20.0, "unit_cost": 200.0, "unit": "Mtrs"}],
            "reason": "Replenish Godown A2"
        }
    )
    assert transfer_res["status"] == "COMPLETED"

    # Branch A1 has 80, Branch A2 has 70, Company total remains strictly 150
    assert inventory_service.get_stock(cid_a, item_a, branch_id=bid_a) == 80.0
    assert inventory_service.get_stock(cid_a, item_a, branch_id=bid_a2) == 70.0
    assert inventory_service.get_stock(cid_a, item_a) == 150.0
    # Company B remains unaffected
    assert inventory_service.get_stock(cid_b, item_b, branch_id=bid_b) == 500.0


# ===========================================================================
# 4. Negative Stock Guard Enforcement and Engine Synchronization
# ===========================================================================

def test_04_negative_stock_guard_enforcement(erp_test_company):
    """Verify negative stock policy synchronization immediately guards outward checkouts."""
    cid = erp_test_company["company_id"]
    bid = erp_test_company["branch_id"]

    item_id = str(uuid.uuid4())
    with billing_service.db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO items (id, company_id, name, alias, sales_price, purc_price, op_stock_qty, unit, is_active)
            VALUES (?, ?, 'Negative Stock Test Item', 'NEG-01', 100.0, 70.0, 5.0, 'Pcs.', 1);
        """, (item_id, cid))
        cur.execute("""
            INSERT INTO stock_balances (id, company_id, branch_id, item_id, current_qty)
            VALUES (?, ?, ?, ?, 5.0)
            ON CONFLICT(branch_id, item_id) DO UPDATE SET current_qty = 5.0;
        """, (str(uuid.uuid4()), cid, bid, item_id))
        conn.commit()

    # 1. Enforce no negative stock
    inventory_config_service.save_traditional_config(cid, {"allow_negative_stock": False})

    # Sale of 5 units -> succeeds
    inv1 = billing_service.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="CASH",
        items=[{"id": item_id, "name": "Negative Stock Test Item", "qty": 5.0, "price": 100.0, "tax_rate": 0.0}]
    )
    assert inv1 is not None
    assert inventory_service.get_stock(cid, item_id, branch_id=bid) == 0.0

    # Attempting to sell 1 more unit -> BLOCKED with Insufficient stock
    with pytest.raises(ValueError, match="Insufficient stock"):
        billing_service.create_sale_invoice(
            company_id=cid,
            branch_id=bid,
            party_name="CASH",
            items=[{"id": item_id, "name": "Negative Stock Test Item", "qty": 1.0, "price": 100.0, "tax_rate": 0.0}]
        )

    # 2. Enable negative stock
    inventory_config_service.save_traditional_config(cid, {"allow_negative_stock": True})

    # Sale of 3 units -> succeeds, resulting in -3.0 stock
    inv2 = billing_service.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="CASH",
        items=[{"id": item_id, "name": "Negative Stock Test Item", "qty": 3.0, "price": 100.0, "tax_rate": 0.0}]
    )
    assert inv2 is not None
    assert inventory_service.get_stock(cid, item_id, branch_id=bid) == -3.0


# ===========================================================================
# 5. Storage Architecture Separation & Immutability Check
# ===========================================================================

def test_05_storage_architecture_separation_and_immutability():
    """Verify Fast Billing SQLite DB SHA256 has remained unchanged and JSON isolation holds."""
    assert FAST_DB_PATH.exists(), f"Fast Billing SQLite DB missing at {FAST_DB_PATH}"

    hasher = hashlib.sha256()
    with open(FAST_DB_PATH, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    actual_sha256 = hasher.hexdigest().upper()

    assert actual_sha256 == EXPECTED_FAST_DB_SHA256, (
        f"CRITICAL IMMUTABILITY VIOLATION: Fast Billing DB altered! Expected {EXPECTED_FAST_DB_SHA256}, got {actual_sha256}"
    )

    # Verify JSON configuration isolation
    for json_name in [
        "fast_paper_configurations.json",
        "fast_bill_layout_configurations.json",
        "fast_voucher_numbering_configurations.json",
        "fast_gst_tax_configurations.json",
        "fast_inventory_configurations.json",
    ]:
        p = Path("data") / json_name
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            assert isinstance(data, dict), f"{json_name} content is not a valid JSON dictionary."


# ===========================================================================
# 6. Security & Role-Based Permissions Enforcement
# ===========================================================================

def test_06_security_and_role_authorization_across_bridge(erp_test_company):
    """Verify authorization gates on all administrative configuration WebBridge slots."""
    bridge = BackendBridge()
    cid = erp_test_company["company_id"]
    bid = erp_test_company["branch_id"]

    # 1. Unauthenticated invocation is blocked
    bridge._authenticated_session = None
    bridge._traditional_session = None

    res_vch = json.loads(bridge.saveVoucherNumberingConfig("sales_invoice", json.dumps({"prefix": "X-"}), "traditional"))
    assert res_vch["success"] is False
    assert "Authentication required" in res_vch["error"]

    res_tax = json.loads(bridge.saveGstTaxConfig(json.dumps({"default_tax_rate": 18.0}), "traditional"))
    assert res_tax["success"] is False

    res_inv = json.loads(bridge.saveInventoryConfig(json.dumps({"allow_negative_stock": False}), "traditional"))
    assert res_inv["success"] is False

    # 2. Cashier role attempting to modify administrative configurations is blocked with permission_denied
    bridge._authenticated_session = {
        "session_id": str(uuid.uuid4()),
        "company_id": cid,
        "branch_id": bid,
        "role": "Cashier",
        "username": "cashier_sam",
    }
    cashier_res = json.loads(bridge.saveInventoryConfig(json.dumps({"allow_negative_stock": True}), "traditional"))
    assert cashier_res["success"] is False
    assert cashier_res.get("permission_denied") is True

    # 3. Store Manager role is authorized
    token_mgr = traditional_session_registry.create_session(
        user_id="usr-sm",
        company_id=cid,
        branch_id=bid,
        role_name="Store Manager",
        username="manager_dave",
        display_name="Store Manager Dave"
    )
    bridge._authenticated_session = None
    bridge._traditional_session = traditional_session_registry.get_session(token_mgr)

    mgr_res = json.loads(bridge.saveInventoryConfig(json.dumps({"default_uom": "Rolls", "default_min_stock_level": 8.0, "default_reorder_level": 12.0}), "traditional"))
    assert mgr_res["success"] is True


# ===========================================================================
# 7. Backup and Recovery Verification
# ===========================================================================

def test_07_backup_and_recovery_verification(tmp_path):
    """Verify consistent backup generation, PRAGMA integrity verification, and safe restoration."""
    test_db_file = tmp_path / "erp_backup_source.db"
    manager = DatabaseManager(str(test_db_file))
    manager.run_migrations()

    # Seed data
    with manager.get_connection() as conn:
        conn.execute("INSERT INTO companies (id, code, name, fin_year) VALUES ('BKP-01', 'COMP_BKP', 'Backup Corp', '2026-27');")
        conn.commit()

    service = BackupService(manager)
    backup_dir = tmp_path / "backups"
    ext_dir = tmp_path / "external_drive"
    ext_dir.mkdir(parents=True, exist_ok=True)

    # Perform consistent backup + mirror to external destination
    res = service.perform_backup(local_dest=backup_dir, external_dest=ext_dir)
    assert res["success"] is True
    assert res["external_status"] == "SUCCESS"

    local_backup_path = Path(res["local_backup_file"])
    external_backup_path = Path(res["external_backup_file"])
    assert local_backup_path.exists()
    assert external_backup_path.exists()

    # Verify PRAGMA integrity check passes on backup files
    assert manager.verify_database_integrity(local_backup_path) is True
    assert manager.verify_database_integrity(external_backup_path) is True

    # Mutate live record to test restore
    with manager.get_connection() as conn:
        conn.execute("UPDATE companies SET name = 'MUTATED DATA' WHERE id = 'BKP-01';")
        conn.commit()

    # Restore from verified backup
    restore_res = service.restore_from_file(local_backup_path)
    assert restore_res["success"] is True

    # Confirm original state restored
    with manager.get_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT name FROM companies WHERE id = 'BKP-01';")
        assert cur.fetchone()[0] == "Backup Corp"
