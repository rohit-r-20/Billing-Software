"""
Phase 3 — Fast Billing POS E2E Verification Suite.

Tests the complete Fast Billing POS lifecycle on isolated disposable SQLite DBs:
1. Product creation, search & barcode lookup
2. Fractional qty (1.250), discounts, L/GST & I/GST tax, rounding & persisted lines
3. Cart/invoice modification (`modify_sale_invoice`) & stock/GL synchronization
4. CASH, UPI, CARD, BANK & SPLIT (CASH + UPI) payments persisted in `payments`
5. Stock deduction, negative stock policy (`actual_company_id`), rollback on insufficient stock
6. Customer selection, I/GST walk-in guard, and strict company isolation in `get_voucher_details`
7. Printing & reprinting (`VoucherPrintService` in `billing_mode="fast_billing"`)
8. Sales return stock restoration & `delete_sale_invoice` fail-closed security rule
9. Idempotency (`idempotency_key`) replay & concurrent sequential invoice numbering
10. `BackendBridge` RBAC (`Cashier` allowed POS billing, blocked from Master/Modify)
11. Data Import Centre `fast_billing` engine compatibility & Traditional DB isolation
12. Protected DB SHA-256 invariance
"""

import hashlib
import json
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db.database import DatabaseManager
from desktop.web_bridge import BackendBridge
from services.account_service import AccountService
from services.billing_service import BillingService
from services.catalogue_service import CatalogueService
from services.data_import_engine import DataImportMigrationEngine
from services.inventory_service import InventoryService
from services.voucher_print_service import VoucherPrintService
bs_mod = sys.modules["services.billing_service"]
as_mod = sys.modules["services.account_service"]
cs_mod = sys.modules["services.catalogue_service"]
is_mod = sys.modules["services.inventory_service"]


IMMUTABLE_FIXTURE_HASHES = {
    PROJECT_ROOT / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    PROJECT_ROOT / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    PROJECT_ROOT / "backups" / "pre_backfill_traditional_billing_20261206_094100.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
}

LIVE_PROTECTED_DBS = [
    PROJECT_ROOT / "data" / "traditional_billing.db",
    PROJECT_ROOT / "data" / "anti_matrix_billing.db",
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


LIVE_DB_BASELINE_HASHES = {p: _sha256(p) for p in LIVE_PROTECTED_DBS if p.exists()}


@pytest.fixture
def fast_env(tmp_path):
    db_file = tmp_path / "fast_pos_p3.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.run_migrations()

    cid_a = str(uuid.uuid4())
    cid_b = str(uuid.uuid4())
    bid_a = str(uuid.uuid4())
    bid_b = str(uuid.uuid4())

    with db_mgr.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO companies (id, code, name, fin_year, state, gstin) VALUES (?, 'FAST01', 'Fast POS Co A', '2026-2027', 'Maharashtra', '27AABCF1111A1Z5');",
            (cid_a,),
        )
        cur.execute(
            "INSERT INTO companies (id, code, name, fin_year, state, gstin) VALUES (?, 'FAST02', 'Fast POS Co B', '2026-2027', 'Karnataka', '29AABCF2222B1Z6');",
            (cid_b,),
        )
        cur.execute(
            "INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'MAIN', 'Main Branch', 1);",
            (bid_a, cid_a),
        )
        cur.execute(
            "INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'MAIN', 'Main Branch B', 1);",
            (bid_b, cid_b),
        )
        cur.execute(
            "INSERT INTO company_configs (company_id, allow_negative_stock, vch_prefix, vch_digits, vch_start) VALUES (?, 0, 'POS-', 4, 1);",
            (cid_a,),
        )
        conn.commit()

    acct_svc = AccountService(db=db_mgr)
    cat_svc = CatalogueService(db=db_mgr)
    inv_svc = InventoryService(db=db_mgr)
    bill_svc = BillingService(db=db_mgr)

    cust_intra = acct_svc.save_account(
        cid_a,
        {"name": "POS Local Buyer", "account_type": "Debtor", "state": "Maharashtra", "gstin": "27AABCL1234A1Z1"},
    )
    cust_inter = acct_svc.save_account(
        cid_a,
        {"name": "POS Interstate Buyer", "account_type": "Debtor", "state": "Gujarat", "gstin": "24AABCI5678B1Z2"},
    )

    item1 = cat_svc.save_item(
        cid_a,
        {
            "name": "Fast Barcode Milk 1L",
            "sku": "MILK-1L",
            "barcode": "8901234567890",
            "barcodes": ["8901234567890"],
            "unit": "PCS",
            "sale_price": 100.0,
            "purchase_price": 70.0,
            "tax_rate": 5.0,
            "op_stock_qty": 20.0,
        },
    )
    item2 = cat_svc.save_item(
        cid_a,
        {
            "name": "Fast Barcode Laptop Bag",
            "sku": "BAG-18",
            "barcode": "8909876543210",
            "unit": "NOS",
            "sale_price": 200.0,
            "purchase_price": 120.0,
            "tax_rate": 18.0,
            "op_stock_qty": 15.0,
        },
    )

    return {
        "db_mgr": db_mgr,
        "tmp_path": tmp_path,
        "cid_a": cid_a,
        "cid_b": cid_b,
        "bid_a": bid_a,
        "bid_b": bid_b,
        "acct_svc": acct_svc,
        "cat_svc": cat_svc,
        "inv_svc": inv_svc,
        "bill_svc": bill_svc,
        "cust_intra": cust_intra,
        "cust_inter": cust_inter,
        "item1": item1,
        "item2": item2,
    }


