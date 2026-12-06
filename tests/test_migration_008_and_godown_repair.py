"""
Regression tests for Phase 2.2: Fast Billing Migration 008 repair and Godown handling.
Validates:
1. Migration 008 adds freight_charges, handling_charges, and landed_cost.
2. Migration 008 idempotency and schema tracking.
3. Purchase voucher creation without an explicit godown behaves safely (godown_id=None).
4. Purchase voucher creation with explicit valid godown succeeds.
5. Purchase voucher creation with explicit invalid godown raises ValueError.
6. Company setup lifecycle initializes default godown for new tenants.
7. PRAGMA foreign_key_check passes with zero violations under foreign_keys=ON.
"""
import uuid
import pytest
from db.database import DatabaseManager
from services.purchase_service import PurchaseService
from services.company_service import CompanyService


@pytest.fixture
def fresh_sqlite_db(tmp_path):
    """Provides a fresh SQLite database migrated to version 008 with FK enforcement."""
    db_file = tmp_path / "test_migration_008.db"
    mgr = DatabaseManager(f"sqlite:///{db_file}")
    applied = mgr.run_migrations()
    assert "008_add_purchase_price_history_and_landed_cost.sql" in applied
    return mgr


def test_migration_008_schema_and_idempotency(fresh_sqlite_db):
    """Test that all three missing columns exist, purchase_price_history exists, and migration is idempotent."""
    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("PRAGMA table_info(purchase_vouchers);")
        pv_cols = {r["name"] for r in c.fetchall()}
        assert "freight_charges" in pv_cols
        assert "handling_charges" in pv_cols

        c.execute("PRAGMA table_info(purchase_voucher_items);")
        pvi_cols = {r["name"] for r in c.fetchall()}
        assert "landed_cost" in pvi_cols

        c.execute("PRAGMA table_info(purchase_price_history);")
        pph_cols = {r["name"] for r in c.fetchall()}
        assert "landed_cost" in pph_cols
        assert "previous_rate" in pph_cols

        c.execute("SELECT version FROM schema_migrations WHERE version = 8;")
        assert c.fetchone() is not None

    # Idempotency re-run
    applied_again = fresh_sqlite_db.run_migrations()
    assert len(applied_again) == 0


def test_godown_handling_and_validation(fresh_sqlite_db):
    """Test safe godown handling: fallback to NULL when none exist, valid godown linking, and strict invalid validation."""
    comp_svc = CompanyService(db=fresh_sqlite_db)
    pur_svc = PurchaseService(db=fresh_sqlite_db)

    # Setup tenant manually without godowns to simulate legacy unseeded company
    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("INSERT INTO companies (id, code, name, fin_year) VALUES (?, 'LEGACY', 'Legacy Store', '2026-2027');", (cid,))
        c.execute("INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'MAIN', 'Main', 1);", (bid, cid))
        c.execute("INSERT INTO items (id, company_id, name, unit, purc_price, sales_price, mrp, is_active) VALUES ('it-1', ?, 'Item 1', 'Pcs', 100.0, 150.0, 150.0, 1);", (cid,))
        c.execute("INSERT INTO suppliers (id, company_id, code, name, is_active) VALUES ('sup-1', ?, 'S1', 'Supplier 1', 1);", (cid,))
        conn.commit()

    # 1. Without explicit godown: must safely succeed with godown_id = NULL
    vch_no_godown = pur_svc.create_purchase_voucher(cid, {
        "supplier_name": "Supplier 1",
        "supplier_id": "sup-1",
        "supplier_invoice_no": "INV-NO-G-01",
        "items": [{"item_id": "it-1", "item_name": "Item 1", "qty": 5, "purchase_rate": 100.0}]
    })
    assert vch_no_godown["id"] is not None

    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("SELECT godown_id FROM purchase_vouchers WHERE id = ?;", (vch_no_godown["id"],))
        assert c.fetchone()["godown_id"] is None

        # Foreign keys intact
        c.execute("PRAGMA foreign_key_check;")
        assert len(c.fetchall()) == 0

    # 2. With invalid nonexistent godown: must raise ValueError and NOT insert
    with pytest.raises(ValueError, match="invalid or does not exist for this company"):
        pur_svc.create_purchase_voucher(cid, {
            "supplier_name": "Supplier 1",
            "supplier_id": "sup-1",
            "supplier_invoice_no": "INV-INVALID-G",
            "godown_id": "NONEXISTENT-GODOWN-ID",
            "items": [{"item_id": "it-1", "item_name": "Item 1", "qty": 1, "purchase_rate": 100.0}]
        })

    # 3. With explicit valid godown
    gid = str(uuid.uuid4())
    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("INSERT INTO godowns (id, company_id, branch_id, code, name, is_default) VALUES (?, ?, ?, 'G1', 'Warehouse 1', 1);", (gid, cid, bid))
        conn.commit()

    vch_valid_godown = pur_svc.create_purchase_voucher(cid, {
        "supplier_name": "Supplier 1",
        "supplier_id": "sup-1",
        "supplier_invoice_no": "INV-VALID-G-02",
        "godown_id": gid,
        "items": [{"item_id": "it-1", "item_name": "Item 1", "qty": 3, "purchase_rate": 100.0}]
    })
    assert vch_valid_godown["id"] is not None

    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("SELECT godown_id FROM purchase_vouchers WHERE id = ?;", (vch_valid_godown["id"],))
        assert c.fetchone()["godown_id"] == gid

        c.execute("PRAGMA foreign_key_check;")
        assert len(c.fetchall()) == 0


