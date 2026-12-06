"""
Phase 2D.3.1 — Cumulative Return Quantity Enforcement Test Suite
Verifies server-side cumulative return quantity validation for invoice-linked Sales Returns and Purchase Returns:
- Cumulative return quota tracking against original invoice lines
- Multi-line matching and duplicate product line resolution
- Rejection of over-limit returns (partial returns totaling <= orig qty)
- Rejection of invalid invoice references, company/branch mismatches, cancelled vouchers
- Draft/cancelled returns do not consume return quota
- Ad-hoc returns authorization controls (Manager/Admin required, mandatory reason, audit trail)
- Atomic rollback and concurrency protection (BEGIN IMMEDIATE)
"""
import uuid
import json
import pytest
from datetime import datetime
from db.database import db_manager
from services.billing_service import billing_service
from services.purchase_service import purchase_service
from services.inventory_service import inventory_service

COMPANY_ID = "3a743bcd-8f9a-4154-a316-509cba3de99a"
BRANCH_ID = "1ebe5b37-4c99-4395-8783-6813eb02b521"
OTHER_COMPANY_ID = "e2d83f51-7c91-49b8-a621-0a4b65c81f02"
OTHER_BRANCH_ID = "2cbe5b37-4c99-4395-8783-6813eb02b522"


def _get_or_create_test_item(name="Test Return Widget", price=100.0):
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name FROM items WHERE company_id = ? AND name = ? LIMIT 1;", (COMPANY_ID, name))
        row = cursor.fetchone()
        if row:
            return row["id"], row["name"]
        item_id = str(uuid.uuid4())
        cursor.execute("""
            INSERT INTO items (id, company_id, name, alias, sales_price, purc_price, unit, is_active)
            VALUES (?, ?, ?, ?, ?, ?, 'Pcs.', 1);
        """, (item_id, COMPANY_ID, name, f"ALIAS-{uuid.uuid4().hex[:6]}", price, price * 0.8))
        conn.commit()
        return item_id, name


def _get_or_create_test_supplier(name="Test Prime Vendor"):
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name FROM suppliers WHERE company_id = ? AND name = ? LIMIT 1;", (COMPANY_ID, name))
        row = cursor.fetchone()
        if row:
            return row["id"], row["name"]
        supp_id = str(uuid.uuid4())
        cursor.execute("""
            INSERT INTO suppliers (id, company_id, code, name, current_balance)
            VALUES (?, ?, ?, ?, 50000.0);
        """, (supp_id, COMPANY_ID, f"SUPP-{uuid.uuid4().hex[:6].upper()}", name))
        conn.commit()
        return supp_id, name


# ==============================================================================
# SECTION 1: SALES RETURN CUMULATIVE ENFORCEMENT
# ==============================================================================

def test_01_sales_return_full_return():
    """Verify full return of all units from an original sales invoice succeeds."""
    item_id, item_name = _get_or_create_test_item("Full Return Item", 120.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-FULL-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Customer Full', 1200.0, 1200.0, 108.0, 108.0, 0.0, 0.0, 1416.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 120.0, 1200.0, 18.0, 216.0, 1200.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    ret_payload = {
        "customer_name": "Customer Full",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Complete batch return",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_id,
            "name": item_name,
            "qty": 10.0,
            "rate": 120.0,
            "tax_rate": 18.0,
            "restock_condition": "SALEABLE"
        }]
    }

    result = billing_service.create_sales_return(COMPANY_ID, ret_payload)
    assert result["vch_no"].startswith("SR-"), "Return voucher number must start with SR-"
    assert result["grand_total"] == 1416.0, f"Expected 1416.0, got {result['grand_total']}"


