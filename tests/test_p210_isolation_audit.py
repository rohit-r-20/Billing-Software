"""
Phase 2.10: Fast Billing Multi-Developer Database Isolation Verification Script
Performs disposable configuration tests to audit:
1. Explicit Fast Billing SQLite selection
2. Explicit Traditional Billing SQLite selection
3. Separation & collision rejection between Fast and Traditional managers
4. Missing database configuration behavior (safe local SQLite default)
5. Developer database safety: omission of DATABASE_URL safely defaults to local SQLite;
   SUPABASE_DATABASE_URL / ANTI_MATRIX_DATABASE_URL cannot silently activate remote connection;
   explicit DATABASE_URL preserves intentional remote opt-in.
6. Staging configuration isolation
7. Production-target rejection in staging
8. Zero mutation of live databases
"""
import os
import sys
import tempfile
import shutil
import hashlib
from pathlib import Path

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    orig_env = os.environ.copy()

    # Capture live database baseline hashes
    fast_live = BASE_DIR / "data" / "anti_matrix_billing.db"
    trad_live = BASE_DIR / "data" / "traditional_billing.db"
    baseline_fast_hash = sha256_file(fast_live)
    baseline_trad_hash = sha256_file(trad_live)

    print(f"LIVE_DB_PRE_TEST_FAST_HASH: {baseline_fast_hash}")
    print(f"LIVE_DB_PRE_TEST_TRAD_HASH: {baseline_trad_hash}")

    tmp_dir = Path(tempfile.mkdtemp(prefix="amb_p210_audit_"))

    try:
        # -------------------------------------------------------------------------
        # TEST 1: Explicit Fast Billing SQLite selection
        # -------------------------------------------------------------------------
        t1_db = tmp_dir / "t1_fast.db"
        os.environ["DATABASE_URL"] = f"sqlite:///{t1_db}"
        os.environ["APP_ENV"] = "development"
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

        from core.configuration import config
        from db.database import DatabaseManager

        assert config.get_database_url() == f"sqlite:///{t1_db}"
        assert config.is_sqlite() is True
        assert config.is_postgres() is False
        assert config.get_database_dialect() == "sqlite"

        mgr1 = DatabaseManager(f"sqlite:///{t1_db}")
        assert mgr1.is_sqlite is True
        assert mgr1.is_postgres is False
        assert mgr1.dialect == "sqlite"
        assert mgr1.db_path == t1_db
        print("TEST_1_EXPLICIT_FAST_SQLITE: PASSED")

        # -------------------------------------------------------------------------
        # TEST 2: Explicit Traditional Billing SQLite selection
        # -------------------------------------------------------------------------
        t2_trad_db = tmp_dir / "t2_trad.db"
        os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{t2_trad_db}"

        from db.traditional_database import TraditionalDatabaseManager, validate_traditional_database_target, TraditionalConfigurationError

        trad_mgr = TraditionalDatabaseManager(f"sqlite:///{t2_trad_db}")
        assert trad_mgr.database_url == f"sqlite:///{t2_trad_db}"
        assert trad_mgr.is_sqlite is True
        assert trad_mgr.is_postgres is False
        print("TEST_2_EXPLICIT_TRADITIONAL_SQLITE: PASSED")

        # -------------------------------------------------------------------------
        # TEST 3: Separation & collision rejection between Fast and Traditional managers
        # -------------------------------------------------------------------------
        # Distinct files: validation passes
        assert str(mgr1.db_path) != str(t2_trad_db)
        val_res = config.validate_configuration()
        assert val_res["valid"] is True

        # Collision test: target Traditional to Fast Billing configured path
        collision_detected = False
        try:
            validate_traditional_database_target(f"sqlite:///{config.get_database_path()}")
        except TraditionalConfigurationError:
            collision_detected = True
        assert collision_detected is True, "Expected TraditionalConfigurationError on Fast Billing DB target"

        # Collision test: target Traditional to 'anti_matrix_billing.db' by name
        collision_name_detected = False
        try:
            validate_traditional_database_target("sqlite:////tmp/some_dir/anti_matrix_billing.db")
        except TraditionalConfigurationError:
            collision_name_detected = True
        assert collision_name_detected is True, "Expected collision detection on anti_matrix_billing.db filename"

        # Validate config detects shared target
        os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{t1_db}"
        val_res_collision = config.validate_configuration()
        assert val_res_collision["valid"] is False
        assert any("cannot share the same database target" in err for err in val_res_collision["errors"])
        print("TEST_3_MANAGER_SEPARATION_AND_COLLISION_REJECTION: PASSED")

        # -------------------------------------------------------------------------
        # TEST 4: Missing database configuration behavior
        # -------------------------------------------------------------------------
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)
        os.environ.pop("TRADITIONAL_DATABASE_URL", None)
        os.environ["APP_ENV"] = "development"

        fast_fallback = config.get_database_url()
        assert fast_fallback == f"sqlite:///{config.get_database_path()}"
        assert "anti_matrix_billing.db" in fast_fallback

        default_trad = TraditionalDatabaseManager().database_url
        assert default_trad == f"sqlite:///{config.get_traditional_database_path().resolve()}"
        assert "traditional_billing.db" in default_trad
        assert fast_fallback != default_trad
        print("TEST_4_MISSING_CONFIG_FALLBACK: PASSED (Falls back to independent local SQLite defaults)")

        # -------------------------------------------------------------------------
        # TEST 5: Developer database safety (WITHOUT network connection)
        # Verifies that omitting DATABASE_URL in development safely defaults to local SQLite,
        # and SUPABASE_DATABASE_URL or ANTI_MATRIX_DATABASE_URL alone never activate remote connection.
        # Explicit DATABASE_URL preserves intentional remote opt-in.
        # -------------------------------------------------------------------------
        # 5a. Omitting DATABASE_URL when SUPABASE_DATABASE_URL is set
        os.environ.pop("DATABASE_URL", None)
        os.environ["SUPABASE_DATABASE_URL"] = "postgresql+psycopg://audit_user:audit_secret@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require"
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)
        os.environ["APP_ENV"] = "development"

        resolved_safe_url = config.get_database_url()
        expected_local_fast = f"sqlite:///{config.get_database_path()}"
        assert resolved_safe_url == expected_local_fast, f"Expected safe local SQLite default, got: {resolved_safe_url}"
        assert config.is_sqlite() is True
        assert config.is_postgres() is False
        assert config.get_database_dialect() == "sqlite"
        assert "supabase" not in resolved_safe_url.lower()

        # 5b. Omitting DATABASE_URL when legacy ANTI_MATRIX_DATABASE_URL is set
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ["ANTI_MATRIX_DATABASE_URL"] = "postgresql+psycopg://legacy_user:legacy_pass@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"
        resolved_legacy_url = config.get_database_url()
        assert resolved_legacy_url == expected_local_fast
        assert config.is_sqlite() is True
        assert config.is_postgres() is False

        # 5c. Intentional remote opt-in: Explicit DATABASE_URL preserves remote connectivity
        remote_test_url = "postgresql+psycopg://audit_user:audit_secret@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require"
        os.environ["DATABASE_URL"] = remote_test_url
        assert config.get_database_url() == remote_test_url
        assert config.is_postgres() is True
        assert config.is_sqlite() is False
        assert config.get_database_dialect() == "postgresql"

        # Traditional must remain independent regardless of Fast remote configuration
        assert TraditionalDatabaseManager().is_sqlite is True
        print("TEST_5_SAFE_DEVELOPMENT_DEFAULT_AND_REMOTE_OPT_IN: PASSED (Local SQLite is default; remote requires explicit DATABASE_URL)")

        # Clean up test env vars
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

        # -------------------------------------------------------------------------
        # TEST 6: Staging configuration isolation
        # -------------------------------------------------------------------------
        os.environ["APP_ENV"] = "staging"
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("STAGING_DATABASE_URL", None)
        os.environ.pop("TRADITIONAL_DATABASE_URL", None)
        # In staging, even if SUPABASE_DATABASE_URL is set, it MUST NOT be used!
        os.environ["SUPABASE_DATABASE_URL"] = "postgresql+psycopg://audit_user:audit_secret@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require"

        staging_fast_url = config.get_database_url()
        assert config.is_staging() is True
        assert "staging_anti_matrix_billing.db" in staging_fast_url
        assert "supabase" not in staging_fast_url.lower()
        assert config.is_sqlite() is True

        staging_trad_path = config.get_traditional_database_path()
        assert "staging_traditional_billing.db" in str(staging_trad_path)
        print("TEST_6_STAGING_CONFIGURATION_ISOLATION: PASSED")

        # -------------------------------------------------------------------------
        # TEST 7: Production-target rejection in staging
        # -------------------------------------------------------------------------
        os.environ["APP_ENV"] = "staging"
        
        # 7a. Reject production SQLite in staging
        os.environ["DATABASE_URL"] = "sqlite:///data/anti_matrix_billing.db"
        os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
        val_staging_prod_sqlite = config.validate_configuration()
        assert val_staging_prod_sqlite["valid"] is False
        assert any("production Fast Billing database" in err for err in val_staging_prod_sqlite["errors"])

        # 7b. Reject production Traditional SQLite in staging
        os.environ["DATABASE_URL"] = "sqlite:///data/staging_anti_matrix_billing.db"
        os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/traditional_billing.db"
        val_staging_prod_trad = config.validate_configuration()
        assert val_staging_prod_trad["valid"] is False
        assert any("production Traditional Billing database" in err for err in val_staging_prod_trad["errors"])

        # 7c. Reject non-staging remote PostgreSQL in staging
        os.environ["DATABASE_URL"] = "postgresql+psycopg://user:pass@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"
        os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
        val_staging_remote = config.validate_configuration()
        assert val_staging_remote["valid"] is False
        assert any("non-staging PostgreSQL/Supabase database URL" in err for err in val_staging_remote["errors"])

        # 7d. Valid staging configuration
        os.environ["DATABASE_URL"] = "sqlite:///data/staging_anti_matrix_billing.db"
        os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
        val_staging_ok = config.validate_configuration()
        assert val_staging_ok["valid"] is True
        assert len(val_staging_ok["errors"]) == 0
        print("TEST_7_STAGING_PRODUCTION_TARGET_REJECTION: PASSED")

    finally:
        # Cleanup temporary test directory
        shutil.rmtree(tmp_dir, ignore_errors=True)
        os.environ.clear()
        os.environ.update(orig_env)

    # -------------------------------------------------------------------------
    # TEST 8: Verify live databases were NEVER modified
    # -------------------------------------------------------------------------
    post_fast_hash = sha256_file(fast_live)
    post_trad_hash = sha256_file(trad_live)

    assert post_fast_hash == baseline_fast_hash, "MUTATION DETECTED: data/anti_matrix_billing.db changed!"
    assert post_trad_hash == baseline_trad_hash, "MUTATION DETECTED: data/traditional_billing.db changed!"

    print(f"LIVE_DB_POST_TEST_FAST_HASH: {post_fast_hash} (MATCH)")
    print(f"LIVE_DB_POST_TEST_TRAD_HASH: {post_trad_hash} (MATCH)")
    print("TEST_8_LIVE_DATABASE_INTEGRITY: PASSED (Zero bytes modified)")
    print("\nALL_DISPOSABLE_CONFIGURATION_TESTS_PASSED_SUCCESSFULLY!")


if __name__ == "__main__":
    main()
