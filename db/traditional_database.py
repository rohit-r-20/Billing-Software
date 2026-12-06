"""
Traditional Billing Database Management Layer.
Dedicated connection manager, engine pools, and transactional scopes for Traditional Billing.
Completely isolated from Fast Billing (data/anti_matrix_billing.db).
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from contextlib import contextmanager
from typing import Optional, Generator, Any, Dict, List, Tuple, Union

from sqlalchemy import create_engine, Engine, event, text
from sqlalchemy.orm import sessionmaker, Session

from core.configuration import config
from core.logging_config import logger


class TraditionalConfigurationError(Exception):
    """Raised when Traditional Billing is misconfigured or attempts to use Fast Billing storage."""
    pass


class TraditionalMigrationRequiredError(TraditionalConfigurationError):
    """
    Raised when an existing Traditional Billing database is behind Alembic head.
    Automatic startup upgrades on existing customer databases are blocked so an explicit
    verified-backup cutover and legacy invoice-item backfill can be executed safely.
    """
    pass


class TraditionalMigrationSafetyError(RuntimeError):
    """Raised when controlled cutover prerequisites (backup verification or backfill) fail."""
    pass


def validate_traditional_database_target(url_or_path: str) -> None:
    """
    Strict validation guard:
    Ensures Traditional Billing never falls back to or operates on the Fast Billing database.
    """
    if not url_or_path:
        raise TraditionalConfigurationError("Traditional Billing database URL or path cannot be empty.")

    normalized = str(url_or_path).strip().lower()

    # Reject any reference to Fast Billing SQLite database
    fast_db_name = "anti_matrix_billing.db"
    if fast_db_name in normalized:
        raise TraditionalConfigurationError(
            f"FATAL: Traditional Billing cannot connect to or operate on Fast Billing database ({url_or_path})."
        )

    # Reject if it exactly matches Fast Billing configured path
    fast_configured_path = str(config.get_database_path()).strip().lower()
    if normalized == fast_configured_path or normalized.endswith(fast_configured_path):
        raise TraditionalConfigurationError(
            "FATAL: Traditional Billing cannot use Fast Billing configured database path."
        )


class TraditionalDatabaseManager:
    """
    Database connection manager for Traditional Billing.
    Maintains separate engines for read and write operations (SQLite WAL + query_only),
    or connection-pooled engines for PostgreSQL.
    """

    def __init__(self, database_url: Optional[str] = None):
        self._custom_url = database_url
        self._url: Optional[str] = None
        self._write_engine: Optional[Engine] = None
        self._read_engine: Optional[Engine] = None
        self._session_factory: Optional[sessionmaker] = None
        self._read_session_factory: Optional[sessionmaker] = None
        self._migrated_urls: set = set()
        self._init_manager()

    def _resolve_database_url(self) -> str:
        """Resolves target database URL, enforcing strict isolation validation."""
        if self._custom_url:
            target = self._custom_url
        else:
            env_url = os.environ.get("TRADITIONAL_DATABASE_URL")
            if env_url and env_url.strip():
                target = env_url.strip()
            else:
                default_sqlite_path = config.get_traditional_database_path().resolve()
                target = f"sqlite:///{default_sqlite_path}"

        validate_traditional_database_target(target)
        return target

    @property
    def database_url(self) -> str:
        if self._url is None:
            self._url = self._resolve_database_url()
        return self._url

    @property
    def is_postgres(self) -> bool:
        u = self.database_url.lower()
        return u.startswith("postgres://") or u.startswith("postgresql://") or u.startswith("postgresql+")

    @property
    def is_sqlite(self) -> bool:
        return not self.is_postgres

    def _normalize_sqlalchemy_url(self, url: str) -> str:
        """Ensures driver prefix is postgresql+psycopg for SQLAlchemy 2.x."""
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://"):]
        return url

    def _init_manager(self) -> None:
        """Initializes isolated engines for Traditional Billing."""
        resolved_url = self.database_url
        norm_url = self._normalize_sqlalchemy_url(resolved_url)

        if self.is_postgres:
            # PostgreSQL: unified engine with connection pool
            pool_opts = config.get_pool_config()
            self._write_engine = create_engine(
                norm_url,
                pool_pre_ping=pool_opts.get("pool_pre_ping", True),
                pool_size=pool_opts.get("pool_size", 5),
                max_overflow=pool_opts.get("max_overflow", 10),
                pool_timeout=pool_opts.get("pool_timeout", 30),
                pool_recycle=pool_opts.get("pool_recycle", 1800),
            )
            self._read_engine = self._write_engine
        else:
            # SQLite: ensure parent directory exists
            clean_path = resolved_url.replace("sqlite:///", "").replace("sqlite://", "")
            if clean_path and clean_path != ":memory:":
                Path(clean_path).parent.mkdir(parents=True, exist_ok=True)

            # SQLite Write Engine (WAL + BEGIN IMMEDIATE)
            self._write_engine = create_engine(norm_url, echo=False)

            @event.listens_for(self._write_engine, "connect")
            def _set_sqlite_write_pragmas(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA journal_mode = WAL;")
                cursor.execute("PRAGMA foreign_keys = ON;")
                cursor.execute("PRAGMA busy_timeout = 30000;")
                cursor.execute("PRAGMA synchronous = NORMAL;")
                cursor.execute("PRAGMA cache_size = -4000;")
                cursor.execute("PRAGMA temp_store = MEMORY;")
                cursor.execute("PRAGMA mmap_size = 0;")
                cursor.close()

            @event.listens_for(self._write_engine, "begin")
            def _sqlite_begin_immediate(conn):
                # Acquire write lock immediately to eliminate SQLITE_BUSY deadlocks
                conn.execute(text("BEGIN IMMEDIATE"))

            # SQLite Read Engine (query_only = ON)
            self._read_engine = create_engine(norm_url, echo=False)

            @event.listens_for(self._read_engine, "connect")
            def _set_sqlite_read_pragmas(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA query_only = ON;")
                cursor.execute("PRAGMA foreign_keys = ON;")
                cursor.execute("PRAGMA busy_timeout = 5000;")
                cursor.execute("PRAGMA cache_size = -4000;")
                cursor.execute("PRAGMA temp_store = MEMORY;")
                cursor.execute("PRAGMA mmap_size = 0;")
                cursor.close()

        self._session_factory = sessionmaker(bind=self._write_engine, expire_on_commit=False)
        self._read_session_factory = sessionmaker(bind=self._read_engine, expire_on_commit=False)

    @property
    def write_engine(self) -> Engine:
        if self._write_engine is None:
            self._init_manager()
        return self._write_engine

    @property
    def read_engine(self) -> Engine:
        if self._read_engine is None:
            self._init_manager()
        return self._read_engine

    @property
    def engine(self) -> Engine:
        """Default engine (write engine)."""
        return self.write_engine

    def get_session(self) -> Session:
        """Returns a new transactional Session bound to the write engine."""
        if self._session_factory is None:
            self._init_manager()
        return self._session_factory()

    def get_read_session(self) -> Session:
        """Returns a read-only Session bound to the read engine."""
        if self._read_session_factory is None:
            self._init_manager()
        return self._read_session_factory()

    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        """
        Transactional context manager for write sessions.
        Commits on normal exit, rolls back on exception, always closes.
        """
        session = self.get_session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def read_session_scope(self) -> Generator[Session, None, None]:
        """
        Read-only session context manager.
        Closes cleanly without committing.
        """
        session = self.get_read_session()
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def get_connection(self) -> Generator[Any, None, None]:
        """Provides a DB connection context (read engine)."""
        conn = self.read_engine.connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def get_write_connection(self) -> Generator[Any, None, None]:
        """Provides a DB connection context (write engine)."""
        conn = self.write_engine.connect()
        try:
            yield conn
        finally:
            conn.close()

    def get_sqlite_file_path(self) -> Optional[Path]:
        """Return resolved filesystem Path for file-backed SQLite targets, or None for :memory:/Postgres."""
        if self.is_postgres:
            return None
        url = self.database_url.strip()
        if ":memory:" in url.lower():
            return None
        if url.startswith("sqlite:///"):
            raw = url[len("sqlite:///"):]
        elif url.startswith("sqlite://"):
            raw = url[len("sqlite://"):]
        else:
            raw = url
        raw = raw.split("?", 1)[0]
        return Path(raw).resolve() if raw else None

    def _build_alembic_config(self):
        """Build CWD-independent Alembic Config resolved from config.BASE_DIR."""
        from alembic.config import Config as AlembicConfig

        ini_path = (config.BASE_DIR / "traditional_alembic.ini").resolve()
        if not ini_path.exists():
            raise FileNotFoundError(f"Missing traditional_alembic.ini at {ini_path}")

        migrations_dir = (config.BASE_DIR / "traditional_migrations").resolve()
        if not migrations_dir.exists():
            raise FileNotFoundError(f"Missing traditional_migrations directory at {migrations_dir}")

        escaped_url = self.database_url.replace("%", "%%")
        alembic_cfg = AlembicConfig(str(ini_path))
        alembic_cfg.set_main_option("script_location", str(migrations_dir))
        alembic_cfg.set_main_option("version_locations", str((migrations_dir / "versions").resolve()))
        alembic_cfg.set_main_option("prepend_sys_path", str(config.BASE_DIR))
        alembic_cfg.set_main_option("sqlalchemy.url", escaped_url)
        return alembic_cfg

    def get_head_revision(self) -> Optional[str]:
        """Return target head revision id from Traditional Alembic scripts."""
        from alembic.script import ScriptDirectory

        alembic_cfg = self._build_alembic_config()
        script = ScriptDirectory.from_config(alembic_cfg)
        return script.get_current_head()

    @staticmethod
    def _sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _has_nonempty_wal(path: Path) -> bool:
        """Return True when a SQLite companion '-wal' file exists and contains bytes."""
        wal = Path(f"{path}-wal")
        return wal.exists() and wal.is_file() and wal.stat().st_size > 0

    @staticmethod
    def _is_wal_header(path: Path) -> bool:
        """Return True when the SQLite database header bytes 18-19 specify WAL journal mode (0x02, 0x02)."""
        try:
            with path.open("rb") as f:
                hdr = f.read(20)
            return len(hdr) >= 20 and hdr[18] == 2 and hdr[19] == 2
        except OSError:
            return False

    @staticmethod
    def _connect_sqlite_readonly(path: Path, busy_timeout_ms: int = 3000) -> sqlite3.Connection:
        """
        Open a SQLite database strictly read-only without modifying source files or sidecars.
        - Non-WAL (DELETE/TRUNCATE/PERSIST) databases always use '?mode=ro' so SQLite rollback
          journals and active write locks (e.g. BEGIN EXCLUSIVE) are strictly respected.
        - Active WAL databases with a non-empty '-wal' or '-shm' file use '?mode=ro' so all
          committed WAL frames are visible without altering source files.
        - Quiescent WAL-header files with no '-wal' and no '-shm' sidecars on disk use
          '?mode=ro&immutable=1' solely to prevent SQLite from spawning empty 0-byte sidecars.
        """
        wal_path = Path(f"{path}-wal")
        shm_path = Path(f"{path}-shm")
        has_sidecars = wal_path.exists() or shm_path.exists()
        is_quiescent_wal = TraditionalDatabaseManager._is_wal_header(path) and not has_sidecars
        uri = f"file:{path}?mode=ro&immutable=1" if is_quiescent_wal else f"file:{path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=max(0.25, busy_timeout_ms / 1000.0))
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
        return conn

    @staticmethod
    def _canonical_cell_key(val: Any) -> Tuple[int, Any]:
        """Deterministic SQLite storage-type sort key across NULL/int/float/str/bytes."""
        if val is None:
            return (0, b"")
        if isinstance(val, int) and not isinstance(val, bool):
            return (1, val)
        if isinstance(val, float):
            norm = 0.0 if val == 0.0 else val
            return (2, struct.pack("!d", norm))
        if isinstance(val, (bytes, bytearray)):
            return (4, bytes(val))
        return (3, str(val).encode("utf-8", errors="surrogateescape"))

    @staticmethod
    def _encode_canonical_cell(val: Any) -> bytes:
        """Length-prefixed typed encoding preserving exact SQLite value/type distinctions."""
        if val is None:
            return b"N"
        if isinstance(val, int) and not isinstance(val, bool):
            raw = str(val).encode("ascii")
            return b"I:" + str(len(raw)).encode("ascii") + b":" + raw
        if isinstance(val, float):
            norm = 0.0 if val == 0.0 else val
            raw = struct.pack("!d", norm)
            return b"F:" + raw
        if isinstance(val, (bytes, bytearray)):
            raw = bytes(val)
            return b"B:" + str(len(raw)).encode("ascii") + b":" + raw
        raw = str(val).encode("utf-8", errors="surrogateescape")
        return b"S:" + str(len(raw)).encode("ascii") + b":" + raw

    @staticmethod
    def _compute_logical_snapshot_sha256(conn: sqlite3.Connection) -> str:
        """
        Compute a deterministic canonical SHA-256 digest of a SQLite database snapshot's
        complete logical state: user_version, schema DDL objects, and ordered typed table rows.
        """
        h = hashlib.sha256()
        uv_row = conn.execute("PRAGMA user_version;").fetchone()
        user_version = int(uv_row[0]) if uv_row and uv_row[0] is not None else 0
        h.update(f"UV:{user_version}\n".encode("ascii"))

        schema_rows = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name, tbl_name;"
        ).fetchall()
        for obj_type, name, tbl_name, sql in schema_rows:
            line = f"OBJ:{obj_type}|{name}|{tbl_name}|{sql or ''}\n".encode("utf-8")
            h.update(str(len(line)).encode("ascii") + b":" + line)

        table_names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
            ).fetchall()
        ]
        for tbl in table_names:
            escaped = tbl.replace('"', '""')
            col_names = [r[1] for r in conn.execute(f'PRAGMA table_info("{escaped}");').fetchall()]
            header = f"TBL:{tbl}|COLS:{','.join(col_names)}\n".encode("utf-8")
            h.update(header)

            rows = conn.execute(f'SELECT * FROM "{escaped}";').fetchall()
            rows.sort(key=lambda row: tuple(TraditionalDatabaseManager._canonical_cell_key(c) for c in row))
            for row in rows:
                encoded_row = b"|".join(TraditionalDatabaseManager._encode_canonical_cell(c) for c in row)
                h.update(b"R:" + str(len(row)).encode("ascii") + b":" + encoded_row + b"\n")

        return h.hexdigest()

    @staticmethod
    def _snapshot_source_logical_state(src: Path, busy_timeout_ms: int = 3000) -> Dict[str, Any]:
        """
        Capture a consistent point-in-time read-only snapshot of src (including committed
        WAL transactions when src-wal is non-empty, excluding uncommitted write transactions)
        into an isolated in-memory SQLite database without modifying src or sidecars.
        """
        src_has_wal = TraditionalDatabaseManager._has_nonempty_wal(src)
        src_conn = None
        mem_conn = sqlite3.connect(":memory:")
        try:
            src_conn = TraditionalDatabaseManager._connect_sqlite_readonly(src, busy_timeout_ms=busy_timeout_ms)
            # Probe lock acquisition within busy_timeout_ms before calling backup(), since CPython
            # Connection.backup() retries SQLITE_BUSY/SQLITE_LOCKED indefinitely without timeout.
            src_conn.execute("BEGIN DEFERRED;")
            src_conn.execute("SELECT COUNT(*) FROM sqlite_master;").fetchone()
            src_conn.backup(mem_conn, pages=-1)
            src_conn.rollback()
            integ = mem_conn.execute("PRAGMA integrity_check;").fetchall()
            if integ != [("ok",)]:
                raise TraditionalMigrationSafetyError(
                    f"Source snapshot integrity_check failed for {src}: {integ}"
                )
            tables = {
                r[0]
                for r in mem_conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
            }
            revision = None
            if "traditional_alembic_version" in tables:
                row = mem_conn.execute("SELECT version_num FROM traditional_alembic_version LIMIT 1;").fetchone()
                if row:
                    revision = row[0]
            logical_sha = TraditionalDatabaseManager._compute_logical_snapshot_sha256(mem_conn)
            return {
                "logical_sha256": logical_sha,
                "revision": revision,
                "user_tables_count": len(tables - {"sqlite_sequence", "traditional_alembic_version"}),
                "has_wal": src_has_wal,
            }
        except sqlite3.DatabaseError as e:
            raise TraditionalMigrationSafetyError(
                f"Failed to establish consistent read-only SQLite snapshot for source {src}: {e}"
            ) from e
        finally:
            if src_conn is not None:
                src_conn.close()
            mem_conn.close()

    @staticmethod
    def _inspect_sales_invoice_backfill_sqlite(conn: sqlite3.Connection) -> Dict[str, Any]:
        """
        Read-only per-invoice backfill completeness check on an open SQLite connection.
        Uses structural line-level comparison compatible with both legacy items_json snapshots
        and live-created post-migration SaleInvoiceItem rows.
        """
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        if "sales_invoices" not in tables:
            return {
                "sales_invoices_count": 0,
                "sales_invoice_items_count": 0,
                "invoices_complete_count": 0,
                "invoices_requiring_backfill": 0,
                "invoices_invalid_count": 0,
            }

        inv_rows = conn.execute("SELECT id, company_id, items_json FROM sales_invoices;").fetchall()
        valid_items_by_company: Dict[str, set[str]] = {}
        all_catalog_item_ids: set[str] = set()
        if "items" in tables:
            for item_id_val, item_company_id in conn.execute("SELECT id, company_id FROM items;").fetchall():
                iid_str = str(item_id_val)
                cid_str = str(item_company_id)
                all_catalog_item_ids.add(iid_str)
                valid_items_by_company.setdefault(cid_str, set()).add(iid_str)

        has_items_table = "sales_invoice_items" in tables
        items_count = 0
        existing_by_inv: Dict[str, List[Tuple[int, str, Any, Any, Any, Any, Any, Any, Any, Any, Any, str]]] = {}
        if has_items_table:
            item_rows = conn.execute(
                "SELECT id, invoice_id, item_id, sn, item_name, quantity, rate, taxable_amount, "
                "tax_rate, cgst_amount, sgst_amount, igst_amount, line_total "
                "FROM sales_invoice_items;"
            ).fetchall()
            items_count = len(item_rows)
            for row_id, invoice_id, item_id, sn, item_name, qty, rate, taxable, t_rate, cgst, sgst, igst, line_total in item_rows:
                existing_by_inv.setdefault(str(invoice_id), []).append(
                    (
                        int(sn or 0),
                        str(item_name or "").strip(),
                        item_id,
                        qty,
                        rate,
                        taxable,
                        line_total,
                        t_rate,
                        cgst,
                        sgst,
                        igst,
                        str(row_id),
                    )
                )

        def _q2(v: Any) -> Decimal:
            if v is None or v == "":
                return Decimal("0.00")
            return Decimal(str(v)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        def _q3(v: Any) -> Decimal:
            if v is None or v == "":
                return Decimal("0.000")
            return Decimal(str(v)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

        complete_count = 0
        requiring_count = 0
        invalid_count = 0

        for inv_id, inv_company_id, raw_json in inv_rows:
            existing = existing_by_inv.get(str(inv_id), [])
            company_valid_item_ids = valid_items_by_company.get(str(inv_company_id), set())
            if not raw_json or not str(raw_json).strip():
                requiring_count += 1
                invalid_count += 1
                continue
            try:
                parsed = json.loads(raw_json)
            except Exception:
                requiring_count += 1
                invalid_count += 1
                continue
            if not isinstance(parsed, list) or any(not isinstance(it, dict) for it in parsed):
                requiring_count += 1
                invalid_count += 1
                continue

            if not has_items_table:
                if len(parsed) > 0:
                    requiring_count += 1
                else:
                    complete_count += 1
                continue

            if len(existing) == 0 and len(parsed) == 0:
                complete_count += 1
                continue
            if len(existing) != len(parsed):
                requiring_count += 1
                continue

            # Compare structural & financial parity deterministically across duplicate-looking lines
            try:
                specs: List[Tuple[int, str, Optional[str], Decimal, Decimal, Decimal, Decimal, bool, Decimal, bool, Decimal, int]] = []
                line_parse_ok = True
                for idx, it in enumerate(parsed):
                    raw_name = str(it.get("name") or it.get("item_name") or "").strip()
                    raw_qty = it.get("qty") if it.get("qty") is not None else it.get("quantity")
                    if not raw_name or raw_qty in (None, ""):
                        line_parse_ok = False
                        break
                    qty = _q3(raw_qty)
                    if qty <= Decimal("0.000"):
                        line_parse_ok = False
                        break
                    raw_rate = (
                        it.get("selling_price")
                        if it.get("selling_price") not in (None, "")
                        else it.get("price")
                        if it.get("price") not in (None, "")
                        else it.get("rate")
                    )
                    rate = _q2(raw_rate)
                    disc_amt = _q2(it.get("discount_amount"))
                    raw_taxable = (
                        it.get("taxable_amount")
                        if it.get("taxable_amount") not in (None, "")
                        else it.get("amount")
                    )
                    if raw_taxable not in (None, ""):
                        taxable = _q2(raw_taxable)
                    elif it.get("gross_amount") not in (None, ""):
                        taxable = (_q2(it.get("gross_amount")) - disc_amt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    else:
                        taxable = (rate * qty - disc_amt).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                    raw_tax_rate = it.get("tax_rate_percent") if it.get("tax_rate_percent") not in (None, "") else it.get("tax_rate")
                    has_explicit_tax_rate = raw_tax_rate not in (None, "")
                    tax_rate = _q2(raw_tax_rate)

                    raw_explicit_lt = it.get("line_total")
                    has_explicit_lt = raw_explicit_lt not in (None, "")
                    if has_explicit_lt:
                        lt = _q2(raw_explicit_lt)
                    elif it.get("amount") not in (None, ""):
                        lt = _q2(it.get("amount"))
                    elif tax_rate > Decimal("0.00"):
                        half = tax_rate / Decimal("2.0")
                        cgst = (taxable * half / Decimal("100.0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        sgst = (taxable * half / Decimal("100.0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        lt = (taxable + cgst + sgst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    else:
                        lt = taxable

                    raw_item_id = it.get("item_id")
                    clean_item_id = str(raw_item_id).strip() if raw_item_id not in (None, "") else None
                    if clean_item_id:
                        if clean_item_id in company_valid_item_ids:
                            resolved_item_id = clean_item_id
                        elif clean_item_id in all_catalog_item_ids:
                            line_parse_ok = False
                            break
                        else:
                            resolved_item_id = None
                    else:
                        resolved_item_id = None
                    sn = int(it.get("sn") or (idx + 1))
                    specs.append(
                        (
                            sn,
                            raw_name,
                            resolved_item_id,
                            qty,
                            rate,
                            taxable,
                            lt,
                            has_explicit_lt,
                            _q2(raw_explicit_lt) if has_explicit_lt else lt,
                            has_explicit_tax_rate,
                            tax_rate,
                            idx,
                        )
                    )
            except (InvalidOperation, ValueError, TypeError):
                line_parse_ok = False

            if not line_parse_ok:
                requiring_count += 1
                invalid_count += 1
                continue

            ordered_existing = sorted(
                existing,
                key=lambda r: (r[0], r[1], str(r[2] or ""), _q3(r[3]), _q2(r[4]), _q2(r[5]), _q2(r[6]), r[11]),
            )
            ordered_specs = sorted(specs, key=lambda s: (s[0], s[1], str(s[2] or ""), s[3], s[4], s[5], s[8], s[11]))

            all_match = True
            for ex, sp in zip(ordered_existing, ordered_specs):
                if _q3(ex[3]) != sp[3] or ex[1] != sp[1]:
                    all_match = False
                    break
                if sp[2] is not None:
                    if ex[2] is None or str(ex[2]) != sp[2]:
                        all_match = False
                        break
                elif ex[2] is not None:
                    all_match = False
                    break

                if _q2(ex[4]) != sp[4]:
                    all_match = False
                    break

                ex_taxable = _q2(ex[5])
                if ex_taxable != sp[5]:
                    all_match = False
                    break

                ex_tax_sum = _q2(ex[8]) + _q2(ex[9]) + _q2(ex[10])
                ex_post_tax = ex_taxable + ex_tax_sum
                ex_total = _q2(ex[6])
                valid_gst_xor_igst = (
                    (_q2(ex[8]) + _q2(ex[9]) == Decimal("0.00"))
                    or (_q2(ex[10]) == Decimal("0.00"))
                )
                if sp[7]:
                    direct_match = ex_total == sp[8]
                    live_pretax_match = (
                        sp[8] == sp[5]
                        and ex_tax_sum > Decimal("0.00")
                        and valid_gst_xor_igst
                        and ex_total > ex_taxable
                        and abs(ex_total - ex_post_tax) <= Decimal("0.01")
                    )
                    if not (direct_match or live_pretax_match):
                        all_match = False
                        break
                else:
                    if ex_total < ex_taxable or not valid_gst_xor_igst or abs(ex_total - ex_post_tax) > Decimal("0.01"):
                        all_match = False
                        break

            if all_match:
                complete_count += 1
            else:
                requiring_count += 1

        return {
            "sales_invoices_count": len(inv_rows),
            "sales_invoice_items_count": items_count,
            "invoices_complete_count": complete_count,
            "invoices_requiring_backfill": requiring_count,
            "invoices_invalid_count": invalid_count,
        }

    @staticmethod
    def verify_backup_file(
        backup_path: Union[str, Path],
        expected_source_path: Optional[Union[str, Path]] = None,
    ) -> Dict[str, Any]:
        """
        Verify that a pre-migration backup file exists, is non-empty, is standalone
        (does not rely on an uncheckpointed '-wal' sidecar), passes SQLite integrity_check
        and foreign_key_check, exposes readable schema/revision state, and matches the
        source database's WAL-aware logical snapshot SHA-256 when expected_source_path is set.
        """
        if not backup_path or not str(backup_path).strip():
            raise TraditionalMigrationSafetyError("Pre-migration backup path is required and cannot be empty.")

        bkp = Path(str(backup_path).strip()).resolve()
        if not bkp.exists() or not bkp.is_file():
            raise TraditionalMigrationSafetyError(f"Verified backup file not found: {bkp}")
        if bkp.stat().st_size == 0:
            raise TraditionalMigrationSafetyError(f"Backup file is empty (0 bytes): {bkp}")

        src: Optional[Path] = None
        if expected_source_path is not None:
            src = Path(str(expected_source_path)).resolve()
            if bkp == src:
                raise TraditionalMigrationSafetyError("Backup path must be separate from target database path.")
            if not src.exists() or not src.is_file():
                raise TraditionalMigrationSafetyError(f"Expected source database not found: {src}")

        if TraditionalDatabaseManager._has_nonempty_wal(bkp):
            raise TraditionalMigrationSafetyError(
                f"Backup file '{bkp}' depends on a non-empty WAL sidecar ({bkp}-wal); "
                "pre-migration backups must be self-contained single-file snapshots."
            )

        bkp_sha = TraditionalDatabaseManager._sha256_file(bkp)
        bkp_logical_sha = ""
        bkp_revision: Optional[str] = None
        user_tables_count = 0

        conn = None
        try:
            conn = sqlite3.connect(f"file:{bkp}?mode=ro&immutable=1", uri=True, timeout=5.0)
            integ = conn.execute("PRAGMA integrity_check;").fetchall()
            fk = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if integ != [("ok",)]:
                raise TraditionalMigrationSafetyError(f"Backup integrity_check failed for {bkp}: {integ}")
            if fk:
                raise TraditionalMigrationSafetyError(f"Backup foreign_key_check failed for {bkp}: {len(fk)} violation(s)")

            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
            }
            user_tables = tables - {"sqlite_sequence", "traditional_alembic_version"}
            user_tables_count = len(user_tables)
            if "traditional_alembic_version" in tables:
                row = conn.execute("SELECT version_num FROM traditional_alembic_version LIMIT 1;").fetchone()
                if row:
                    bkp_revision = row[0]

            bkp_logical_sha = TraditionalDatabaseManager._compute_logical_snapshot_sha256(conn)
        except sqlite3.DatabaseError as e:
            raise TraditionalMigrationSafetyError(f"Backup SQLite verification failed for {bkp}: {e}") from e
        finally:
            if conn is not None:
                conn.close()

        src_main_sha: Optional[str] = None
        src_logical_sha: Optional[str] = None
        src_has_wal = False

        if src is not None:
            src_main_sha = TraditionalDatabaseManager._sha256_file(src)
            src_snap = TraditionalDatabaseManager._snapshot_source_logical_state(src)
            src_logical_sha = src_snap["logical_sha256"]
            src_has_wal = bool(src_snap["has_wal"])
            if bkp_logical_sha != src_logical_sha:
                raise TraditionalMigrationSafetyError(
                    f"Backup logical snapshot SHA-256 ({bkp_logical_sha}) does not match "
                    f"source DB snapshot SHA-256 ({src_logical_sha})."
                )

        return {
            "backup_path": str(bkp),
            "size_bytes": bkp.stat().st_size,
            "sha256": bkp_sha,
            "logical_sha256": bkp_logical_sha,
            "source_main_sha256": src_main_sha,
            "source_logical_sha256": src_logical_sha,
            "source_has_wal": src_has_wal,
            "revision": bkp_revision,
            "user_tables_count": user_tables_count,
            "verified": True,
        }

    def inspect_migration_state(self) -> Dict[str, Any]:
        """
        Inspect SQLite schema, Alembic version, and per-invoice backfill state
        read-only without mutating files or creating WAL/SHM sidecars.
        Distinguishes a fresh database from an existing database requiring controlled cutover.
        """
        head_rev = self.get_head_revision()
        db_path = self.get_sqlite_file_path()
        if db_path is None:
            return {
                "is_sqlite": self.is_sqlite,
                "exists": False,
                "is_fresh": True,
                "current_revision": None,
                "head_revision": head_rev,
                "needs_upgrade": False,
                "user_tables_count": 0,
                "sales_invoices_count": 0,
                "sales_invoice_items_count": 0,
                "invoices_complete_count": 0,
                "invoices_requiring_backfill": 0,
                "invoices_invalid_count": 0,
            }

        if not db_path.exists() or db_path.stat().st_size == 0:
            return {
                "is_sqlite": True,
                "exists": db_path.exists(),
                "is_fresh": True,
                "current_revision": None,
                "head_revision": head_rev,
                "needs_upgrade": False,
                "user_tables_count": 0,
                "sales_invoices_count": 0,
                "sales_invoice_items_count": 0,
                "invoices_complete_count": 0,
                "invoices_requiring_backfill": 0,
                "invoices_invalid_count": 0,
                "db_path": str(db_path),
            }

        conn = self._connect_sqlite_readonly(db_path)
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
            }
            user_tables = tables - {"sqlite_sequence", "traditional_alembic_version"}
            current_rev = None
            if "traditional_alembic_version" in tables:
                row = conn.execute("SELECT version_num FROM traditional_alembic_version LIMIT 1;").fetchone()
                if row:
                    current_rev = row[0]

            backfill_info = self._inspect_sales_invoice_backfill_sqlite(conn)

            is_fresh = len(user_tables) == 0 and current_rev is None
            needs_upgrade = (not is_fresh) and (current_rev != head_rev)
            return {
                "is_sqlite": True,
                "exists": True,
                "is_fresh": is_fresh,
                "current_revision": current_rev,
                "head_revision": head_rev,
                "needs_upgrade": needs_upgrade,
                "user_tables_count": len(user_tables),
                "sales_invoices_count": backfill_info["sales_invoices_count"],
                "sales_invoice_items_count": backfill_info["sales_invoice_items_count"],
                "invoices_complete_count": backfill_info["invoices_complete_count"],
                "invoices_requiring_backfill": backfill_info["invoices_requiring_backfill"],
                "invoices_invalid_count": backfill_info["invoices_invalid_count"],
                "db_path": str(db_path),
            }
        finally:
            conn.close()

    def run_traditional_migrations(self) -> bool:
        """
        Executes Alembic migrations for Traditional Billing up to 'head'.
        Intended for fresh database creation, isolated test environments, or explicit cutover.
        Strict security rules:
        1. Validates target database URL. Rejects any reference to Fast Billing database.
        2. If target is PostgreSQL or external/production database, refuses automatic execution
           and logs that explicit migration authorization is required.
        3. If target is local SQLite, applies migrations using traditional_alembic.ini and
           traditional_migrations/ in order through 'head' via config.BASE_DIR.
        4. Does NOT use Base.metadata.create_all() as a substitute.
        5. Sanitizes error messages to prevent credential leakage.
        """
        validate_traditional_database_target(self.database_url)

        if self.is_postgres:
            logger.warning(
                "Traditional Billing database target is PostgreSQL. "
                "Automatic startup migrations are disabled for external/production databases. "
                "Explicit migration authorization is required."
            )
            return False

        from alembic import command

        alembic_cfg = self._build_alembic_config()

        try:
            logger.info("Executing Traditional Billing migrations to head...")
            command.upgrade(alembic_cfg, "head")
            logger.info("Traditional Billing migrations completed successfully.")
            self._migrated_urls.add(self.database_url)
            return True
        except Exception as e:
            err_msg = str(e)
            if "@" in err_msg:
                err_msg = re.sub(r"://([^:]+):([^@]+)@", r"://\1:****@", err_msg)
            logger.error(f"Traditional Billing migration failed: {err_msg}")
            raise RuntimeError(f"Traditional Billing migration error: {err_msg}") from None

    def ensure_initialized(self) -> None:
        """
        Startup schema gate for local SQLite:
        - Fresh/empty databases are initialized automatically via Alembic.
        - Existing databases already at Alembic head pass immediately with zero writes.
        - Existing databases behind Alembic head fail closed without auto-upgrading,
          requiring an explicit verified-backup cutover via run_controlled_cutover().
        """
        if not self.is_sqlite:
            return
        if self.database_url in getattr(self, "_migrated_urls", ()):
            return

        state = self.inspect_migration_state()
        if state["is_fresh"]:
            self.run_traditional_migrations()
            return

        req_backfill = int(state.get("invoices_requiring_backfill", 0) or 0)
        invalid_cnt = int(state.get("invoices_invalid_count", 0) or 0)
        if not state["needs_upgrade"] and req_backfill == 0 and invalid_cnt == 0:
            self._migrated_urls.add(self.database_url)
            return

        cur_rev = state.get("current_revision") or "UNVERSIONED"
        head_rev = state.get("head_revision") or "head"
        db_path = state.get("db_path") or self.database_url
        if not state["needs_upgrade"]:
            raise TraditionalMigrationRequiredError(
                f"Existing Traditional Billing database at '{db_path}' is at revision '{cur_rev}', "
                f"but incomplete or invalid invoice backfill remains "
                f"(invoices_requiring_backfill={req_backfill}, invoices_invalid_count={invalid_cnt}, "
                f"sales_invoices_count={state.get('sales_invoices_count', 0)}, "
                f"sales_invoice_items_count={state.get('sales_invoice_items_count', 0)}). "
                "Automatic backfill or restoration on startup is disabled to protect financial history. "
                "Stop the application, restore from a verified pre-cutover backup, or complete explicit "
                "controlled cutover remediation before launching."
            )
        raise TraditionalMigrationRequiredError(
            f"Existing Traditional Billing database at '{db_path}' is at revision '{cur_rev}', "
            f"below required head '{head_rev}'. Automatic startup upgrade is disabled to protect customer data. "
            f"Take a verified backup and run an explicit controlled cutover (with legacy invoice-item backfill "
            f"via scripts/backfill_sales_invoice_items.py) before launching."
        )

    def run_controlled_cutover(
        self,
        backup_path: Union[str, Path],
        *,
        confirm_upgrade: bool = False,
        create_backup: bool = False,
        run_backfill: bool = True,
    ) -> Dict[str, Any]:
        """
        Execute an explicit, verified-backup upgrade of an existing Traditional SQLite database
        from its current revision to Alembic head, incorporating legacy invoice-item backfill.
        """
        validate_traditional_database_target(self.database_url)
        if not self.is_sqlite:
            raise TraditionalConfigurationError("Controlled SQLite cutover cannot target PostgreSQL.")
        if not confirm_upgrade:
            raise TraditionalMigrationSafetyError(
                "Controlled migration requires confirm_upgrade=True explicit authorization."
            )

        db_path = self.get_sqlite_file_path()
        if db_path is None or not db_path.exists():
            raise TraditionalMigrationSafetyError(
                f"Existing Traditional SQLite database not found at target: {self.database_url}"
            )
        if not backup_path or not str(backup_path).strip():
            raise TraditionalMigrationSafetyError("Pre-migration backup_path is required.")

        bkp = Path(str(backup_path).strip()).resolve()
        if bkp == db_path:
            raise TraditionalMigrationSafetyError("Backup path must be separate from target database path.")

        pre_state = self.inspect_migration_state()

        # Close open SQLAlchemy engines cleanly before backup/migration
        self.close()

        if create_backup:
            try:
                bkp.parent.mkdir(parents=True, exist_ok=True)
                src_conn = self._connect_sqlite_readonly(db_path)
                try:
                    src_conn.execute("BEGIN DEFERRED;")
                    src_conn.execute("SELECT COUNT(*) FROM sqlite_master;").fetchone()
                    dst_conn = sqlite3.connect(str(bkp), timeout=5.0)
                    try:
                        src_conn.backup(dst_conn, pages=-1)
                        # Ensure the backup is a standalone single-file snapshot with no WAL sidecars.
                        dst_conn.execute("PRAGMA journal_mode=DELETE;")
                        dst_conn.commit()
                    finally:
                        dst_conn.close()
                    src_conn.rollback()
                finally:
                    src_conn.close()
            except Exception as e:
                raise TraditionalMigrationSafetyError(f"Failed to create pre-migration backup at {bkp}: {e}") from e
            backup_info = self.verify_backup_file(bkp, expected_source_path=db_path)
        else:
            backup_info = self.verify_backup_file(bkp, expected_source_path=db_path)

        # Upgrade schema via Alembic
        self.run_traditional_migrations()

        # Per-invoice legacy backfill inspection & transactional execution
        from scripts.backfill_sales_invoice_items import backfill_sales_invoice_items

        with self.session_scope() as session:
            dry_report = backfill_sales_invoice_items(session, dry_run=True)
            needs_backfill = (
                dry_report.get("invoices_requiring_backfill", 0) > 0
                or dry_report.get("quarantined", 0) > 0
                or bool(dry_report.get("failures"))
            )
            if needs_backfill:
                if not run_backfill:
                    raise TraditionalMigrationSafetyError(
                        f"Legacy sales_invoices require backfill/remediation "
                        f"({dry_report.get('invoices_requiring_backfill', 0)} invoice(s)); "
                        "scripts/backfill_sales_invoice_items.py cannot be silently skipped during cutover."
                    )
                backfill_report = backfill_sales_invoice_items(session, dry_run=False)
                if backfill_report.get("quarantined", 0) > 0 or backfill_report.get("failures"):
                    raise TraditionalMigrationSafetyError(
                        f"Backfill quarantined/failed {backfill_report.get('quarantined', len(backfill_report.get('failures', [])))} "
                        f"invoice(s); backfill transaction rolled back. Restore from verified backup '{bkp}'."
                    )
            else:
                backfill_report = dry_report

        # Independent post-backfill completeness & parity verification
        with self.session_scope() as verify_session:
            post_parity = backfill_sales_invoice_items(verify_session, dry_run=True)
            if not post_parity.get("parity_verified", False):
                raise TraditionalMigrationSafetyError(
                    f"Post-backfill parity verification failed: remaining requiring_backfill="
                    f"{post_parity.get('invoices_requiring_backfill')}, failures={len(post_parity.get('failures', []))}."
                )
        if backfill_report is not None:
            backfill_report["parity_verified"] = True

        # Post-cutover integrity & revision verification
        post_state = self.inspect_migration_state()
        if post_state.get("current_revision") != post_state.get("head_revision"):
            raise TraditionalMigrationSafetyError(
                f"Post-cutover revision mismatch: got {post_state.get('current_revision')}, expected {post_state.get('head_revision')}"
            )
        if post_state.get("invoices_requiring_backfill", 0) > 0:
            raise TraditionalMigrationSafetyError(
                f"Post-cutover verification found {post_state['invoices_requiring_backfill']} invoice(s) still requiring backfill."
            )

        conn = self._connect_sqlite_readonly(db_path)
        try:
            integ = conn.execute("PRAGMA integrity_check;").fetchall()
            fk = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if integ != [("ok",)] or fk:
                raise TraditionalMigrationSafetyError(f"Post-cutover DB verification failed: integrity={integ}, fk={fk}")
        finally:
            conn.close()

        return {
            "success": True,
            "db_path": str(db_path),
            "pre_revision": pre_state.get("current_revision"),
            "post_revision": post_state.get("current_revision"),
            "backup": backup_info,
            "backfill_report": backfill_report,
            "recovery_steps": (
                f"Stop application, replace '{db_path}' with verified backup '{bkp}', "
                f"remove '{db_path}-wal' and '{db_path}-shm' if present, and verify SHA-256 == {backup_info['sha256']}."
            ),
        }

    def close(self) -> None:
        """Closes all underlying engines."""
        if self._write_engine:
            self._write_engine.dispose()
        if self._read_engine and self._read_engine != self._write_engine:
            self._read_engine.dispose()


# Global singleton instance for Traditional Billing
traditional_db_manager = TraditionalDatabaseManager()