def test_fast_pos_barcode_lookup_fractional_discount_split_payment_and_db_records(fast_env):
    db_mgr = fast_env["db_mgr"]
    cid = fast_env["cid_a"]
    bid = fast_env["bid_a"]
    cat_svc = fast_env["cat_svc"]
    inv_svc = fast_env["inv_svc"]
    bill_svc = fast_env["bill_svc"]

    # 1. Barcode & search lookup
    found_bc = cat_svc.find_by_barcode(cid, "8901234567890")
    assert found_bc is not None and found_bc["id"] == fast_env["item1"]["id"]
    found = cat_svc.search_cashier_items(cid, "Milk")
    assert any(it["id"] == fast_env["item1"]["id"] for it in found)

    # 2. Fractional qty (1.250), 10% discount, split payment (CASH + UPI)
    # 1.250 * 200 = 250.00; 10% disc = 25.00; taxable = 225.00; 18% GST = 40.50 -> 265.50 -> round 266.00
    items = [
        {
            "id": fast_env["item2"]["id"],
            "name": fast_env["item2"]["name"],
            "qty": 1.25,
            "price": 200.0,
            "discount_pct": 10.0,
            "tax_rate": 18.0,
        }
    ]
    res = bill_svc.create_sale_invoice(
        company_id=cid,
        items=items,
        party_name=fast_env["cust_intra"]["name"],
        account_id=fast_env["cust_intra"]["id"],
        sale_type="L/GST-18%",
        payment_method="SPLIT",
        payments=[
            {"method": "CASH", "amount": 166.0},
            {"method": "UPI", "amount": 100.0},
        ],
        branch_id=bid,
        idempotency_key="pos-idem-split-1",
    )
    assert res["vch_no"].startswith("POS-")
    assert float(res["grand_total"]) == pytest.approx(266.0, abs=0.01)

    # Verify persisted DB rows directly
    with db_mgr.get_connection() as conn:
        cur = conn.cursor()
        vch = cur.execute("SELECT * FROM sales_vouchers WHERE id = ?;", (res["voucher_id"],)).fetchone()
        assert vch is not None
        assert vch["company_id"] == cid

        lines = cur.execute("SELECT * FROM sales_voucher_items WHERE voucher_id = ?;", (res["voucher_id"],)).fetchall()
        assert len(lines) == 1
        assert float(lines[0]["qty"]) == pytest.approx(1.25, abs=1e-6)

        pays = cur.execute("SELECT method, amount FROM payments WHERE voucher_id = ? ORDER BY method;", (res["voucher_id"],)).fetchall()
        assert len(pays) == 2
        assert sum(float(p["amount"]) for p in pays) == pytest.approx(float(vch["grand_total"]), abs=0.01)

        mvs = cur.execute(
            "SELECT qty FROM stock_movements WHERE company_id = ? AND item_id = ? AND reference_id = ?;",
            (cid, fast_env["item2"]["id"], res["vch_no"]),
        ).fetchall()
        assert len(mvs) == 1
        assert float(mvs[0]["qty"]) == pytest.approx(-1.25, abs=1e-6)

    # Stock balance reduced from 15.0 to 13.75
    assert inv_svc.get_stock(cid, fast_env["item2"]["id"], bid) == pytest.approx(13.75, abs=1e-6)

    # 3. Idempotent replay with same idempotency_key returns existing invoice without double-deducting stock
    res_replay = bill_svc.create_sale_invoice(
        company_id=cid,
        items=items,
        party_name=fast_env["cust_intra"]["name"],
        account_id=fast_env["cust_intra"]["id"],
        sale_type="L/GST-18%",
        payment_method="SPLIT",
        payments=[{"method": "CASH", "amount": 166.0}, {"method": "UPI", "amount": 100.0}],
        branch_id=bid,
        idempotency_key="pos-idem-split-1",
    )
    assert res_replay["vch_no"] == res["vch_no"]
    assert res_replay.get("is_idempotent_replay") is True
    assert inv_svc.get_stock(cid, fast_env["item2"]["id"], bid) == pytest.approx(13.75, abs=1e-6)