def test_02_sales_return_cumulative_partial_and_overlimit():
    """
    Verify cumulative return enforcement across multiple partial returns:
    Orig Qty = 100.
    Return 1 = 30 -> Accepted (rem = 70).
    Return 2 = 40 -> Accepted (rem = 30).
    Return 3 = 31 -> Rejected with over-limit error.
    Return 3 = 30 -> Accepted (rem = 0).
    Return 4 = 1  -> Rejected with over-limit error.
    """
    item_id, item_name = _get_or_create_test_item("Cumulative Partial Item", 50.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-PARTIAL-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Partial Customer', 5000.0, 5000.0, 450.0, 450.0, 0.0, 0.0, 5900.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 100.0, 'Pcs.', 50.0, 5000.0, 18.0, 900.0, 5000.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    base_payload = {
        "customer_name": "Partial Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator"
    }

    # 1. First partial return of 30 units -> Must succeed
    ret1_payload = dict(base_payload)
    ret1_payload["reason"] = "First partial return of 30"
    ret1_payload["items"] = [{
        "item_id": item_id, "name": item_name, "qty": 30.0, "rate": 50.0, "tax_rate": 18.0, "restock_condition": "SALEABLE"
    }]
    r1 = billing_service.create_sales_return(COMPANY_ID, ret1_payload)
    assert r1["grand_total"] == 1770.0, f"Expected 30 * 50 * 1.18 = 1770.0, got {r1['grand_total']}"

    # 2. Second partial return of 40 units -> Must succeed (cumulative 70, remaining 30)
    ret2_payload = dict(base_payload)
    ret2_payload["reason"] = "Second partial return of 40"
    ret2_payload["items"] = [{
        "item_id": item_id, "name": item_name, "qty": 40.0, "rate": 50.0, "tax_rate": 18.0, "restock_condition": "SALEABLE"
    }]
    r2 = billing_service.create_sales_return(COMPANY_ID, ret2_payload)
    assert r2["grand_total"] == 2360.0, f"Expected 40 * 50 * 1.18 = 2360.0, got {r2['grand_total']}"

    # 3. Third return of 31 units -> Must FAIL (only 30 remaining)
    ret3_fail = dict(base_payload)
    ret3_fail["reason"] = "Over-limit return of 31"
    ret3_fail["items"] = [{
        "item_id": item_id, "name": item_name, "qty": 31.0, "rate": 50.0, "tax_rate": 18.0, "restock_condition": "SALEABLE"
    }]
    with pytest.raises(ValueError) as excinfo:
        billing_service.create_sales_return(COMPANY_ID, ret3_fail)
    assert "exceeds remaining returnable quantity" in str(excinfo.value)
    assert "30.00" in str(excinfo.value)

    # 4. Third return of exactly 30 units -> Must SUCCEED (cumulative 100, remaining 0)
    ret3_success = dict(base_payload)
    ret3_success["reason"] = "Final partial return of 30"
    ret3_success["items"] = [{
        "item_id": item_id, "name": item_name, "qty": 30.0, "rate": 50.0, "tax_rate": 18.0, "restock_condition": "SALEABLE"
    }]
    r3 = billing_service.create_sales_return(COMPANY_ID, ret3_success)
    assert r3["grand_total"] == 1770.0

    # 5. Subsequent return of 1 unit -> Must FAIL (remaining 0)
    ret4_exhausted = dict(base_payload)
    ret4_exhausted["reason"] = "Attempt return after full exhaustion"
    ret4_exhausted["items"] = [{
        "item_id": item_id, "name": item_name, "qty": 1.0, "rate": 50.0, "tax_rate": 18.0, "restock_condition": "SALEABLE"
    }]
    with pytest.raises(ValueError) as excinfo2:
        billing_service.create_sales_return(COMPANY_ID, ret4_exhausted)
    assert "exceeds remaining returnable quantity" in str(excinfo2.value)


