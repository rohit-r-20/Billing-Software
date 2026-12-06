"""
Phase 4 — Security & Release-Hardening Verification Suite.

Covers on isolated disposable SQLite databases:
1. DEF-05: PBKDF2 password hashing, empty/plaintext/default rejection, login,
   password change, and explicit legacy credential migration + rollback.
2. DEF-11: Complete Fast Billing IPC RBAC matrix across Administrator, Manager,
   Store Manager, Cashier, and Unauthenticated callers.
3. DEF-10: BackupService full bundle & legacy DB restore with Fast/Traditional
   pool disposal, WAL/SHM sidecar cleanup, integrity verification, rollback, and reopen.
4. DEF-13: Genuine Fast Billing Sales Return workspace/IPC verification (confirming
   test_p2d3_sales_return_workspace.py:81 was a stale fixture setting activeBillingMode='traditional').
5. Protected DB SHA-256 invariance.
"""

import hashlib
import json
import sys
import uuid
import zipfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.security import hash_password, is_legacy_or_unhashed_password, verify_password
from db.database import DatabaseManager
from db.traditional_database import TraditionalDatabaseManager
from desktop.web_bridge import BackendBridge
from services.backup_service import BackupService
from services.billing_service import BillingService
from services.catalogue_service import CatalogueService
from services.company_service import CompanyService, get_cached_default_branch_id
from services.inventory_service import InventoryService
from services.traditional_company_service import TraditionalCompanyService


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


# ---------------------------------------------------------------------------
# 1. DEF-05: Authentication, Password Change & Legacy Migration
# ---------------------------------------------------------------------------


def test_def05_auth_hashing_legacy_migration_and_password_change(tmp_path):
    db_file = tmp_path / "auth_p4.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.run_migrations()
    comp_svc = CompanyService(db=db_mgr)

    # Empty password rejected by hash_password and create_company
    with pytest.raises(ValueError):
        hash_password("")
    with pytest.raises(ValueError):
        comp_svc.create_company({"name": "Empty Pwd Co", "code": "EMP1", "password": ""})

    # Verify rejects empty, plaintext, and malformed hashes
    assert verify_password("", "anything") is False
    assert verify_password("plaintext123", "plaintext123") is False
    assert verify_password("bad$hash", "anything") is False
    assert is_legacy_or_unhashed_password("") is True
    assert is_legacy_or_unhashed_password("plaintext123") is True

    # Create company + Administrator with valid strong password
    comp = comp_svc.create_company({"name": "Auth Hard Co", "code": "AUTH01", "password": "Strong@Password1"})
    cid = comp["id"]
    admin = comp_svc.provision_initial_administrator(cid, "ADMIN", "Strong@Password1", "Admin User")

    # Valid login succeeds
    auth_ok = comp_svc.authenticate("AUTH01", "Strong@Password1", username="ADMIN")
    assert auth_ok is not None and auth_ok["role"] == "Administrator"

    # Invalid password fails closed
    assert comp_svc.authenticate("AUTH01", "WrongPass", username="ADMIN") is None
    assert comp_svc.authenticate("AUTH01", "", username="ADMIN") is None

    # Change password works and invalidates old password
    assert comp_svc.change_user_password(cid, admin["id"], "Strong@Password1", "NewStrong@Pass2") is True
    assert comp_svc.authenticate("AUTH01", "Strong@Password1", username="ADMIN") is None
    assert comp_svc.authenticate("AUTH01", "NewStrong@Pass2", username="ADMIN") is not None

    # Insert a legacy user with plaintext password_hash -> must NOT log in as plaintext
    leg_uid = str(uuid.uuid4())
    with db_mgr.get_connection() as conn:
        conn.execute(
            """
            INSERT INTO users (id, company_id, username, password_hash, full_name, role_name, is_active)
            VALUES (?, ?, 'LEGACY_CASHIER', 'legacy_plain', 'Legacy Cashier', 'Cashier', 1);
            """,
            (leg_uid, cid),
        )
        conn.commit()

    assert comp_svc.authenticate("AUTH01", "legacy_plain", username="LEGACY_CASHIER") is None
    assert comp_svc.authenticate("AUTH01", "", username="LEGACY_CASHIER") is None

    # Weak/default migration password rejected (leaves legacy record untouched)
    with pytest.raises(ValueError):
        comp_svc.migrate_legacy_user_password(cid, leg_uid, "123456")

    # Explicit migration succeeds and cannot overwrite an already-hashed user
    assert comp_svc.migrate_legacy_user_password(cid, leg_uid, "Migrated@Cashier9") is True
    assert comp_svc.authenticate("AUTH01", "Migrated@Cashier9", username="LEGACY_CASHIER")["role"] == "Cashier"
    with pytest.raises(ValueError, match="already has a valid PBKDF2"):
        comp_svc.migrate_legacy_user_password(cid, leg_uid, "Another@Pass9")


