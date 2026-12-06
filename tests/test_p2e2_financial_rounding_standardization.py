"""
Phase 2E.2 — Financial Rounding Standardization & Journal Balancing Tests
Tests unified Decimal ROUND_HALF_UP arithmetic across:
- Sales invoice & Fast Billing calculations (L/GST CGST+SGST, I/GST, inclusive, discounts, round-off)
- Purchase invoice calculations (intermediate quantization, freight/handling landed cost, round-off)
- Sales Returns & Purchase Returns (ROUND_HALF_UP vs banker's rounding, multi-line non-drift, IGST preservation)
- Single-journal Purchase Return reversal & double-entry journal balancing
- Partial returns & company-wide Trial Balance reconciliation
- Historical finalized transaction preservation
"""
import uuid
import sqlite3
from decimal import Decimal
import pytest

from db.database import DatabaseManager
from services.tax_service import TaxService, to_decimal, round_money, round_rupee
from services.billing_service import BillingService
from services.purchase_service import PurchaseService
from services.accounting_service import AccountingService
from services.supplier_service import SupplierService
from services.reporting_service import ReportingService


@pytest.fixture
def isolated_fin_env(tmp_path):
    """Creates a clean isolated SQLite DatabaseManager and seeded company/branch/items/parties."""
    db_file = tmp_path / "p2e2_rounding.db"
    db = DatabaseManager(f"sqlite:///{db_file}")
    db.run_migrations()

    comp_id = str(uuid.uuid4())
    branch_id = str(uuid.uuid4())
    godown_id = str(uuid.uuid4())
    cust_local_id = str(uuid.uuid4())
    cust_inter_id = str(uuid.uuid4())
    supp_local_id = str(uuid.uuid4())
    supp_inter_id = str(uuid.uuid4())
    item1_id = str(uuid.uuid4())
    item2_id = str(uuid.uuid4())

    with db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO companies (id, code, name, gstin, state, fin_year, username, password_hash)
            VALUES (?, 'P2E2', 'Phase 2E2 Trading Pvt Ltd', '33AAACP2E21A1Z5', 'Tamilnadu', '2026-2027', 'admin', 'hash');
            """,
            (comp_id,),
        )
        cur.execute(
            """
            INSERT INTO company_configs (company_id, vch_start, vch_digits, vch_prefix, default_tax, auto_round, allow_negative_stock)
            VALUES (?, 1, 4, '', 18.0, 1, 1);
            """,
            (comp_id,),
        )
        cur.execute(
            """
            INSERT INTO branches (id, company_id, code, name, is_default)
            VALUES (?, ?, 'BR01', 'Main Branch', 1);
            """,
            (branch_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO godowns (id, company_id, branch_id, code, name, is_default)
            VALUES (?, ?, ?, 'MAIN', 'Main Store', 1);
            """,
            (godown_id, comp_id, branch_id),
        )
        cur.execute(
            """
            INSERT INTO accounts (id, company_id, name, account_group, state, customer_category, is_active)
            VALUES (?, ?, 'Local Buyer Co', 'Sundry Debtors', 'Tamilnadu', 'Direct Customer', 1);
            """,
            (cust_local_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO accounts (id, company_id, name, account_group, state, customer_category, is_active)
            VALUES (?, ?, 'Karnataka Inter Buyer', 'Sundry Debtors', 'Karnataka', 'Commercial', 1);
            """,
            (cust_inter_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO suppliers (id, company_id, code, name, state, gstin, opening_balance, current_balance, is_active)
            VALUES (?, ?, 'SUP-LOC', 'Local Steel Agency', 'Tamilnadu', '33AAAPL0001A1Z1', 0.0, 0.0, 1);
            """,
            (supp_local_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO suppliers (id, company_id, code, name, state, gstin, opening_balance, current_balance, is_active)
            VALUES (?, ?, 'SUP-INT', 'Maharashtra Vendors', 'Maharashtra', '27AAAPM0002B1Z2', 0.0, 0.0, 1);
            """,
            (supp_inter_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO items (id, company_id, name, alias, unit, sales_price, purc_price, mrp, tax_category, op_stock_qty, is_active)
            VALUES (?, ?, 'Precision Bolt 10mm', 'PB10', 'Pcs.', 33.33, 25.00, 40.00, 'GST 18%', 500.0, 1);
            """,
            (item1_id, comp_id),
        )
        cur.execute(
            """
            INSERT INTO items (id, company_id, name, alias, unit, sales_price, purc_price, mrp, tax_category, op_stock_qty, is_active)
            VALUES (?, ?, 'Copper Washer', 'CW05', 'Pcs.', 10.05, 8.00, 15.00, 'GST 5%', 500.0, 1);
            """,
            (item2_id, comp_id),
        )
        for it_id in (item1_id, item2_id):
            cur.execute(
                """
                INSERT INTO stock_balances (id, company_id, branch_id, item_id, current_qty)
                VALUES (?, ?, ?, ?, 500.0);
                """,
                (str(uuid.uuid4()), comp_id, branch_id, it_id),
            )
        conn.commit()

    return {
        "db": db,
        "company_id": comp_id,
        "branch_id": branch_id,
        "godown_id": godown_id,
        "cust_local_id": cust_local_id,
        "cust_inter_id": cust_inter_id,
        "supp_local_id": supp_local_id,
        "supp_inter_id": supp_inter_id,
        "item1_id": item1_id,
        "item2_id": item2_id,
        "billing": BillingService(db=db),
        "purchase": PurchaseService(db=db),
        "accounting": AccountingService(db=db),
        "supplier": SupplierService(db=db),
        "reporting": ReportingService(db=db),
    }


def _assert_journal_balanced(db: DatabaseManager, company_id: str, reference_id: str, expected_count: int = 1):
    with db.get_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, vch_no, vch_type FROM journal_entries WHERE company_id = ? AND reference_id = ?;",
            (company_id, reference_id),
        )
        journals = cur.fetchall()
        assert len(journals) == expected_count, (
            f"Expected {expected_count} journal entry for {reference_id}, found {len(journals)}"
        )
        for j in journals:
            cur.execute(
                "SELECT account_name, debit, credit FROM journal_entry_lines WHERE journal_id = ?;",
                (j["id"],),
            )
            lines = cur.fetchall()
            assert len(lines) >= 2
            tot_dr = sum(round_money(to_decimal(l["debit"])) for l in lines)
            tot_cr = sum(round_money(to_decimal(l["credit"])) for l in lines)
            assert tot_dr == tot_cr, (
                f"Journal {j['vch_no']} ({j['vch_type']}) unbalanced: Dr={tot_dr} != Cr={tot_cr}"
            )


def _has_at_most_2dp(val: float) -> bool:
    d = Decimal(str(val))
    return d == d.quantize(Decimal("0.01"))


def test_01_tax_service_decimal_round_half_up_boundaries():
    """Verify exact Decimal half-up boundaries, string safety, and zero CGST+SGST penny mismatch."""
    # Exact 0.005 half-up check: 100.10 * 5% = 5.005 -> 5.01 (Python round() would yield 5.00!)
    line = TaxService.calculate_line_item(price="100.10", qty="1", tax_rate="5", discount_percent="0")
    assert line["taxable_amount"] == 100.10
    assert line["tax_amount"] == 5.01
    assert line["cgst_amount"] == 2.51
    assert line["sgst_amount"] == 2.50
    assert line["cgst_amount"] + line["sgst_amount"] == line["tax_amount"]
    assert line["line_total"] == 105.11

    # Discount with odd fraction & IEEE float poison number: 0.29 * 100 with 3.33% discount
    line_disc = TaxService.calculate_line_item(price="0.29", qty="100", tax_rate="18", discount_percent="3.33")
    # Gross = 29.00, Disc = round_money(0.9657) = 0.97, Taxable = 28.03, Tax = round_money(5.0454) = 5.05
    assert line_disc["discount_amount"] == 0.97
    assert line_disc["taxable_amount"] == 28.03
    assert line_disc["tax_amount"] == 5.05
    assert line_disc["cgst_amount"] == 2.53
    assert line_disc["sgst_amount"] == 2.52
    assert line_disc["line_total"] == 33.08

    # Exact .50 rupee boundary: round_rupee(10.50) == 11 (ROUND_HALF_UP, not banker's 10!)
    assert round_rupee("10.50") == Decimal("11")
    # Voucher round-off normalized cleanly to 2dp on 0.50 boundary
    v_res = TaxService.calculate_voucher_totals(
        [{"price": "10.00", "qty": "1", "tax_rate": "5"}],
        auto_round=True,
    )
    assert v_res["taxable_amount"] == 10.0
    assert v_res["total_tax"] == 0.50
    assert v_res["grand_total"] == 11.0
    assert v_res["round_off"] == 0.50


def test_02_sales_invoice_and_fast_billing_rounding_and_journal_balance(isolated_fin_env):
    """Verify Fast Billing & Sales Invoices (intra-state + inter-state + discounts + round-off) balance to 0.00."""
    env = isolated_fin_env
    bs = env["billing"]
    cid = env["company_id"]
    bid = env["branch_id"]

    # 1. Intra-state multi-line invoice with fractional weight, discount, positive & negative tax splits
    sale1 = bs.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="Local Buyer Co",
        account_id=env["cust_local_id"],
        sale_type="L/GST-18%",
        payment_method="CASH",
        items=[
            {"id": env["item1_id"], "name": "Precision Bolt 10mm", "price": 33.33, "qty": 3, "discount_percent": 3.33, "tax_rate": 18.0},
            {"id": env["item2_id"], "name": "Copper Washer", "price": 10.05, "qty": 0.250, "discount_percent": 0.0, "tax_rate": 5.0},
        ],
    )
    assert _has_at_most_2dp(sale1["round_off"])
    assert _has_at_most_2dp(sale1["cgst_amount"])
    assert _has_at_most_2dp(sale1["sgst_amount"])
    assert sale1["igst_amount"] == 0.0
    _assert_journal_balanced(env["db"], cid, sale1["voucher_id"], expected_count=1)

    # 2. Inter-state IGST invoice
    sale2 = bs.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="Karnataka Inter Buyer",
        account_id=env["cust_inter_id"],
        sale_type="I/GST-18%",
        payment_method="CREDIT",
        items=[
            {"id": env["item1_id"], "name": "Precision Bolt 10mm", "price": 33.33, "qty": 1, "discount_percent": 2.5, "tax_rate": 18.0},
        ],
    )
    assert sale2["cgst_amount"] == 0.0
    assert sale2["sgst_amount"] == 0.0
    assert sale2["igst_amount"] > 0.0
    assert _has_at_most_2dp(sale2["igst_amount"])
    assert _has_at_most_2dp(sale2["round_off"])
    _assert_journal_balanced(env["db"], cid, sale2["voucher_id"], expected_count=1)


