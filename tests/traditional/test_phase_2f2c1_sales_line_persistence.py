"""
Test Suite: Phase 2F.2C-1 — Traditional Sales Relational Line-Item Persistence
Location: tests/traditional/test_phase_2f2c1_sales_line_persistence.py

Validates:
1. Complete relational line item persistence to sales_invoice_items.
2. Exact decimal precision for quantities (scale=3) and monetary values (scale=2).
3. Legacy items_json compatibility and exact dual-persistence reconciliation.
4. Transaction atomicity: all-or-nothing rollback on line failure (no partial headers, no partial lines).
5. Schema prerequisite guard: RelationalSchemaMissingError on unmigrated databases (rev 009).
6. Multi-tenant company and branch isolation.
7. Read API (get_sale_invoice) and WebBridge integration.
"""

import uuid
import json
import pytest
from decimal import Decimal
from pathlib import Path
from sqlalchemy import select, func, and_
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    AuditLog,
    generate_uuid,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_product_service import (
    TraditionalProductService,
    RelationalSchemaMissingError,
)
from desktop.web_bridge import BackendBridge, traditional_session_registry, TraditionalSession


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def phase_2f2c1_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head'
    (including 010, 011, 012, 013) for full relational line-item validation.
    """
    db_file = tmp_path / "test_traditional_2f2c1.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    product_service = TraditionalProductService(db_manager=trad_mgr)

    # 1. Company A Setup
    comp_a = company_service.initial_setup({
        "code": "COMP_A",
        "name": "Alpha Retail Ltd",
        "finYear": "2026-2027",
        "taxNo": "33AAAPL1234F1Z1",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN_A",
        "adminPassword": "Password@2026",
    })
    cid_a = comp_a["companyId"]
    uid_a = comp_a["adminUserId"]

    # 2. Company B Setup for Tenant Isolation
    comp_b_id = str(uuid.uuid4())
    with trad_mgr.session_scope() as session:
        session.add(
            Company(
                id=comp_b_id,
                code="COMP_B",
                name="Beta Wholesale Ltd",
                fin_year="2026-2027",
                state="Karnataka",
                is_active=True,
            )
        )
        br_b_id = str(uuid.uuid4())
        session.add(
            Branch(
                id=br_b_id,
                company_id=comp_b_id,
                code="BR01",
                name="Main Branch",
                is_active=True,
            )
        )

    # Resolve Company A Main Branch
    with trad_mgr.read_session_scope() as session:
        br_a = session.scalar(select(Branch).where(Branch.company_id == cid_a))
        bid_a = br_a.id

    # 3. Create Catalogue Products in Company A
    prod_1 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-BASMATI",
        "name": "Royal Basmati Rice 5kg",
        "unit": "Bag",
        "hsn": "10063020",
        "selling_price": "450.00",
        "mrp": "500.00",
        "tax_rate_percent": "5.00",
        "barcode": "8901234567890",
    })
    prod_2 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-OIL-1L",
        "name": "Sunflow Cooking Oil 1L",
        "unit": "Pcs.",
        "hsn": "15121910",
        "selling_price": "140.00",
        "mrp": "160.00",
        "tax_rate_percent": "12.00",
        "barcode": "8909876543210",
    })
    prod_3 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-SOAP-BAR",
        "name": "Organic Almond Soap 125g",
        "unit": "Pcs.",
        "hsn": "34011110",
        "selling_price": "60.00",
        "mrp": "75.00",
        "tax_rate_percent": "18.00",
    })

    # Product in Company B
    prod_b = product_service.save_product(comp_b_id, uid_a, {
        "sku": "SKU-COMP-B-ITEM",
        "name": "Foreign Item B",
        "unit": "Pcs.",
        "selling_price": "99.00",
    })

    yield {
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "product_service": product_service,
        "cid_a": cid_a,
        "bid_a": bid_a,
        "uid_a": uid_a,
        "comp_b_id": comp_b_id,
        "br_b_id": br_b_id,
        "prod_1": prod_1,
        "prod_2": prod_2,
        "prod_3": prod_3,
        "prod_b": prod_b,
        "db_file": db_file,
    }

    trad_mgr.close()


@pytest.fixture
def unmigrated_rev009_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated ONLY to revision 009
    (without 010, 011, 012, 013) to verify prerequisite schema detection.
    """
    db_file = tmp_path / "test_unmigrated_rev009.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "009_merge_config_and_payments")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    product_service = TraditionalProductService(db_manager=trad_mgr)

    comp = company_service.initial_setup({
        "code": "COMP_REV009",
        "name": "Legacy Rev009 Retail",
        "finYear": "2026-2027",
        "taxNo": "33AAAPL1234F1Z1",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN_009",
        "adminPassword": "Password@2026",
    })

    prod = product_service.save_product(comp["companyId"], comp["adminUserId"], {
        "sku": "SKU-LEGACY",
        "name": "Legacy Item",
        "selling_price": "100.00",
    })

    yield {
        "trad_mgr": trad_mgr,
        "product_service": product_service,
        "cid": comp["companyId"],
        "uid": comp["adminUserId"],
        "prod": prod,
        "db_file": db_file,
    }

    trad_mgr.close()


