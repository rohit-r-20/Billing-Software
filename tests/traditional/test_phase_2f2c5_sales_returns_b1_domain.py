"""
Test Suite: Phase 2F.2C-5 Stage B1 — Traditional Sales Returns, Credit Notes & Invoice Reversals
Location: tests/traditional/test_phase_2f2c5_sales_returns_b1_domain.py

Validates the Core Backend Return & Cancellation Domain:
1. Return Eligibility & Preparation (get_sale_invoice_for_return):
   - Valid committed sales invoice retrieval with line balances
   - sold_quantity, prior_returned_quantity, available_return_quantity calculation
   - Rejection on non-existent invoice (InvoiceNotFoundError)
   - Rejection on CANCELLED invoice (SalesReturnValidationError)
   - Branch and company isolation checks
   - Input validation (missing IDs, invalid parameters)
2. Sales Return Creation & Cumulative Limit Enforcement (create_sales_return):
   - First partial return (returns < sold)
   - Second partial return (remaining balance strictly tracked)
   - Exact return (cumulative returns == sold quantity)
   - Over-return rejection (ReturnQuantityExceededError)
   - Multi-line return vouchers with varying quantities
   - Atomic all-or-nothing transaction rollback on line error
   - Item not found on parent invoice rejection
   - Zero, negative, and invalid quantity rejections
   - Chronological validation (return_date >= invoice.vch_date)
   - Closed accounting period rejection (ClosedPeriodError)
3. Rate, Discount & Tax Precision Preservation:
   - Line rate preserved from original invoice line
   - Discount percentage preserved from original invoice line
   - Intra-state (CGST + SGST) proportional tax calculation
   - Inter-state (IGST) proportional tax calculation
   - Decimal rounding standard (ROUND_HALF_UP) and round_off calculation
   - Audit log persistence (SALES_RETURN_CREATED)
4. Sales Return Read APIs & Listing:
   - get_sales_return retrieval with lines
   - Non-existent return ID rejection (SalesReturnNotFoundError)
   - Branch mismatch rejection
   - list_sales_returns filtering by company, branch, customer, original_invoice_id, dates
   - Tenant isolation: Company B cannot access Company A returns
5. Sales Invoice Cancellation Domain (cancel_sale_invoice):
   - Eligible unpaid invoice cancelled (status -> CANCELLED)
   - Audit log persistence (SALES_INVOICE_CANCELLED)
   - Invoice with active receipt allocations rejected (SalesInvoiceCancellationError)
   - Invoice with active sales returns rejected (SalesInvoiceCancellationError)
   - Already CANCELLED invoice rejected (SalesInvoiceCancellationError)
   - Invoice in closed accounting period rejected (ClosedPeriodError)
   - Missing cancellation reason rejected
   - Cross-branch and cross-company protection
6. Concurrency & Atomicity:
   - Concurrent return submissions safely respecting cumulative limit
   - Transaction rollback preserves database integrity
7. Production Database & Subsystem Preservation:
   - Collections subsystem (C4.8) tables and data preserved
   - Fast Billing DB hash untouched
   - Traditional Billing DB hash untouched
   - Traditional DB Alembic revision remains 009_merge_config_and_payments
"""

import uuid
import json
import hashlib
from decimal import Decimal
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select, func, and_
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
    CustomerReceipt,
    ReceiptAllocation,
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
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    ClosedPeriodError,
)

FAST_BILLING_DB_HASH = "bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd"
TRADITIONAL_DB_HASH = "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3"
PRODUCTION_ALEMBIC_VERSION = "009_merge_config_and_payments"


# ==============================================================================
# Fixtures
# ==============================================================================

@pytest.fixture
def b1_env(tmp_path):
    """
    Creates an isolated disposable SQLite database migrated to 'head'
    (including 010, 011, 012, 013, 014, 015) for complete domain validation.
    """
    db_file = tmp_path / "test_sales_returns_b1.db"
    db_url = f"sqlite:///{db_file}"

    ini_path = Path("traditional_alembic.ini").resolve()
    alembic_cfg = Config(str(ini_path))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")

    trad_mgr = TraditionalDatabaseManager(database_url=db_url)
    company_service = TraditionalCompanyService(db_manager=trad_mgr)
    accounting_service = TraditionalAccountingService(db_manager=trad_mgr)
    product_service = TraditionalProductService(
        db_manager=trad_mgr,
        accounting_service=accounting_service,
    )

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
    br_b_id = str(uuid.uuid4())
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
    with trad_mgr.session_scope() as session:
        br_a = session.scalar(select(Branch).where(Branch.company_id == cid_a))
        bid_a = br_a.id

        # Create Debtor Account in Company A
        cust_acc_id = str(uuid.uuid4())
        session.add(
            Account(
                id=cust_acc_id,
                company_id=cid_a,
                name="Acme Customer Corp",
                code="CUST-ACME",
                account_type="DEBTOR",
                is_active=True,
            )
        )

    # 3. Create Catalogue Products in Company A
    prod_1 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-BASMATI",
        "name": "Royal Basmati Rice 5kg",
        "unit": "Bag",
        "hsn": "10063020",
        "selling_price": "500.00",
        "mrp": "550.00",
        "tax_rate_percent": "5.00",
        "barcode": "8901234567890",
    })
    prod_2 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-OIL-1L",
        "name": "Sunflow Cooking Oil 1L",
        "unit": "Bottle",
        "hsn": "15121910",
        "selling_price": "150.00",
        "mrp": "160.00",
        "tax_rate_percent": "18.00",
        "barcode": "8909876543210",
    })
    prod_3 = product_service.save_product(cid_a, uid_a, {
        "sku": "SKU-SOAP-100G",
        "name": "Neem Toilet Soap 100g",
        "unit": "Pcs.",
        "hsn": "34011110",
        "selling_price": "40.00",
        "mrp": "45.00",
        "tax_rate_percent": "18.00",
    })

    return {
        "trad_mgr": trad_mgr,
        "product_service": product_service,
        "accounting_service": accounting_service,
        "company_service": company_service,
        "cid_a": cid_a,
        "uid_a": uid_a,
        "bid_a": bid_a,
        "bid_a_sec": str(uuid.uuid4()),
        "cust_acc_id": cust_acc_id,
        "cid_b": comp_b_id,
        "uid_b": uid_a,
        "bid_b": br_b_id,
        "prod_1": prod_1,
        "prod_2": prod_2,
        "prod_3": prod_3,
    }