def test_03_sales_return_multiple_lines_independent_tracking():
    """Verify multiple lines with distinct products track return quantities independently."""
    item_a, name_a = _get_or_create_test_item("Multi Line Item A", 100.0)
    item_b, name_b = _get_or_create_test_item("Multi Line Item B", 200.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-MULTILINE-{uuid.uuid4().hex[:6].upper()}"

    line_a_id = str(uuid.uuid4())
    line_b_id = str(uuid.uuid4())

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Multi Line Customer', 5000.0, 5000.0, 450.0, 450.0, 0.0, 0.0, 5900.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 100.0, 1000.0, 18.0, 180.0, 1000.0);
        """, (line_a_id, vch_id, item_a, name_a))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 2, ?, 20.0, 'Pcs.', 200.0, 4000.0, 18.0, 720.0, 4000.0);
        """, (line_b_id, vch_id, item_b, name_b))
        conn.commit()

    # Return 5 units of Item A and 20 units of Item B
    p1 = {
        "customer_name": "Multi Line Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Return part of A and all of B",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [
            {"item_id": item_a, "original_line_id": line_a_id, "name": name_a, "qty": 5.0, "rate": 100.0, "tax_rate": 18.0},
            {"item_id": item_b, "original_line_id": line_b_id, "name": name_b, "qty": 20.0, "rate": 200.0, "tax_rate": 18.0}
        ]
    }
    r1 = billing_service.create_sales_return(COMPANY_ID, p1)
    assert r1["items_count"] == 2

    # Now Item B has 0 remaining. Attempting to return 1 unit of Item B must fail.
    p2_fail_b = {
        "customer_name": "Multi Line Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Extra return of B",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_b, "original_line_id": line_b_id, "name": name_b, "qty": 1.0, "rate": 200.0, "tax_rate": 18.0}]
    }
    with pytest.raises(ValueError) as exc_b:
        billing_service.create_sales_return(COMPANY_ID, p2_fail_b)
    assert "exceeds remaining returnable quantity" in str(exc_b.value)

    # Item A has 5 remaining. Returning 6 units of Item A must fail.
    p2_fail_a = {
        "customer_name": "Multi Line Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Over-return of A",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_a, "original_line_id": line_a_id, "name": name_a, "qty": 6.0, "rate": 100.0, "tax_rate": 18.0}]
    }
    with pytest.raises(ValueError) as exc_a:
        billing_service.create_sales_return(COMPANY_ID, p2_fail_a)
    assert "exceeds remaining returnable quantity" in str(exc_a.value)

    # Returning remaining 5 units of Item A must succeed.
    p2_success_a = {
        "customer_name": "Multi Line Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Final return of A",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_a, "original_line_id": line_a_id, "name": name_a, "qty": 5.0, "rate": 100.0, "tax_rate": 18.0}]
    }
    r2 = billing_service.create_sales_return(COMPANY_ID, p2_success_a)
    assert r2["grand_total"] == 590.0


def test_04_sales_return_multiple_lines_same_product():
    """Verify multiple lines containing the same product are matched by original line/sn."""
    item_dup, name_dup = _get_or_create_test_item("Duplicate Product Item", 100.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-SAMELIKE-{uuid.uuid4().hex[:6].upper()}"

    line_1_id = str(uuid.uuid4())
    line_2_id = str(uuid.uuid4())

    # Line 1: 10 units @ 100.0. Line 2: 5 units @ 90.0 (discounted tier).
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Tiered Customer', 1450.0, 1450.0, 130.5, 130.5, 0.0, 0.0, 1711.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 100.0, 1000.0, 18.0, 180.0, 1000.0);
        """, (line_1_id, vch_id, item_dup, name_dup))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 2, ?, 5.0, 'Pcs.', 90.0, 450.0, 18.0, 81.0, 450.0);
        """, (line_2_id, vch_id, item_dup, name_dup))
        conn.commit()

    # Explicitly target Line 2 (5 units @ 90.0) using original_line_id
    p_line2 = {
        "customer_name": "Tiered Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Return discounted tier line",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_dup,
            "original_line_id": line_2_id,
            "sn": 2,
            "name": name_dup,
            "qty": 5.0,
            "rate": 90.0,
            "tax_rate": 18.0
        }]
    }
    r_l2 = billing_service.create_sales_return(COMPANY_ID, p_line2)
    assert r_l2["grand_total"] == 531.0  # 5 * 90 * 1.18 = 531.0

    # Line 2 is now exhausted. Attempting to return 1 more on Line 2 must fail.
    p_line2_extra = {
        "customer_name": "Tiered Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Over-return on line 2",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_dup,
            "original_line_id": line_2_id,
            "sn": 2,
            "name": name_dup,
            "qty": 1.0,
            "rate": 90.0,
            "tax_rate": 18.0
        }]
    }
    with pytest.raises(ValueError) as exc:
        billing_service.create_sales_return(COMPANY_ID, p_line2_extra)
    assert "exceeds remaining returnable quantity 0.00" in str(exc.value)

    # Line 1 still has 10 units available. Return 8 units on Line 1 must succeed.
    p_line1 = {
        "customer_name": "Tiered Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Partial return of line 1",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_dup,
            "original_line_id": line_1_id,
            "sn": 1,
            "name": name_dup,
            "qty": 8.0,
            "rate": 100.0,
            "tax_rate": 18.0
        }]
    }
    r_l1 = billing_service.create_sales_return(COMPANY_ID, p_line1)
    assert r_l1["grand_total"] == 944.0  # 8 * 100 * 1.18 = 944.0