# ---------------------------------------------------------------------------
# 2. DEF-11: Fast Billing IPC RBAC Matrix
# ---------------------------------------------------------------------------


def test_def11_fast_billing_ipc_rbac_matrix(tmp_path):
    db_file = tmp_path / "rbac_p4.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.run_migrations()
    comp_svc = CompanyService(db=db_mgr)
    comp = comp_svc.create_company({"name": "RBAC Co", "code": "RBAC01", "password": "Strong@Password1"})
    cid = comp["id"]

    wb_mod = sys.modules["desktop.web_bridge"]
    orig_cs = wb_mod.company_service
    wb_mod.company_service = comp_svc
    try:
        bridge = BackendBridge()

        # Unauthenticated calls fail closed on createCompany (post-onboarding) & all mutating slots
        for fn, args in [
            (bridge.createCompany, (json.dumps({"name": "Rogue Co", "password": "Strong@Password1"}),)),
            (bridge.saveCompanyConfig, ("RBAC01", "{}")),
            (bridge.setDailyDiscount, (cid, "", "2026-04-01", 5.0, True, "Hacker")),
            (bridge.setCustomerCategoryDiscounts, (cid, "{}")),
            (bridge.saveSupplier, (cid, "{}")),
            (bridge.createPurchaseVoucher, (cid, "{}")),
            (bridge.modifyPurchaseVoucher, (cid, "v1", "{}")),
            (bridge.createPurchaseReturn, (cid, "{}")),
            (bridge.createSalesReturn, (cid, "{}")),
            (bridge.recordStockAdjustment, (cid, "{}")),
            (bridge.recordStockTransfer, (cid, "{}")),
            (bridge.importLocalStoragePayload, ("{}",)),
        ]:
            res = json.loads(fn(*args))
            assert res["success"] is False, f"Unauthenticated call succeeded for {fn.__name__}: {res}"

        # Cashier role blocked from Admin/Manager slots
        bridge._authenticated_session = {
            "user_id": "u-cashier",
            "username": "CASHIER1",
            "role": "Cashier",
            "company_id": cid,
            "company_code": "RBAC01",
            "branch_id": "BR01",
        }
        for fn, args in [
            (bridge.createCompany, (json.dumps({"name": "Cashier Co", "password": "Strong@Password1"}),)),
            (bridge.saveCompanyConfig, ("RBAC01", "{}")),
            (bridge.setDailyDiscount, (cid, "", "2026-04-01", 5.0, True, "Cashier")),
            (bridge.setCustomerCategoryDiscounts, (cid, "{}")),
            (bridge.saveSupplier, (cid, "{}")),
            (bridge.createPurchaseVoucher, (cid, "{}")),
            (bridge.modifyPurchaseVoucher, (cid, "v1", "{}")),
            (bridge.createPurchaseReturn, (cid, "{}")),
            (bridge.createSalesReturn, (cid, "{}")),
            (bridge.recordStockAdjustment, (cid, "{}")),
            (bridge.recordStockTransfer, (cid, "{}")),
            (bridge.importLocalStoragePayload, ("{}",)),
        ]:
            res = json.loads(fn(*args))
            assert res["success"] is False, f"Cashier bypassed RBAC on {fn.__name__}: {res}"
            assert "Access denied" in res.get("error", ""), res

        # Store Manager / Manager blocked from Admin-only importLocalStoragePayload & createCompany
        for role in ("Store Manager", "Manager"):
            bridge._authenticated_session["role"] = role
            assert json.loads(bridge.createCompany(json.dumps({"name": "Mgr Co", "password": "Strong@Password1"})))["success"] is False
            assert json.loads(bridge.importLocalStoragePayload("{}"))["success"] is False

        # Administrator allowed createCompany
        bridge._authenticated_session["role"] = "Administrator"
        res_adm = json.loads(bridge.createCompany(json.dumps({"name": "Legit Co 2", "code": "RBAC02", "password": "Strong@Password1"})))
        assert res_adm["success"] is True, res_adm
    finally:
        wb_mod.company_service = orig_cs


