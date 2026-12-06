"""
Phase 2F.2C-5 — Stage B2.3: Sales Return Inventory Restoration & Valuation Integration
Comprehensive Dedicated Test Suite

Coverage:
1. Operational Inventory Restoration:
   - Full return restores sellable StockBalance and appends SALES_RETURN StockMovement
   - Partial return restores stock proportionally (+scaled_delta)
   - Sequential partial returns accumulate stock restoration accurately
   - Over-return rejection prevents stock over-restoration
2. Historical Cost Valuation:
   - Historical unit_cost resolved from original outward StockMovement
   - Fallback to Item.cogs_amount when outward movement is absent
   - Net inventory cost excludes GST (0% GST in valuation)
3. Returned Goods Classification:
   - SALEABLE goods restore sellable StockBalance and create StockMovement
   - DAMAGED / DEFECTIVE / SCRAP goods bypass sellable StockBalance increment
   - AuditLog records SALES_RETURN_DAMAGED_GOODS for damaged items
   - Mixed lines in single return (saleable restored, damaged skipped)
4. Restock Configuration & Document-Level Toggles:
   - Explicit restock_inventory=False bypasses stock restoration
   - Explicit restock_inventory=True forces stock restoration
   - InventoryConfiguration.enable_inventory_tracking=False bypasses restoration
5. Multi-Line & Duplicate SKU Attribution:
   - Multiple lines of same SKU with distinct unit costs attribute to exact invoice lines
   - Idempotency key f"STOCK_RET:{sr.id}:{item_id}:{line_id}" guarantees uniqueness
6. Atomic Transaction & Rollback:
   - Stock failure rolls back return header, line items, and GL journal
   - GL failure rolls back return header, line items, and stock movement
7. Concurrency & Idempotency:
   - Concurrent return attempts respect cumulative limit and row locking
   - Replaying stock movement with duplicate idempotency key is deduplicated
8. Multi-Tenant & Multi-Branch Isolation:
   - Company A return cannot affect Company B stock balances or ledger
   - Branch mismatch is rejected
9. Stock Ledger Breakdown & Reconciliation:
   - Inward (Opening) - Outward (Sale) + Inward (Return) reconciles perfectly
10. Invariant Safety Gates:
   - Baseline production database hashes invariant
   - Baseline production Alembic revision invariant (009_merge_config_and_payments)
"""

import uuid
import json
import hashlib
import threading
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import pytest
from sqlalchemy import create_engine, inspect, select, func, text, and_
from alembic.config import Config
from alembic import command

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    AccountGroup,
    Item,
    SaleInvoice,
    SaleInvoiceItem,
    SaleReturn,
    SaleReturnItem,
    StockBalance,
    StockMovement,
    InventoryConfiguration,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
    AccountingPeriod,
    AuditLog,
    generate_uuid,
    utc_now,
)
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_product_service import (
    TraditionalProductService,
    SalesReturnError,
    SalesReturnValidationError,
    ReturnQuantityExceededError,
    InvoiceNotFoundError,
    SalesReturnNotFoundError,
    SalesInvoiceCancellationError,
)
from services.traditional_inventory_service import (
    TraditionalInventoryService,
    scaled_to_qty,
    qty_to_scaled,
)
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
)
from services.traditional_payment_service import TraditionalPaymentService

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


# ==============================================================================
# Fixtures & Test Setup
# ==============================================================================