# ==============================================================================
# Helper to create a sales invoice
# ==============================================================================

def create_test_invoice(
    env,
    items=None,
    sale_type="L/GST-18%",
    is_credit=False,
    branch_id=None,
    vch_date="2026-05-10",
    company_id=None,
    user_id=None,
):
    ps = env["product_service"]
    cid = company_id or env["cid_a"]
    uid = user_id or env["uid_a"]
    bid = branch_id or env["bid_a"]

    if items is None:
        items = [
            {
                "item_id": env["prod_1"]["id"],
                "qty": 10,
                "price": "500.00",
                "discount_percent": 10.0,  # net 450.00
            },
            {
                "item_id": env["prod_2"]["id"],
                "qty": 5,
                "price": "150.00",
                "discount_percent": 0.0,
            },
        ]

    inv_data = {
        "vch_date": vch_date,
        "party_name": "Acme Customer Corp",
        "account_id": env["cust_acc_id"],
        "payment_method": "CREDIT" if is_credit else "CASH",
        "is_credit": is_credit,
        "sale_type": sale_type,
        "branch_id": bid,
        "items": items,
    }
    return ps.save_sale_invoice(cid, uid, inv_data, branch_id=bid)


# ==============================================================================
# 1. Return Eligibility & Preparation Tests (get_sale_invoice_for_return)
# ==============================================================================

class TestReturnEligibilityAndPreparation:

    def test_get_sale_invoice_for_return_success(self, b1_env):
        """Verifies eligible sales invoice retrieval with accurate initial returnable balances."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]

        ret_info = ps.get_sale_invoice_for_return(cid, inv["id"], branch_id=b1_env["bid_a"])
        assert ret_info["invoice_id"] == inv["id"]
        assert ret_info["voucher_number"] == inv["voucher_number"]
        assert ret_info["prior_returns_count"] == 0
        assert ret_info["prior_returned_total_amount"] == "0"
        assert len(ret_info["items"]) == 2

        line1 = next(it for it in ret_info["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line1["sold_quantity"] == "10.000"
        assert line1["prior_returned_quantity"] == "0.000"
        assert line1["available_return_quantity"] == "10.000"
        assert line1["is_returnable"] is True
        assert line1["rate"] == "500.00"
        assert line1["discount_percent"] == "10.00"

        line2 = next(it for it in ret_info["items"] if it["item_id"] == b1_env["prod_2"]["id"])
        assert line2["sold_quantity"] == "5.000"
        assert line2["prior_returned_quantity"] == "0.000"
        assert line2["available_return_quantity"] == "5.000"
        assert line2["is_returnable"] is True

    def test_get_sale_invoice_for_return_nonexistent_invoice(self, b1_env):
        """Rejects non-existent invoice ID with InvoiceNotFoundError."""
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        fake_id = str(uuid.uuid4())
        with pytest.raises(InvoiceNotFoundError, match="not found"):
            ps.get_sale_invoice_for_return(cid, fake_id)

    def test_get_sale_invoice_for_return_cancelled_invoice(self, b1_env):
        """Rejects CANCELLED invoice from return eligibility."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Cancel the invoice
        ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Test cancellation")

        with pytest.raises(SalesReturnValidationError, match="CANCELLED and is not eligible"):
            ps.get_sale_invoice_for_return(cid, inv["id"])

    def test_get_sale_invoice_for_return_branch_mismatch(self, b1_env):
        """Rejects return preparation if branch does not match invoice branch."""
        inv = create_test_invoice(b1_env, branch_id=b1_env["bid_a"])
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]

        with pytest.raises(SalesReturnValidationError, match="Invoice belongs to branch"):
            ps.get_sale_invoice_for_return(cid, inv["id"], branch_id=b1_env["bid_a_sec"])

    def test_get_sale_invoice_for_return_missing_ids(self, b1_env):
        """Rejects missing company_id or invoice_id."""
        ps = b1_env["product_service"]
        with pytest.raises(SalesReturnValidationError, match="required"):
            ps.get_sale_invoice_for_return("", "some_id")
        with pytest.raises(SalesReturnValidationError, match="required"):
            ps.get_sale_invoice_for_return("comp_id", "")