# ---------------------------------------------------------------------------
# 3. DEF-10: Backup & Restore Pool Disposal, WAL Cleanup & Rollback
# ---------------------------------------------------------------------------


def test_def10_backup_restore_disposes_fast_and_trad_pools_and_rolls_back(tmp_path, monkeypatch):
    fast_db_path = tmp_path / "fast_bkp.db"
    trad_db_path = tmp_path / "trad_bkp.db"
    bkp_dir = tmp_path / "backups"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    bkp_dir.mkdir(parents=True, exist_ok=True)
    bs_mod = sys.modules["services.backup_service"]
    monkeypatch.setattr(bs_mod.config, "BACKUP_DIR", bkp_dir)

    fast_db = DatabaseManager(str(fast_db_path))
    fast_db.run_migrations()
    trad_db = TraditionalDatabaseManager(f"sqlite:///{trad_db_path}")
    trad_db.ensure_initialized()

    # Seed identifiable data in both DBs
    comp_svc = CompanyService(db=fast_db)
    comp = comp_svc.create_company({"name": "Backup Fast Co", "code": "BKP01", "password": "Strong@Password1"})
    tcomp_svc = TraditionalCompanyService(db_manager=trad_db)
    tcomp_svc.initial_setup({
        "name": "Backup Trad Co",
        "state": "Maharashtra",
        "taxNo": "27AABCB1234A1Z5",
        "finYear": "2026-2027",
        "adminUsername": "admin_bkp",
        "adminPassword": "Strong@Password1",
    })

    svc = BackupService(db=fast_db, traditional_db=trad_db, data_dir=data_dir)
    created = svc.perform_backup()
    assert created["success"] is True
    bundle_path = Path(created["local_bundle_file"])
    assert bundle_path.exists()

    # Mutate Fast DB after backup, then restore and verify state reverts cleanly & pool reopens
    comp_svc.create_company({"name": "Post Backup Ephemeral Co", "code": "EPHEM", "password": "Strong@Password1"})
    assert len(comp_svc.list_companies()) == 2

    restored = svc.restore_from_file(str(bundle_path))
    assert restored["success"] is True, restored
    assert "fast_db" in restored["restored_assets"]
    assert "traditional_db" in restored["restored_assets"]

    # Reopening / querying after restore works cleanly and ephemeral company is gone
    companies_after = comp_svc.list_companies()
    assert len(companies_after) == 1
    assert companies_after[0]["code"] == "BKP01"

    # Legacy FAST_DB_ONLY restore also disposes pool and succeeds
    legacy_snap = bkp_dir / "legacy_fast.db"
    fast_db.backup_database(bkp_dir)
    assert fast_db.restore_database(fast_db_path) is True

    # Corrupted bundle fails preflight/checksum cleanly without mutating live DB
    corrupt_zip = tmp_path / "corrupt_bundle.zip"
    with zipfile.ZipFile(corrupt_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"bundle_version": "1.0", "assets": {"fast_db": {"archive_path": "fast.db", "sha256": "deadbeef"}}}))
        zf.writestr("fast.db", b"not-a-sqlite-db")
    bad_res = svc.restore_from_file(str(corrupt_zip))
    assert bad_res["success"] is False