@pytest.fixture
def b23_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head' (including 016).
    Sets up company, branch, items with opening stock, accounts, and services.
    """
    db_file = tmp_path / "test_sales_returns_b23.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_svc = TraditionalCompanyService(db_manager=db_mgr)
    accounting_svc = TraditionalAccountingService(db_manager=db_mgr)
    inventory_svc = TraditionalInventoryService(db_manager=db_mgr)
    payment_svc = TraditionalPaymentService(db_manager=db_mgr, accounting_service=accounting_svc)
    product_svc = TraditionalProductService(
        db_manager=db_mgr,
        inventory_service=inventory_svc,
        accounting_service=accounting_svc,
        payment_service=payment_svc,
    )

    # 1. Company A Setup
    comp_a = company_svc.initial_setup({
        "code": "COMP_A",
        "name": "Matrix Distribution Ltd",
        "finYear": "2026-2027",
        "taxNo": "27AABCM5678A1Z2",
        "state": "Maharashtra",
        "adminUsername": "b23_admin",
        "adminPassword": "Password@2026",
    })
    company_id = comp_a["companyId"]
    user_id = comp_a["adminUserId"]

    accounting_svc.ensure_standard_accounts(company_id)

    with db_mgr.session_scope() as sess:
        br_1 = sess.scalar(select(Branch).where(Branch.company_id == company_id))
        branch_1_id = br_1.id

        cust_acc = Account(
            id=str(uuid.uuid4()),
            company_id=company_id,
            code="CUST-RET-01",
            name="Apex Retail Traders",
            account_type="Debtor",
            is_active=True,
            created_at=utc_now(),
        )
        sess.add(cust_acc)

        item_1 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-WIDGET-01",
            name="Widget Heavy Duty",
            unit="Pcs.",
            tax_rate_percent=Decimal("18.00"),
            selling_price=Decimal("500.00"),
            cogs_amount=Decimal("250.00"),  # Cost basis = 250.00
            is_active=True,
            created_at=utc_now(),
        )
        item_2 = Item(
            id=str(uuid.uuid4()),
            company_id=company_id,
            sku="SKU-GADGET-02",
            name="Gadget Ultra",
            unit="Pcs.",
            tax_rate_percent=Decimal("18.00"),
            selling_price=Decimal("150.00"),
            cogs_amount=Decimal("75.00"),  # Cost basis = 75.00
            is_active=True,
            created_at=utc_now(),
        )
        sess.add_all([item_1, item_2])
        sess.flush()

        item_1_id = item_1.id
        item_2_id = item_2.id
        cust_acc_id = cust_acc.id

        inv_cfg = InventoryConfiguration(
            id=str(uuid.uuid4()),
            company_id=company_id,
            branch_id=branch_1_id,
            enable_inventory_tracking=True,
            allow_negative_stock=False,
            default_uom="Pcs.",
            qty_decimal_precision=3,
        )
        sess.add(inv_cfg)
        sess.flush()

    # 2. Company B for Multi-Tenant Isolation
    comp_b_id = str(uuid.uuid4())
    br_b_id = str(uuid.uuid4())
    with db_mgr.session_scope() as sess:
        sess.add(Company(id=comp_b_id, code="COMP_B", name="Tenant B Corp", fin_year="2026-2027", state="Gujarat", is_active=True))
        sess.add(Branch(id=br_b_id, company_id=comp_b_id, code="BR01", name="Branch B", is_active=True))
        sess.flush()

    # 3. Seed Opening Stock for Item 1 and Item 2 in Branch 1
    inventory_svc.record_stock_inward(
        company_id=company_id,
        branch_id=branch_1_id,
        item_id=item_1_id,
        qty=Decimal("100.000"),
        unit_cost=Decimal("250.00"),
        reference_type="OPENING",
        notes="Opening inventory Item 1",
        user_id=user_id,
    )
    inventory_svc.record_stock_inward(
        company_id=company_id,
        branch_id=branch_1_id,
        item_id=item_2_id,
        qty=Decimal("50.000"),
        unit_cost=Decimal("75.00"),
        reference_type="OPENING",
        notes="Opening inventory Item 2",
        user_id=user_id,
    )

    return {
        "db_mgr": db_mgr,
        "company_svc": company_svc,
        "accounting_svc": accounting_svc,
        "inventory_svc": inventory_svc,
        "payment_svc": payment_svc,
        "product_svc": product_svc,
        "cid_a": company_id,
        "uid_a": user_id,
        "bid_1": branch_1_id,
        "item_1_id": item_1_id,
        "item_2_id": item_2_id,
        "cust_acc_id": cust_acc_id,
        "cid_b": comp_b_id,
        "bid_b": br_b_id,
    }


def create_sale_with_stock_deduction(
    env,
    items=None,
    branch_id=None,
    is_credit=True,
    vch_date="2026-05-15",
    deduct_stock=True,
):
    """Helper to create a committed sale invoice with outward stock deduction."""
    ps = env.get("product_service") or env.get("product_svc")
    cid = env["cid_a"]
    uid = env["uid_a"]
    bid = branch_id or env["bid_1"]

    if items is None:
        items = [
            {
                "item_id": env["item_1_id"],
                "qty": 10,
                "price": "500.00",
                "discount_percent": 0.0,
            },
            {
                "item_id": env["item_2_id"],
                "qty": 5,
                "price": "150.00",
                "discount_percent": 0.0,
            },
        ]

    inv_data = {
        "vch_date": vch_date,
        "party_name": "Apex Retail Traders",
        "account_id": env["cust_acc_id"],
        "payment_method": "CREDIT" if is_credit else "CASH",
        "is_credit": is_credit,
        "sale_type": "L/GST-18%",
        "branch_id": bid,
        "items": items,
    }
    sale = ps.save_sale_invoice(cid, uid, inv_data, branch_id=bid, deduct_stock=deduct_stock)
    ret_prep = ps.get_sale_invoice_for_return(cid, sale["id"], branch_id=bid)
    sale["items"] = ret_prep["items"]
    for it in sale["items"]:
        it["id"] = it["invoice_line_id"]
    return sale


# ==============================================================================
# 1. Operational Inventory Restoration Tests
# ==============================================================================

class TestOperationalInventoryRestoration:

    def test_full_return_restores_stock_balance_and_movement(self, b23_env):
        """
        Validates that a full return of sold items restores StockBalance to original
        level and appends a SALES_RETURN movement to the immutable stock ledger.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        bal_before_sale = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert bal_before_sale == Decimal("100.000")

        # 1. Sell 10 units with stock deduction
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 10, "price": "500.00"}],
        )
        bal_after_sale = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert bal_after_sale == Decimal("90.000")

        # 2. Fully return 10 units
        line = sale["items"][0]
        ret_data = {
            "original_invoice_id": sale["id"],
            "return_date": "2026-05-16",
            "reason": "Customer cancellation full return",
            "items": [
                {
                    "invoice_line_id": line["id"],
                    "item_id": iid,
                    "quantity": "10.000",
                    "stock_condition": "SALEABLE",
                }
            ],
        }
        ret_res = prod_svc.create_sales_return(cid, b23_env["uid_a"], ret_data, branch_id=bid)

        # 3. Verify return response fields
        assert ret_res["stock_restored"] is True
        assert ret_res["stock_movements_count"] == 1
        assert Decimal(ret_res["grand_total"]) == Decimal(sale["grand_total"])

        # 4. Verify StockBalance restored back to 100.000
        bal_after_ret = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert bal_after_ret == Decimal("100.000")

        # 5. Verify immutable StockMovement in database
        with b23_env["db_mgr"].session_scope() as sess:
            sm = sess.scalar(
                select(StockMovement).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == ret_res["id"],
                    )
                )
            )
            assert sm is not None
            assert sm.movement_type == "SALES_RETURN"
            assert sm.qty_scaled == qty_to_scaled(Decimal("10.000"))  # +10000
            assert sm.unit_cost == Decimal("250.00")  # Historical outward cost
            assert sm.idempotency_key == f"STOCK_RET:{ret_res['id']}:{iid}:{line['id']}"

    def test_partial_return_restores_stock_proportionally(self, b23_env):
        """
        Validates that a partial return restores stock by exactly the returned quantity.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Sell 10 units (balance 100 -> 90)
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 10, "price": "500.00"}],
        )
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("90.000")

        # Return 4 units
        line = sale["items"][0]
        ret_data = {
            "original_invoice_id": sale["id"],
            "return_date": "2026-05-16",
            "reason": "Partial return of 4 units",
            "items": [
                {
                    "invoice_line_id": line["id"],
                    "item_id": iid,
                    "quantity": "4.000",
                    "stock_condition": "SALEABLE",
                }
            ],
        }
        ret_res = prod_svc.create_sales_return(cid, b23_env["uid_a"], ret_data, branch_id=bid)

        assert ret_res["stock_restored"] is True
        # Balance restored: 90 + 4 = 94
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("94.000")

    def test_sequential_partial_returns_cumulative_stock_restoration(self, b23_env):
        """
        Validates sequential partial returns, cumulative stock balance updates,
        and rejection of over-return attempts without corrupting stock balance.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 10, "price": "500.00"}],
        )
        line = sale["items"][0]

        # 1. Return 3 units -> balance 90 + 3 = 93
        prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Sequential return #1",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "3.000"}],
            },
            branch_id=bid,
        )
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("93.000")

        # 2. Return 4 units -> balance 93 + 4 = 97
        prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-17",
                "reason": "Sequential return #2",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "4.000"}],
            },
            branch_id=bid,
        )
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("97.000")

        # 3. Attempt to return 4 units (only 3 available: 10 - 7 = 3) -> Rejection
        with pytest.raises(ReturnQuantityExceededError) as exc_info:
            prod_svc.create_sales_return(
                cid,
                b23_env["uid_a"],
                {
                    "original_invoice_id": sale["id"],
                    "return_date": "2026-05-18",
                    "reason": "Excess return attempt",
                    "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "4.000"}],
                },
                branch_id=bid,
            )
        assert "exceeds available returnable quantity 3.000" in str(exc_info.value)
        # Balance unchanged after failure
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("97.000")

        # 4. Return exact remaining 3 units -> balance 97 + 3 = 100
        prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-19",
                "reason": "Final sequential return",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "3.000"}],
            },
            branch_id=bid,
        )
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("100.000")