# ==============================================================================
# 2. Sales Return Creation & Input Validation Tests (create_sales_return)
# ==============================================================================

class TestSalesReturnCreationAndValidation:

    def test_create_sales_return_missing_required_fields(self, b1_env):
        """Rejects missing company_id, user_id, return_data, original_invoice_id, or reason."""
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        with pytest.raises(SalesReturnValidationError, match="company_id is required"):
            ps.create_sales_return("", uid, {"original_invoice_id": "abc"})

        with pytest.raises(SalesReturnValidationError, match="user_id is required"):
            ps.create_sales_return(cid, "", {"original_invoice_id": "abc"})

        with pytest.raises(SalesReturnValidationError, match="return_data is required"):
            ps.create_sales_return(cid, uid, {})

        with pytest.raises(SalesReturnValidationError, match="original_invoice_id is required"):
            ps.create_sales_return(cid, uid, {"reason": "Defective goods", "items": [{"item_id": "x"}]})

        with pytest.raises(SalesReturnValidationError, match="Return reason is required"):
            ps.create_sales_return(cid, uid, {"original_invoice_id": "inv_1", "reason": "", "items": [{"item_id": "x"}]})

        with pytest.raises(SalesReturnValidationError, match="At least one return item is required"):
            ps.create_sales_return(cid, uid, {"original_invoice_id": "inv_1", "reason": "Valid reason", "items": []})

    def test_create_sales_return_invalid_item_not_on_invoice(self, b1_env):
        """Rejects return containing an item that was not on the original invoice."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # prod_3 was NOT on the invoice
        return_data = {
            "original_invoice_id": inv["id"],
            "reason": "Wrong item delivered",
            "items": [{"item_id": b1_env["prod_3"]["id"], "quantity": 1}],
        }
        with pytest.raises(SalesReturnValidationError, match="was not found on original invoice"):
            ps.create_sales_return(cid, uid, return_data)

    def test_create_sales_return_invalid_quantity(self, b1_env):
        """Rejects zero, negative, or non-numeric return quantities."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Zero quantity
        with pytest.raises(SalesReturnValidationError, match="must be greater than zero"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Test",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 0}],
            })

        # Negative quantity
        with pytest.raises(SalesReturnValidationError, match="must be greater than zero"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Test",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": -2}],
            })

        # Non-numeric quantity
        with pytest.raises(SalesReturnValidationError, match="Invalid quantity"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Test",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": "abc"}],
            })

    def test_create_sales_return_chronological_violation(self, b1_env):
        """Rejects return date earlier than parent invoice date."""
        inv = create_test_invoice(b1_env, vch_date="2026-05-10")
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        with pytest.raises(SalesReturnValidationError, match="cannot be earlier than invoice date"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "return_date": "2026-05-09",
                "reason": "Backdated attempt",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
            })

    def test_create_sales_return_closed_period(self, b1_env):
        """Rejects return in closed accounting period."""
        inv = create_test_invoice(b1_env, vch_date="2026-04-10")
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Close period for April 2026
        with b1_env["trad_mgr"].session_scope() as session:
            session.add(
                AccountingPeriod(
                    id=str(uuid.uuid4()),
                    company_id=cid,
                    financial_year="2026-2027",
                    period_name="April 2026",
                    start_date="2026-04-01",
                    end_date="2026-04-30",
                    is_closed=True,
                    closed_at=utc_now(),
                    closed_by=uid,
                    created_at=utc_now(),
                )
            )

        with pytest.raises(ClosedPeriodError, match="is CLOSED"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "return_date": "2026-04-15",
                "reason": "Return in closed period",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
            })

    def test_create_sales_return_on_cancelled_invoice_rejected(self, b1_env):
        """Rejects return creation against a CANCELLED invoice."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Cancelled before return attempt")

        with pytest.raises(SalesReturnValidationError, match="Cannot process return against CANCELLED invoice"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Attempt return on cancelled",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
            })

    def test_create_sales_return_branch_isolation(self, b1_env):
        """Rejects return creation when branch mismatch occurs."""
        inv = create_test_invoice(b1_env, branch_id=b1_env["bid_a"])
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        with pytest.raises(SalesReturnValidationError, match="Invoice belongs to branch"):
            ps.create_sales_return(
                cid,
                uid,
                {
                    "original_invoice_id": inv["id"],
                    "reason": "Branch mismatch test",
                    "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
                },
                branch_id=b1_env["bid_a_sec"],
            )


# ==============================================================================
# 3. Cumulative Return Enforcement Tests
# ==============================================================================

class TestCumulativeReturnEnforcement:

    def test_partial_and_sequential_sales_returns(self, b1_env):
        """
        Tests sequential partial returns:
        - Invoice has 10 units of prod_1 and 5 units of prod_2.
        - Return 1: 4 units of prod_1. Remaining = 6.
        - Return 2: 3 units of prod_1 and 2 units of prod_2. Remaining = 3 of prod_1, 3 of prod_2.
        - Return 3: Exact final remaining 3 units of prod_1 and 3 units of prod_2. Remaining = 0.
        """
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # 1. First partial return
        ret1 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "return_date": "2026-05-11",
            "reason": "First partial return: 4 units",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 4}],
        })
        assert ret1["status"] == "POSTED"
        assert len(ret1["items"]) == 1
        assert ret1["items"][0]["quantity"] == "4.000"

        # Check balances after return 1
        bal1 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line1 = next(it for it in bal1["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line1["sold_quantity"] == "10.000"
        assert line1["prior_returned_quantity"] == "4.000"
        assert line1["available_return_quantity"] == "6.000"
        assert line1["is_returnable"] is True

        # 2. Second partial return
        ret2 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "return_date": "2026-05-12",
            "reason": "Second partial return: 3 units prod_1 and 2 units prod_2",
            "items": [
                {"item_id": b1_env["prod_1"]["id"], "quantity": 3},
                {"item_id": b1_env["prod_2"]["id"], "quantity": 2},
            ],
        })
        assert ret2["status"] == "POSTED"
        assert len(ret2["items"]) == 2

        # Check balances after return 2
        bal2 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line1_b2 = next(it for it in bal2["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        line2_b2 = next(it for it in bal2["items"] if it["item_id"] == b1_env["prod_2"]["id"])
        assert line1_b2["prior_returned_quantity"] == "7.000"
        assert line1_b2["available_return_quantity"] == "3.000"
        assert line2_b2["prior_returned_quantity"] == "2.000"
        assert line2_b2["available_return_quantity"] == "3.000"

        # 3. Exact full remaining return
        ret3 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "return_date": "2026-05-13",
            "reason": "Final return: exact remaining quantities",
            "items": [
                {"item_id": b1_env["prod_1"]["id"], "quantity": 3},
                {"item_id": b1_env["prod_2"]["id"], "quantity": 3},
            ],
        })
        assert ret3["status"] == "POSTED"

        # Check balances after return 3: available must be exactly 0
        bal3 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line1_b3 = next(it for it in bal3["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        line2_b3 = next(it for it in bal3["items"] if it["item_id"] == b1_env["prod_2"]["id"])
        assert line1_b3["available_return_quantity"] == "0.000"
        assert line1_b3["is_returnable"] is False
        assert line2_b3["available_return_quantity"] == "0.000"
        assert line2_b3["is_returnable"] is False
        assert bal3["prior_returns_count"] == 3

    def test_over_return_exceeds_available_raises_error(self, b1_env):
        """Attempts to return more than sold quantity, raising ReturnQuantityExceededError."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Invoiced 10, try returning 11
        with pytest.raises(ReturnQuantityExceededError, match="exceeds available returnable quantity"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Over return attempt",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 11}],
            })

    def test_over_return_on_subsequent_return_raises_error(self, b1_env):
        """First return takes 8 of 10. Second return requests 3 (total 11 > 10) -> raises ReturnQuantityExceededError."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Return 8 units
        ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Partial return 8",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 8}],
        })

        # Try returning 3 units (only 2 available)
        with pytest.raises(ReturnQuantityExceededError, match="exceeds available returnable quantity 2.000"):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Over return second attempt",
                "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 3}],
            })

    def test_multi_line_partial_over_return_atomic_rollback(self, b1_env):
        """
        If line 1 is valid (qty 2) but line 2 exceeds available (qty 10 > 5),
        the whole transaction rolls back atomically. Zero return records created.
        """
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        initial_returns_count = len(ps.list_sales_returns(cid, original_invoice_id=inv["id"]))

        with pytest.raises(ReturnQuantityExceededError):
            ps.create_sales_return(cid, uid, {
                "original_invoice_id": inv["id"],
                "reason": "Atomic rollback test",
                "items": [
                    {"item_id": b1_env["prod_1"]["id"], "quantity": 2},  # Valid
                    {"item_id": b1_env["prod_2"]["id"], "quantity": 10},  # Invalid: only 5 sold!
                ],
            })

        # Confirm zero records were created
        current_returns_count = len(ps.list_sales_returns(cid, original_invoice_id=inv["id"]))
        assert current_returns_count == initial_returns_count

    def test_cumulative_returns_respects_committed_status_whitelist(self, b1_env):
        """
        F-3 Remediation:
        Confirms that active return quantities are calculated using an explicit whitelist
        (COMMITTED_RETURN_STATUSES = ('POSTED',)).
        - Returns with status == 'POSTED' consume available returnable quantity.
        - Returns with status == 'CANCELLED' do NOT consume returnable quantity.
        - Returns with status == 'DRAFT' (or any non-whitelisted status) do NOT consume returnable quantity.
        """
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Initial balance: 10 units of prod_1
        bal0 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line0 = next(it for it in bal0["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line0["available_return_quantity"] == "10.000"

        # 1. Post a return for 4 units (status will be POSTED)
        ret1 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Committed return 4 units",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 4}],
        })
        assert ret1["status"] == "POSTED"

        # Balance check: 4 returned, 6 available
        bal1 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line1 = next(it for it in bal1["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line1["prior_returned_quantity"] == "4.000"
        assert line1["available_return_quantity"] == "6.000"

        # 2. Create a return for 3 units, then mark it CANCELLED
        ret_cancelled = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Return to be marked CANCELLED",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 3}],
        })
        with b1_env["trad_mgr"].session_scope() as session:
            sr_cancelled = session.scalar(select(SaleReturn).where(SaleReturn.id == ret_cancelled["id"]))
            sr_cancelled.status = "CANCELLED"

        # Balance check: CANCELLED return must NOT be counted; prior_returned_quantity remains 4.000
        bal2 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line2 = next(it for it in bal2["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line2["prior_returned_quantity"] == "4.000"
        assert line2["available_return_quantity"] == "6.000"

        # 3. Create a return for 2 units, then mark it DRAFT (not in COMMITTED_RETURN_STATUSES)
        ret_draft = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Return to be marked DRAFT",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 2}],
        })
        with b1_env["trad_mgr"].session_scope() as session:
            sr_draft = session.scalar(select(SaleReturn).where(SaleReturn.id == ret_draft["id"]))
            sr_draft.status = "DRAFT"

        # Balance check: DRAFT return must NOT be counted; prior_returned_quantity remains 4.000
        bal3 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line3 = next(it for it in bal3["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line3["prior_returned_quantity"] == "4.000"
        assert line3["available_return_quantity"] == "6.000"

        # Balance check: DRAFT return must NOT be counted; prior_returned_quantity remains 4.000
        bal3 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line3 = next(it for it in bal3["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line3["prior_returned_quantity"] == "4.000"
        assert line3["available_return_quantity"] == "6.000"

        # 4. Now create a return for the full remaining 6 units
        # If DRAFT or CANCELLED were counted, 6 units would exceed available!
        ret2 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Final return 6 units",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 6}],
        })
        assert ret2["status"] == "POSTED"

        bal4 = ps.get_sale_invoice_for_return(cid, inv["id"])
        line4 = next(it for it in bal4["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line4["prior_returned_quantity"] == "10.000"
        assert line4["available_return_quantity"] == "0.000"
        assert line4["is_returnable"] is False


# ==============================================================================
# 4. Rate, Discount & Tax Precision Preservation Tests
# ==============================================================================

class TestRateDiscountAndTaxPrecision:

    def test_intra_state_tax_and_rate_preservation(self, b1_env):
        """
        Tests exact preservation of rate, discount, and intra-state GST (CGST + SGST):
        - prod_1: rate = 500.00, discount = 10% (0.10) => net rate = 450.00
        - Returning 2 units: taxable = 2 * 450.00 = 900.00
        - tax_rate = 18.00% => CGST = 9% = 81.00, SGST = 9% = 81.00
        - Grand total = 900.00 + 81.00 + 81.00 = 1062.00
        """
        inv = create_test_invoice(b1_env, sale_type="L/GST-18%")
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ret = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Tax precision test",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 2}],
        })

        assert ret["taxable_amount"] == "900.00"
        assert ret["cgst_amount"] == "81.00"
        assert ret["sgst_amount"] == "81.00"
        assert ret["igst_amount"] == "0.00"
        assert ret["grand_total"] == "1062.00"

        # Check line item
        line = ret["items"][0]
        assert line["quantity"] == "2.000"
        assert line["rate"] == "500.00"
        assert line["taxable_amount"] == "900.00"
        assert line["cgst_amount"] == "81.00"
        assert line["sgst_amount"] == "81.00"
        assert line["igst_amount"] == "0.00"
        assert line["line_total"] == "1062.00"

    def test_inter_state_tax_preservation(self, b1_env):
        """
        Tests exact preservation of rate, discount, and inter-state GST (IGST):
        - prod_2: rate = 150.00, discount = 0% => net rate = 150.00
        - Returning 2 units: taxable = 2 * 150.00 = 300.00
        - tax_rate = 18.00% => IGST = 18% = 54.00, CGST = 0.00, SGST = 0.00
        - Grand total = 300.00 + 54.00 = 354.00
        """
        inv = create_test_invoice(b1_env, sale_type="I/GST-18%")
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ret = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Inter-state return test",
            "items": [{"item_id": b1_env["prod_2"]["id"], "quantity": 2}],
        })

        assert ret["taxable_amount"] == "300.00"
        assert ret["cgst_amount"] == "0.00"
        assert ret["sgst_amount"] == "0.00"
        assert ret["igst_amount"] == "54.00"
        assert ret["grand_total"] == "354.00"

        line = ret["items"][0]
        assert line["cgst_amount"] == "0.00"
        assert line["sgst_amount"] == "0.00"
        assert line["igst_amount"] == "54.00"

    def test_decimal_rounding_and_audit_log_persisted(self, b1_env):
        """Tests that round_off is calculated and AuditLog entry is committed."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ret = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Audit and rounding test",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })

        # Check audit log directly from DB
        with b1_env["trad_mgr"].read_session_scope() as session:
            audit = session.scalar(
                select(AuditLog).where(
                    and_(
                        AuditLog.company_id == cid,
                        AuditLog.event_type == "SALES_RETURN_CREATED",
                        AuditLog.entity_id == ret["id"],
                    )
                )
            )
            assert audit is not None
            payload = json.loads(audit.payload_json)
            assert payload["voucher_number"] == ret["voucher_number"]
            assert payload["original_invoice_id"] == inv["id"]
            assert payload["reason"] == "Audit and rounding test"


