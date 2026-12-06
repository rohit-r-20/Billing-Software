"""
Phase 2.11: Fast Billing Developer Database Safety and Regression Test Suite

Verifies:
1. Explicit Fast SQLite URL is respected.
2. Missing DATABASE_URL with SUPABASE_DATABASE_URL present resolves to local SQLite in development.
3. Missing both variables resolves to local SQLite in development.
4. Explicit remote DATABASE_URL remains supported as an intentional opt-in (subject to safety validation).
5. Traditional Billing remains independent.
6. Fast/Traditional target collision remains rejected.
7. Staging resolution and production-target rejection remain unchanged.
8. No secret values appear in configuration diagnostics.
9. Zero mutation of live databases throughout all operations.
"""

import os
import sys
import tempfile
import shutil
import hashlib
from pathlib import Path
import pytest

# Ensure project root is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.configuration import config
from db.database import DatabaseManager
from db.traditional_database import (
    TraditionalDatabaseManager,
    validate_traditional_database_target,
    TraditionalConfigurationError,
)

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

FAST_LIVE = BASE_DIR / "data" / "anti_matrix_billing.db"
TRAD_LIVE = BASE_DIR / "data" / "traditional_billing.db"


@pytest.fixture(autouse=True)
def preserve_env_and_check_live_db():
    """Captures and restores environment variables, and asserts live DB integrity."""
    orig_env = os.environ.copy()
    pre_fast_hash = sha256_file(FAST_LIVE)
    pre_trad_hash = sha256_file(TRAD_LIVE)

    yield

    os.environ.clear()
    os.environ.update(orig_env)

    post_fast_hash = sha256_file(FAST_LIVE)
    post_trad_hash = sha256_file(TRAD_LIVE)
    assert post_fast_hash == pre_fast_hash, "MUTATION DETECTED in data/anti_matrix_billing.db!"
    assert post_trad_hash == pre_trad_hash, "MUTATION DETECTED in data/traditional_billing.db!"


def test_1_explicit_fast_sqlite_url_is_respected():
    """Verify that an explicit local SQLite DATABASE_URL is respected."""
    with tempfile.TemporaryDirectory(prefix="amb_p211_t1_") as tmp:
        db_path = Path(tmp) / "explicit_test.db"
        explicit_url = f"sqlite:///{db_path}"
        os.environ["APP_ENV"] = "development"
        os.environ["DATABASE_URL"] = explicit_url
        os.environ.pop("SUPABASE_DATABASE_URL", None)
        os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

        assert config.get_database_url() == explicit_url
        assert config.is_sqlite() is True
        assert config.is_postgres() is False
        assert config.get_database_dialect() == "sqlite"

        mgr = DatabaseManager(explicit_url)
        assert mgr.is_sqlite is True
        assert mgr.is_postgres is False
        assert mgr.db_path == db_path


def test_2_missing_database_url_with_supabase_var_resolves_to_local_sqlite():
    """Verify that omitting DATABASE_URL when SUPABASE_DATABASE_URL is set safely defaults to local SQLite in development."""
    os.environ["APP_ENV"] = "development"
    os.environ.pop("DATABASE_URL", None)
    os.environ["SUPABASE_DATABASE_URL"] = (
        "postgresql+psycopg://postgres.fake_ref:fake_secret_pass@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres?sslmode=require"
    )
    os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

    resolved = config.get_database_url()
    expected_local = f"sqlite:///{config.get_database_path()}"

    assert resolved == expected_local, f"Expected safe local SQLite fallback, but got: {resolved}"
    assert "anti_matrix_billing.db" in resolved
    assert config.is_sqlite() is True
    assert config.is_postgres() is False
    assert config.get_database_dialect() == "sqlite"
    assert "supabase" not in resolved.lower()


def test_3_missing_both_variables_resolves_to_local_sqlite():
    """Verify that when both DATABASE_URL and SUPABASE_DATABASE_URL are missing, it defaults to local SQLite."""
    os.environ["APP_ENV"] = "development"
    os.environ.pop("DATABASE_URL", None)
    os.environ.pop("SUPABASE_DATABASE_URL", None)
    os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

    resolved = config.get_database_url()
    expected_local = f"sqlite:///{config.get_database_path()}"

    assert resolved == expected_local
    assert "anti_matrix_billing.db" in resolved
    assert config.is_sqlite() is True