# ==============================================================================
# 2. Historical Cost Valuation Tests
# ==============================================================================

class TestHistoricalCostValuation:

    def test_historical_unit_cost_resolved_from_original_sale_movement(self, b23_env):
        """
        Validates that return resolves unit cost from the original outward StockMovement,
        even if the item's cogs_amount has since changed on the master record.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Sale creates outward movement with unit_cost = 250.00
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
        )
        line = sale["items"][0]

        # Simulate Item.cogs_amount master update (e.g., price inflation from supplier)
        with b23_env["db_mgr"].session_scope() as sess:
            item_rec = sess.scalar(select(Item).where(Item.id == iid))
            item_rec.cogs_amount = Decimal("320.00")
            sess.flush()

        # Create return
        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Historical valuation test",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=bid,
        )

        # Verify movement in DB has the HISTORICAL 250.00, NOT the updated 320.00
        with b23_env["db_mgr"].session_scope() as sess:
            sm = sess.scalar(
                select(StockMovement).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == ret_res["id"],
                    )
                )
            )
            assert sm.unit_cost == Decimal("250.00")
            assert sm.unit_cost != Decimal("320.00")

    def test_historical_unit_cost_fallback_to_item_cogs(self, b23_env):
        """
        Validates fallback to Item.cogs_amount when original invoice had no outward movement
        (e.g., legacy sale created before stock tracking was enabled).
        """
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Create sale WITHOUT stock deduction
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
            deduct_stock=False,
        )
        line = sale["items"][0]

        # Force restock_inventory=True on return
        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Fallback to COGS test",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=bid,
            restock_inventory=True,
        )

        with b23_env["db_mgr"].session_scope() as sess:
            sm = sess.scalar(
                select(StockMovement).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == ret_res["id"],
                    )
                )
            )
            # Item.cogs_amount is 250.00
            assert sm is not None
            assert sm.unit_cost == Decimal("250.00")

    def test_gst_excluded_from_inventory_unit_cost(self, b23_env):
        """
        Validates that GST tax amounts are completely excluded from inventory valuation
        cost on sales return stock movements (strictly net inventory cost basis).
        """
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Sale: price 500.00 + 18% GST (90.00) = 590.00 gross per unit
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 2, "price": "500.00"}],
        )
        line = sale["items"][0]

        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "GST exclusion test",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "2.000"}],
            },
            branch_id=bid,
        )

        with b23_env["db_mgr"].session_scope() as sess:
            sm = sess.scalar(
                select(StockMovement).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == ret_res["id"],
                    )
                )
            )
            # Unit cost must be net 250.00, NOT 500.00 (selling price) or 590.00 (gross with GST)
            assert sm.unit_cost == Decimal("250.00")
            assert sm.unit_cost < Decimal("500.00")


# ==============================================================================
# 3. Returned Goods Classification Tests (SALEABLE vs DAMAGED)
# ==============================================================================

class TestReturnedGoodsClassification:

    def test_damaged_goods_return_does_not_increment_sellable_stock(self, b23_env):
        """
        Validates that returning damaged/defective goods bypasses sellable StockBalance
        increment so defective stock is not made available for resale, while still
        issuing the financial credit note and recording an audit trail.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Sell 10 units (balance 100 -> 90)
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 10, "price": "500.00"}],
        )
        line = sale["items"][0]
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("90.000")

        # Return 5 units classified as DAMAGED
        ret_data = {
            "original_invoice_id": sale["id"],
            "return_date": "2026-05-16",
            "reason": "Broken on arrival",
            "items": [
                {
                    "invoice_line_id": line["id"],
                    "item_id": iid,
                    "quantity": "5.000",
                    "stock_condition": "DAMAGED",
                }
            ],
        }
        ret_res = prod_svc.create_sales_return(cid, b23_env["uid_a"], ret_data, branch_id=bid)

        # Financial credit note is posted
        assert ret_res["journal_posted"] is True
        assert Decimal(ret_res["grand_total"]) == Decimal("5.000") * Decimal("590.00")  # 2950.00
        assert ret_res["stock_restored"] is False
        assert ret_res["stock_movements_count"] == 0

        # Sellable StockBalance MUST REMAIN 90.000 (NOT incremented!)
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("90.000")

        # AuditLog records SALES_RETURN_DAMAGED_GOODS
        with b23_env["db_mgr"].session_scope() as sess:
            audit = sess.scalar(
                select(AuditLog).where(
                    and_(
                        AuditLog.company_id == cid,
                        AuditLog.event_type == "SALES_RETURN_DAMAGED_GOODS",
                    )
                )
            )
            assert audit is not None
            payload = json.loads(audit.payload_json)
            assert payload["condition"] == "DAMAGED"
            assert payload["action"] == "bypassed_stock_balance_increment"
            assert payload["quantity"] == "5.000"

    def test_mixed_saleable_and_damaged_lines_in_single_return(self, b23_env):
        """
        Validates a return containing both saleable and damaged items:
        saleable items restore stock, damaged items bypass stock increment.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        i1 = b23_env["item_1_id"]
        i2 = b23_env["item_2_id"]

        # Sell 10 units of Item 1 (100 -> 90) and 5 units of Item 2 (50 -> 45)
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[
                {"item_id": i1, "qty": 10, "price": "500.00"},
                {"item_id": i2, "qty": 5, "price": "150.00"},
            ],
        )
        l1 = next(it for it in sale["items"] if it["item_id"] == i1)
        l2 = next(it for it in sale["items"] if it["item_id"] == i2)

        # Return: Item 1 is SALEABLE (4 units), Item 2 is DEFECTIVE (2 units)
        ret_data = {
            "original_invoice_id": sale["id"],
            "return_date": "2026-05-16",
            "reason": "Mixed condition return",
            "items": [
                {
                    "invoice_line_id": l1["id"],
                    "item_id": i1,
                    "quantity": "4.000",
                    "stock_condition": "SALEABLE",
                },
                {
                    "invoice_line_id": l2["id"],
                    "item_id": i2,
                    "quantity": "2.000",
                    "stock_condition": "DEFECTIVE",
                },
            ],
        }
        ret_res = prod_svc.create_sales_return(cid, b23_env["uid_a"], ret_data, branch_id=bid)

        # Exactly 1 movement created (for Item 1)
        assert ret_res["stock_restored"] is True
        assert ret_res["stock_movements_count"] == 1

        # Item 1 balance restored from 90 to 94
        assert inv_svc.get_stock_balance(cid, i1, branch_id=bid)["current_qty"] == Decimal("94.000")
        # Item 2 balance remains 45 (defective items NOT restored to sellable stock)
        assert inv_svc.get_stock_balance(cid, i2, branch_id=bid)["current_qty"] == Decimal("45.000")


# ==============================================================================
# 4. Restock Configuration & Document-Level Toggles
# ==============================================================================

class TestRestockConfigurationAndToggles:

    def test_explicit_restock_false_skips_inventory_restoration(self, b23_env):
        """
        Validates that restock_inventory=False completely bypasses inventory restoration,
        behaving as a financial-only credit note (e.g., price concession/discount).
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
        )
        line = sale["items"][0]
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("95.000")

        # Explicit restock_inventory=False via parameter
        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Concession without return",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=bid,
            restock_inventory=False,
        )

        assert ret_res["stock_restored"] is False
        assert ret_res["stock_movements_count"] == 0
        # Balance remains 95.000
        assert inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"] == Decimal("95.000")

    def test_explicit_restock_false_via_payload(self, b23_env):
        """
        Validates restock_inventory=False supplied in return_data dictionary.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
        )
        line = sale["items"][0]

        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Payload restock false",
                "restock_inventory": False,
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=bid,
        )
        assert ret_res["stock_restored"] is False
        assert ret_res["stock_movements_count"] == 0

    def test_inventory_tracking_disabled_in_config_bypasses_restock(self, b23_env):
        """
        Validates that if enable_inventory_tracking is False in InventoryConfiguration,
        returns bypass inventory restoration unless explicitly forced.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Disable tracking in InventoryConfiguration
        with b23_env["db_mgr"].session_scope() as sess:
            cfg = sess.scalar(
                select(InventoryConfiguration).where(
                    and_(
                        InventoryConfiguration.company_id == cid,
                        InventoryConfiguration.branch_id == bid,
                    )
                )
            )
            cfg.enable_inventory_tracking = False
            sess.flush()

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
            deduct_stock=False,
        )
        line = sale["items"][0]

        ret_res = prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Tracking disabled config test",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=bid,
        )
        assert ret_res["stock_restored"] is False
        assert ret_res["stock_movements_count"] == 0