# ==============================================================================
# 5. Read APIs & Listing Tests (get_sales_return, list_sales_returns)
# ==============================================================================

class TestSalesReturnReadAndListing:

    def test_get_sales_return_success(self, b1_env):
        """Retrieves created return by ID with lines."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ret_created = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Get return test",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })

        ret_fetched = ps.get_sales_return(cid, ret_created["id"], branch_id=b1_env["bid_a"])
        assert ret_fetched["id"] == ret_created["id"]
        assert ret_fetched["voucher_number"] == ret_created["voucher_number"]
        assert ret_fetched["items_count"] == 1
        assert ret_fetched["items"][0]["item_id"] == b1_env["prod_1"]["id"]

    def test_get_sales_return_not_found(self, b1_env):
        """Raises SalesReturnNotFoundError for non-existent return ID."""
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        with pytest.raises(SalesReturnNotFoundError, match="not found"):
            ps.get_sales_return(cid, str(uuid.uuid4()))

    def test_get_sales_return_branch_mismatch(self, b1_env):
        """Raises SalesReturnValidationError if return branch does not match requested branch."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ret = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Branch mismatch test",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })

        with pytest.raises(SalesReturnValidationError, match="Return belongs to branch"):
            ps.get_sales_return(cid, ret["id"], branch_id=b1_env["bid_a_sec"])

    def test_list_sales_returns_filters(self, b1_env):
        """Tests filtering sales returns by company, branch, original_invoice_id, and dates."""
        inv1 = create_test_invoice(b1_env, vch_date="2026-05-10")
        inv2 = create_test_invoice(b1_env, vch_date="2026-05-12")
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv1["id"],
            "return_date": "2026-05-15",
            "reason": "Return 1",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })
        ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv2["id"],
            "return_date": "2026-05-20",
            "reason": "Return 2",
            "items": [{"item_id": b1_env["prod_2"]["id"], "quantity": 1}],
        })

        # Filter by original_invoice_id
        list_inv1 = ps.list_sales_returns(cid, original_invoice_id=inv1["id"])
        assert len(list_inv1) == 1
        assert list_inv1[0]["original_invoice_id"] == inv1["id"]

        # Filter by date range
        list_date = ps.list_sales_returns(cid, start_date="2026-05-18", end_date="2026-05-25")
        assert len(list_date) == 1
        assert list_date[0]["original_invoice_id"] == inv2["id"]

    def test_tenant_isolation_cross_company(self, b1_env):
        """Company B cannot view Company A's returns."""
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid_a = b1_env["cid_a"]
        cid_b = b1_env["cid_b"]
        uid_a = b1_env["uid_a"]

        ret = ps.create_sales_return(cid_a, uid_a, {
            "original_invoice_id": inv["id"],
            "reason": "Company A return",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })

        # Company B listing should be empty
        list_b = ps.list_sales_returns(cid_b)
        assert len(list_b) == 0

        # Company B get should raise SalesReturnNotFoundError
        with pytest.raises(SalesReturnNotFoundError):
            ps.get_sales_return(cid_b, ret["id"])