def test_4_explicit_remote_database_url_opt_in_respected():
    """Verify that an intentional opt-in via explicit DATABASE_URL pointing to remote PostgreSQL is respected."""
    remote_url = (
        "postgresql+psycopg://custom_user:custom_pass@custom-remote.example.com:5432/custom_db?sslmode=require"
    )
    os.environ["APP_ENV"] = "development"
    os.environ["DATABASE_URL"] = remote_url
    os.environ.pop("SUPABASE_DATABASE_URL", None)

    resolved = config.get_database_url()
    assert resolved == remote_url
    assert config.is_postgres() is True
    assert config.is_sqlite() is False
    assert config.get_database_dialect() == "postgresql"


def test_5_traditional_billing_remains_independent():
    """Verify Traditional Billing resolves to its own independent local SQLite file."""
    os.environ["APP_ENV"] = "development"
    os.environ.pop("DATABASE_URL", None)
    os.environ.pop("TRADITIONAL_DATABASE_URL", None)

    trad_mgr = TraditionalDatabaseManager()
    fast_url = config.get_database_url()
    trad_url = trad_mgr.database_url

    assert "traditional_billing.db" in trad_url
    assert "anti_matrix_billing.db" in fast_url
    assert trad_url != fast_url
    assert trad_mgr.is_sqlite is True


def test_6_fast_traditional_target_collision_remains_rejected():
    """Verify that pointing Traditional Billing to Fast Billing's database raises TraditionalConfigurationError and invalidates config."""
    # 6a. Direct call to validate_traditional_database_target with Fast Billing path
    fast_configured = f"sqlite:///{config.get_database_path()}"
    with pytest.raises(TraditionalConfigurationError) as exc_info:
        validate_traditional_database_target(fast_configured)
    assert "cannot connect to or operate on Fast Billing database" in str(exc_info.value)

    # 6b. Named anti_matrix_billing.db rejection
    with pytest.raises(TraditionalConfigurationError) as exc_info2:
        validate_traditional_database_target("sqlite:////tmp/some_dir/anti_matrix_billing.db")
    assert "cannot connect to or operate on Fast Billing database" in str(exc_info2.value)

    # 6c. Configuration diagnostic detects shared target
    with tempfile.TemporaryDirectory(prefix="amb_p211_t6_") as tmp:
        shared_db = Path(tmp) / "shared.db"
        os.environ["APP_ENV"] = "development"
        os.environ["DATABASE_URL"] = f"sqlite:///{shared_db}"
        os.environ["TRADITIONAL_DATABASE_URL"] = f"sqlite:///{shared_db}"

        diag = config.validate_configuration()
        assert diag["valid"] is False
        assert any("cannot share the same database target" in err for err in diag["errors"])


def test_7_staging_resolution_and_production_target_rejection():
    """Verify that staging profile safeguards remain completely intact."""
    os.environ["APP_ENV"] = "staging"
    os.environ.pop("DATABASE_URL", None)
    os.environ.pop("STAGING_DATABASE_URL", None)
    os.environ.pop("TRADITIONAL_DATABASE_URL", None)
    os.environ["SUPABASE_DATABASE_URL"] = "postgresql+psycopg://audit:pass@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"

    # Default staging resolution is local staging SQLite files
    staging_fast = config.get_database_url()
    assert "staging_anti_matrix_billing.db" in staging_fast
    assert config.is_sqlite() is True

    staging_trad = config.get_traditional_database_path()
    assert "staging_traditional_billing.db" in str(staging_trad)

    # Reject production Fast SQLite in staging
    os.environ["DATABASE_URL"] = "sqlite:///data/anti_matrix_billing.db"
    os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
    val = config.validate_configuration()
    assert val["valid"] is False
    assert any("production Fast Billing database" in err for err in val["errors"])

    # Reject production Traditional SQLite in staging
    os.environ["DATABASE_URL"] = "sqlite:///data/staging_anti_matrix_billing.db"
    os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/traditional_billing.db"
    val2 = config.validate_configuration()
    assert val2["valid"] is False
    assert any("production Traditional Billing database" in err for err in val2["errors"])

    # Reject non-staging remote PostgreSQL in staging
    os.environ["DATABASE_URL"] = "postgresql+psycopg://user:pass@aws-0-ap-northeast-1.pooler.supabase.com:5432/postgres"
    os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
    val3 = config.validate_configuration()
    assert val3["valid"] is False
    assert any("non-staging PostgreSQL/Supabase database URL" in err for err in val3["errors"])

    # Valid staging config passes
    os.environ["DATABASE_URL"] = "sqlite:///data/staging_anti_matrix_billing.db"
    os.environ["TRADITIONAL_DATABASE_URL"] = "sqlite:///data/staging_traditional_billing.db"
    val_ok = config.validate_configuration()
    assert val_ok["valid"] is True