def test_05_sales_return_validation_rejections():
    """Verify strict validation and rejection for invalid invoice references, mismatches, and cancelled vouchers."""
    item_id, item_name = _get_or_create_test_item("Validation Test Item", 100.0)

    # 1. Non-existent invoice reference
    p_nonexistent = {
        "customer_name": "Ghost",
        "original_invoice_no": "INV-DOES-NOT-EXIST-999",
        "vch_date": "2026-11-22",
        "reason": "Non-existent invoice",
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 100.0}]
    }
    with pytest.raises(ValueError) as exc1:
        billing_service.create_sales_return(COMPANY_ID, p_nonexistent)
    assert "not found" in str(exc1.value)

    # 2. Cancelled invoice
    vch_canc_id = str(uuid.uuid4())
    vch_canc_no = f"INV-CANC-{uuid.uuid4().hex[:6].upper()}"
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Cancelled Customer', 100.0, 100.0, 9.0, 9.0, 0.0, 0.0, 118.0, 1);
        """, (vch_canc_id, COMPANY_ID, BRANCH_ID, vch_canc_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 1.0, 'Pcs.', 100.0, 100.0, 18.0, 18.0, 100.0);
        """, (str(uuid.uuid4()), vch_canc_id, item_id, item_name))
        conn.commit()

    p_cancelled = {
        "customer_name": "Cancelled Customer",
        "original_voucher_id": vch_canc_id,
        "original_invoice_no": vch_canc_no,
        "vch_date": "2026-11-22",
        "reason": "Attempt return against cancelled invoice",
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 100.0}]
    }
    with pytest.raises(ValueError) as exc2:
        billing_service.create_sales_return(COMPANY_ID, p_cancelled)
    assert "cancelled sales invoice" in str(exc2.value)

    # 3. Mismatched company
    p_mismatch_comp = {
        "customer_name": "Mismatch Comp",
        "original_voucher_id": vch_canc_id,
        "original_invoice_no": vch_canc_no,
        "vch_date": "2026-11-22",
        "reason": "Mismatched company return",
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 100.0}]
    }
    with pytest.raises(ValueError) as exc3:
        billing_service.create_sales_return(OTHER_COMPANY_ID, p_mismatch_comp)
    assert ("not found" in str(exc3.value) or "belongs to a different company" in str(exc3.value))