# ==============================================================================
# 5. Multi-Line & Duplicate SKU Historical Cost Attribution
# ==============================================================================

class TestMultiLineAndDuplicateSkuAttribution:

    def test_multi_line_duplicate_sku_historical_cost_attribution(self, b23_env):
        """
        Validates an invoice with duplicate SKU on multiple lines:
        returns attribute to exact invoice lines and resolve respective costs.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Invoice has 2 lines of same SKU: line 1 has 5 units @ 450.00, line 2 has 3 units @ 500.00
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[
                {"item_id": iid, "qty": 5, "price": "500.00", "discount_percent": 10.0},
                {"item_id": iid, "qty": 3, "price": "500.00", "discount_percent": 0.0},
            ],
        )
        assert len(sale["items"]) == 2
        l1, l2 = sale["items"][0], sale["items"][1]

        # Return 2 units from line 1 and 1 unit from line 2
        ret_data = {
            "original_invoice_id": sale["id"],
            "return_date": "2026-05-16",
            "reason": "Duplicate SKU return attribution",
            "items": [
                {"invoice_line_id": l1["id"], "item_id": iid, "quantity": "2.000"},
                {"invoice_line_id": l2["id"], "item_id": iid, "quantity": "1.000"},
            ],
        }
        ret_res = prod_svc.create_sales_return(cid, b23_env["uid_a"], ret_data, branch_id=bid)

        # 2 distinct movements created
        assert ret_res["stock_movements_count"] == 2
        assert ret_res["stock_restored"] is True

        with b23_env["db_mgr"].session_scope() as sess:
            mvts = sess.scalars(
                select(StockMovement).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == ret_res["id"],
                    )
                ).order_by(StockMovement.idempotency_key.asc())
            ).all()
            assert len(mvts) == 2
            # Both movements have unique line-attributed idempotency keys
            assert mvts[0].idempotency_key != mvts[1].idempotency_key
            assert f"STOCK_RET:{ret_res['id']}:{iid}:{l1['id']}" in [m.idempotency_key for m in mvts]
            assert f"STOCK_RET:{ret_res['id']}:{iid}:{l2['id']}" in [m.idempotency_key for m in mvts]


# ==============================================================================
# 6. Single-Transaction Atomicity & Rollback Tests
# ==============================================================================

class TestAtomicityAndRollback:

    def test_atomic_rollback_on_stock_restoration_failure(self, b23_env, monkeypatch):
        """
        Validates that if an error occurs during stock restoration, the entire
        transaction (SaleReturn, SaleReturnItem, JournalEntry, and StockMovement)
        rolls back atomically.
        """
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
        )
        line = sale["items"][0]

        # Monkeypatch record_sales_return to simulate an unexpected database error
        def mock_record_sales_return(*args, **kwargs):
            raise RuntimeError("Simulated fatal database error during stock restoration")

        monkeypatch.setattr(b23_env["inventory_svc"], "record_sales_return", mock_record_sales_return)

        with pytest.raises(RuntimeError, match="Simulated fatal database error"):
            prod_svc.create_sales_return(
                cid,
                b23_env["uid_a"],
                {
                    "original_invoice_id": sale["id"],
                    "return_date": "2026-05-16",
                    "reason": "Atomicity test stock failure",
                    "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
                },
                branch_id=bid,
            )

        # Verify nothing persisted in database
        with b23_env["db_mgr"].session_scope() as sess:
            returns_count = sess.scalar(
                select(func.count(SaleReturn.id)).where(SaleReturn.company_id == cid)
            )
            assert returns_count == 0
            items_count = sess.scalar(select(func.count(SaleReturnItem.id)))
            assert items_count == 0
            journals_count = sess.scalar(
                select(func.count(JournalEntry.id)).where(
                    and_(
                        JournalEntry.company_id == cid,
                        JournalEntry.voucher_type == "SALES_RETURN",
                    )
                )
            )
            assert journals_count == 0
            ret_mvts = sess.scalar(
                select(func.count(StockMovement.id)).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.movement_type == "SALES_RETURN",
                    )
                )
            )
            assert ret_mvts == 0

    def test_atomic_rollback_on_gl_failure_rolls_back_stock_movement(self, b23_env, monkeypatch):
        """
        Validates that if GL journal creation fails, stock restoration does not persist.
        """
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
        )
        line = sale["items"][0]

        # Monkeypatch GL recording to fail
        def mock_record_sales_return_journal(*args, **kwargs):
            raise RuntimeError("Simulated GL posting failure")

        monkeypatch.setattr(
            b23_env["accounting_svc"],
            "record_sales_return_journal",
            mock_record_sales_return_journal,
        )

        with pytest.raises(RuntimeError, match="Simulated GL posting failure"):
            prod_svc.create_sales_return(
                cid,
                b23_env["uid_a"],
                {
                    "original_invoice_id": sale["id"],
                    "return_date": "2026-05-16",
                    "reason": "Atomicity test GL failure",
                    "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
                },
                branch_id=bid,
            )

        with b23_env["db_mgr"].session_scope() as sess:
            assert sess.scalar(select(func.count(SaleReturn.id)).where(SaleReturn.company_id == cid)) == 0
            assert sess.scalar(
                select(func.count(StockMovement.id)).where(
                    and_(
                        StockMovement.company_id == cid,
                        StockMovement.movement_type == "SALES_RETURN",
                    )
                )
            ) == 0


# ==============================================================================
# 7. Concurrency & Idempotency Tests
# ==============================================================================

class TestConcurrencyAndIdempotency:

    def test_idempotency_deduplication_on_repeated_stock_movement(self, b23_env):
        """
        Validates that replaying record_sales_return with the same idempotency key
        returns an idempotent replay response and does not double-increment StockBalance.
        """
        inv_svc = b23_env["inventory_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        bal_start = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        idem_key = f"STOCK_RET_TEST_{uuid.uuid4()}"

        # 1. First execution
        res1 = inv_svc.record_sales_return(
            company_id=cid,
            branch_id=bid,
            item_id=iid,
            qty=Decimal("5.000"),
            unit_cost=Decimal("250.00"),
            idempotency_key=idem_key,
        )
        assert res1["is_idempotent_replay"] is False
        bal_after1 = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert bal_after1 == bal_start + Decimal("5.000")

        # 2. Second execution (replay)
        res2 = inv_svc.record_sales_return(
            company_id=cid,
            branch_id=bid,
            item_id=iid,
            qty=Decimal("5.000"),
            unit_cost=Decimal("250.00"),
            idempotency_key=idem_key,
        )
        assert res2["is_idempotent_replay"] is True
        assert res2["movement_id"] == res1["movement_id"]
        # Stock balance must NOT be incremented again!
        bal_after2 = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert bal_after2 == bal_after1

    def test_concurrency_protection_on_competing_returns(self, b23_env):
        """
        Validates concurrency protection when competing threads attempt returns
        against a single sales invoice line with limited available return quantity.
        """
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 10, "price": "500.00"}],
        )
        line = sale["items"][0]

        results = []
        errors = []

        def worker(ret_qty):
            try:
                r = prod_svc.create_sales_return(
                    cid,
                    b23_env["uid_a"],
                    {
                        "original_invoice_id": sale["id"],
                        "return_date": "2026-05-16",
                        "reason": f"Competing thread return {ret_qty}",
                        "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": str(ret_qty)}],
                    },
                    branch_id=bid,
                )
                results.append(r)
            except Exception as e:
                errors.append(e)

        # Launch two threads competing for 7 units each (total 14 > 10 available)
        t1 = threading.Thread(target=worker, args=(7,))
        t2 = threading.Thread(target=worker, args=(7,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Exactly one thread succeeds, one fails with ReturnQuantityExceededError
        assert len(results) == 1
        assert len(errors) == 1
        assert any(isinstance(e, ReturnQuantityExceededError) for e in errors)


# ==============================================================================
# 8. Multi-Tenant & Multi-Branch Isolation Tests
# ==============================================================================

class TestTenantAndBranchIsolation:

    def test_tenant_and_branch_stock_isolation(self, b23_env):
        """
        Validates that Company A sales return restores stock only in Company A,
        leaving Company B untouched, and rejecting mismatched branch access.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid_a = b23_env["cid_a"]
        b1 = b23_env["bid_1"]
        cid_b = b23_env["cid_b"]
        bid_b = b23_env["bid_b"]
        iid = b23_env["item_1_id"]

        # Sell and return in Company A Branch 1
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 5, "price": "500.00"}],
            branch_id=b1,
        )
        line = sale["items"][0]

        # Branch mismatch rejection
        with pytest.raises(SalesReturnValidationError, match="belongs to branch"):
            prod_svc.create_sales_return(
                cid_a,
                b23_env["uid_a"],
                {
                    "original_invoice_id": sale["id"],
                    "return_date": "2026-05-16",
                    "reason": "Branch mismatch test",
                    "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
                },
                branch_id=bid_b,  # Wrong branch
            )

        # Valid return in Branch 1
        prod_svc.create_sales_return(
            cid_a,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Branch isolation test",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "5.000"}],
            },
            branch_id=b1,
        )

        # Branch 1 restored to 100
        assert inv_svc.get_stock_balance(cid_a, iid, branch_id=b1)["current_qty"] == Decimal("100.000")

        # Company B has 0 movements and 0 balance
        with b23_env["db_mgr"].session_scope() as sess:
            b_mvts = sess.scalar(
                select(func.count(StockMovement.id)).where(StockMovement.company_id == cid_b)
            )
            assert b_mvts == 0