def test_8_no_secret_values_in_configuration_diagnostics():
    """Verify that credentials and tokens in database URLs are strictly masked in configuration diagnostics."""
    secret_pass = "SuperSecret_P@ssword123!"
    secret_url = f"postgresql+psycopg://billing_admin:{secret_pass}@db.internal:5432/billing_prod"
    trad_secret_pass = "TradSecret_987#xyz"
    trad_secret_url = f"postgresql+psycopg://trad_admin:{trad_secret_pass}@db.internal:5432/trad_prod"

    os.environ["APP_ENV"] = "production"
    os.environ["DATABASE_URL"] = secret_url
    os.environ["TRADITIONAL_DATABASE_URL"] = trad_secret_url

    diag = config.validate_configuration()
    fast_masked = diag["fast_db_url_masked"]
    trad_masked = diag["traditional_db_url_masked"]

    assert secret_pass not in fast_masked
    assert "****" in fast_masked
    assert trad_secret_pass not in trad_masked
    assert "****" in trad_masked


def test_9_production_resolution_precedence_retained():
    """Verify that production mode preserves legacy fallback precedence when DATABASE_URL is unset."""
    os.environ["APP_ENV"] = "production"
    os.environ.pop("DATABASE_URL", None)
    os.environ["SUPABASE_DATABASE_URL"] = "postgresql+psycopg://prod_user:p@prod-db.example.com:5432/postgres"
    os.environ.pop("ANTI_MATRIX_DATABASE_URL", None)

    resolved = config.get_database_url()
    assert resolved == os.environ["SUPABASE_DATABASE_URL"]

    # Now verify ANTI_MATRIX_DATABASE_URL fallback in production when SUPABASE_DATABASE_URL is absent
    os.environ.pop("SUPABASE_DATABASE_URL", None)
    os.environ["ANTI_MATRIX_DATABASE_URL"] = "postgresql+psycopg://legacy_user:p@legacy-db.example.com:5432/legacy"
    resolved_legacy = config.get_database_url()
    assert resolved_legacy == os.environ["ANTI_MATRIX_DATABASE_URL"]


if __name__ == "__main__":
    baseline_fast = sha256_file(FAST_LIVE)
    baseline_trad = sha256_file(TRAD_LIVE)
    print(f"PRE-TEST LIVE FAST DB HASH: {baseline_fast}")
    print(f"PRE-TEST LIVE TRAD DB HASH: {baseline_trad}")

    tests = [
        ("test_1_explicit_fast_sqlite_url_is_respected", test_1_explicit_fast_sqlite_url_is_respected),
        ("test_2_missing_database_url_with_supabase_var_resolves_to_local_sqlite", test_2_missing_database_url_with_supabase_var_resolves_to_local_sqlite),
        ("test_3_missing_both_variables_resolves_to_local_sqlite", test_3_missing_both_variables_resolves_to_local_sqlite),
        ("test_4_explicit_remote_database_url_opt_in_respected", test_4_explicit_remote_database_url_opt_in_respected),
        ("test_5_traditional_billing_remains_independent", test_5_traditional_billing_remains_independent),
        ("test_6_fast_traditional_target_collision_remains_rejected", test_6_fast_traditional_target_collision_remains_rejected),
        ("test_7_staging_resolution_and_production_target_rejection", test_7_staging_resolution_and_production_target_rejection),
        ("test_8_no_secret_values_in_configuration_diagnostics", test_8_no_secret_values_in_configuration_diagnostics),
        ("test_9_production_resolution_precedence_retained", test_9_production_resolution_precedence_retained),
    ]

    orig_env = os.environ.copy()
    passed = 0
    failed = 0

    for name, test_fn in tests:
        os.environ.clear()
        os.environ.update(orig_env)
        try:
            test_fn()
            print(f"  [PASS] {name}")
            passed += 1
        except Exception as e:
            print(f"  [FAIL] {name}: {e}")
            failed += 1

    os.environ.clear()
    os.environ.update(orig_env)

    post_fast = sha256_file(FAST_LIVE)
    post_trad = sha256_file(TRAD_LIVE)
    assert post_fast == baseline_fast, "MUTATION DETECTED in Fast Billing live DB!"
    assert post_trad == baseline_trad, "MUTATION DETECTED in Traditional Billing live DB!"

    print(f"\nPOST-TEST LIVE FAST DB HASH: {post_fast} (MATCH)")
    print(f"POST-TEST LIVE TRAD DB HASH: {post_trad} (MATCH)")
    print(f"\nRESULTS: {passed} passed, {failed} failed out of {len(tests)} tests.")
    if failed > 0:
        sys.exit(1)
    print("ALL TESTS PASSED SUCCESSFULLY!")