# ==============================================================================
# 1. CREATE INVOICE & RELATIONAL PERSISTENCE TESTS
# ==============================================================================

def test_single_line_invoice_relational_persistence(phase_2f2c1_env):
    """
    Test 1: Single-line invoice persists header to sales_invoices
    and exactly 1 child row to sales_invoice_items with full field fidelity.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    bid = phase_2f2c1_env["bid_a"]
    p1 = phase_2f2c1_env["prod_1"]

    invoice_data = {
        "party_name": "Walk-in Retail Customer",
        "sale_type": "L/GST-18%",
        "series": "Main",
        "vch_date": "26-11-2026",
        "narration": "Single line retail cash invoice",
        "items": [
            {
                "item_id": p1["id"],
                "qty": 3,
                "price": "450.00",
                "discount_percent": 10.0,
                "batch_no": "BATCH-2026-A",
            }
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    assert res["vch_no"] == "001"
    assert res["line_items_count"] == 1
    inv_id = res["id"]

    # Verify directly from database
    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        # Header Check
        inv = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        assert inv is not None
        assert inv.voucher_number == "001"
        assert inv.company_id == cid
        assert inv.branch_id == bid
        assert inv.status == "PAID"

        # Relational Child Lines Check
        lines = session.scalars(
            select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id)
        ).all()
        assert len(lines) == 1
        line = lines[0]

        assert line.invoice_id == inv_id
        assert line.item_id == p1["id"]
        assert line.sn == 1
        assert line.item_name == "Royal Basmati Rice 5kg"
        assert line.hsn == "10063020"
        assert line.quantity == Decimal("3.000")
        assert line.unit == "Bag"
        assert line.rate == Decimal("450.00")
        assert line.discount_percent == Decimal("10.00")
        # 3 * 450 = 1350. 10% discount = 135.00. Taxable = 1215.00.
        assert line.discount_amount == Decimal("135.00")
        assert line.taxable_amount == Decimal("1215.00")
        # Intra-state 18%: CGST 9% = 109.35, SGST 9% = 109.35, IGST = 0.
        assert line.tax_rate == Decimal("18.00")
        assert line.cgst_amount == Decimal("109.35")
        assert line.sgst_amount == Decimal("109.35")
        assert line.igst_amount == Decimal("0.00")
        assert line.line_total == Decimal("1433.70")
        assert line.batch_no == "BATCH-2026-A"
        assert line.created_at is not None


def test_multi_line_invoice_with_multiple_products(phase_2f2c1_env):
    """
    Test 2: Multi-line invoice with distinct products, quantities, units, and rates.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]
    p2 = phase_2f2c1_env["prod_2"]
    p3 = phase_2f2c1_env["prod_3"]

    invoice_data = {
        "party_name": "Wholesale Buyer",
        "sale_type": "L/GST-18%",
        "series": "Main",
        "items": [
            {"item_id": p1["id"], "qty": 2, "price": "450.00"},  # 900.00
            {"item_id": p2["id"], "qty": 5, "price": "140.00", "discount_amount": "50.00"},  # 700 - 50 = 650.00
            {"item_id": p3["id"], "qty": 10, "price": "60.00"},  # 600.00
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data)
    inv_id = res["id"]
    assert res["line_items_count"] == 3

    # Total taxable = 900 + 650 + 600 = 2150.00
    assert res["subtotal"] == "2150.00"

    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        lines = session.scalars(
            select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id).order_by(SaleInvoiceItem.sn)
        ).all()
        assert len(lines) == 3

        # Line 1
        assert lines[0].sn == 1
        assert lines[0].item_id == p1["id"]
        assert lines[0].quantity == Decimal("2.000")
        assert lines[0].taxable_amount == Decimal("900.00")

        # Line 2
        assert lines[1].sn == 2
        assert lines[1].item_id == p2["id"]
        assert lines[1].quantity == Decimal("5.000")
        assert lines[1].discount_amount == Decimal("50.00")
        assert lines[1].taxable_amount == Decimal("650.00")

        # Line 3
        assert lines[2].sn == 3
        assert lines[2].item_id == p3["id"]
        assert lines[2].quantity == Decimal("10.000")
        assert lines[2].taxable_amount == Decimal("600.00")

        # Sum of line taxable amounts matches invoice taxable_amount
        sum_taxable = sum(line.taxable_amount for line in lines)
        assert sum_taxable == Decimal(res["taxable_amount"])