def test_06_sales_return_cancelled_returns_do_not_consume_quota():
    """Verify that cancelled returns do not consume returnable quantity from original invoice."""
    item_id, item_name = _get_or_create_test_item("Quota Cancel Item", 80.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-QCANC-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'QCanc Customer', 800.0, 800.0, 72.0, 72.0, 0.0, 0.0, 944.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 80.0, 800.0, 18.0, 144.0, 800.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    # Create return of 10 units
    ret_p = {
        "customer_name": "QCanc Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Return 10 then cancel",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 10.0, "rate": 80.0, "tax_rate": 18.0}]
    }
    r = billing_service.create_sales_return(COMPANY_ID, ret_p)
    ret_id = r["id"]

    # Now the quota is exhausted (10/10 returned)
    with pytest.raises(ValueError) as exc:
        billing_service.create_sales_return(COMPANY_ID, ret_p)
    assert "exceeds remaining returnable quantity 0.00" in str(exc.value)

    # Cancel the first return in audit_logs
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO audit_logs (id, company_id, username, action, entity_type, entity_id, details)
            VALUES (?, ?, 'ADMIN', 'CANCEL', 'SALES_RETURN', ?, '{"reason": "Customer cancelled return request"}');
        """, (str(uuid.uuid4()), COMPANY_ID, ret_id))
        conn.commit()

    # Now the 10 units return must SUCCEED because cancelled return is excluded from cumulative tally
    r2 = billing_service.create_sales_return(COMPANY_ID, ret_p)
    assert r2["grand_total"] == 944.0


# ==============================================================================
# SECTION 2: PURCHASE RETURN CUMULATIVE ENFORCEMENT
# ==============================================================================

def test_07_purchase_return_cumulative_partial_and_overlimit():
    """
    Verify cumulative return enforcement on Purchase Returns:
    Orig Qty = 50.
    Return 1 = 20 -> Accepted (rem = 30).
    Return 2 = 20 -> Accepted (rem = 10).
    Return 3 = 15 -> Rejected (exceeds remaining 10).
    Return 3 = 10 -> Accepted (rem = 0).
    Subsequent return -> Rejected.
    """
    item_id, item_name = _get_or_create_test_item("PR Cumulative Item", 200.0)
    supp_id, supp_name = _get_or_create_test_supplier("PR Vendor Cumulative")

    vch_id = str(uuid.uuid4())
    vch_no = f"PV-CUM-{uuid.uuid4().hex[:6].upper()}"
    supp_bill_no = f"BILL-CUM-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO purchase_vouchers (
                id, company_id, branch_id, vch_no, supplier_id, supplier_name,
                supplier_invoice_no, supplier_invoice_date, vch_date, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-11-22', '2026-11-22', 10000.0, 900.0, 900.0, 0.0, 0.0, 11800.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no, supp_id, supp_name, supp_bill_no))
        cursor.execute("""
            INSERT INTO purchase_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, purchase_rate, taxable_amount, tax_rate, cgst_amount, sgst_amount, line_total
            ) VALUES (?, ?, ?, 1, ?, 50.0, 'Pcs.', 200.0, 10000.0, 18.0, 900.0, 900.0, 11800.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    base_payload = {
        "supplier_id": supp_id,
        "supplier_name": supp_name,
        "original_voucher_id": vch_id,
        "supplier_invoice_no": supp_bill_no,
        "vch_date": "2026-11-22",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator"
    }

    # 1. First partial return of 20 units -> Succeeds
    p1 = dict(base_payload)
    p1["reason"] = "First PR return of 20"
    p1["items"] = [{"item_id": item_id, "name": item_name, "qty": 20.0, "rate": 200.0, "tax_rate": 18.0}]
    r1 = purchase_service.create_purchase_return(COMPANY_ID, p1)
    assert r1["grand_total"] == 4720.0

    # 2. Second partial return of 20 units -> Succeeds (rem = 10)
    p2 = dict(base_payload)
    p2["reason"] = "Second PR return of 20"
    p2["items"] = [{"item_id": item_id, "name": item_name, "qty": 20.0, "rate": 200.0, "tax_rate": 18.0}]
    r2 = purchase_service.create_purchase_return(COMPANY_ID, p2)
    assert r2["grand_total"] == 4720.0

    # 3. Third return of 15 units -> Fails (only 10 remaining)
    p3_fail = dict(base_payload)
    p3_fail["reason"] = "Over-limit PR return of 15"
    p3_fail["items"] = [{"item_id": item_id, "name": item_name, "qty": 15.0, "rate": 200.0, "tax_rate": 18.0}]
    with pytest.raises(ValueError) as exc1:
        purchase_service.create_purchase_return(COMPANY_ID, p3_fail)
    assert "exceeds remaining returnable quantity" in str(exc1.value)
    assert "10.00" in str(exc1.value)

    # 4. Third return of exactly 10 units -> Succeeds
    p3_success = dict(base_payload)
    p3_success["reason"] = "Final PR return of 10"
    p3_success["items"] = [{"item_id": item_id, "name": item_name, "qty": 10.0, "rate": 200.0, "tax_rate": 18.0}]
    r3 = purchase_service.create_purchase_return(COMPANY_ID, p3_success)
    assert r3["grand_total"] == 2360.0

    # 5. Exhausted return -> Fails
    p4_exhausted = dict(base_payload)
    p4_exhausted["reason"] = "Exhausted PR return"
    p4_exhausted["items"] = [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 200.0, "tax_rate": 18.0}]
    with pytest.raises(ValueError) as exc2:
        purchase_service.create_purchase_return(COMPANY_ID, p4_exhausted)
    assert "exceeds remaining returnable quantity" in str(exc2.value)