def test_company_creation_lifecycle_initializes_godown(fresh_sqlite_db):
    """Test that creating a company initializes exactly one default godown belonging to the new company and branch."""
    comp_svc = CompanyService(db=fresh_sqlite_db)
    pur_svc = PurchaseService(db=fresh_sqlite_db)

    new_comp = comp_svc.create_company({
        "name": "Beta Enterprises",
        "finYear": "2026-2027",
        "taxNo": "33AABCB1234P1Z1",
        "state": "Tamilnadu",
        "username": "beta_admin",
        "password": "beta_password"
    })
    cid = new_comp["id"]

    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT id FROM branches WHERE company_id = ? AND is_default = 1;", (cid,))
        bid = c.fetchone()["id"]

    godowns = pur_svc.list_godowns(cid)
    assert len(godowns) == 1
    assert godowns[0]["code"] == "MAIN"
    assert godowns[0]["name"] == "Main Store"
    assert godowns[0]["is_default"] == 1

    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT company_id, branch_id FROM godowns WHERE id = ?;", (godowns[0]["id"],))
        g_row = c.fetchone()
        assert g_row["company_id"] == cid
        assert g_row["branch_id"] == bid


def test_company_creation_rollback_on_godown_failure(fresh_sqlite_db):
    """Test that a failure during default godown creation rolls back company, branch, register, and config."""
    comp_svc = CompanyService(db=fresh_sqlite_db)

    # Invalidate godown insertion with an abortive trigger
    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("""
            CREATE TRIGGER abort_godown_insert BEFORE INSERT ON godowns
            BEGIN
                SELECT RAISE(ABORT, 'Simulated godown creation failure');
            END;
        """)
        conn.commit()

    with pytest.raises(Exception, match="Simulated godown creation failure"):
        comp_svc.create_company({
            "name": "Fail Company Ltd",
            "code": "FAIL01",
            "finYear": "2026-2027",
            "taxNo": "33AABCF9999P1Z1",
            "state": "Tamilnadu"
        })

    # Verify atomic rollback: no orphan company, branch, register, or config exists
    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM companies WHERE code = 'FAIL01';")
        assert c.fetchone()[0] == 0

        c.execute("SELECT COUNT(*) FROM branches WHERE code = 'BR01' AND company_id NOT IN (SELECT id FROM companies);")
        assert c.fetchone()[0] == 0

        c.execute("SELECT COUNT(*) FROM registers WHERE code = 'REG01' AND branch_id NOT IN (SELECT id FROM branches);")
        assert c.fetchone()[0] == 0

        c.execute("SELECT COUNT(*) FROM company_configs WHERE company_id NOT IN (SELECT id FROM companies);")
        assert c.fetchone()[0] == 0

        c.execute("SELECT COUNT(*) FROM godowns WHERE code = 'MAIN' AND company_id NOT IN (SELECT id FROM companies);")
        assert c.fetchone()[0] == 0


def test_duplicate_company_creation_rejected(fresh_sqlite_db):
    """Test that creating a company with duplicate code is rejected by uniqueness constraint."""
    import sqlite3
    comp_svc = CompanyService(db=fresh_sqlite_db)

    c1 = comp_svc.create_company({
        "name": "Original Company",
        "code": "ORIG01",
        "finYear": "2026-2027"
    })
    assert c1["id"] is not None

    with pytest.raises(sqlite3.IntegrityError):
        comp_svc.create_company({
            "name": "Duplicate Company",
            "code": "ORIG01",
            "finYear": "2026-2027"
        })


def test_cross_company_godown_selection_rejected(fresh_sqlite_db):
    """Test that a company cannot use a godown belonging to another company."""
    comp_svc = CompanyService(db=fresh_sqlite_db)
    pur_svc = PurchaseService(db=fresh_sqlite_db)

    cA = comp_svc.create_company({"name": "Company Alpha", "code": "COA", "finYear": "2026-2027"})
    cB = comp_svc.create_company({"name": "Company Beta", "code": "COB", "finYear": "2026-2027"})

    gB = pur_svc.list_godowns(cB["id"])[0]

    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("INSERT INTO items (id, company_id, name, unit, purc_price, sales_price, mrp, is_active) VALUES ('it-A', ?, 'Item A', 'Pcs', 100, 150, 150, 1);", (cA["id"],))
        c.execute("INSERT INTO suppliers (id, company_id, code, name, is_active) VALUES ('sup-A', ?, 'SA', 'Supplier A', 1);", (cA["id"],))
        conn.commit()

    with pytest.raises(ValueError, match="invalid or does not exist for this company"):
        pur_svc.create_purchase_voucher(cA["id"], {
            "supplier_name": "Supplier A",
            "supplier_id": "sup-A",
            "supplier_invoice_no": "INV-CROSS-01",
            "godown_id": gB["id"],
            "items": [{"item_id": "it-A", "item_name": "Item A", "qty": 1, "purchase_rate": 100}]
        })

    with fresh_sqlite_db.get_connection() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM purchase_vouchers WHERE company_id = ?;", (cA["id"],))
        assert c.fetchone()[0] == 0