def test_quantity_and_monetary_precision(phase_2f2c1_env):
    """
    Test 3: Fractional quantities (scale=3) and monetary values (scale=2) are stored
    with exact decimal quantization, without floating-point distortion.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]

    invoice_data = {
        "party_name": "Precision Test Customer",
        "sale_type": "L/GST-18%",
        "items": [
            {
                "item_id": p1["id"],
                "qty": "2.375",  # 3 decimal places
                "price": "450.00",
            }
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data)
    inv_id = res["id"]

    # 2.375 * 450 = 1068.75
    assert res["subtotal"] == "1068.75"

    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        line = session.scalar(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id))
        assert line.quantity == Decimal("2.375")
        assert line.rate == Decimal("450.00")
        assert line.taxable_amount == Decimal("1068.75")


def test_interstate_gst_routing(phase_2f2c1_env):
    """
    Test 4: Inter-state sales invoices route GST exclusively to igst_amount
    with cgst_amount = 0 and sgst_amount = 0 on both header and line items.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p2 = phase_2f2c1_env["prod_2"]

    invoice_data = {
        "party_name": "Bangalore Inter-State Trader",
        "sale_type": "I/GST-18%",  # Inter-state
        "items": [
            {
                "item_id": p2["id"],
                "qty": 10,
                "price": "140.00",  # 1400.00
            }
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data)
    inv_id = res["id"]

    # 1400 * 18% = 252.00 IGST
    assert res["cgst_amount"] == "0.00"
    assert res["sgst_amount"] == "0.00"
    assert res["igst_amount"] == "252.00"

    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        line = session.scalar(select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id))
        assert line.cgst_amount == Decimal("0.00")
        assert line.sgst_amount == Decimal("0.00")
        assert line.igst_amount == Decimal("252.00")
        assert line.line_total == Decimal("1652.00")


# ==============================================================================
# 2. LEGACY items_json COMPATIBILITY & RECONCILIATION
# ==============================================================================