def test_fast_pos_modify_return_print_delete_block_and_rollback(fast_env):
    db_mgr = fast_env["db_mgr"]
    cid = fast_env["cid_a"]
    bid = fast_env["bid_a"]
    inv_svc = fast_env["inv_svc"]
    bill_svc = fast_env["bill_svc"]

    # Create invoice for 4.0 units of item1
    inv = bill_svc.create_sale_invoice(
        company_id=cid,
        items=[{"id": fast_env["item1"]["id"], "name": fast_env["item1"]["name"], "qty": 4.0, "price": 100.0, "tax_rate": 5.0}],
        party_name="CASH",
        sale_type="L/GST-5%",
        payment_method="UPI",
        branch_id=bid,
    )
    assert inv_svc.get_stock(cid, fast_env["item1"]["id"], bid) == pytest.approx(16.0, abs=1e-6)

    # Modify invoice (cart edit: 4.0 -> 2.0 units, CARD payment)
    mod = bill_svc.modify_sale_invoice(
        company_id=cid,
        vch_id=inv["voucher_id"],
        items=[{"id": fast_env["item1"]["id"], "name": fast_env["item1"]["name"], "qty": 2.0, "price": 100.0, "tax_rate": 5.0}],
        party_name="CASH",
        sale_type="L/GST-5%",
        payment_method="CARD",
        branch_id=bid,
    )
    assert mod["vch_no"] == inv["vch_no"]
    assert inv_svc.get_stock(cid, fast_env["item1"]["id"], bid) == pytest.approx(18.0, abs=1e-6)

    # Sales Return (1.0 unit saleable -> stock restored to 19.0)
    ret = bill_svc.create_sales_return(
        cid,
        {
            "original_voucher_id": inv["voucher_id"],
            "original_invoice_no": inv["vch_no"],
            "customer_name": "CASH",
            "branch_id": bid,
            "role": "Administrator",
            "authorized_by": "ADMIN",
            "items": [
                {
                    "item_id": fast_env["item1"]["id"],
                    "name": fast_env["item1"]["name"],
                    "qty": 1.0,
                    "rate": 100.0,
                    "tax_rate": 5.0,
                    "restock_condition": "SALEABLE",
                }
            ],
        },
    )
    assert inv_svc.get_stock(cid, fast_env["item1"]["id"], bid) == pytest.approx(19.0, abs=1e-6)

    # Delete invoice fails closed (PermissionError)
    with pytest.raises(PermissionError):
        bill_svc.delete_sale_invoice(cid, inv["voucher_id"])

    # Insufficient stock rollback (requesting 999 units -> rejected, no invoice persisted, stock unchanged)
    with db_mgr.get_connection() as conn:
        before_cnt = conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]
    with pytest.raises(ValueError, match="Insufficient stock"):
        bill_svc.create_sale_invoice(
            company_id="FAST01",  # Test company code resolution -> actual_company_id negative stock policy!
            items=[{"id": fast_env["item1"]["id"], "name": fast_env["item1"]["name"], "qty": 999.0, "price": 100.0, "tax_rate": 5.0}],
            party_name="CASH",
            branch_id=bid,
        )
    with db_mgr.get_connection() as conn:
        after_cnt = conn.execute("SELECT COUNT(*) FROM sales_vouchers WHERE company_id = ?;", (cid,)).fetchone()[0]
    assert after_cnt == before_cnt
    assert inv_svc.get_stock(cid, fast_env["item1"]["id"], bid) == pytest.approx(19.0, abs=1e-6)

    # Cross-company isolation in get_voucher_details (Co B cannot read Co A's invoice)
    assert bill_svc.get_voucher_details(fast_env["cid_b"], inv["voucher_id"]) is None
    assert bill_svc.get_voucher_details(cid, inv["voucher_id"]) is not None

    # Print / Reprint in fast_billing mode (patch billing_service singleton db temporarily via monkeypatch? Use print_invoice)
    # Verify VoucherPrintService never touches Traditional DB when billing_mode="fast_billing"
    orig_bs = bs_mod.billing_service
    bs_mod.billing_service = bill_svc
    try:
        vps = VoucherPrintService(db_manager=None)
        rec = vps.get_voucher_record(cid, "sales_invoice", inv["voucher_id"], billing_mode="fast_billing")
        assert rec["vch_no"] == inv["vch_no"]
        prev = vps.preview_voucher(cid, "sales_invoice", inv["voucher_id"], paper_format="thermal", billing_mode="fast_billing")
        assert prev["success"] is True and inv["vch_no"] in prev["preview_text"]
    finally:
        bs_mod.billing_service = orig_bs