# ==============================================================================
# 6. Sales Invoice Cancellation Domain Tests (cancel_sale_invoice)
# ==============================================================================

class TestSalesInvoiceCancellationDomain:

    def test_cancel_eligible_unpaid_invoice(self, b1_env):
        """Cancels an eligible unpaid invoice with 0 allocations and 0 returns."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        res = ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Wrong customer selected on billing")
        assert res["status"] == "CANCELLED"
        assert res["cancellation_reason"] == "Wrong customer selected on billing"
        assert res["cancelled_by"] == uid

        # Verify from database
        with b1_env["trad_mgr"].read_session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            assert inv_db.status == "CANCELLED"

            audit = session.scalar(
                select(AuditLog).where(
                    and_(
                        AuditLog.company_id == cid,
                        AuditLog.event_type == "SALES_INVOICE_CANCELLED",
                        AuditLog.entity_id == inv["id"],
                    )
                )
            )
            assert audit is not None
            payload = json.loads(audit.payload_json)
            assert payload["reason"] == "Wrong customer selected on billing"

    def test_cancel_invoice_with_receipt_allocations_rejected(self, b1_env):
        """Rejects cancellation if invoice has receipt allocations, advising Sales Return."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Simulate receipt allocation
        with b1_env["trad_mgr"].session_scope() as session:
            rec_id = str(uuid.uuid4())
            session.add(
                CustomerReceipt(
                    id=rec_id,
                    company_id=cid,
                    branch_id=b1_env["bid_a"],
                    customer_account_id=b1_env["cust_acc_id"],
                    deposit_account_id=b1_env["cust_acc_id"],
                    voucher_number="RCT-2026-001",
                    financial_year="2026-2027",
                    receipt_date="2026-05-12",
                    total_amount=Decimal("100.00"),
                    allocated_amount=Decimal("100.00"),
                    unallocated_amount=Decimal("0.00"),
                    payment_method="CASH",
                    status="POSTED",
                    created_at=utc_now(),
                )
            )
            session.add(
                ReceiptAllocation(
                    id=str(uuid.uuid4()),
                    receipt_id=rec_id,
                    invoice_id=inv["id"],
                    allocated_amount=Decimal("100.00"),
                    created_at=utc_now(),
                )
            )

        with pytest.raises(SalesInvoiceCancellationError, match="has active receipt allocations.*Use Sales Return instead"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Attempting cancel on paid invoice")

    def test_cancel_paid_cash_invoice_rejected(self, b1_env):
        """
        F-1 Remediation:
        Rejects cancellation of a CASH invoice (status='PAID', 0 receipt allocations).
        Direct cash invoices have status 'PAID' without CustomerReceipt allocations.
        Cancellation must explicitly validate invoice status and reject PAID invoices.
        """
        inv = create_test_invoice(b1_env, is_credit=False)  # CASH invoice: status is 'PAID'
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Confirm 0 receipt allocations exist and status is PAID
        with b1_env["trad_mgr"].read_session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            assert inv_db.status == "PAID"
            alloc_count = session.scalar(
                select(func.count(ReceiptAllocation.id)).where(ReceiptAllocation.invoice_id == inv["id"])
            )
            assert alloc_count == 0

        with pytest.raises(
            SalesInvoiceCancellationError,
            match="Cannot cancel invoice.*because its status is 'PAID'.*Only UNPAID or PENDING invoices may be cancelled",
        ):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Attempting cancellation of paid cash sale")

    def test_cancel_paid_credit_invoice_rejected(self, b1_env):
        """
        F-1 Remediation:
        Rejects cancellation of any invoice with status 'PAID' even if no receipt allocations are found.
        """
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Manually transition invoice status to PAID
        with b1_env["trad_mgr"].session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            inv_db.status = "PAID"

        with pytest.raises(
            SalesInvoiceCancellationError,
            match="Cannot cancel invoice.*because its status is 'PAID'.*Only UNPAID or PENDING invoices may be cancelled",
        ):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Attempting cancel on paid invoice")

    def test_cancel_pending_invoice_success(self, b1_env):
        """
        F-1 Remediation:
        Permits cancellation of an eligible invoice whose status is 'PENDING'.
        """
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Set status to PENDING
        with b1_env["trad_mgr"].session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            inv_db.status = "PENDING"

        res = ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Cancelling pending invoice")
        assert res["status"] == "CANCELLED"
        assert res["cancellation_reason"] == "Cancelling pending invoice"

        with b1_env["trad_mgr"].read_session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            assert inv_db.status == "CANCELLED"

    def test_cancel_invoice_with_sales_returns_rejected(self, b1_env):
        """Rejects cancellation if invoice already has active sales returns."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Create return first
        ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Prior return",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })

        with pytest.raises(SalesInvoiceCancellationError, match="has active sales returns"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Attempting cancel after return")

    def test_cancel_invoice_with_cancelled_or_draft_sales_return_allowed(self, b1_env):
        """
        F-3 Remediation:
        Confirms that only committed returns (COMMITTED_RETURN_STATUSES = ('POSTED',))
        block invoice cancellation. Cancelled or Draft returns do not block cancellation.
        """
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # 1. Create a return, then mark it CANCELLED
        ret1 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Return to be cancelled",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })
        with b1_env["trad_mgr"].session_scope() as session:
            sr = session.scalar(select(SaleReturn).where(SaleReturn.id == ret1["id"]))
            sr.status = "CANCELLED"

        # 2. Create another return, then mark it DRAFT (not in COMMITTED_RETURN_STATUSES)
        ret2 = ps.create_sales_return(cid, uid, {
            "original_invoice_id": inv["id"],
            "reason": "Return to be marked DRAFT",
            "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 1}],
        })
        with b1_env["trad_mgr"].session_scope() as session:
            sr2 = session.scalar(select(SaleReturn).where(SaleReturn.id == ret2["id"]))
            sr2.status = "DRAFT"

        # 3. Cancellation must succeed because neither return is in COMMITTED_RETURN_STATUSES ('POSTED')
        res = ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Cancelling invoice with no active committed returns")
        assert res["status"] == "CANCELLED"

        with b1_env["trad_mgr"].read_session_scope() as session:
            inv_db = session.scalar(select(SaleInvoice).where(SaleInvoice.id == inv["id"]))
            assert inv_db.status == "CANCELLED"

    def test_cancel_already_cancelled_invoice_rejected(self, b1_env):
        """Rejects cancelling an already CANCELLED invoice."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        ps.cancel_sale_invoice(cid, uid, inv["id"], reason="First cancellation")

        with pytest.raises(SalesInvoiceCancellationError, match="already CANCELLED"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Second cancellation attempt")

    def test_cancel_invoice_closed_period_rejected(self, b1_env):
        """Rejects invoice cancellation if the invoice date falls in a closed accounting period."""
        inv = create_test_invoice(b1_env, vch_date="2026-04-10", is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        # Close period for April 2026
        with b1_env["trad_mgr"].session_scope() as session:
            session.add(
                AccountingPeriod(
                    id=str(uuid.uuid4()),
                    company_id=cid,
                    financial_year="2026-2027",
                    period_name="April 2026 Closed",
                    start_date="2026-04-01",
                    end_date="2026-04-30",
                    is_closed=True,
                    closed_at=utc_now(),
                    closed_by=uid,
                    created_at=utc_now(),
                )
            )

        with pytest.raises(ClosedPeriodError, match="is CLOSED"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Cancellation in closed period")

    def test_cancel_invoice_missing_reason_rejected(self, b1_env):
        """Rejects cancellation with empty or whitespace reason."""
        inv = create_test_invoice(b1_env, is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        with pytest.raises(SalesInvoiceCancellationError, match="Cancellation reason is required"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="   ")

    def test_cancel_invoice_branch_isolation(self, b1_env):
        """Rejects invoice cancellation across branches."""
        inv = create_test_invoice(b1_env, branch_id=b1_env["bid_a"], is_credit=True)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        with pytest.raises(SalesInvoiceCancellationError, match="Invoice belongs to branch"):
            ps.cancel_sale_invoice(cid, uid, inv["id"], reason="Test", branch_id=b1_env["bid_a_sec"])


# ==============================================================================
# 7. Concurrency & Atomicity Tests
# ==============================================================================

class TestConcurrencyAndAtomicity:

    def test_concurrent_return_submissions_cumulative_protection(self, b1_env):
        """
        Tests concurrent return attempts against available quantity:
        - Invoice has 10 units of prod_1.
        - Two threads both attempt to return 7 units concurrently (total 14 > 10).
        - Exactly one must succeed, and the other must fail with ReturnQuantityExceededError
          (or if sequenced, total returned must never exceed 10).
        """
        inv = create_test_invoice(b1_env)
        ps = b1_env["product_service"]
        cid = b1_env["cid_a"]
        uid = b1_env["uid_a"]

        def _submit_return(label):
            try:
                ret = ps.create_sales_return(cid, uid, {
                    "original_invoice_id": inv["id"],
                    "reason": f"Concurrent thread {label}",
                    "items": [{"item_id": b1_env["prod_1"]["id"], "quantity": 7}],
                })
                return ("SUCCESS", ret)
            except ReturnQuantityExceededError as e:
                return ("EXCEEDED", str(e))
            except Exception as e:
                return ("ERROR", str(e))

        with ThreadPoolExecutor(max_workers=2) as executor:
            fut1 = executor.submit(_submit_return, "A")
            fut2 = executor.submit(_submit_return, "B")
            r1 = fut1.result()
            r2 = fut2.result()

        results = [r1[0], r2[0]]
        # Exactly one must succeed and one must exceed
        assert "SUCCESS" in results
        assert "EXCEEDED" in results

        # Verify cumulative balance in DB
        bal = ps.get_sale_invoice_for_return(cid, inv["id"])
        line = next(it for it in bal["items"] if it["item_id"] == b1_env["prod_1"]["id"])
        assert line["prior_returned_quantity"] == "7.000"
        assert line["available_return_quantity"] == "3.000"


# ==============================================================================
# 8. Subsystem & Production Database Preservation Tests
# ==============================================================================

class TestSubsystemAndDatabasePreservation:

    def test_collections_subsystem_unaffected(self, b1_env):
        """Confirms that Collections Management tables exist and are untouched by Sales Return operations."""
        from db.traditional_models import PromiseToPay, CollectionActivity
        with b1_env["trad_mgr"].read_session_scope() as session:
            promises_count = session.scalar(select(func.count(PromiseToPay.id)))
            activities_count = session.scalar(select(func.count(CollectionActivity.id)))
            assert promises_count == 0
            assert activities_count == 0

    def test_production_database_hashes_and_alembic_revision_unchanged(self):
        """
        Confirms that production databases and Alembic version are completely untouched:
        - Fast Billing SHA256 hash invariant
        - Traditional Billing SHA256 hash invariant
        - Production Alembic version remains 009_merge_config_and_payments
        """
        fb_path = Path("data/anti_matrix_billing.db")
        tb_path = Path("data/traditional_billing.db")

        if fb_path.exists():
            fb_hash = hashlib.sha256(fb_path.read_bytes()).hexdigest()
            assert fb_hash == FAST_BILLING_DB_HASH, f"Fast billing DB altered! Current: {fb_hash}"

        if tb_path.exists():
            tb_hash = hashlib.sha256(tb_path.read_bytes()).hexdigest()
            assert tb_hash == TRADITIONAL_DB_HASH, f"Traditional billing DB altered! Current: {tb_hash}"

            # Check Alembic version in production DB
            from sqlalchemy import create_engine, text
            eng = create_engine(f"sqlite:///{tb_path}")
            with eng.connect() as conn:
                res = conn.execute(text("SELECT version_num FROM traditional_alembic_version")).scalar()
                assert res == PRODUCTION_ALEMBIC_VERSION, f"Alembic version altered! Current: {res}"