def test_03_purchase_invoice_intermediate_rounding_and_landed_cost(isolated_fin_env):
    """Verify Purchase taxes quantize intermediate amounts cleanly to 0.01 and journals balance to 0.00."""
    env = isolated_fin_env
    ps = env["purchase"]
    cid = env["company_id"]

    # Case A: Intra-state with 3 * 33.33 * 3.33% disc + 5% GST + freight & handling
    pur1 = ps.create_purchase_voucher(cid, {
        "supplier_id": env["supp_local_id"],
        "supplier_name": "Local Steel Agency",
        "supplier_state": "Tamilnadu",
        "supplier_invoice_no": "SUP-INV-P2E2-1",
        "godown_id": env["godown_id"],
        "payment_mode": "CREDIT",
        "freight_charges": 12.345,   # tests expense normalization (12.35)
        "handling_charges": 7.655,   # tests expense normalization (7.66)
        "items": [
            {
                "item_id": env["item1_id"],
                "name": "Precision Bolt 10mm",
                "qty": 3,
                "free_qty": 1,
                "cost_rate": 33.33,
                "discount_pct": 3.33,
                "tax_rate": 5.0,
            }
        ],
    })
    for field in ("taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "round_off", "grand_total", "outstanding_balance"):
        assert _has_at_most_2dp(pur1[field]), f"{field} exceeded 2dp: {pur1[field]}"

    line = pur1["items"][0]
    for lf in ("discount_amount", "taxable_amount", "cgst_amount", "sgst_amount", "igst_amount", "line_total", "landed_cost"):
        assert _has_at_most_2dp(line[lf]), f"Line {lf} exceeded 2dp: {line[lf]}"
    # Gross = 99.99; Disc 3.33% = round_money(3.329667) = 3.33; Taxable = 96.66
    # Tax 5% = round_money(4.833) = 4.83 -> cgst = 2.42, sgst = 2.41
    assert line["discount_amount"] == 3.33
    assert line["taxable_amount"] == 96.66
    assert line["cgst_amount"] == 2.42
    assert line["sgst_amount"] == 2.41
    assert Decimal(str(pur1["amount_paid"])) + Decimal(str(pur1["outstanding_balance"])) == Decimal(str(pur1["grand_total"]))
    _assert_journal_balanced(env["db"], cid, pur1["id"], expected_count=1)

    # Case B: Inter-state Purchase (IGST only)
    pur2 = ps.create_purchase_voucher(cid, {
        "supplier_id": env["supp_inter_id"],
        "supplier_name": "Maharashtra Vendors",
        "supplier_state": "Maharashtra",
        "supplier_invoice_no": "SUP-INV-P2E2-2",
        "godown_id": env["godown_id"],
        "payment_mode": "CREDIT",
        "items": [
            {
                "item_id": env["item2_id"],
                "name": "Copper Washer",
                "qty": 3,
                "cost_rate": 33.33,
                "discount_pct": 0.0,
                "tax_rate": 5.0,
            }
        ],
    })
    assert pur2["cgst_amount"] == 0.0
    assert pur2["sgst_amount"] == 0.0
    # 99.99 * 5% = 4.9995 -> quantized to 5.00!
    assert pur2["igst_amount"] == 5.00
    assert _has_at_most_2dp(pur2["round_off"])
    _assert_journal_balanced(env["db"], cid, pur2["id"], expected_count=1)


def test_04_sales_return_round_half_up_and_igst_preservation(isolated_fin_env):
    """Verify Sales Returns use Decimal ROUND_HALF_UP (not float half-even), avoid float drift, and preserve IGST."""
    env = isolated_fin_env
    bs = env["billing"]
    cid = env["company_id"]
    bid = env["branch_id"]

    # 1. Intra-state ad-hoc Sales Return hitting 5.005 half-up boundary & multi-line float accumulation
    ret1 = bs.create_sales_return(cid, {
        "branch_id": bid,
        "return_type": "ADHOC",
        "role": "Administrator",
        "authorized_by": "admin",
        "reason": "ROUND_HALF_UP Audit Return",
        "customer_name": "Local Buyer Co",
        "items": [
            {"item_id": env["item2_id"], "name": "Copper Washer", "qty": 1, "rate": 100.10, "tax_rate": 5.0},
            {"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 1, "rate": 0.10, "tax_rate": 0.0},
            {"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 1, "rate": 0.20, "tax_rate": 0.0},
        ],
    })
    # Line 1: 100.10 * 5% = 5.005 -> 5.01 (CGST 2.51, SGST 2.50), Total = 105.11
    # Lines 2+3: 0.10 + 0.20 = 0.30 exact (no 0.30000000000000004 float artifact)
    assert ret1["taxable_amount"] == 100.40
    assert ret1["cgst_amount"] == 2.51
    assert ret1["sgst_amount"] == 2.50
    assert ret1["igst_amount"] == 0.0
    assert ret1["grand_total"] == 105.41
    _assert_journal_balanced(env["db"], cid, ret1["return_id"], expected_count=1)

    # 2. Invoice-linked Inter-state Sales Return preserves IGST
    orig_igst_sale = bs.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="Karnataka Inter Buyer",
        account_id=env["cust_inter_id"],
        sale_type="I/GST-18%",
        payment_method="CREDIT",
        items=[{"id": env["item1_id"], "name": "Precision Bolt 10mm", "price": 100.0, "qty": 4, "tax_rate": 18.0}],
    )
    ret_igst = bs.create_sales_return(cid, {
        "branch_id": bid,
        "original_voucher_id": orig_igst_sale["voucher_id"],
        "original_invoice_no": orig_igst_sale["vch_no"],
        "reason": "Damaged inter-state batch",
        "items": [{"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 2, "rate": 100.0, "tax_rate": 18.0}],
    })
    assert ret_igst["cgst_amount"] == 0.0
    assert ret_igst["sgst_amount"] == 0.0
    assert ret_igst["igst_amount"] == 36.0
    assert ret_igst["grand_total"] == 236.0
    _assert_journal_balanced(env["db"], cid, ret_igst["return_id"], expected_count=1)


def test_05_purchase_return_rounding_single_journal_and_igst_preservation(isolated_fin_env):
    """Verify Purchase Returns quantize cleanly, preserve IGST, and post ONE balanced reversal journal."""
    env = isolated_fin_env
    ps = env["purchase"]
    cid = env["company_id"]

    # Create inter-state purchase first
    orig_pur = ps.create_purchase_voucher(cid, {
        "supplier_id": env["supp_inter_id"],
        "supplier_name": "Maharashtra Vendors",
        "supplier_state": "Maharashtra",
        "supplier_invoice_no": "SUP-INT-RET-01",
        "godown_id": env["godown_id"],
        "payment_mode": "CREDIT",
        "items": [{"item_id": env["item2_id"], "name": "Copper Washer", "qty": 10, "cost_rate": 33.33, "tax_rate": 5.0}],
    })

    # Partial inter-state return of 3 units
    pret = ps.create_purchase_return(cid, {
        "original_voucher_id": orig_pur["id"],
        "supplier_id": env["supp_inter_id"],
        "supplier_name": "Maharashtra Vendors",
        "reason": "Partial short weight",
        "items": [{"item_id": env["item2_id"], "name": "Copper Washer", "qty": 3, "rate": 33.33, "tax_rate": 5.0}],
    })
    assert pret["taxable_amount"] == 99.99
    assert pret["cgst_amount"] == 0.0
    assert pret["sgst_amount"] == 0.0
    assert pret["igst_amount"] == 5.00
    assert pret["grand_total"] == 104.99
    # Crucial check: must be EXACTLY 1 journal entry (not duplicate!) and balanced Dr == Cr
    _assert_journal_balanced(env["db"], cid, pret["return_id"], expected_count=1)


def test_06_partial_returns_cumulative_totals_and_trial_balance(isolated_fin_env):
    """Verify sequential partial returns and end-to-end Trial Balance reconciliation (0.00 diff)."""
    env = isolated_fin_env
    bs = env["billing"]
    ps = env["purchase"]
    acc = env["accounting"]
    cid = env["company_id"]
    bid = env["branch_id"]

    # Post local sales invoice for 5 qty @ 100.10 (5% GST)
    sale = bs.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="Local Buyer Co",
        account_id=env["cust_local_id"],
        sale_type="L/GST-5%",
        payment_method="CASH",
        items=[{"id": env["item2_id"], "name": "Copper Washer", "price": 100.10, "qty": 5, "tax_rate": 5.0}],
    )
    _assert_journal_balanced(env["db"], cid, sale["voucher_id"], expected_count=1)

    # Partial Return 1: 1 unit, Partial Return 2: 2 units
    sr1 = bs.create_sales_return(cid, {
        "branch_id": bid,
        "original_voucher_id": sale["voucher_id"],
        "reason": "Partial 1",
        "items": [{"item_id": env["item2_id"], "name": "Copper Washer", "qty": 1, "rate": 100.10, "tax_rate": 5.0}],
    })
    sr2 = bs.create_sales_return(cid, {
        "branch_id": bid,
        "original_voucher_id": sale["voucher_id"],
        "reason": "Partial 2",
        "items": [{"item_id": env["item2_id"], "name": "Copper Washer", "qty": 2, "rate": 100.10, "tax_rate": 5.0}],
    })
    assert sr1["grand_total"] == 105.11
    assert sr2["grand_total"] == 210.21

    # Post local purchase voucher + two partial purchase returns
    pur = ps.create_purchase_voucher(cid, {
        "supplier_id": env["supp_local_id"],
        "supplier_name": "Local Steel Agency",
        "supplier_state": "Tamilnadu",
        "supplier_invoice_no": "SUP-PART-01",
        "godown_id": env["godown_id"],
        "payment_mode": "CREDIT",
        "items": [{"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 10, "cost_rate": 25.05, "tax_rate": 18.0}],
    })
    pr1 = ps.create_purchase_return(cid, {
        "original_voucher_id": pur["id"],
        "supplier_id": env["supp_local_id"],
        "supplier_name": "Local Steel Agency",
        "reason": "Partial P1",
        "items": [{"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 3, "rate": 25.05, "tax_rate": 18.0}],
    })
    pr2 = ps.create_purchase_return(cid, {
        "original_voucher_id": pur["id"],
        "supplier_id": env["supp_local_id"],
        "supplier_name": "Local Steel Agency",
        "reason": "Partial P2",
        "items": [{"item_id": env["item1_id"], "name": "Precision Bolt 10mm", "qty": 2, "rate": 25.05, "tax_rate": 18.0}],
    })
    assert _has_at_most_2dp(pr1["grand_total"])
    assert _has_at_most_2dp(pr2["grand_total"])

    # Company-wide Trial Balance must reconcile cleanly to 0.00 difference
    tb = acc.get_trial_balance(cid)
    assert tb["difference"] == 0.0
    assert tb["is_balanced"] is True
    assert tb["total_debit"] == tb["total_credit"] > 0.0


def test_07_supplier_ledger_and_reporting_decimal_precision(isolated_fin_env):
    """Verify supplier ledger running balance & reporting metrics have zero IEEE float representation drift."""
    env = isolated_fin_env
    ps = env["purchase"]
    bs = env["billing"]
    ss = env["supplier"]
    rs = env["reporting"]
    cid = env["company_id"]

    # Post 3 purchases with odd amounts + 1 partial purchase return
    for i, rate in enumerate((10.01, 20.02, 30.03), start=1):
        ps.create_purchase_voucher(cid, {
            "supplier_id": env["supp_local_id"],
            "supplier_name": "Local Steel Agency",
            "supplier_state": "Tamilnadu",
            "supplier_invoice_no": f"SUP-LED-{i}",
            "godown_id": env["godown_id"],
            "payment_mode": "CREDIT",
            "items": [{"item_id": env["item2_id"], "name": "Copper Washer", "qty": 1, "cost_rate": rate, "tax_rate": 5.0}],
        })

    ledger = ss.get_supplier_ledger(cid, env["supp_local_id"])
    for entry in ledger["entries"]:
        for k in ("debit", "credit", "balance"):
            assert _has_at_most_2dp(entry[k]), f"Drift in ledger entry {k}: {entry[k]}"
    assert _has_at_most_2dp(ledger["closing_balance"])

    bs.create_sale_invoice(
        company_id=cid,
        branch_id=env["branch_id"],
        party_name="CASH",
        sale_type="L/GST-5%",
        payment_method="CASH",
        items=[{"id": env["item2_id"], "name": "Copper Washer", "price": 10.05, "qty": 1, "tax_rate": 5.0}],
    )
    gst_rep = rs.get_gst_summary(cid)
    gp_rep = rs.get_gross_profit_report(cid)
    for k in ("total_taxable", "total_cgst", "total_sgst", "total_igst", "total_gst", "total_invoiced"):
        assert _has_at_most_2dp(gst_rep[k])
    for k in ("total_sales_revenue", "total_estimated_cost", "estimated_gross_profit", "margin_percentage"):
        assert _has_at_most_2dp(gp_rep[k])


def test_08_historical_finalized_invoices_preserved(isolated_fin_env):
    """Verify creating new transactions never recalculates or mutates pre-existing finalized invoices."""
    env = isolated_fin_env
    bs = env["billing"]
    cid = env["company_id"]
    bid = env["branch_id"]

    hist_id = str(uuid.uuid4())
    with env["db"].get_connection() as conn:
        cur = conn.cursor()
        # Simulate historical finalized invoice with legacy values (e.g. non-rounded grand_total)
        cur.execute(
            """
            INSERT INTO sales_vouchers (
                id, company_id, branch_id, vch_no, series, vch_date, sale_type, party_name,
                subtotal, gross_subtotal, discount_total, taxable_amount, tax_rate,
                cgst_amount, sgst_amount, igst_amount, round_off, grand_total, payment_method, payment_status, is_cancelled
            ) VALUES (?, ?, ?, 'HIST-001', 'HIST', '2025-01-15', 'L/GST-18%', 'Legacy Customer',
                      123.45, 123.45, 0.0, 123.45, 18.0, 11.11, 11.11, 0.0, 0.0, 145.67, 'CASH', 'PAID', 0);
            """,
            (hist_id, cid, bid),
        )
        conn.commit()

    # Post a new current invoice
    bs.create_sale_invoice(
        company_id=cid,
        branch_id=bid,
        party_name="CASH",
        sale_type="L/GST-18%",
        payment_method="CASH",
        items=[{"id": env["item1_id"], "name": "Precision Bolt 10mm", "price": 50.0, "qty": 1, "tax_rate": 18.0}],
    )

    with env["db"].get_connection() as conn:
        cur = conn.cursor()
        row = cur.execute("SELECT * FROM sales_vouchers WHERE id = ?;", (hist_id,)).fetchone()
        assert row["grand_total"] == 145.67
        assert row["cgst_amount"] == 11.11
        assert row["sgst_amount"] == 11.11
        assert row["round_off"] == 0.0