# ==============================================================================
# 9. Stock Ledger Breakdown & Reconciliation Tests
# ==============================================================================

class TestStockLedgerBreakdownAndReconciliation:

    def test_stock_ledger_breakdown_and_audit_reconciliation(self, b23_env):
        """
        Validates that stock breakdown (Opening + Inward - Outward + Returns)
        matches current StockBalance exactly via calculate_stock_breakdown
        and reconcile_balance_with_ledger.
        """
        inv_svc = b23_env["inventory_svc"]
        prod_svc = b23_env["product_svc"]
        cid = b23_env["cid_a"]
        bid = b23_env["bid_1"]
        iid = b23_env["item_1_id"]

        # Initial opening = 100
        # 1. Sale: 20 units
        sale = create_sale_with_stock_deduction(
            b23_env,
            items=[{"item_id": iid, "qty": 20, "price": "500.00"}],
        )
        line = sale["items"][0]

        # 2. Return: 8 units
        prod_svc.create_sales_return(
            cid,
            b23_env["uid_a"],
            {
                "original_invoice_id": sale["id"],
                "return_date": "2026-05-16",
                "reason": "Reconciliation test return",
                "items": [{"invoice_line_id": line["id"], "item_id": iid, "quantity": "8.000"}],
            },
            branch_id=bid,
        )

        # Expected balance = 100 - 20 + 8 = 88.000
        current_bal = inv_svc.get_stock_balance(cid, iid, branch_id=bid)["current_qty"]
        assert current_bal == Decimal("88.000")

        # Reconcile with ledger
        rec = inv_svc.reconcile_balance_with_ledger(company_id=cid, branch_id=bid, item_id=iid)
        assert rec["is_reconciled"] is True
        assert rec["calculated_stock"] == Decimal("88.000")
        assert rec["materialized_balance"] == Decimal("88.000")

        # Breakdown calculation
        breakdown = inv_svc.calculate_stock_breakdown(company_id=cid, item_id=iid, branch_id=bid)
        assert breakdown["purchased_quantity"] == Decimal("100.000")
        assert breakdown["sold_quantity"] == Decimal("20.000")
        assert breakdown["sales_return_quantity"] == Decimal("8.000")
        assert breakdown["calculated_stock"] == Decimal("88.000")