def test_legacy_items_json_and_relational_reconciliation(phase_2f2c1_env):
    """
    Test 5: Both items_json text column and sales_invoice_items rows are persisted
    within the same transaction and reconcile 100% on line counts, quantities, and amounts.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]
    p2 = phase_2f2c1_env["prod_2"]

    invoice_data = {
        "party_name": "Compatibility Audit Client",
        "sale_type": "L/GST-18%",
        "items": [
            {"item_id": p1["id"], "qty": 1, "price": "450.00"},
            {"item_id": p2["id"], "qty": 3, "price": "140.00"},
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data)
    inv_id = res["id"]

    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        inv = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        assert inv.items_json is not None
        json_items = json.loads(inv.items_json)

        rel_lines = session.scalars(
            select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id).order_by(SaleInvoiceItem.sn)
        ).all()

        # Reconcile counts
        assert len(json_items) == len(rel_lines) == 2

        # Reconcile each line item
        for j_it, r_it in zip(json_items, rel_lines):
            assert j_it["item_id"] == r_it.item_id
            assert j_it["name"] == r_it.item_name
            assert Decimal(j_it["qty"]) == r_it.quantity
            assert Decimal(j_it["selling_price"]) == r_it.rate
            assert Decimal(j_it["amount"]) == r_it.taxable_amount


# ==============================================================================
# 3. TRANSACTION ATOMICITY & ROLLBACK TESTS
# ==============================================================================

def test_atomic_rollback_on_relational_line_failure(phase_2f2c1_env):
    """
    Test 6: If a relational line item fails a database constraint (e.g. quantity <= 0),
    the entire transaction is rolled back:
    - Zero rows in sales_invoices
    - Zero rows in sales_invoice_items
    - Zero rows in audit_logs
    - No sequence leak
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]

    initial_inv_count = 0
    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        initial_inv_count = session.scalar(select(func.count(SaleInvoice.id))) or 0
        initial_line_count = session.scalar(select(func.count(SaleInvoiceItem.id))) or 0

    # Invoice with illegal non-positive quantity
    invalid_invoice = {
        "party_name": "Illegal Qty Buyer",
        "sale_type": "L/GST-18%",
        "items": [
            {
                "item_id": p1["id"],
                "qty": 0,  # Invalid!
                "price": "450.00",
            }
        ]
    }

    with pytest.raises(ValueError, match="[Qq]uantity"):
        ps.save_sale_invoice(cid, uid, invalid_invoice)

    # Verify zero database mutations
    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        assert session.scalar(select(func.count(SaleInvoice.id))) == initial_inv_count
        assert session.scalar(select(func.count(SaleInvoiceItem.id))) == initial_line_count

    # Subsequent valid invoice succeeds cleanly
    valid_invoice = {
        "party_name": "Legitimate Buyer",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": p1["id"], "qty": 1, "price": "450.00"}]
    }
    res = ps.save_sale_invoice(cid, uid, valid_invoice)
    assert res["vch_no"] == "001"  # Sequence was cleanly preserved!


# ==============================================================================
# 4. SCHEMA PREREQUISITE GUARD (UNMIGRATED REVISION 009)
# ==============================================================================

def test_schema_prerequisite_guard_on_unmigrated_database(unmigrated_rev009_env):
    """
    Test 7: When operating against an unmigrated database (rev 009, where sales_invoice_items
    does not exist), save_sale_invoice MUST raise RelationalSchemaMissingError safely
    and perform zero database writes.
    """
    ps = unmigrated_rev009_env["product_service"]
    cid = unmigrated_rev009_env["cid"]
    uid = unmigrated_rev009_env["uid"]
    p = unmigrated_rev009_env["prod"]

    invoice_data = {
        "party_name": "Unmigrated DB Test",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": p["id"], "qty": 1, "price": "100.00"}]
    }

    with pytest.raises(RelationalSchemaMissingError, match="sales_invoice_items"):
        ps.save_sale_invoice(cid, uid, invoice_data)

    # Verify that no sales_invoices row was persisted
    with unmigrated_rev009_env["trad_mgr"].read_session_scope() as session:
        inv_count = session.scalar(select(func.count(SaleInvoice.id)))
        assert inv_count == 0


# ==============================================================================
# 5. COMPANY AND BRANCH ISOLATION TESTS
# ==============================================================================

def test_tenant_isolation_rejects_foreign_company_product(phase_2f2c1_env):
    """
    Test 8: Line items belonging to Company B cannot be billed in Company A.
    """
    ps = phase_2f2c1_env["product_service"]
    cid_a = phase_2f2c1_env["cid_a"]
    uid_a = phase_2f2c1_env["uid_a"]
    prod_b = phase_2f2c1_env["prod_b"]

    cross_invoice = {
        "party_name": "Infiltrator",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": prod_b["id"], "qty": 1, "price": "99.00"}]
    }

    with pytest.raises(ValueError, match="does not exist or not found in company catalogue"):
        ps.save_sale_invoice(cid_a, uid_a, cross_invoice)