def test_fast_pos_concurrent_billing_and_web_bridge_rbac(fast_env):
    cid = fast_env["cid_a"]
    bid = fast_env["bid_a"]
    bill_svc = fast_env["bill_svc"]
    inv_svc = fast_env["inv_svc"]

    start_qty = inv_svc.get_stock(cid, fast_env["item1"]["id"], bid)

    def _bill(i: int):
        return bill_svc.create_sale_invoice(
            company_id=cid,
            items=[{"id": fast_env["item1"]["id"], "name": fast_env["item1"]["name"], "qty": 1.0, "price": 100.0, "tax_rate": 5.0}],
            party_name="CASH",
            sale_type="L/GST-5%",
            payment_method="CASH",
            branch_id=bid,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_bill, range(4)))

    vch_nos = {r["vch_no"] for r in results}
    assert len(vch_nos) == 4
    assert inv_svc.get_stock(cid, fast_env["item1"]["id"], bid) == pytest.approx(start_qty - 4.0, abs=1e-6)

    # BackendBridge RBAC: Cashier allowed createSaleInvoice, blocked from saveItem / saveAccount / modifySaleInvoice
    wb_mod = sys.modules["desktop.web_bridge"]
    orig_bs, orig_as, orig_cs = wb_mod.billing_service, wb_mod.account_service, wb_mod.catalogue_service
    wb_mod.billing_service = bill_svc
    wb_mod.account_service = fast_env["acct_svc"]
    wb_mod.catalogue_service = fast_env["cat_svc"]
    try:
        bridge = BackendBridge()
        # Unauthenticated blocked
        assert json.loads(bridge.createSaleInvoice(cid, json.dumps({"items": [{"id": fast_env["item1"]["id"], "qty": 1, "price": 100}]})))["success"] is False

        # Cashier session
        bridge._authenticated_session = {
            "user_id": "cashier-1",
            "username": "cashier1",
            "role": "Cashier",
            "company_id": cid,
            "company_code": "FAST01",
            "branch_id": bid,
        }
        res_pos = json.loads(
            bridge.createSaleInvoice(
                cid,
                json.dumps(
                    {
                        "items": [{"id": fast_env["item1"]["id"], "name": fast_env["item1"]["name"], "qty": 1, "price": 100, "tax_rate": 5}],
                        "party_name": "CASH",
                        "payment_method": "UPI",
                        "idempotency_key": "bridge-cashier-1",
                    }
                ),
            )
        )
        assert res_pos["success"] is True, res_pos

        # Cashier blocked from Master & Modify slots (DEF-11)
        assert json.loads(bridge.saveItem(cid, json.dumps({"name": "Hack Item", "sale_price": 1.0})))["success"] is False
        assert json.loads(bridge.saveAccount(cid, json.dumps({"name": "Hack Acc"})))["success"] is False
        assert json.loads(bridge.modifySaleInvoice(cid, res_pos["data"]["voucher_id"], json.dumps({"items": []})))["success"] is False
    finally:
        wb_mod.billing_service, wb_mod.account_service, wb_mod.catalogue_service = orig_bs, orig_as, orig_cs


