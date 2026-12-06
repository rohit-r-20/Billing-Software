# Anti-Matrix Billing V2 — Developer Onboarding and Database Setup Guide

Welcome to the Anti-Matrix Billing V2 engineering repository. This document defines developer domain ownership, local environment setup, physical database isolation, migration protocols, and verification procedures for all four team members.

---

## 1. Four-Developer Setup & Module Ownership

The Anti-Matrix Billing V2 platform consists of two distinct engines (Fast Billing / POS and Traditional Billing / ERP) developed across four dedicated engineering domains:

| Engineer | Primary Module / Domain | Owned Subsystems & Responsibilities | Key Integration Boundaries & Contracts |
| :--- | :--- | :--- | :--- |
| **Friend 1** | **Sales Module** | POS checkout, barcode scanning, cart calculations, split payments, cash/card/UPI receipts, thermal slip printing (`app.js`, sales endpoints). | Consumes products and inventory from Inventory Engine. Must not modify stock balance logic directly; dispatches voucher payloads to bridge/backend. |
| **Friend 2** | **Purchase Module** | Purchase vouchers, inward supplier goods, landed cost adjustments, duplicate supplier invoice detection, OCR bill scanning (`services/purchase_service.py`). | Interfaces with inventory for godown receiving. Writes purchase vouchers and landed costs; triggers stock inward updates via authoritative services. |
| **Friend 3** | **Configuration Module**| Voucher series & numbering rules, tax profiles, negative stock guards, print templates, company/branch defaults (`services/config_service.py`, `services/voucher_numbering_service.py`). | Supplies numbering generators and business policies to Sales and Purchase. Must preserve schema integrity and default godown rules. |
| **Main Developer** | **Core, Inventory, Accounting, Security & QA** | Authoritative inventory engine, double-entry financial ledger, user auth & RBAC, company/branch lifecycle, background workers, migrations, packaging, testing & CI/CD. | Maintains `core/`, `db/`, `services/inventory_service.py`, `services/accounting_service.py`, bridge layer (`desktop/web_bridge.py`), and test infrastructure. |

### Shared Service Integration Boundaries
- **No Direct Table Mutation**: Frontend code and module services must access data through dedicated service boundaries (`CompanyService`, `InventoryService`, `PurchaseService`, `TraditionalCompanyService`).
- **Strict Decoupling**: Fast Billing and Traditional Billing remain 100% physically and logically decoupled. Never introduce cross-database transactions, shared ORM models, or cross-database foreign keys.

---

## 2. Local Database Configuration & Multi-Developer Isolation

### The Safe Local Development Rule
Every developer operates against their own **isolated local SQLite databases** on their own laptop.

```dotenv
# .env Configuration for Local Development
APP_ENV=development
DATABASE_URL=sqlite:///data/anti_matrix_billing.db
TRADITIONAL_DATABASE_URL=sqlite:///data/traditional_billing.db
```

### Isolation Mandates
1. **Independent Local Database Files**:
   - Fast Billing resolves to `data/anti_matrix_billing.db` on your local filesystem.
   - Traditional Billing resolves to `data/traditional_billing.db` on your local filesystem.
   - Any modifications made on your computer remain local and will never overwrite a teammate's test state.
2. **Never Share or Point to the Same Writable Database**:
   - `core/configuration.py` and `db/traditional_database.py` enforce strict separation: pointing Traditional Billing to `anti_matrix_billing.db` or vice versa will cause the application to fail immediately with `TraditionalConfigurationError`.
3. **No Silent Remote Fallback in Development**:
   - In `development` mode, `AppConfig.get_database_url()` will **never** automatically connect to Supabase or remote PostgreSQL simply because `SUPABASE_DATABASE_URL` is set in the environment.
   - If `DATABASE_URL` is omitted, Fast Billing **always defaults safely to local SQLite**.
   - Remote database connection requires an explicit opt-in: `DATABASE_URL=postgresql+psycopg://...`.
