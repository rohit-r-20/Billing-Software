"""
Tests for Phase 2.8: Targeted Desktop Defect Repair
Verifies:
1. app.js compiles cleanly with 0 syntax errors.
2. Desktop bridge getStockItemLedger safely serializes SQLite datetime values to valid JSON.
3. Movement quantities, balances, and unit costs remain accurate.
4. Error handling rejects unauthenticated and cross-company requests.
"""
import json
import subprocess
import uuid
import pytest
from pathlib import Path

from db.database import db_manager
from desktop.web_bridge import BackendBridge


def test_defect_1_app_js_syntax_clean():
    """Verify app.js has zero syntax errors."""
    app_js_path = Path("app.js")
    assert app_js_path.exists(), "app.js must exist"
    res = subprocess.run(["node", "-c", str(app_js_path)], capture_output=True, text=True)
    assert res.returncode == 0, f"app.js syntax error: {res.stderr}"


def test_defect_2_stock_ledger_datetime_serialization(qt_app):
    """Verify getStockItemLedger handles datetime serialization in SQLite cleanly."""
    db_manager.run_migrations()

    bridge = BackendBridge()

    # 1. Unauthenticated request must reject
    unauth_resp = json.loads(bridge.getStockItemLedger("COMP0001", "nonexistent-item", ""))
    assert unauth_resp["success"] is False
    assert "Authentication required" in unauth_resp["error"]

    # 2. Authenticate
    auth_resp = json.loads(bridge.authenticateUser("COMP0001", "A", "a"))
    assert auth_resp["success"] is True
    cid = auth_resp["data"]["id"]
    bid = auth_resp["data"]["branchId"]

    # 3. Cross-company request must reject
    cross_resp = json.loads(bridge.getStockItemLedger("cd064e32-7201-4af5-9772-991447d06504", "nonexistent-item", ""))
    assert cross_resp["success"] is False
    assert "Access denied" in cross_resp["error"]

    # 4. Create an item and record a purchase with landed cost
    item_code = uuid.uuid4().hex[:6].upper()
    item_resp = json.loads(bridge.saveItem(cid, json.dumps({
        "name": f"P28 COMMODITY {item_code}",
        "unit": "Pcs.",
        "purc_price": 50.0,
        "sale_price": 75.0,
        "tax_rate": 18.0,
        "op_stock_qty": 10.0
    })))
    assert item_resp["success"] is True
    item_id = item_resp["data"]["id"]

    supp_code = f"SUPP-{uuid.uuid4().hex[:6].upper()}"
    supp_resp = json.loads(bridge.saveSupplier(cid, json.dumps({
        "name": f"P28 SUPPLIER {supp_code}",
        "code": supp_code,
        "mobile": "9876543210"
    })))
    assert supp_resp["success"] is True
    supp_id = supp_resp["data"]["id"]

    pur_payload = {
        "voucher_type": "PURCHASE",
        "supplier_id": supp_id,
        "supplier_name": supp_resp["data"]["name"],
        "supplier_invoice_no": f"SINV-{uuid.uuid4().hex[:6].upper()}",
        "supplier_invoice_date": "2026-11-19",
        "bill_no": f"BILL-{uuid.uuid4().hex[:6].upper()}",
        "bill_date": "2026-11-19",
        "branch_id": bid,
        "freight_charges": 20.0,
        "handling_charges": 30.0,
        "items": [{
            "item_id": item_id,
            "item_name": item_resp["data"]["name"],
            "qty": 10.0,
            "rate": 50.0,
            "tax_rate": 18.0,
            "unit": "Pcs."
        }]
    }
    pur_resp = json.loads(bridge.createPurchaseVoucher(cid, json.dumps(pur_payload)))
    assert pur_resp["success"] is True, f"Purchase creation failed: {pur_resp}"

    # 5. Call getStockItemLedger via bridge
    raw_ledger = bridge.getStockItemLedger(cid, item_id, bid)
    assert isinstance(raw_ledger, str)
    parsed_ledger = json.loads(raw_ledger)

    assert parsed_ledger["success"] is True, f"Expected success: True, got {parsed_ledger}"
    data = parsed_ledger["data"]

    # Datetime in item must be serialized as string
    assert isinstance(data["item"]["created_at"], str)

    # Ledger entries verification
    ledger = data["ledger"]
    assert len(ledger) == 2
    # Opening entry: 10.0
    assert ledger[0]["transaction_type"] == "Opening Stock"
    assert ledger[0]["inward_qty"] == 10.0
    assert ledger[0]["running_balance"] == 10.0
    # Purchase entry: 10.0 inward @ landed cost 50 + (20+30)/10 = 55.0
    assert ledger[1]["transaction_type"] == "PURCHASE"
    assert ledger[1]["inward_qty"] == 10.0
    assert ledger[1]["unit_cost"] == 55.0
    assert ledger[1]["running_balance"] == 20.0

    assert data["closing_balance"] == 20.0