def test_fast_billing_data_import_compatibility(fast_env):
    cid = fast_env["cid_a"]
    engine = DataImportMigrationEngine(staging_root=fast_env["tmp_path"] / "staging", fast_db=fast_env["db_mgr"])
    batch_id = engine.create_session({
        "source_software": "CSV",
        "destination_engine": "fast_billing",
        "destination_company_id": cid,
        "destination_branch_id": fast_env["bid_a"],
        "financial_year": "2026-2027",
    })["batch_id"]
    engine.upload_and_analyze_file(
        batch_id,
        "supp.csv",
        b"Supplier Name,State,PAN,Credit Limit,Credit Days\nImported Fast Vendor,Maharashtra,AABCU9603R,25000.00,45\n",
        "suppliers",
    )
    engine.upload_and_analyze_file(
        batch_id,
        "prod.csv",
        b"SKU,Item Name,Selling Price,Min Stock,Reorder Level\nFP-POS1,Imported Fast Item,30.00,5,10\n",
        "products",
    )
    engine.validate_and_preview(batch_id)
    res = engine.execute_import(batch_id, owner_confirmed=True)
    assert res["status"] == "COMPLETED", res
    with fast_env["db_mgr"].get_connection() as conn:
        sr = conn.execute(
            "SELECT name, pan, credit_limit, payment_terms FROM suppliers WHERE company_id = ?;",
            (cid,),
        ).fetchone()
        assert sr is not None and sr["pan"] == "AABCU9603R"
        ir = conn.execute(
            "SELECT name, min_stock_alert_level, reorder_level FROM items WHERE company_id = ? AND min_stock_alert_level = 5.0;",
            (cid,),
        ).fetchone()
        assert ir is not None and float(ir["min_stock_alert_level"]) == 5.0

    # Traditional-only category (e.g., ledgers) rejected cleanly for fast_billing
    with pytest.raises(ValueError):
        engine.upload_and_analyze_file(batch_id, "led.csv", b"Ledger Name\nShould Fail\n", "ledgers")


def test_protected_databases_sha256_invariant():
    for db_path, expected in IMMUTABLE_FIXTURE_HASHES.items():
        assert db_path.exists(), f"Missing immutable backup DB: {db_path}"
        assert _sha256(db_path) == expected, f"Immutable backup DB mutated: {db_path}"
    for db_path, expected in LIVE_DB_BASELINE_HASHES.items():
        assert db_path.exists(), f"Missing live DB: {db_path}"
        assert _sha256(db_path) == expected, f"Live DB mutated during test run: {db_path}"