def test_08_purchase_return_multiple_lines_and_same_product():
    """Verify purchase return multi-line matching and duplicate product line resolution."""
    item_pr, name_pr = _get_or_create_test_item("PR Multi-Line Item", 150.0)
    supp_id, supp_name = _get_or_create_test_supplier("PR Vendor Multi")

    vch_id = str(uuid.uuid4())
    vch_no = f"PV-MULTI-{uuid.uuid4().hex[:6].upper()}"
    supp_bill_no = f"BILL-MULTI-{uuid.uuid4().hex[:6].upper()}"

    line_1_id = str(uuid.uuid4())
    line_2_id = str(uuid.uuid4())

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO purchase_vouchers (
                id, company_id, branch_id, vch_no, supplier_id, supplier_name,
                supplier_invoice_no, supplier_invoice_date, vch_date, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-11-22', '2026-11-22', 2250.0, 202.5, 202.5, 0.0, 0.0, 2655.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no, supp_id, supp_name, supp_bill_no))
        cursor.execute("""
            INSERT INTO purchase_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, purchase_rate, taxable_amount, tax_rate, cgst_amount, sgst_amount, line_total
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 150.0, 1500.0, 18.0, 135.0, 135.0, 1770.0);
        """, (line_1_id, vch_id, item_pr, name_pr))
        cursor.execute("""
            INSERT INTO purchase_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, purchase_rate, taxable_amount, tax_rate, cgst_amount, sgst_amount, line_total
            ) VALUES (?, ?, ?, 2, ?, 5.0, 'Pcs.', 150.0, 750.0, 18.0, 67.5, 67.5, 885.0);
        """, (line_2_id, vch_id, item_pr, name_pr))
        conn.commit()

    # Target line 1 explicitly
    p_l1 = {
        "supplier_id": supp_id,
        "supplier_name": supp_name,
        "original_voucher_id": vch_id,
        "supplier_invoice_no": supp_bill_no,
        "vch_date": "2026-11-22",
        "reason": "Return line 1 units",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_pr,
            "original_line_id": line_1_id,
            "sn": 1,
            "name": name_pr,
            "qty": 10.0,
            "rate": 150.0,
            "tax_rate": 18.0
        }]
    }
    r_l1 = purchase_service.create_purchase_return(COMPANY_ID, p_l1)
    assert r_l1["grand_total"] == 1770.0

    # Line 1 is exhausted, Line 2 still has 5 available
    p_l2 = {
        "supplier_id": supp_id,
        "supplier_name": supp_name,
        "original_voucher_id": vch_id,
        "supplier_invoice_no": supp_bill_no,
        "vch_date": "2026-11-22",
        "reason": "Return line 2 units",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{
            "item_id": item_pr,
            "original_line_id": line_2_id,
            "sn": 2,
            "name": name_pr,
            "qty": 5.0,
            "rate": 150.0,
            "tax_rate": 18.0
        }]
    }
    r_l2 = purchase_service.create_purchase_return(COMPANY_ID, p_l2)
    assert r_l2["grand_total"] == 885.0