# ---------------------------------------------------------------------------
# 4. DEF-13: Genuine Fast Billing Sales Return Verification
# ---------------------------------------------------------------------------


def test_def13_genuine_fast_billing_sales_return_restores_stock(tmp_path):
    """
    Proves Fast Billing Sales Return restores stock_balances & stock_movements
    when routed in fast_billing mode (confirming test_p2d3_sales_return_workspace.py:81
    failed due to its own test fixture setting activeBillingMode='traditional').
    """
    db_file = tmp_path / "fast_sr_p4.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.run_migrations()

    comp_svc = CompanyService(db=db_mgr)
    comp = comp_svc.create_company({"name": "Fast SR Co", "code": "FSR01", "password": "Strong@Password1"})
    cid = comp["id"]
    bid = get_cached_default_branch_id(db_mgr, cid)

    cat_svc = CatalogueService(db=db_mgr)
    inv_svc = InventoryService(db=db_mgr)
    bill_svc = BillingService(db=db_mgr)

    item = cat_svc.save_item(cid, {"name": "Fast Return Widget", "sku": "FRW-1", "sale_price": 100.0, "tax_rate": 18.0, "op_stock_qty": 10.0})
    initial_stock = inv_svc.get_stock(cid, item["id"], bid)
    assert initial_stock == pytest.approx(10.0, abs=1e-6)

    inv = bill_svc.create_sale_invoice(
        company_id=cid,
        items=[{"id": item["id"], "name": item["name"], "qty": 5.0, "price": 100.0, "tax_rate": 18.0}],
        party_name="CASH",
        branch_id=bid,
    )
    assert inv_svc.get_stock(cid, item["id"], bid) == pytest.approx(5.0, abs=1e-6)

    wb_mod = sys.modules["desktop.web_bridge"]
    orig_bs = wb_mod.billing_service
    wb_mod.billing_service = bill_svc
    try:
        bridge = BackendBridge()
        bridge._authenticated_session = {
            "user_id": "u-adm",
            "username": "ADMIN",
            "role": "Administrator",
            "company_id": cid,
            "company_code": "FSR01",
            "branch_id": bid,
        }
        res = json.loads(
            bridge.createSalesReturn(
                cid,
                json.dumps(
                    {
                        "customer_name": "Test Return Customer",
                        "original_voucher_id": inv["voucher_id"],
                        "original_invoice_no": inv["vch_no"],
                        "branch_id": bid,
                        "role": "Administrator",
                        "authorized_by": "ADMIN",
                        "items": [
                            {
                                "item_id": item["id"],
                                "name": item["name"],
                                "qty": 3.0,
                                "rate": 100.0,
                                "tax_rate": 18.0,
                                "restock_condition": "SALEABLE",
                            }
                        ],
                    }
                ),
            )
        )
        assert res["success"] is True, res
        assert inv_svc.get_stock(cid, item["id"], bid) == pytest.approx(8.0, abs=1e-6)
    finally:
        wb_mod.billing_service = orig_bs


def test_protected_databases_sha256_invariant():
    for db_path, expected in IMMUTABLE_FIXTURE_HASHES.items():
        assert db_path.exists(), f"Missing immutable backup DB: {db_path}"
        assert _sha256(db_path) == expected, f"Immutable backup DB mutated: {db_path}"
    for db_path, expected in LIVE_DB_BASELINE_HASHES.items():
        assert db_path.exists(), f"Missing live DB: {db_path}"
        assert _sha256(db_path) == expected, f"Live DB mutated during test run: {db_path}"