def test_landed_cost_and_price_history_integration(fresh_sqlite_db):
    """Test landed cost apportionment and purchase price history recording."""
    pur_svc = PurchaseService(db=fresh_sqlite_db)

    cid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("INSERT INTO companies (id, code, name, fin_year) VALUES (?, 'COMP_LC', 'Landed Cost Test Co', '2026-2027');", (cid,))
        c.execute("INSERT INTO branches (id, company_id, code, name, is_default) VALUES (?, ?, 'MAIN', 'Main', 1);", (bid, cid))
        c.execute("INSERT INTO items (id, company_id, name, unit, purc_price, sales_price, mrp, is_active) VALUES ('it-lc-1', ?, 'Cement 53', 'Bag', 300.0, 400.0, 450.0, 1);", (cid,))
        c.execute("INSERT INTO items (id, company_id, name, unit, purc_price, sales_price, mrp, is_active) VALUES ('it-lc-2', ?, 'Steel 10mm', 'Kg', 100.0, 150.0, 160.0, 1);", (cid,))
        c.execute("INSERT INTO suppliers (id, company_id, code, name, is_active) VALUES ('sup-lc', ?, 'SUPLC', 'Landed Cost Supplier', 1);", (cid,))
        conn.commit()

    # 10 bags @ 300 = 3000, 20 kg @ 100 = 2000. Total = 5000.
    # Freight = 300, Handling = 200. Total expenses = 500.
    # Apportionment:
    # Item 1: (3000 / 5000) * 500 = 300 total expense -> 300 / 10 = 30/unit -> landed cost = 300 + 30 = 330.
    # Item 2: (2000 / 5000) * 500 = 200 total expense -> 200 / 20 = 10/unit -> landed cost = 100 + 10 = 110.
    vch = pur_svc.create_purchase_voucher(cid, {
        "supplier_name": "Landed Cost Supplier",
        "supplier_id": "sup-lc",
        "supplier_invoice_no": "INV-LC-001",
        "freight_charges": 300.0,
        "handling_charges": 200.0,
        "items": [
            {"item_id": "it-lc-1", "item_name": "Cement 53", "qty": 10, "purchase_rate": 300.0, "tax_rate": 18.0},
            {"item_id": "it-lc-2", "item_name": "Steel 10mm", "qty": 20, "purchase_rate": 100.0, "tax_rate": 18.0}
        ]
    })
    vch_id = vch["id"]

    with fresh_sqlite_db.get_connection() as conn:
        conn.execute("PRAGMA foreign_keys = ON;")
        c = conn.cursor()
        c.execute("SELECT freight_charges, handling_charges FROM purchase_vouchers WHERE id = ?;", (vch_id,))
        pv = c.fetchone()
        assert pv["freight_charges"] == 300.0
        assert pv["handling_charges"] == 200.0

        c.execute("SELECT item_id, purchase_rate, landed_cost FROM purchase_voucher_items WHERE voucher_id = ? ORDER BY item_id;", (vch_id,))
        items = c.fetchall()
        assert abs(items[0]["landed_cost"] - 330.0) < 0.01
        assert abs(items[1]["landed_cost"] - 110.0) < 0.01

        # Check purchase_price_history
        c.execute("SELECT item_id, purchase_rate, landed_cost FROM purchase_price_history WHERE voucher_id = ? ORDER BY item_id;", (vch_id,))
        pph = c.fetchall()
        assert len(pph) == 2
        assert abs(pph[0]["landed_cost"] - 330.0) < 0.01
        assert abs(pph[1]["landed_cost"] - 110.0) < 0.01

        # Double entry accounting balance check
        c.execute("""
            SELECT SUM(jel.debit) as tot_dr, SUM(jel.credit) as tot_cr
            FROM journal_entries je
            JOIN journal_entry_lines jel ON jel.journal_id = je.id
            WHERE je.reference_id = ?;
        """, (vch_id,))
        j = c.fetchone()
        assert abs(j["tot_dr"] - j["tot_cr"]) < 0.001

        # Foreign key integrity check
        c.execute("PRAGMA foreign_key_check;")
        assert len(c.fetchall()) == 0

        c.execute("PRAGMA integrity_check;")
        assert c.fetchone()[0] == "ok"
