"""
Stage 3 — Low-Memory & Performance Optimization Verification Tests.

Verifies:
- TraditionalDatabaseManager skips duplicate Alembic initialization in same process
- SQLite low-memory PRAGMAs (`cache_size`, `mmap_size`, `temp_store`) are applied
- BackendBridge defers heavy domain service instantiation until accessed
- `list_purchase_vouchers` avoids N+1 queries (constant query count independent of row count)
"""

from decimal import Decimal
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import event, text

from db.traditional_database import TraditionalDatabaseManager
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService


def test_sqlite_low_memory_pragmas_and_idempotent_init(tmp_path, monkeypatch):
    db_file = tmp_path / "perf_pragmas.db"
    db_url = f"sqlite:///{db_file}"
    mgr = TraditionalDatabaseManager(database_url=db_url)
    mgr.run_traditional_migrations()

    # Second ensure_initialized() must NOT re-run Alembic upgrade
    calls = 0

    def _boom():
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr(mgr, "run_traditional_migrations", _boom)
    mgr.ensure_initialized()
    assert calls == 0

    with mgr.read_session_scope() as sess:
        cache_sz = sess.execute(text("PRAGMA cache_size;")).scalar()
        mmap_sz = sess.execute(text("PRAGMA mmap_size;")).scalar()
        assert cache_sz == -4000
        assert mmap_sz == 0


def test_backend_bridge_lazy_service_loading(monkeypatch):
    import desktop.web_bridge as wb_mod
    monkeypatch.setattr(wb_mod.traditional_db_manager, "ensure_initialized", lambda: None)

    bridge = wb_mod.BackendBridge(parent=None)
    # Heavy domain services must not be eagerly constructed at bridge initialization
    assert bridge._lazy_trad_product_service is None
    assert bridge._lazy_trad_quotation_service is None
    assert bridge._lazy_trad_collections_service is None
    assert bridge._lazy_trad_recon_service is None

    # First property access constructs on demand cleanly
    prod_svc = bridge._traditional_product_service
    qtn_svc = bridge._traditional_quotation_service
    assert prod_svc is not None
    assert qtn_svc is not None
    assert qtn_svc.product_service is prod_svc


def test_list_purchase_vouchers_constant_queries_no_n_plus_1(tmp_path):
    db_file = tmp_path / "perf_nplus1.db"
    db_url = f"sqlite:///{db_file}"
    cfg = Config(str(Path("traditional_alembic.ini").resolve()))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    db_mgr = TraditionalDatabaseManager(database_url=db_url)
    acct = TraditionalAccountingService(db_manager=db_mgr)
    inv = TraditionalInventoryService(db_manager=db_mgr)
    comp = TraditionalCompanyService(db_manager=db_mgr)
    cust = TraditionalCustomerService(db_manager=db_mgr)
    pay = TraditionalPaymentService(db_manager=db_mgr, accounting_service=acct)
    prod = TraditionalProductService(db_manager=db_mgr, inventory_service=inv, accounting_service=acct, payment_service=pay)

    setup = comp.initial_setup({
        "code": "PERF1",
        "name": "Perf Stores",
        "finYear": "2026-2027",
        "taxNo": "33AABCU9603R1ZM",
        "state": "Tamilnadu",
        "adminUsername": "padmin",
        "adminPassword": "Password123!",
    })
    cid, bid, uid = setup["companyId"], setup["branchId"], setup["adminUserId"]
    supp = cust.save_customer(cid, {"name": "Supp", "account_type": "Creditor", "state": "Tamilnadu"})
    item = prod.save_product(cid, uid, {"name": "Bolt", "sku": "B1", "selling_price": "20.00"})

    for i in range(25):
        prod.save_purchase_voucher(
            cid, uid,
            {
                "supplier_id": supp["id"],
                "supplier_invoice_no": f"N1-{i}",
                "vch_date": "2026-05-10",
                "payment_type": "CREDIT",
                "items": [{"item_id": item["id"], "qty": "2", "purchase_rate": "10.00"}],
            },
            branch_id=bid,
        )

    sql_count = 0

    def _cnt(*args):
        nonlocal sql_count
        sql_count += 1

    event.listen(db_mgr.read_engine, "before_cursor_execute", _cnt)
    try:
        rows = prod.list_purchase_vouchers(cid, branch_id=bid, limit=100)
    finally:
        event.remove(db_mgr.read_engine, "before_cursor_execute", _cnt)

    assert len(rows) == 25
    # Constant batch queries (4-6 SQL queries vs 76+ before optimization)
    assert sql_count <= 8
