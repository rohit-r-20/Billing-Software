"""
Phase 2.18: Focused Tests for DatabaseManager.verify_database_integrity() and BackupService.

Validates:
1. Valid disposable SQLite database returns a successful integrity result (True).
2. Invalid or corrupted disposable database fails safely (returns False, or raises on raise_on_error=True).
3. Foreign-key violations are detected when check_foreign_keys=True.
4. Database errors propagate or return failure according to raise_on_error configuration.
5. BackupService.perform_backup() successfully completes its integrity-verification path.
6. Failed verification prevents a backup from being reported as successful (MIRROR_FAILED).
7. PostgreSQL configuration does not execute SQLite PRAGMA statements.
"""

import os
import sqlite3
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from db.database import DatabaseManager
from services.backup_service import BackupService


@pytest.fixture
def disposable_sqlite_db(tmp_path):
    """Creates a healthy disposable SQLite database with migrations applied."""
    db_file = tmp_path / "valid_test.db"
    manager = DatabaseManager(db_file)
    manager.run_migrations()

    with manager.get_connection() as conn:
        conn.execute(
            "INSERT INTO companies (id, code, name, fin_year) VALUES ('TEST_C1', 'COMP9999', 'DISPOSABLE CO', '2026-27');"
        )
        conn.commit()

    return manager, db_file


def test_01_valid_sqlite_database_returns_successful_integrity(disposable_sqlite_db):
    """Scenario 1: Valid disposable SQLite database returns True."""
    manager, db_file = disposable_sqlite_db

    # Verify target file directly
    assert manager.verify_database_integrity(db_file) is True

    # Verify active instance default path
    assert manager.verify_database_integrity() is True


def test_02_corrupted_sqlite_database_fails_safely(tmp_path):
    """Scenario 2: Physically corrupted SQLite database fails safely."""
    corrupted_file = tmp_path / "corrupted.db"
    # Write garbage header/content
    with open(corrupted_file, "wb") as f:
        f.write(b"NOT A SQLITE FILE -- CORRUPTED BYTES -- " * 20)

    manager = DatabaseManager(tmp_path / "dummy.db")

    # Safe return without raising
    assert manager.verify_database_integrity(corrupted_file, raise_on_error=False) is False

    # Safe propagation when raise_on_error is True
    with pytest.raises(sqlite3.DatabaseError):
        manager.verify_database_integrity(corrupted_file, raise_on_error=True)


def test_03_foreign_key_violations_detected(tmp_path):
    """Scenario 3: Foreign-key violations are detected when check_foreign_keys=True."""
    fk_db_file = tmp_path / "fk_test.db"
    # Create schema with FK constraints
    conn = sqlite3.connect(fk_db_file)
    conn.execute("PRAGMA foreign_keys = OFF;")  # Disable during insertion to create violation
    conn.execute("CREATE TABLE parent (id TEXT PRIMARY KEY, name TEXT);")
    conn.execute("CREATE TABLE child (id TEXT PRIMARY KEY, parent_id TEXT REFERENCES parent(id));")
    # Insert orphan record
    conn.execute("INSERT INTO child (id, parent_id) VALUES ('CH1', 'NONEXISTENT_PARENT');")
    conn.commit()
    conn.close()

    manager = DatabaseManager(fk_db_file)

    # With FK checks enabled: returns False
    assert manager.verify_database_integrity(fk_db_file, check_foreign_keys=True, raise_on_error=False) is False

    # With FK checks enabled and raise_on_error=True: raises IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        manager.verify_database_integrity(fk_db_file, check_foreign_keys=True, raise_on_error=True)

    # With FK checks disabled (only integrity_check): returns True because physical pages are valid
    assert manager.verify_database_integrity(fk_db_file, check_foreign_keys=False, raise_on_error=False) is True


def test_04_database_errors_propagate_or_return_failure(tmp_path):
    """Scenario 4: Non-existent files and errors propagate or return failure according to conventions."""
    missing_file = tmp_path / "does_not_exist.db"
    manager = DatabaseManager(tmp_path / "dummy.db")

    # Default convention: returns False safely
    assert manager.verify_database_integrity(missing_file, raise_on_error=False) is False

    # raise_on_error: raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        manager.verify_database_integrity(missing_file, raise_on_error=True)


def test_05_backup_service_successful_mirror_and_integrity_path(disposable_sqlite_db, tmp_path):
    """Scenario 5: BackupService.perform_backup() successfully completes integrity-verification path."""
    manager, _ = disposable_sqlite_db
    service = BackupService(manager)

    local_dir = tmp_path / "local_backups"
    external_dir = tmp_path / "mounted_usb"
    external_dir.mkdir()

    res = service.perform_backup(local_dest=local_dir, external_dest=external_dir)

    assert res["success"] is True
    assert res["external_status"] == "SUCCESS"
    assert res["external_backup_file"] is not None

    mirrored_file = Path(res["external_backup_file"])
    assert mirrored_file.exists()
    assert manager.verify_database_integrity(mirrored_file) is True


def test_06_failed_verification_prevents_successful_backup(disposable_sqlite_db, tmp_path, monkeypatch):
    """Scenario 6: Failed integrity check prevents external mirror from reporting SUCCESS."""
    manager, _ = disposable_sqlite_db
    service = BackupService(manager)

    local_dir = tmp_path / "local_backups"
    external_dir = tmp_path / "usb_dest"
    external_dir.mkdir()

    # Monkeypatch verify_database_integrity to simulate an integrity check failure on the external copy
    def mock_verify_failed(target_path=None, check_foreign_keys=True, raise_on_error=False):
        return False

    monkeypatch.setattr(manager, "verify_database_integrity", mock_verify_failed)

    res = service.perform_backup(local_dest=local_dir, external_dest=external_dir)

    assert res["success"] is True  # Local backup succeeded
    assert res["external_status"] == "MIRROR_FAILED"  # External mirror failed safely
    assert "integrity verification failed" in res["message"].lower()


def test_07_postgresql_mode_does_not_execute_sqlite_pragmas(tmp_path):
    """Scenario 7: PostgreSQL configuration validates without executing SQLite PRAGMA statements."""
    manager = DatabaseManager.__new__(DatabaseManager)
    manager.is_postgres = True
    manager.is_sqlite = False
    manager.dialect = "postgresql"
    manager.env = "testing"
    manager.database_url = "postgresql+psycopg://mock_user:mock_pass@localhost:5432/mock_db"

    # Mock connection and cursor
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = (1,)  # SELECT 1 AS alive

    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cursor
    mock_conn.__enter__.return_value = mock_conn

    manager.get_connection = MagicMock(return_value=mock_conn)

    # Call verify_database_integrity in postgres mode
    result = manager.verify_database_integrity()
    assert result is True

    # Verify that PRAGMA was NEVER executed
    for call in mock_cursor.execute.call_args_list:
        stmt = str(call[0][0])
        assert "PRAGMA" not in stmt, f"SQLite PRAGMA erroneously executed in PostgreSQL mode: {stmt}"
        assert "SELECT 1" in stmt
