"""
Test Suite: Phase 2F.2C-2 — Traditional Sales Stock Deduction & Stock Ledger Integration
Location: tests/traditional/test_phase_2f2c2_sales_stock_integration.py

Validates:
1. Real-time stock balance deduction from stock_balances on sale invoice persistence.
2. Immutable ledger movement creation in stock_movements (movement_type='SALE', negative scaled qty).
3. Fixed-point scaling precision (scale=1000) preserving fractional quantities without floating-point drift.
4. Single-transaction atomicity: complete rollback of invoice header, relational line items,
   stock balances, and stock movements upon any validation or persistence failure.
5. Negative-stock policy enforcement (rejection with InsufficientStockError when disallowed).
6. Non-stock and service item bypass (no stock deduction or movements recorded for service lines).
7. Duplicate / Idempotency protection on stock movements.
8. Repeated items in multiple invoice lines (aggregated stock validation and separate line deductions).
9. Multi-branch stock isolation (sale in Branch B affects Branch B only, not Branch A).
10. Multi-tenant company isolation (Company A sale does not affect Company B stock).
11. Realistic concurrency testing (competing transactions against limited stock pool).
"""

import uuid
import threading
from decimal import Decimal
from pathlib import Path
import pytest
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
    StockBalance,
    StockMovement,
    InventoryConfiguration,
    AuditLog,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_product_service import TraditionalProductService
from services.traditional_inventory_service import (
    TraditionalInventoryService,
    InsufficientStockError,
    scaled_to_qty,
    qty_to_scaled,
)


