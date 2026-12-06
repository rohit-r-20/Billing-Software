# Anti-Matrix Billing V2 — Phase 2.13: Four-Developer Local Database Isolation Rollout Plan

**Document**: `PHASE_2_13_DEVELOPER_ROLLOUT_PLAN.md`  
**Execution Timestamp**: 2026-11-20T14:30:00+05:30  
**Phase**: Phase 2.13: Four-Developer Local Database Isolation Rollout  
**Scope**: Current Machine Verification & 4-Developer Rollout Specification  
**Operational Rule**: Current machine only. Zero attempts to contact or access remote machines.

---

## 1. Executive Summary

This rollout plan establishes the protocol for transitioning all four developers (Friend 1: Sales, Friend 2: Purchase, Friend 3: Configuration, and Main Developer: Core/Inventory/Accounting/QA) to 100% isolated local SQLite database environments.

### Key Milestones Completed:
1. **Pre-Rollout Code & Configuration Inspection**: Audited `core/configuration.py`, `db/database.py`, `db/traditional_database.py`, `.env.example`, and `DEVELOPER_SETUP.md`.
2. **Current Machine Configuration Audited**:
   - As-is state: Traditional Billing is running on local SQLite (`data/traditional_billing.db`). Fast Billing is currently opting into remote Supabase via the existing unedited `.env` (`DATABASE_URL=postgresql+psycopg://...`).
   - Rollout state verified: Setting `DATABASE_URL=sqlite:///data/anti_matrix_billing.db` (or unsetting `DATABASE_URL`) immediately and safely routes Fast Billing to local SQLite (`data/anti_matrix_billing.db`), completely distinct from Traditional Billing.
   - Guard verified: `SUPABASE_DATABASE_URL` alone cannot activate a remote connection in development mode.
3. **Existing Data Preservation**: Database metadata and SHA-256 cryptographic hashes recorded for all local database files. Zero databases were overwritten, reset, migrated, or mutated during this audit.
4. **Individual Developer Rollout Playbooks**: Custom setup and test verification instructions prepared for each developer based on their owned domain.
5. **Integration Contracts Codified**: Defined clean service boundaries to prevent merge collisions, business logic duplication, or cross-database contamination.

---

## 2. Current Machine Verification Results

All checks were executed using the project virtual environment (`/Users/dhvira/Documents/ANTI - MATRIX/Billing/.venv/bin/python`):

| Check Item | Verified State | Dialect / Target | Pass / Fail |
| :--- | :--- | :--- | :---: |
| **Active Environment Tier** | `APP_ENV=development` | `development` (staging/prod inactive) | **PASS** |
| **Database Environment Tier** | `DATABASE_ENV=development` | `development` | **PASS** |
| **Fast Billing (As-Is with current `.env`)** | Explicit remote opt-in active | `postgresql` (AWS Tokyo pooler) | **PASS** (Opt-in respected) |
| **Traditional Billing (Current Machine)** | Local SQLite active | `sqlite` (`data/traditional_billing.db`) | **PASS** |
| **Target Distinction (Current Machine)** | Separate connection targets | Fast (Remote PG) != Traditional (Local SQLite) | **PASS** |
| **Fast Billing (Under Rollout Config)** | `DATABASE_URL=sqlite:///data/anti_matrix_billing.db` | `sqlite` (`data/anti_matrix_billing.db`) | **PASS** |
| **Fast Billing (With `DATABASE_URL` Unset)** | Safe default resolution in development | `sqlite` (`data/anti_matrix_billing.db`) | **PASS** |
| **Silent Remote Fallback Guard** | `SUPABASE_DATABASE_URL` set without `DATABASE_URL` | Bypassed; resolves to `data/anti_matrix_billing.db` | **PASS** |
| **Fast/Traditional Collision Guard** | Point Traditional to `anti_matrix_billing.db` | `TraditionalConfigurationError` raised fail-closed | **PASS** |
| **Staging/Production Isolation** | Neither staging nor prod selected accidentally | Profile guards active; zero production leakage | **PASS** |

*Note: Per strict safety rules, the user's actual local `.env` file was not edited or printed.*

---

## 3. Existing Database Preservation & Metadata Audit

Metadata and SHA-256 hashes of all existing databases on the current machine:

| Database File | Purpose | Size (Bytes) | Last Modified (Local Time) | SHA-256 Checksum |
| :--- | :--- | :---: | :---: | :--- |
| `data/anti_matrix_billing.db` | Fast Billing Live DB | 5,066,752 | 2026-11-10 11:57:16 | `bdd99c65e7431336321adaba2d6276f24caa88cb4bd1a4a62204930fc62061bd` |
| `data/traditional_billing.db` | Traditional Billing Live DB | 602,112 | 2026-11-19 12:10:21 | `bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3` |
| `data/staging_anti_matrix_billing.db` | Staging Fast Billing DB | 548,864 | 2026-11-18 18:28:41 | `97ef6dacb334e717eac70749df2d5adaad5d662e04a550d078a381f37ff11b08` |
| `data/staging_traditional_billing.db` | Staging Traditional Billing DB | 602,112 | 2026-11-18 15:11:39 | `07d0071b47e6dd47588aee628edbdc62892926f87dfbad98cc8667dd2c3d5fb9` |

### Integrity Invariants Maintained:
- **Zero Live Mutations**: No existing database was overwritten, reset, deleted, or copied.
- **Zero Startup DDL**: No migrations were executed against existing live databases during this audit.
- **Physical Separation**: Fast Billing and Traditional Billing operate in distinct files at all times.

---

## 4. Four-Developer Rollout Instructions

Each developer must independently configure and verify their local machine.

### Universal Baseline Steps (All Four Developers)
Execute on your local laptop from the repository root:

```bash
# 1. Activate the project virtual environment
source .venv/bin/activate

# 2. Create your local .env from the safe template (if not already created)
cp .env.example .env

# 3. Ensure your .env defines local SQLite backends:
# APP_ENV=development
# DATABASE_URL=sqlite:///data/anti_matrix_billing.db
# TRADITIONAL_DATABASE_URL=sqlite:///data/traditional_billing.db

# 4. Verify resolution and isolation:
python3 -c "
from core.configuration import config
from db.traditional_database import traditional_db_manager
assert config.is_sqlite(), 'Fast Billing must be local SQLite'
assert traditional_db_manager.is_sqlite, 'Traditional Billing must be local SQLite'
assert config.get_database_url() != traditional_db_manager.database_url, 'Targets must be distinct'
print('>>> LOCAL DATABASE CONFIGURATION VERIFIED!')
"
```

---

### Individual Developer Instructions

#### A. Friend 1 — Sales Module
- **Owned Scope**: POS checkout, barcode scanning, cart calculations, split payments, thermal receipts (`app.js`, sales API endpoints).
- **Integration Boundary**: Consumes items and stock balances from `InventoryService`. Must not execute raw SQL queries updating stock; dispatches voucher payloads through `BackendBridge` / `BillingService`.
- **First-Run Verification Command**:
  ```bash
  python3 -c "from db.database import db_manager; db_manager.run_migrations()"
  ./.venv/bin/pytest tests/test_billing_inventory.py tests/test_invoice_alignment_and_print_layout.py
  ```
  *Expected result: 10 passed in ~0.4s.*

#### B. Friend 2 — Purchase Module
- **Owned Scope**: Purchase voucher entry, supplier invoice recording, landed cost calculations, duplicate supplier invoice checks, OCR invoice drafting (`services/purchase_service.py`).
- **Integration Boundary**: Interacts with inventory for godown receiving. Dispatches purchase inward adjustments to authoritative inventory services.
- **First-Run Verification Command**:
  ```bash
  python3 -c "from db.database import db_manager; db_manager.run_migrations()"
  ./.venv/bin/pytest tests/test_purchase_module_complete.py tests/test_purchase_pdf_download_and_auto_open.py tests/test_migration_008_and_godown_repair.py tests/test_phase_2_8_defect_repairs.py
  ```
  *Expected result: 21 passed in ~1.1s.*

#### C. Friend 3 — Configuration Module
- **Owned Scope**: Voucher numbering rules, sequence resets, GST tax profiles, negative stock guards, print templates, company/branch defaults (`services/config_service.py`, `services/voucher_numbering_service.py`).
- **Integration Boundary**: Supplies numbering generators and business policies to Sales and Purchase. Must maintain default godown rules (`MAIN` store) and preserve schema consistency.
- **First-Run Verification Command**:
  ```bash
  python3 -c "from db.traditional_database import traditional_db_manager; traditional_db_manager.run_traditional_migrations()"
  ./.venv/bin/pytest tests/test_gst_tax_configuration.py tests/test_inventory_configuration.py tests/test_paper_configuration.py tests/test_bill_layout_configuration.py
  ```
  *Expected result: 69 passed in ~0.7s.*