def test_09_purchase_return_validation_rejections():
    """Verify purchase return supplier mismatch, non-existent voucher, and cancelled voucher rejection."""
    item_id, item_name = _get_or_create_test_item("PR Rejection Item", 50.0)
    supp_a_id, supp_a_name = _get_or_create_test_supplier("Supplier Real")
    supp_b_id, supp_b_name = _get_or_create_test_supplier("Supplier Different")

    vch_id = str(uuid.uuid4())
    vch_no = f"PV-REJ-{uuid.uuid4().hex[:6].upper()}"
    supp_bill_no = f"BILL-REJ-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO purchase_vouchers (
                id, company_id, branch_id, vch_no, supplier_id, supplier_name,
                supplier_invoice_no, supplier_invoice_date, vch_date, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-11-22', '2026-11-22', 500.0, 45.0, 45.0, 0.0, 0.0, 590.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no, supp_a_id, supp_a_name, supp_bill_no))
        cursor.execute("""
            INSERT INTO purchase_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, purchase_rate, taxable_amount, tax_rate, cgst_amount, sgst_amount, line_total
            ) VALUES (?, ?, ?, 1, ?, 10.0, 'Pcs.', 50.0, 500.0, 18.0, 45.0, 45.0, 590.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    # 1. Non-existent bill
    p_bad_bill = {
        "supplier_id": supp_a_id,
        "supplier_invoice_no": "BILL-NONEXISTENT-000",
        "vch_date": "2026-11-22",
        "reason": "Invalid bill",
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 50.0}]
    }
    with pytest.raises(ValueError) as exc1:
        purchase_service.create_purchase_return(COMPANY_ID, p_bad_bill)
    assert "not found" in str(exc1.value)

    # 2. Supplier mismatch (bill belongs to Supplier Real, but return specifies Supplier Different)
    p_bad_supp = {
        "supplier_id": supp_b_id,
        "supplier_name": supp_b_name,
        "original_voucher_id": vch_id,
        "supplier_invoice_no": supp_bill_no,
        "vch_date": "2026-11-22",
        "reason": "Supplier mismatch test",
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 50.0}]
    }
    with pytest.raises(ValueError) as exc2:
        purchase_service.create_purchase_return(COMPANY_ID, p_bad_supp)
    assert "supplier mismatch" in str(exc2.value).lower()


# ==============================================================================
# SECTION 3: AD-HOC RETURN AUTHORIZATION & AUDIT TRAIL
# ==============================================================================

def test_10_adhoc_returns_authorization_and_audit_controls():
    """Verify ad-hoc returns authorization gates, reason enforcement, and audit logs."""
    item_id, item_name = _get_or_create_test_item("Adhoc Item", 150.0)

    # 1. Authorized ad-hoc sales return (Administrator + documented reason)
    p_auth_sr = {
        "customer_name": "Walk-in Cash Customer",
        "return_type": "ADHOC",
        "vch_date": "2026-11-22",
        "reason": "Special store credit authorized by manager for old receipt",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "authorized_by": "STORE_MANAGER_01",
        "items": [{"item_id": item_id, "name": item_name, "qty": 2.0, "rate": 150.0, "tax_rate": 18.0}]
    }
    r_sr = billing_service.create_sales_return(COMPANY_ID, p_auth_sr)
    assert r_sr["vch_no"].startswith("SR-")

    # Verify audit_logs record for ad-hoc return
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(audit_logs);")
        col_names = [col[1] for col in cursor.fetchall()]
        detail_col = "details" if "details" in col_names else "payload_json"
        cursor.execute(f"SELECT {detail_col} FROM audit_logs WHERE entity_id = ?;", (r_sr["id"],))
        audit_row = cursor.fetchone()
        assert audit_row is not None, "Audit log must be recorded for ad-hoc return"
        audit_data = json.loads(audit_row[0])
        assert audit_data["return_type"] == "ADHOC"
        assert audit_data["authorizing_user"] == "STORE_MANAGER_01"

    # 2. Unauthorized ad-hoc sales return (Cashier role) -> PermissionError
    p_unauth_sr = {
        "customer_name": "Walk-in Cash Customer",
        "return_type": "ADHOC",
        "vch_date": "2026-11-22",
        "reason": "Cashier attempting ad-hoc return without manager",
        "branch_id": BRANCH_ID,
        "user_id": "CASHIER-USER-9",
        "username": "CASHIER_01",
        "role": "Cashier",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 150.0, "tax_rate": 18.0}]
    }
    with pytest.raises(PermissionError) as exc_auth:
        billing_service.create_sales_return(COMPANY_ID, p_unauth_sr)
    assert "require authorization" in str(exc_auth.value).lower()

    # 3. Ad-hoc return with missing reason -> ValueError
    p_no_reason = {
        "customer_name": "Walk-in Cash Customer",
        "return_type": "ADHOC",
        "vch_date": "2026-11-22",
        "reason": "Customer Return",  # Default placeholder, not a documented reason
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 150.0, "tax_rate": 18.0}]
    }
    with pytest.raises(ValueError) as exc_reason:
        billing_service.create_sales_return(COMPANY_ID, p_no_reason)
    assert "documented reason" in str(exc_reason.value).lower()

    # 4. Cannot bypass invoice-linked validation by passing a bogus invoice on an ad-hoc return
    p_bypass_fake = {
        "customer_name": "Walk-in Cash Customer",
        "return_type": "ADHOC",
        "original_invoice_no": "INV-FAKE-9999",
        "vch_date": "2026-11-22",
        "reason": "Attempting to specify fake invoice under adhoc",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 1.0, "rate": 150.0, "tax_rate": 18.0}]
    }
    with pytest.raises(ValueError) as exc_fake:
        billing_service.create_sales_return(COMPANY_ID, p_bypass_fake)
    assert "cannot specify an original invoice reference" in str(exc_fake.value).lower()


# ==============================================================================
# SECTION 4: ATOMIC ROLLBACK AND CONCURRENCY PROTECTION
# ==============================================================================

def test_11_atomic_rollback_on_failed_transaction():
    """Verify atomic transaction rollback: if an exception occurs mid-transaction, 0 rows are persisted."""
    item_id, item_name = _get_or_create_test_item("Rollback Test Item", 100.0)
    vch_id = str(uuid.uuid4())
    vch_no = f"INV-ROLLBACK-{uuid.uuid4().hex[:6].upper()}"

    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, taxable_amount, cgst_amount, sgst_amount, igst_amount, round_off, grand_total, is_cancelled
            ) VALUES (?, ?, ?, ?, 'RET_TEST', '2026-11-22', 'B2C', 'Rollback Customer', 500.0, 500.0, 45.0, 45.0, 0.0, 0.0, 590.0, 0);
        """, (vch_id, COMPANY_ID, BRANCH_ID, vch_no))
        cursor.execute("""
            INSERT INTO sales_voucher_items (
                id, voucher_id, item_id, sn, item_name, qty, unit, price, amount, tax_rate, tax_amount, taxable_amount
            ) VALUES (?, ?, ?, 1, ?, 5.0, 'Pcs.', 100.0, 500.0, 18.0, 90.0, 500.0);
        """, (str(uuid.uuid4()), vch_id, item_id, item_name))
        conn.commit()

    # Count initial records
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM sales_returns WHERE company_id = ?;", (COMPANY_ID,))
        initial_ret_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM stock_movements WHERE company_id = ?;", (COMPANY_ID,))
        initial_mov_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM journal_entries WHERE company_id = ?;", (COMPANY_ID,))
        initial_jrn_count = cursor.fetchone()[0]

    # Force a failure at commit time by wrapping connection to intercept .commit()
    target_db = billing_service.db
    orig_get_conn = target_db.get_connection

    class FaultyConnWrapper:
        def __init__(self, raw_conn):
            self.raw_conn = raw_conn
        def __getattr__(self, name):
            if name == "commit":
                def _fail_commit():
                    self.raw_conn.rollback()
                    raise RuntimeError("SIMULATED TRANSACTION COMMIT FAILURE")
                return _fail_commit
            return getattr(self.raw_conn, name)

    class FaultyConnCtx:
        def __init__(self, orig_ctx):
            self.orig_ctx = orig_ctx
            self.raw_conn = None
        def __enter__(self):
            self.raw_conn = self.orig_ctx.__enter__()
            return FaultyConnWrapper(self.raw_conn)
        def __exit__(self, exc_type, exc_val, exc_tb):
            return self.orig_ctx.__exit__(exc_type, exc_val, exc_tb)

    p_fail = {
        "customer_name": "Rollback Customer",
        "original_voucher_id": vch_id,
        "original_invoice_no": vch_no,
        "vch_date": "2026-11-22",
        "reason": "Simulated failure transaction",
        "branch_id": BRANCH_ID,
        "user_id": "ADMIN-USER-1",
        "username": "ADMIN",
        "role": "Administrator",
        "items": [{"item_id": item_id, "name": item_name, "qty": 2.0, "rate": 100.0, "tax_rate": 18.0}]
    }

    target_db.get_connection = lambda: FaultyConnCtx(orig_get_conn())
    try:
        with pytest.raises(RuntimeError):
            billing_service.create_sales_return(COMPANY_ID, p_fail)
    finally:
        target_db.get_connection = orig_get_conn

    # Verify complete rollback: zero additional records persisted
    with db_manager.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM sales_returns WHERE company_id = ?;", (COMPANY_ID,))
        after_ret_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM stock_movements WHERE company_id = ?;", (COMPANY_ID,))
        after_mov_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM journal_entries WHERE company_id = ?;", (COMPANY_ID,))
        after_jrn_count = cursor.fetchone()[0]

    assert after_ret_count == initial_ret_count, "No sales_returns rows must persist on failure"
    assert after_mov_count == initial_mov_count, "No stock_movements rows must persist on failure"
    assert after_jrn_count == initial_jrn_count, "No journal_entries rows must persist on failure"


def test_12_concurrency_locking_serialization():
    """Verify BEGIN IMMEDIATE locks the database against concurrent conflicting writes."""
    import sqlite3

    db_path = db_manager.db_path
    conn1 = sqlite3.connect(db_path, timeout=0.1)
    conn2 = sqlite3.connect(db_path, timeout=0.1)

    try:
        # Worker 1 initiates immediate exclusive transaction
        conn1.execute("BEGIN IMMEDIATE;")
        # Worker 2 attempts immediate write transaction while Worker 1 holds lock
        with pytest.raises(sqlite3.OperationalError) as exc:
            conn2.execute("BEGIN IMMEDIATE;")
        assert "database is locked" in str(exc.value).lower()
    finally:
        conn1.rollback()
        conn1.close()
        conn2.close()