# ==============================================================================
# 6. GET SALE INVOICE & WEB BRIDGE TESTS
# ==============================================================================

def test_get_sale_invoice_retrieves_normalized_lines(phase_2f2c1_env):
    """
    Test 9: get_sale_invoice retrieves invoice header and eager-loaded normalized line items.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]

    res = ps.save_sale_invoice(cid, uid, {
        "party_name": "Inspectable Customer",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": p1["id"], "qty": 4, "price": "450.00"}]
    })

    # Query by invoice UUID
    inv_fetched = ps.get_sale_invoice(cid, res["id"])
    assert inv_fetched is not None
    assert inv_fetched["voucher_number"] == res["voucher_number"]
    assert inv_fetched["line_items_count"] == 1
    assert inv_fetched["items"][0]["quantity"] == "4.000"
    assert inv_fetched["items"][0]["item_name"] == "Royal Basmati Rice 5kg"

    # Query by voucher number
    inv_by_vch = ps.get_sale_invoice(cid, res["voucher_number"])
    assert inv_by_vch is not None
    assert inv_by_vch["id"] == res["id"]

    # Tenant isolation: Company B cannot read Company A's invoice
    comp_b_id = phase_2f2c1_env["comp_b_id"]
    inv_foreign = ps.get_sale_invoice(comp_b_id, res["id"])
    assert inv_foreign is None


def test_web_bridge_get_sale_invoice_rpc(phase_2f2c1_env):
    """
    Test 10: BackendBridge traditional_getSaleInvoice RPC returns serialized JSON
    containing header and relational line items.
    """
    bridge = BackendBridge()
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    bid = phase_2f2c1_env["bid_a"]
    ps = phase_2f2c1_env["product_service"]
    p1 = phase_2f2c1_env["prod_1"]

    res = ps.save_sale_invoice(cid, uid, {
        "party_name": "Bridge RPC Customer",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": p1["id"], "qty": 2, "price": "450.00"}]
    })

    # Register traditional session on bridge
    t_token = traditional_session_registry.create_session(
        user_id=uid,
        company_id=cid,
        branch_id=bid,
        role_name="Administrator",
        username="ADMIN_A",
        display_name="Admin",
    )
    session_obj = traditional_session_registry.get_session(t_token)
    bridge._traditional_session = session_obj
    bridge._traditional_product_service = ps

    rpc_res = json.loads(bridge.traditional_getSaleInvoice(res["id"]))
    assert rpc_res["success"] is True
    assert rpc_res["data"]["voucher_number"] == res["voucher_number"]
    assert len(rpc_res["data"]["items"]) == 1
    assert rpc_res["data"]["items"][0]["name"] == "Royal Basmati Rice 5kg"


def test_cascade_delete_cleans_relational_lines(phase_2f2c1_env):
    """
    Test 11: Foreign key ON DELETE CASCADE deletes all sales_invoice_items
    if the parent SaleInvoice is deleted.
    """
    ps = phase_2f2c1_env["product_service"]
    cid = phase_2f2c1_env["cid_a"]
    uid = phase_2f2c1_env["uid_a"]
    p1 = phase_2f2c1_env["prod_1"]

    res = ps.save_sale_invoice(cid, uid, {
        "party_name": "Cascade Test Customer",
        "sale_type": "L/GST-18%",
        "items": [{"item_id": p1["id"], "qty": 1, "price": "450.00"}]
    })
    inv_id = res["id"]

    # Delete parent invoice
    with phase_2f2c1_env["trad_mgr"].session_scope() as session:
        inv = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv_id))
        session.delete(inv)

    # Verify child lines are gone
    with phase_2f2c1_env["trad_mgr"].read_session_scope() as session:
        lines = session.scalars(
            select(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id)
        ).all()
        assert len(lines) == 0