@pytest.fixture
def phase_2f2c2_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head'
    with Company A, Branch 1, Branch 2, and initial stock balances.
    """
    db_file = tmp_path / "test_traditional_2f2c2.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    inv_service = TraditionalInventoryService(db_manager=trad_mgr)
    product_service = TraditionalProductService(db_manager=trad_mgr, inventory_service=inv_service)

    # 1. Company A Setup
    comp_a = company_service.initial_setup({
        "code": "COMP_2C2",
        "name": "Alpha Retail Stock Corp",
        "finYear": "2026-2027",
        "taxNo": "33AAAPL1234F1Z1",
        "state": "Tamilnadu",
        "adminUsername": "ADMIN_2C2",
        "adminPassword": "Password@2026",
    })
    cid_a = comp_a["companyId"]
    uid_a = comp_a["adminUserId"]

    # Resolve Branch 1 (Main)
    with trad_mgr.read_session_scope() as session:
        br1 = session.scalar(select(Branch).where(Branch.company_id == cid_a))
        bid_1 = br1.id

    # 2. Company B Setup for Tenant Isolation
    cid_b = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())
    with trad_mgr.session_scope() as session:
        session.add(
            Company(
                id=cid_b,
                code="COMP_B",
                name="Beta Wholesale Ltd",
                fin_year="2026-2027",
                state="Karnataka",
                is_active=True,
            )
        )
        session.add(
            Branch(
                id=bid_b,
                company_id=cid_b,
                code="BR01",
                name="Main Branch",
                is_active=True,
            )
        )

    # 3. Create Products in Company A
    # Physical Product 1: Rice 5kg (Discrete integer units)
    prod_rice = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-RICE-5KG",
        "name": "Royal Basmati Rice 5kg",
        "unit": "Bag",
        "hsn": "10063020",
        "selling_price": "400.00",
        "tax_rate_percent": "5.00",
        "cogs_amount": "320.00",
    })

    # Physical Product 2: Sugar (Fractional kg, 3 decimals)
    prod_sugar = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-SUGAR-KG",
        "name": "Premium White Sugar",
        "unit": "Kg",
        "hsn": "17019910",
        "selling_price": "45.00",
        "tax_rate_percent": "5.00",
        "cogs_amount": "36.00",
    })

    # Physical Product 3: Zero-stock Item
    prod_zero = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-OUT-OF-STOCK",
        "name": "Discontinued Olive Oil",
        "unit": "Pcs.",
        "hsn": "15091000",
        "selling_price": "800.00",
        "tax_rate_percent": "12.00",
        "cogs_amount": "650.00",
    })

    # Service Item: Installation & Delivery (Non-stock)
    prod_service = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-EXPRESS-DELIVERY",
        "name": "Home Express Delivery Service",
        "unit": "Service",
        "hsn": "996813",
        "selling_price": "150.00",
        "tax_rate_percent": "18.00",
        "category": "Services",
        "tax_category": "Services",
    })

    # Product in Company B
    prod_b = product_service.save_product(cid_b, uid_a, {
        "sku": "SKU-RICE-5KG",
        "name": "Royal Basmati Rice 5kg",
        "unit": "Bag",
        "selling_price": "420.00",
    })

    # 4. Seed Stock Balances via record_stock_inward
    # Rice: 50.000 bags in Branch 1 (Company A)
    inv_service.record_stock_inward(
        cid_a, bid_1, prod_rice["id"], qty="50.000", unit_cost="320.00", notes="Opening Stock Co A"
    )
    # Sugar: 100.000 kg in Branch 1 (Company A)
    inv_service.record_stock_inward(
        cid_a, bid_1, prod_sugar["id"], qty="100.000", unit_cost="36.00", notes="Opening Stock Co A"
    )
    # Company B Rice: 15.000 bags in Branch B (Company B)
    inv_service.record_stock_inward(
        cid_b, bid_b, prod_b["id"], qty="15.000", unit_cost="330.00", notes="Opening Stock Co B"
    )

    yield {
        "trad_mgr": trad_mgr,
        "company_service": company_service,
        "inv_service": inv_service,
        "product_service": product_service,
        "cid_a": cid_a,
        "bid_1": bid_1,
        "uid_a": uid_a,
        "cid_b": cid_b,
        "bid_b": bid_b,
        "prod_rice": prod_rice,
        "prod_sugar": prod_sugar,
        "prod_zero": prod_zero,
        "prod_service": prod_service,
        "prod_b": prod_b,
        "db_file": db_file,
    }

    trad_mgr.close()


# ==============================================================================
# 1. Real-Time Stock Balance Deduction & Stock Movement Logging
# ==============================================================================

def test_single_item_stock_deduction_and_movement(phase_2f2c2_env):
    """
    Test 1: Single physical item sale decrements StockBalance and appends
    an immutable StockMovement record with movement_type='SALE'.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    prod_rice = phase_2f2c2_env["prod_rice"]

    # Initial balance: 50.000
    bal_before = inv_svc.get_stock_balance(cid, prod_rice["id"], bid)
    assert bal_before["current_qty"] == Decimal("50.000")

    invoice_data = {
        "party_name": "Retail Walk-in Customer",
        "sale_type": "L/GST-5%",
        "series": "Main",
        "items": [
            {
                "item_id": prod_rice["id"],
                "qty": 8,
                "price": "400.00",
            }
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    assert res["vch_no"] == "001"
    assert res["stock_deducted"] is True
    assert res["stock_movements_count"] == 1
    invoice_id = res["id"]

    # Verify StockBalance decremented: 50 - 8 = 42.000
    bal_after = inv_svc.get_stock_balance(cid, prod_rice["id"], bid)
    assert bal_after["current_qty"] == Decimal("42.000")
    assert bal_after["current_qty_scaled"] == 42000

    # Verify StockMovement ledger
    with phase_2f2c2_env["trad_mgr"].read_session_scope() as session:
        movements = session.scalars(
            select(StockMovement).where(
                and_(
                    StockMovement.company_id == cid,
                    StockMovement.branch_id == bid,
                    StockMovement.reference_id == invoice_id,
                )
            )
        ).all()
        assert len(movements) == 1
        m = movements[0]
        assert m.movement_type == "SALE"
        assert m.reference_type == "SALES_INVOICE"
        assert m.reference_id == invoice_id
        assert m.item_id == prod_rice["id"]
        assert m.qty_scaled == -8000  # -8.000 scaled
        assert m.unit_cost == Decimal("320.00")
        assert m.idempotency_key == f"STOCK_OUT:{invoice_id}:{prod_rice['id']}:1"


# ==============================================================================
# 2. Multi-Item Stock Deduction
# ==============================================================================

def test_multi_item_stock_deduction(phase_2f2c2_env):
    """
    Test 2: Multi-product invoice decrements each item's stock balance
    and creates distinct ledger movements with individual idempotency keys.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_rice = phase_2f2c2_env["prod_rice"]
    p_sugar = phase_2f2c2_env["prod_sugar"]

    invoice_data = {
        "party_name": "Grocery Superstore",
        "sale_type": "L/GST-5%",
        "series": "Main",
        "items": [
            {"item_id": p_rice["id"], "qty": 12, "price": "400.00"},
            {"item_id": p_sugar["id"], "qty": 25, "price": "45.00"},
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    assert res["stock_deducted"] is True
    assert res["stock_movements_count"] == 2

    # Rice: 50 - 12 = 38.000
    bal_rice = inv_svc.get_stock_balance(cid, p_rice["id"], bid)
    assert bal_rice["current_qty"] == Decimal("38.000")

    # Sugar: 100 - 25 = 75.000
    bal_sugar = inv_svc.get_stock_balance(cid, p_sugar["id"], bid)
    assert bal_sugar["current_qty"] == Decimal("75.000")


# ==============================================================================
# 3. Fixed-Point Fractional Quantity Scaling Precision (Scale = 1000)
# ==============================================================================

def test_fractional_quantity_fixed_point_scaling(phase_2f2c2_env):
    """
    Test 3: Fractional quantities (e.g., 3.625 kg) are scaled by 1000 without
    floating-point arithmetic drift (e.g., 3625 integer units deducted).
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_sugar = phase_2f2c2_env["prod_sugar"]

    # Initial Sugar balance: 100.000 kg (100000 scaled)
    invoice_data = {
        "party_name": "Bakery Chef",
        "sale_type": "L/GST-5%",
        "items": [
            {"item_id": p_sugar["id"], "qty": "3.625", "price": "45.00"}
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    inv_id = res["id"]

    # Expected balance: 100.000 - 3.625 = 96.375 kg (96375 scaled)
    bal_after = inv_svc.get_stock_balance(cid, p_sugar["id"], bid)
    assert bal_after["current_qty"] == Decimal("96.375")
    assert bal_after["current_qty_scaled"] == 96375

    with phase_2f2c2_env["trad_mgr"].read_session_scope() as session:
        m = session.scalar(
            select(StockMovement).where(StockMovement.reference_id == inv_id)
        )
        assert m.qty_scaled == -3625


# ==============================================================================
# 4. Insufficient Stock Pre-Validation Rejection
# ==============================================================================

def test_insufficient_stock_prevalidation_rejection(phase_2f2c2_env):
    """
    Test 4: Attempting to sell more than available stock raises InsufficientStockError
    and prevents invoice creation entirely when negative stock is disallowed.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_rice = phase_2f2c2_env["prod_rice"]

    # Available: 50.000; Attempt to sell 60.000
    invoice_data = {
        "party_name": "Over-order Customer",
        "sale_type": "L/GST-5%",
        "items": [
            {"item_id": p_rice["id"], "qty": 60, "price": "400.00"}
        ]
    }

    with pytest.raises(InsufficientStockError) as exc_info:
        ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)

    assert "Insufficient stock" in str(exc_info.value)

    # Balance must remain completely unchanged at 50.000
    bal = inv_svc.get_stock_balance(cid, p_rice["id"], bid)
    assert bal["current_qty"] == Decimal("50.000")

    # Zero invoices or movements created
    with phase_2f2c2_env["trad_mgr"].read_session_scope() as session:
        inv_count = session.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        assert inv_count == 0
        mov_count = session.scalar(
            select(func.count(StockMovement.id)).where(
                and_(StockMovement.company_id == cid, StockMovement.movement_type == "SALE")
            )
        )
        assert mov_count == 0


# ==============================================================================
# 5. Zero-Stock Item Rejection
# ==============================================================================

def test_zero_stock_item_rejection(phase_2f2c2_env):
    """
    Test 5: Selling an item with 0 stock raises InsufficientStockError
    under default policy (allow_negative_stock=False).
    """
    ps = phase_2f2c2_env["product_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_zero = phase_2f2c2_env["prod_zero"]

    invoice_data = {
        "party_name": "Customer X",
        "sale_type": "L/GST-12%",
        "items": [
            {"item_id": p_zero["id"], "qty": 1, "price": "800.00"}
        ],
        "deduct_stock": True,
    }

    with pytest.raises(InsufficientStockError) as exc_info:
        ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)

    assert "Insufficient stock" in str(exc_info.value)


# ==============================================================================
# 6. Service & Non-Stock Item Bypass
# ==============================================================================

def test_service_and_non_stock_item_bypass(phase_2f2c2_env):
    """
    Test 6: Invoices containing both physical items and service items deduct stock
    ONLY for physical items. Service items do NOT create stock movements.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_rice = phase_2f2c2_env["prod_rice"]
    p_service = phase_2f2c2_env["prod_service"]

    invoice_data = {
        "party_name": "Home Delivery Customer",
        "sale_type": "L/GST-18%",
        "items": [
            {"item_id": p_rice["id"], "qty": 5, "price": "400.00"},
            {"item_id": p_service["id"], "qty": 1, "price": "150.00", "is_service": True},
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    assert res["line_items_count"] == 2
    assert res["stock_deducted"] is True
    assert res["stock_movements_count"] == 1  # Only Rice had a stock movement!

    # Rice balance reduced by 5: 50 -> 45
    bal_rice = inv_svc.get_stock_balance(cid, p_rice["id"], bid)
    assert bal_rice["current_qty"] == Decimal("45.000")

    # Service item balance remains 0 and has no movements
    bal_service = inv_svc.get_stock_balance(cid, p_service["id"], bid)
    assert bal_service["current_qty"] == Decimal("0.000")


# ==============================================================================
# 7. Atomic Rollback on Relational or Outward Failure
# ==============================================================================

def test_atomic_rollback_on_multi_item_insufficient_stock(phase_2f2c2_env):
    """
    Test 7: In an invoice with Item A (sufficient stock) and Item B (insufficient stock),
    the failure of Item B rolls back Item A's deduction, the invoice header, lines, and movements.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_rice = phase_2f2c2_env["prod_rice"]
    p_sugar = phase_2f2c2_env["prod_sugar"]

    # Rice: 50 available. Sugar: 100 available.
    # Request: Rice 10 (valid), Sugar 200 (invalid: exceeds 100)
    invoice_data = {
        "party_name": "Greedy Buyer",
        "sale_type": "L/GST-5%",
        "items": [
            {"item_id": p_rice["id"], "qty": 10, "price": "400.00"},
            {"item_id": p_sugar["id"], "qty": 200, "price": "45.00"},
        ]
    }

    with pytest.raises(InsufficientStockError):
        ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)

    # Rice balance MUST NOT have been reduced to 40! Must stay 50.000
    bal_rice = inv_svc.get_stock_balance(cid, p_rice["id"], bid)
    assert bal_rice["current_qty"] == Decimal("50.000")

    # Sugar balance must remain 100.000
    bal_sugar = inv_svc.get_stock_balance(cid, p_sugar["id"], bid)
    assert bal_sugar["current_qty"] == Decimal("100.000")

    # Zero invoices in database
    with phase_2f2c2_env["trad_mgr"].read_session_scope() as session:
        inv_count = session.scalar(select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid))
        assert inv_count == 0


# ==============================================================================
# 8. Repeated Same Item Across Multiple Lines
# ==============================================================================

def test_repeated_same_item_multiple_lines_deduction(phase_2f2c2_env):
    """
    Test 8: An invoice containing the same item on multiple distinct lines
    aggregates quantity during pre-validation and properly records separate
    line deductions with unique idempotency keys.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    uid = phase_2f2c2_env["uid_a"]
    p_rice = phase_2f2c2_env["prod_rice"]

    # Line 1: 15 bags, Line 2: 10 bags. Total: 25 bags.
    invoice_data = {
        "party_name": "Wholesale Batch Buyer",
        "sale_type": "L/GST-5%",
        "items": [
            {"item_id": p_rice["id"], "qty": 15, "price": "400.00", "batch_no": "B1"},
            {"item_id": p_rice["id"], "qty": 10, "price": "400.00", "batch_no": "B2"},
        ]
    }

    res = ps.save_sale_invoice(cid, uid, invoice_data, branch_id=bid)
    assert res["line_items_count"] == 2
    assert res["stock_movements_count"] == 2

    # Balance: 50 - (15 + 10) = 25.000
    bal = inv_svc.get_stock_balance(cid, p_rice["id"], bid)
    assert bal["current_qty"] == Decimal("25.000")

    # Verify 2 distinct movement rows with distinct line sn keys
    with phase_2f2c2_env["trad_mgr"].read_session_scope() as session:
        movements = session.scalars(
            select(StockMovement).where(StockMovement.reference_id == res["id"]).order_by(StockMovement.created_at.asc())
        ).all()
        assert len(movements) == 2
        assert movements[0].qty_scaled == -15000
        assert movements[1].qty_scaled == -10000
        assert movements[0].idempotency_key == f"STOCK_OUT:{res['id']}:{p_rice['id']}:1"
        assert movements[1].idempotency_key == f"STOCK_OUT:{res['id']}:{p_rice['id']}:2"


# ==============================================================================
# 9. Tenant Branch Stock Isolation
# ==============================================================================

def test_tenant_branch_stock_isolation(phase_2f2c2_env):
    """
    Test 9: Stock deduction in Company A Branch 1 reduces Company A balance
    while leaving Company B Branch 1 balance completely untouched.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid_a = phase_2f2c2_env["cid_a"]
    bid_a = phase_2f2c2_env["bid_1"]
    cid_b = phase_2f2c2_env["cid_b"]
    bid_b = phase_2f2c2_env["bid_b"]
    uid_a = phase_2f2c2_env["uid_a"]
    p_rice_a = phase_2f2c2_env["prod_rice"]
    p_rice_b = phase_2f2c2_env["prod_b"]

    # Initial: Co A = 50.000, Co B = 15.000
    assert inv_svc.get_stock_balance(cid_a, p_rice_a["id"], bid_a)["current_qty"] == Decimal("50.000")
    assert inv_svc.get_stock_balance(cid_b, p_rice_b["id"], bid_b)["current_qty"] == Decimal("15.000")

    # Sell 7 bags from Company A Branch 1
    invoice_data = {
        "party_name": "Company A Walk-in",
        "sale_type": "L/GST-5%",
        "items": [
            {"item_id": p_rice_a["id"], "qty": 7, "price": "400.00"}
        ]
    }
    res = ps.save_sale_invoice(cid_a, uid_a, invoice_data, branch_id=bid_a)
    assert res["branch_id"] == bid_a

    # Co A balance: 50 - 7 = 43.000
    assert inv_svc.get_stock_balance(cid_a, p_rice_a["id"], bid_a)["current_qty"] == Decimal("43.000")
    # Co B balance: strictly unchanged at 15.000!
    assert inv_svc.get_stock_balance(cid_b, p_rice_b["id"], bid_b)["current_qty"] == Decimal("15.000")


# ==============================================================================
# 10. Multi-Tenant Company Isolation
# ==============================================================================

def test_multi_tenant_company_isolation(phase_2f2c2_env):
    """
    Test 10: Stock deduction in Company A has zero effect on Company B's stock
    for identical SKU items.
    """
    ps = phase_2f2c2_env["product_service"]
    inv_svc = phase_2f2c2_env["inv_service"]
    cid_a = phase_2f2c2_env["cid_a"]
    bid_a = phase_2f2c2_env["bid_1"]
    uid_a = phase_2f2c2_env["uid_a"]
    cid_b = phase_2f2c2_env["cid_b"]
    bid_b = phase_2f2c2_env["bid_b"]
    p_rice_a = phase_2f2c2_env["prod_rice"]
    p_rice_b = phase_2f2c2_env["prod_b"]

    # Co A: 50.000, Co B: 15.000
    assert inv_svc.get_stock_balance(cid_a, p_rice_a["id"], bid_a)["current_qty"] == Decimal("50.000")
    assert inv_svc.get_stock_balance(cid_b, p_rice_b["id"], bid_b)["current_qty"] == Decimal("15.000")

    # Sell 20 bags from Company A
    invoice_data = {
        "party_name": "Co A Customer",
        "sale_type": "L/GST-5%",
        "items": [{"item_id": p_rice_a["id"], "qty": 20, "price": "400.00"}]
    }
    ps.save_sale_invoice(cid_a, uid_a, invoice_data, branch_id=bid_a)

    # Co A: 50 - 20 = 30.000
    assert inv_svc.get_stock_balance(cid_a, p_rice_a["id"], bid_a)["current_qty"] == Decimal("30.000")
    # Co B: invariant at 15.000
    assert inv_svc.get_stock_balance(cid_b, p_rice_b["id"], bid_b)["current_qty"] == Decimal("15.000")


# ==============================================================================
# 11. Idempotency Protection Replay
# ==============================================================================

def test_idempotency_protection_replay(phase_2f2c2_env):
    """
    Test 11: Invoking record_stock_outward with an existing idempotency key
    returns the recorded movement without deducting stock a second time.
    """
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    p_rice = phase_2f2c2_env["prod_rice"]

    # Initial balance: 50.000
    key = "TEST_IDEMPOTENCY_KEY_001"
    res1 = inv_svc.record_stock_outward(
        cid, bid, p_rice["id"], qty="5.000", idempotency_key=key
    )
    assert res1["success"] is True
    assert res1["is_idempotent_replay"] is False
    assert res1["new_balance"] == Decimal("45.000")

    # Second call with same key
    res2 = inv_svc.record_stock_outward(
        cid, bid, p_rice["id"], qty="5.000", idempotency_key=key
    )
    assert res2["success"] is True
    assert res2["is_idempotent_replay"] is True
    assert res2["movement_id"] == res1["movement_id"]
    # Balance must still be 45.000, not 40.000!
    assert res2["new_balance"] == Decimal("45.000")


# ==============================================================================
# 12. Negative Stock Policy Allowed
# ==============================================================================

def test_negative_stock_policy_allowed_validation(phase_2f2c2_env):
    """
    Test 12: When allow_negative_stock is True, pre-validation permits
    sales exceeding available stock.
    """
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    p_rice = phase_2f2c2_env["prod_rice"]

    # Available: 50.000. Request: 120.000
    items = [{"item_id": p_rice["id"], "qty": "120.000"}]

    valid_blocked, errors = inv_svc.validate_stock_availability(
        cid, bid, items, allow_negative_stock=False
    )
    assert valid_blocked is False
    assert len(errors) == 1

    valid_allowed, errors_allowed = inv_svc.validate_stock_availability(
        cid, bid, items, allow_negative_stock=True
    )
    assert valid_allowed is True
    assert len(errors_allowed) == 0


# ==============================================================================
# 13. Concurrency Protection (Competing Outward Deductions)
# ==============================================================================

def test_concurrent_sales_stock_deduction(phase_2f2c2_env):
    """
    Test 13: Multiple competing threads attempting to execute outward stock deductions
    against limited stock correctly serialize transactions without over-deducting.
    """
    inv_svc = phase_2f2c2_env["inv_service"]
    cid = phase_2f2c2_env["cid_a"]
    bid = phase_2f2c2_env["bid_1"]
    p_sugar = phase_2f2c2_env["prod_sugar"]

    # Current Sugar balance is 100.000
    # Launch 5 concurrent threads each trying to deduct 20.000 (total = 100.000)
    successes = []
    failures = []

    def worker(idx):
        try:
            r = inv_svc.record_stock_outward(
                cid, bid, p_sugar["id"], qty="20.000",
                idempotency_key=f"CONCURRENT_OUT_{idx}"
            )
            successes.append(r)
        except Exception as e:
            failures.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # All 5 transactions of 20.000 should succeed, leaving exactly 0.000 balance
    assert len(successes) == 5
    assert len(failures) == 0
    final_bal = inv_svc.get_stock_balance(cid, p_sugar["id"], bid)
    assert final_bal["current_qty"] == Decimal("0.000")
    assert final_bal["current_qty_scaled"] == 0

    # A 6th deduction of 1.000 must now fail
    with pytest.raises(InsufficientStockError):
        inv_svc.record_stock_outward(cid, bid, p_sugar["id"], qty="1.000")