4. **Never Copy Database Files Between Developers or From Production**:
   - Database files (`*.db`) are git-ignored. Do not copy live production databases to developer laptops. Initialize fresh schemas using the verified migration commands below.

---

## 3. Verified Migration Procedures

Fast Billing and Traditional Billing use **completely separate migration frameworks**. Follow the exact commands below:

### A. Fast Billing SQLite Runtime Migrations
Fast Billing on local SQLite executes sequential SQL migration scripts tracked in `db/migrations/*.sql` (`001_initial_schema.sql` through `008_company_default_godown_atomic.sql`) and recorded in the `schema_migrations` table.

> **Command to apply Fast Billing SQLite migrations:**
```bash
python3 -c "from db.database import db_manager; applied = db_manager.run_migrations(); print('Fast Billing migrations applied:', applied)"
```

*(Note: Alembic is only invoked for Fast Billing if explicitly connected to PostgreSQL via `DATABASE_URL=postgresql+psycopg://...`)*.

### B. Traditional Billing Alembic Migrations
Traditional Billing uses Alembic with dedicated configuration `traditional_alembic.ini` and versions in `traditional_migrations/versions/`, tracked in table `traditional_alembic_version`.

> **Command to apply Traditional Billing migrations:**
```bash
# Via Python manager (recommended - respects path collision guards):
python3 -c "from db.traditional_database import traditional_db_manager; traditional_db_manager.run_traditional_migrations()"

# Or via Alembic CLI with explicit configuration:
python3 -m alembic -c traditional_alembic.ini upgrade head
```

---

## 4. Staging and Production Guidance

- **Staging is Local**: When `APP_ENV=staging`, the application resolves to local staging SQLite files:
  - Fast Billing: `data/staging_anti_matrix_billing.db`
  - Traditional Billing: `data/staging_traditional_billing.db`
  - Staging does NOT connect to a centralized remote cloud database by default.
- **Production Safeguards**:
  - `core/configuration.py::AppConfig.validate_configuration()` prevents running staging profiles against production database files (`anti_matrix_billing.db` or `traditional_billing.db`).
  - Staging rejects production cloud PostgreSQL connection strings.
- **Cloud Database Warning**:
  - Shared remote cloud databases (such as Supabase) must **never** be used for ordinary local feature development. Concurrent testing by four developers causes voucher number race conditions, stock balance overwrites, and dirty test states.

---

## 5. First-Run Developer Verification Commands

After setting up your local `.env` from `.env.example`, execute these verification commands to ensure complete isolation:

### Step 1: Verify Configuration Resolution and Safety Guards
Run this one-liner to confirm both billing engines resolve to independent local SQLite databases and diagnostics report valid:
```bash
python3 -c "
from core.configuration import config
from db.database import db_manager
from db.traditional_database import traditional_db_manager

diag = config.validate_configuration()
print('Environment:', config.get_environment())
print('Fast Billing URL:', config.get_database_url())
print('Traditional Billing URL:', traditional_db_manager.database_url)
print('Configuration Valid:', diag['valid'])
print('Configuration Errors:', diag['errors'])
assert config.is_sqlite(), 'Expected Fast Billing SQLite'
assert traditional_db_manager.is_sqlite, 'Expected Traditional Billing SQLite'
assert config.get_database_url() != traditional_db_manager.database_url, 'Engines must be distinct'
print('>>> ALL CONFIGURATION CHECKS PASSED!')
"
```

### Step 2: Initialize and Migrate Databases
```bash
# Migrate Fast Billing SQLite
python3 -c "from db.database import db_manager; db_manager.run_migrations(); print('Fast DB Ready')"

# Migrate Traditional Billing SQLite
python3 -c "from db.traditional_database import traditional_db_manager; traditional_db_manager.run_traditional_migrations(); print('Traditional DB Ready')"
```

### Step 3: Run the Regression Test Suite
Verify that all isolation and safety safeguards are intact:
```bash
python3 tests/test_p211_database_safety.py
```
All tests must report `PASSED` with zero live database mutations.