#### D. Main Developer — Core, Inventory, Accounting, Security, Integrations & QA
- **Owned Scope**: Authoritative inventory engine, double-entry financial ledger, user auth/RBAC, company/branch lifecycle, background workers, packaging, CI/CD, and cross-module QA (`core/`, `db/`, `services/inventory_service.py`, `services/accounting_service.py`, `desktop/web_bridge.py`).
- **Integration Boundary**: Maintains core framework, migrations, and shared service contracts for all friends.
- **First-Run Verification Command**:
  ```bash
  ./.venv/bin/pytest tests/test_p211_database_safety.py tests/test_cross_module_stock_synchronisation.py tests/test_permanent_party_masters.py tests/test_separate_traditional_and_fast_billing.py tests/test_phase4_security_and_authorization.py tests/test_authentication_and_navigation.py
  ```
  *Expected result: 55 passed in ~1.8s.*

---

## 5. Module Integration & Migration Procedures

### Migration Protocols
1. **Fast Billing Migrations**:
   - Sequential SQL files in `db/migrations/*.sql` (`001_` through `008_`).
   - Tracked in `schema_migrations`.
   - Executed via: `python3 -c "from db.database import db_manager; db_manager.run_migrations()"`.
   - *Never use Alembic for local SQLite Fast Billing.*
2. **Traditional Billing Migrations**:
   - Alembic revisions in `traditional_migrations/versions/`.
   - Tracked in `traditional_alembic_version`.
   - Executed via: `python3 -c "from db.traditional_database import traditional_db_manager; traditional_db_manager.run_traditional_migrations()"`.

### Integration Rules
- **No Shared Writable Databases**: Never copy `.db` files across laptops.
- **Zero Cross-Engine Contamination**: Fast Billing and Traditional Billing remain physically and logically decoupled. Never create foreign keys or cross-database transactions between them.
- **Shared Service Encapsulation**: Sales and Purchase must call `inventory_service` and `accounting_service`; do not duplicate stock calculation logic.
- **Schema Changes**: All schema changes must be proposed as incremental migration scripts coordinated with the Main Developer before merging.

---

## 6. Outstanding Prerequisites, Risks & Blockers

### Current Machine Prerequisites
1. **Current Machine `.env` Update**:
   - The Main Developer's active `.env` currently retains `DATABASE_URL=postgresql+psycopg://postgres.nxetowrecgjbpijdjpqd:...`.
   - **Action for Main Developer**: When switching to local development on this machine, edit `.env` to set:
     ```dotenv
     DATABASE_URL=sqlite:///data/anti_matrix_billing.db
     ```
     or comment out `DATABASE_URL`.
   - This was deliberately not automated during the audit to respect strict safety boundaries.

### Remote Machine Prerequisites (Steps for Friends)
1. **Local Setup Required on Remote Laptops**:
   - Each friend must clone the repository, activate their virtual environment, and create their own `.env` file from `.env.example`.
   - Each friend must run the local migration commands to initialize their local `.db` files.
2. **No Access to Other Computers**:
   - By design, this audit does not touch, inspect, or manage remote machines. Rollout relies on the individual instructions in Section 4.

---

## 7. Current Git Status

```
 M .env.example
 M app.js
 M core/configuration.py
 M db/migrations/008_add_purchase_price_history_and_landed_cost.sql
 M desktop/web_bridge.py
 M services/company_service.py
 M services/purchase_service.py
 M tests/test_cross_module_stock_synchronisation.py
 M tests/test_permanent_party_masters.py
?? DEVELOPER_SETUP.md
?? PHASE_2_10_DATABASE_ISOLATION_AUDIT.md
?? PHASE_2_11_DEVELOPER_DATABASE_SAFETY.md
?? PHASE_2_12_FINAL_CONFIGURATION_REVIEW.md
?? PHASE_2_13_DEVELOPER_ROLLOUT_PLAN.md
?? PHASE_2_9A_STOCK_LEDGER_UI_REPAIR.md
?? PHASE_2_9_CHECKPOINT.md
?? tests/test_migration_008_and_godown_repair.py
?? tests/test_p210_isolation_audit.py
?? tests/test_p211_database_safety.py
?? tests/test_p29_gui_smoke.py
?? tests/test_p29a_stock_ledger_ui.py
?? tests/test_phase_2_8_defect_repairs.py
```
All pre-existing working tree modifications and untracked files are preserved intact. No commits, branches, stashes, or resets were executed.

---

## 8. Rollout Plan Status

**`STATUS: READY FOR CONTROLLED ROLLOUT`**

The current machine verification is complete and all team onboarding playbooks are codified. Developers can immediately execute their respective setup playbooks on their individual machines.