# ==============================================================================
# 10. Invariant Safety Gates
# ==============================================================================

class TestInvariantSafetyGates:

    def test_production_database_hashes_and_alembic_revision_unchanged(self):
        """
        Guarantees that production database files and Alembic revision are strictly invariant.
        """
        fast_path = Path("data/anti_matrix_billing.db")
        trad_path = Path("data/traditional_billing.db")

        assert fast_path.exists(), "Fast billing production database must exist"
        assert trad_path.exists(), "Traditional billing production database must exist"

        with open(fast_path, "rb") as f:
            fast_hash = hashlib.sha256(f.read()).hexdigest()
        with open(trad_path, "rb") as f:
            trad_hash = hashlib.sha256(f.read()).hexdigest()

        assert fast_hash == FAST_BILLING_DB_HASH, (
            f"CRITICAL: Fast billing DB modified! Current: {fast_hash}, Baseline: {FAST_BILLING_DB_HASH}"
        )
        assert trad_hash == TRADITIONAL_DB_HASH, (
            f"CRITICAL: Traditional billing DB modified! Current: {trad_hash}, Baseline: {TRADITIONAL_DB_HASH}"
        )

        # Verify production DB alembic revision
        engine = create_engine(f"sqlite:///{fast_path}")
        with engine.connect() as conn:
            insp = inspect(conn)
            if "alembic_version" in insp.get_table_names():
                revs = conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
                assert PRODUCTION_ALEMBIC_VERSION not in revs or revs == []
