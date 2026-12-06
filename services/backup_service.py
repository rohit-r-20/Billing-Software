"""
Automated Backup, Integrity Verification & Atomic Recovery Service for Anti Matrix Billing ERP.

Covers BOTH Fast Billing (`anti_matrix_billing.db` + `data/fast_*.json` configuration files)
and Traditional Billing (`traditional_billing.db`) inside versioned, checksum-verified backup bundles
while retaining single-DB `.db` compatibility for legacy backups.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from db.database import db_manager, DatabaseManager
from db.traditional_database import traditional_db_manager, TraditionalDatabaseManager
from core.configuration import config
from core.logging_config import logger


MANIFEST_FILENAME = "manifest.json"
SUPPORTED_MANIFEST_VERSIONS = {"2.0"}
FAST_CONFIG_FILENAMES: Tuple[Tuple[str, str], ...] = (
    ("fast_paper_config", "fast_paper_configurations.json"),
    ("fast_bill_layout_config", "fast_bill_layout_configurations.json"),
    ("fast_voucher_numbering_config", "fast_voucher_numbering_configurations.json"),
    ("fast_gst_tax_config", "fast_gst_tax_configurations.json"),
    ("fast_inventory_config", "fast_inventory_configurations.json"),
)


def _compute_sha256(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_dst = dst.parent / f".{dst.name}.tmp_{uuid.uuid4().hex[:8]}"
    try:
        shutil.copy2(src, tmp_dst)
        os.replace(tmp_dst, dst)
    finally:
        if tmp_dst.exists():
            try:
                tmp_dst.unlink()
            except OSError:
                pass


def _cleanup_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            try:
                sidecar.unlink()
            except OSError:
                pass


class BackupService:
    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        traditional_db: Optional[TraditionalDatabaseManager] = None,
        data_dir: Optional[Path] = None,
    ):
        self.db = db or db_manager
        self.traditional_db = traditional_db or traditional_db_manager
        self.data_dir = Path(data_dir) if data_dir is not None else Path(config.DATA_DIR)

    def _get_traditional_sqlite_path(self) -> Optional[Path]:
        mgr = self.traditional_db
        if mgr is None or not getattr(mgr, "is_sqlite", False):
            return None
        url = str(getattr(mgr, "database_url", "") or "")
        if not url.lower().startswith("sqlite"):
            return None
        clean = url.replace("sqlite:///", "").replace("sqlite://", "").strip()
        if not clean or clean == ":memory:":
            return None
        return Path(clean)

    @staticmethod
    def _sqlite_online_backup(src_path: Path, dst_path: Path) -> None:
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(str(src_path))
        dst_conn = sqlite3.connect(str(dst_path))
        try:
            with dst_conn:
                src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

    @staticmethod
    def _direct_sqlite_integrity_check(db_path: Path) -> bool:
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                res = conn.execute("PRAGMA integrity_check;").fetchone()
                return bool(res and str(res[0]).lower() == "ok")
            finally:
                conn.close()
        except Exception:
            return False

    def _verify_sqlite_file(self, db_path: Path) -> bool:
        return bool(self.db.verify_database_integrity(db_path))

    def _verify_bundle_archive(self, bundle_path: Path, use_direct_sqlite_check: bool = False) -> Dict[str, Any]:
        """Validate ZIP integrity, manifest schema, SHA-256 checksums, SQLite PRAGMA integrity, and JSON syntax."""
        errors: List[str] = []
        warnings: List[str] = []
        manifest: Dict[str, Any] = {}

        if not bundle_path.exists():
            return {"valid": False, "errors": [f"Backup file not found: {bundle_path}"], "warnings": [], "manifest": {}}

        if not zipfile.is_zipfile(bundle_path):
            return {"valid": False, "errors": ["Backup bundle is not a valid ZIP archive."], "warnings": [], "manifest": {}}

        try:
            with zipfile.ZipFile(bundle_path, "r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None:
                    return {
                        "valid": False,
                        "errors": [f"Corrupted ZIP archive member: {bad_member}"],
                        "warnings": [],
                        "manifest": {},
                    }

                names = set(zf.namelist())
                if MANIFEST_FILENAME not in names:
                    return {
                        "valid": False,
                        "errors": ["Backup bundle missing required manifest.json metadata."],
                        "warnings": [],
                        "manifest": {},
                    }

                # Reject any path-traversal entries in ZIP archive
                for member in names:
                    if member.startswith("/") or member.startswith("\\") or ".." in Path(member).parts:
                        return {
                            "valid": False,
                            "errors": [f"Unsafe archive entry path detected: {member}"],
                            "warnings": [],
                            "manifest": {},
                        }

                try:
                    manifest = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
                except Exception as exc:
                    return {
                        "valid": False,
                        "errors": [f"Unreadable manifest.json: {exc}"],
                        "warnings": [],
                        "manifest": {},
                    }

                version = str(manifest.get("manifest_version") or "")
                if version not in SUPPORTED_MANIFEST_VERSIONS:
                    errors.append(f"Unsupported backup manifest version: {version or 'missing'}")

                assets = manifest.get("assets")
                if not isinstance(assets, dict) or "fast_db" not in assets:
                    errors.append("Manifest missing required 'fast_db' asset descriptor.")

                if errors:
                    return {"valid": False, "errors": errors, "warnings": warnings, "manifest": manifest}

                with tempfile.TemporaryDirectory(prefix="amb_preflight_") as tmp_dir_str:
                    tmp_dir = Path(tmp_dir_str)
                    for asset_key, meta in assets.items():
                        arc_path = str(meta.get("archive_path") or "")
                        if arc_path not in names:
                            errors.append(f"Missing archived asset '{asset_key}': {arc_path}")
                            continue
                        extracted = tmp_dir / arc_path
                        extracted.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(arc_path, "r") as src_f, open(extracted, "wb") as out_f:
                            shutil.copyfileobj(src_f, out_f)

                        actual_size = extracted.stat().st_size
                        expected_size = meta.get("size_bytes")
                        if expected_size is not None and int(expected_size) != actual_size:
                            errors.append(
                                f"Size mismatch for '{asset_key}': expected {expected_size}, got {actual_size}"
                            )
                            continue

                        expected_sha = str(meta.get("sha256") or "").lower()
                        actual_sha = _compute_sha256(extracted).lower()
                        if not expected_sha or expected_sha != actual_sha:
                            errors.append(f"Checksum mismatch for '{asset_key}': integrity verification failed")
                            continue

                        kind = meta.get("kind")
                        if kind == "sqlite":
                            sqlite_ok = (
                                self._direct_sqlite_integrity_check(extracted)
                                if use_direct_sqlite_check
                                else self._verify_sqlite_file(extracted)
                            )
                            if not sqlite_ok:
                                errors.append(f"SQLite integrity check failed for '{asset_key}'")
                        elif kind == "json":
                            try:
                                parsed = json.loads(extracted.read_text(encoding="utf-8"))
                                if not isinstance(parsed, dict):
                                    errors.append(f"JSON asset '{asset_key}' must be an object")
                            except Exception as exc:
                                errors.append(f"Invalid JSON in asset '{asset_key}': {exc}")

        except Exception as exc:
            errors.append(f"Bundle verification error: {exc}")

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "manifest": manifest,
        }

    def perform_backup(
        self,
        local_dest: Optional[Path] = None,
        external_dest: Optional[Path] = None,
        retention_count: int = 15,
    ) -> Dict[str, Any]:
        """
        Execute local backup + multi-asset bundle (Fast DB, Traditional DB, Fast JSON configs + manifest)
        and optionally mirror both artifacts to an external drive with integrity verification.
        """
        local_dir = Path(local_dest) if local_dest is not None else Path(config.BACKUP_DIR)
        local_dir.mkdir(parents=True, exist_ok=True)

        # 1. Primary SQLite snapshot (retains legacy single-.db contract)
        local_backup_path = Path(self.db.backup_database(local_dir))
        stem_parts = local_backup_path.stem.replace("backup_anti_matrix_", "")
        timestamp = stem_parts or datetime.now().strftime("%Y%m%d_%H%M%S")

        # 2. Build complete multi-asset bundle ZIP
        bundle_path = local_dir / f"backup_bundle_{timestamp}.zip"
        assets_manifest: Dict[str, Dict[str, Any]] = {}

        with tempfile.TemporaryDirectory(prefix="amb_bundle_stage_") as stage_dir_str:
            stage_dir = Path(stage_dir_str)
            with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                # 2a. Fast DB (verified copy)
                fast_arc = "databases/anti_matrix_billing.db"
                zf.write(local_backup_path, fast_arc)
                assets_manifest["fast_db"] = {
                    "archive_path": fast_arc,
                    "target_name": Path(self.db.db_path).name if self.db.db_path != ":memory:" else "anti_matrix_billing.db",
                    "kind": "sqlite",
                    "required": True,
                    "size_bytes": local_backup_path.stat().st_size,
                    "sha256": _compute_sha256(local_backup_path),
                }

                # 2b. Traditional DB (online SQLite backup + integrity verification)
                trad_src = self._get_traditional_sqlite_path()
                if trad_src and trad_src.exists():
                    staged_trad = stage_dir / "traditional_billing.db"
                    self._sqlite_online_backup(trad_src, staged_trad)
                    if not self._direct_sqlite_integrity_check(staged_trad):
                        raise RuntimeError("Traditional database backup failed SQLite integrity check.")
                    trad_arc = "databases/traditional_billing.db"
                    zf.write(staged_trad, trad_arc)
                    assets_manifest["traditional_db"] = {
                        "archive_path": trad_arc,
                        "target_name": trad_src.name,
                        "kind": "sqlite",
                        "required": False,
                        "size_bytes": staged_trad.stat().st_size,
                        "sha256": _compute_sha256(staged_trad),
                    }

                # 2c. Fast Billing JSON config files
                for asset_key, cfg_filename in FAST_CONFIG_FILENAMES:
                    cfg_path = self.data_dir / cfg_filename
                    if cfg_path.exists() and cfg_path.is_file():
                        # Validate JSON readability before packaging
                        json.loads(cfg_path.read_text(encoding="utf-8"))
                        cfg_arc = f"configs/{cfg_filename}"
                        zf.write(cfg_path, cfg_arc)
                        assets_manifest[asset_key] = {
                            "archive_path": cfg_arc,
                            "target_name": cfg_filename,
                            "kind": "json",
                            "required": False,
                            "size_bytes": cfg_path.stat().st_size,
                            "sha256": _compute_sha256(cfg_path),
                        }

                manifest = {
                    "manifest_version": "2.0",
                    "milestone": "2F.1",
                    "app_version": getattr(config, "VERSION", "2.0.0"),
                    "backup_id": str(uuid.uuid4()),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "timestamp": timestamp,
                    "assets": assets_manifest,
                }
                zf.writestr(MANIFEST_FILENAME, json.dumps(manifest, indent=2))

        bundle_check = self._verify_bundle_archive(bundle_path, use_direct_sqlite_check=True)
        if not bundle_check["valid"]:
            raise RuntimeError(f"Generated backup bundle failed self-verification: {'; '.join(bundle_check['errors'])}")

        # Enforce retention on local DB snapshots and bundle archives
        if retention_count > 0:
            for pattern in ("backup_anti_matrix_*.db", "backup_bundle_*.zip"):
                existing_files = sorted(local_dir.glob(pattern), key=os.path.getmtime)
                for old_file in existing_files[:-retention_count]:
                    try:
                        old_file.unlink()
                    except OSError:
                        pass

        # 3. External Drive Mirroring with integrity verification
        ext_status = "NOT_CONFIGURED"
        ext_path: Optional[Path] = None
        ext_bundle_path: Optional[Path] = None
        if external_dest is not None:
            ext_dir = Path(external_dest)
            if ext_dir.exists() and ext_dir.is_dir():
                try:
                    ext_target = ext_dir / local_backup_path.name
                    shutil.copy2(local_backup_path, ext_target)
                    ext_bundle_target = ext_dir / bundle_path.name
                    shutil.copy2(bundle_path, ext_bundle_target)

                    if not self.db.verify_database_integrity(ext_target):
                        logger.error(f"External DB backup failed integrity check: {ext_target}")
                        for p in (ext_target, ext_bundle_target):
                            if p.exists():
                                p.unlink()
                        ext_status = "MIRROR_FAILED"
                    elif not self._verify_bundle_archive(ext_bundle_target, use_direct_sqlite_check=True)["valid"]:
                        logger.error(f"External bundle backup failed verification: {ext_bundle_target}")
                        for p in (ext_target, ext_bundle_target):
                            if p.exists():
                                p.unlink()
                        ext_status = "MIRROR_FAILED"
                    else:
                        ext_status = "SUCCESS"
                        ext_path = ext_target
                        ext_bundle_path = ext_bundle_target
                except Exception as e:
                    logger.error(f"External backup mirror failed: {e}")
                    ext_status = "MIRROR_FAILED"
            else:
                ext_status = "DRIVE_UNAVAILABLE"

        if ext_status == "DRIVE_UNAVAILABLE":
            status_detail = "External drive unreachable (DRIVE_UNAVAILABLE)"
        elif ext_status == "MIRROR_FAILED":
            status_detail = "MIRROR_FAILED: integrity verification failed"
        else:
            status_detail = f"Mirror: {ext_status}"
        return {
            "success": True,
            "timestamp": timestamp,
            "local_backup_file": str(local_backup_path),
            "local_bundle_file": str(bundle_path),
            "external_status": ext_status,
            "external_backup_file": str(ext_path) if ext_path else None,
            "external_bundle_file": str(ext_bundle_path) if ext_bundle_path else None,
            "bundle_assets": list(assets_manifest.keys()),
            "manifest": manifest,
            "message": f"Backup created at {bundle_path.name} ({len(assets_manifest)} verified assets) | {status_detail}",
        }

    def list_backups(self, backup_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
        """List all complete backup bundles and legacy DB snapshots ordered newest-first."""
        b_dir = Path(backup_dir) if backup_dir is not None else Path(config.BACKUP_DIR)
        if not b_dir.exists():
            return []

        entries: List[Tuple[float, Dict[str, Any]]] = []

        for f in b_dir.glob("backup_bundle_*.zip"):
            stat = f.stat()
            assets: List[str] = []
            manifest_ver = None
            try:
                with zipfile.ZipFile(f, "r") as zf:
                    if MANIFEST_FILENAME in zf.namelist():
                        m = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
                        manifest_ver = m.get("manifest_version")
                        assets = list((m.get("assets") or {}).keys())
            except Exception:
                pass
            entries.append((
                stat.st_mtime,
                {
                    "filename": f.name,
                    "filepath": str(f),
                    "backup_type": "FULL_BUNDLE",
                    "manifest_version": manifest_ver,
                    "assets": assets,
                    "size_kb": round(stat.st_size / 1024, 2),
                    "created_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                },
            ))

        for f in b_dir.glob("backup_anti_matrix_*.db"):
            stat = f.stat()
            entries.append((
                stat.st_mtime,
                {
                    "filename": f.name,
                    "filepath": str(f),
                    "backup_type": "FAST_DB_ONLY",
                    "manifest_version": None,
                    "assets": ["fast_db"],
                    "size_kb": round(stat.st_size / 1024, 2),
                    "created_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                },
            ))

        entries.sort(key=lambda item: (item[0], 1 if item[1]["backup_type"] == "FULL_BUNDLE" else 0), reverse=True)
        return [item[1] for item in entries]

    def preflight_restore(self, backup_filepath: str) -> Dict[str, Any]:
        """
        Perform non-destructive preflight validation before restoring a backup bundle or DB snapshot.
        Checks format compatibility, checksums, SQLite integrity, JSON parseability, and writable targets.
        """
        source_path = Path(str(backup_filepath or ""))
        if not str(backup_filepath or "").strip() or not source_path.exists():
            return {"valid": False, "backup_type": "UNKNOWN", "errors": [f"Backup file not found: {backup_filepath}"], "assets": []}

        if source_path.suffix.lower() == ".zip":
            check = self._verify_bundle_archive(source_path)
            assets = list((check.get("manifest", {}).get("assets") or {}).keys())
            errors = list(check.get("errors") or [])

            # Check write permissions for targets that already exist or parent directories
            targets: List[Path] = []
            if self.db.db_path != ":memory:":
                targets.append(Path(self.db.db_path))
            trad_target = self._get_traditional_sqlite_path()
            if trad_target and "traditional_db" in assets:
                targets.append(trad_target)
            for t in targets:
                if t.exists() and not os.access(t, os.W_OK):
                    errors.append(f"Target database is not writable: {t}")
                elif not t.parent.exists() or not os.access(t.parent, os.W_OK):
                    if t.parent.exists():
                        errors.append(f"Target directory is not writable: {t.parent}")

            return {
                "valid": len(errors) == 0,
                "backup_type": "FULL_BUNDLE",
                "manifest": check.get("manifest", {}),
                "assets": assets,
                "errors": errors,
            }

        # Legacy .db snapshot preflight
        is_ok = self._verify_sqlite_file(source_path)
        return {
            "valid": is_ok,
            "backup_type": "FAST_DB_ONLY",
            "assets": ["fast_db"],
            "errors": [] if is_ok else ["SQLite integrity verification failed for backup file."],
        }

    def restore_from_file(self, backup_filepath: str) -> Dict[str, Any]:
        """
        Safely restore either a complete `.zip` backup bundle (both DBs + JSON configs)
        or a legacy single `.db` snapshot with preflight checks, pre-restore safety snapshot,
        atomic staged replacement, post-restore validation, and automatic rollback on failure.
        """
        source_path = Path(str(backup_filepath or ""))
        preflight = self.preflight_restore(str(source_path))
        if not preflight.get("valid"):
            msg = "; ".join(preflight.get("errors") or ["Preflight validation failed."])
            return {
                "success": False,
                "message": f"Restore aborted during preflight validation: {msg}",
                "preflight": preflight,
            }

        if preflight["backup_type"] == "FAST_DB_ONLY":
            ok = self.db.restore_database(source_path)
            if ok:
                return {
                    "success": True,
                    "backup_type": "FAST_DB_ONLY",
                    "restored_assets": ["fast_db"],
                    "message": "Fast Billing database restored successfully. Application data synchronized.",
                }
            return {
                "success": False,
                "backup_type": "FAST_DB_ONLY",
                "message": "Restore failed or integrity verification failed. Database rolled back to pre-restore snapshot.",
            }

        # --- Full Multi-Asset Bundle Restore ---
        manifest = preflight["manifest"]
        assets = manifest.get("assets", {})
        trad_target = self._get_traditional_sqlite_path()

        safety_root = Path(config.BACKUP_DIR) / "pre_restore_safety"
        safety_root.mkdir(parents=True, exist_ok=True)
        snapshot_dir = safety_root / f"bundle_safety_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        snapshot_dir.mkdir(parents=True, exist_ok=True)

        # Resolve target destination for every asset inside the bundle
        target_map: Dict[str, Tuple[Path, str]] = {}
        if "fast_db" in assets and self.db.db_path != ":memory:":
            target_map["fast_db"] = (Path(self.db.db_path), "sqlite")
        if "traditional_db" in assets and trad_target is not None:
            target_map["traditional_db"] = (trad_target, "sqlite")
        for cfg_key, cfg_filename in FAST_CONFIG_FILENAMES:
            if cfg_key in assets:
                target_map[cfg_key] = (self.data_dir / cfg_filename, "json")

        # 1. Capture pre-restore safety snapshot of EVERY target asset before mutating anything
        safety_records: List[Dict[str, Any]] = []
        try:
            for asset_key, (target_path, kind) in target_map.items():
                existed = target_path.exists()
                snap_file: Optional[Path] = None
                if existed:
                    snap_file = snapshot_dir / f"{asset_key}_{target_path.name}"
                    if kind == "sqlite":
                        self._sqlite_online_backup(target_path, snap_file)
                    else:
                        shutil.copy2(target_path, snap_file)
                safety_records.append({
                    "asset_key": asset_key,
                    "target_path": target_path,
                    "kind": kind,
                    "existed": existed,
                    "snapshot_path": snap_file,
                })
        except Exception as exc:
            logger.error(f"Pre-restore safety snapshot failed: {exc}")
            return {
                "success": False,
                "message": f"Restore aborted: unable to capture pre-restore safety snapshot ({exc}).",
            }

        restored_assets: List[str] = []
        try:
            with tempfile.TemporaryDirectory(prefix="amb_restore_stage_") as stage_dir_str:
                stage_dir = Path(stage_dir_str)
                with zipfile.ZipFile(source_path, "r") as zf:
                    for asset_key, (target_path, kind) in target_map.items():
                        meta = assets[asset_key]
                        arc_path = meta["archive_path"]
                        staged_file = stage_dir / arc_path
                        staged_file.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(arc_path, "r") as src_f, open(staged_file, "wb") as out_f:
                            shutil.copyfileobj(src_f, out_f)

                        # Re-verify checksum before applying
                        if _compute_sha256(staged_file).lower() != str(meta.get("sha256") or "").lower():
                            raise RuntimeError(f"Checksum mismatch on extracted asset '{asset_key}'")

                        if asset_key == "fast_db" and self.db is not None:
                            self.db.dispose()
                        if asset_key == "traditional_db" and self.traditional_db is not None:
                            self.traditional_db.close()

                        if kind == "sqlite":
                            _cleanup_sqlite_sidecars(target_path)
                        _atomic_copy_file(staged_file, target_path)
                        if kind == "sqlite":
                            _cleanup_sqlite_sidecars(target_path)
                        restored_assets.append(asset_key)

            # 2. Post-restore recovery validation on EVERY restored asset
            for asset_key, (target_path, kind) in target_map.items():
                if not target_path.exists():
                    raise RuntimeError(f"Restored target missing after copy: {target_path}")
                if kind == "sqlite":
                    if not self._verify_sqlite_file(target_path):
                        raise RuntimeError(f"Post-restore SQLite integrity check failed for '{asset_key}'")
                elif kind == "json":
                    parsed = json.loads(target_path.read_text(encoding="utf-8"))
                    if not isinstance(parsed, dict):
                        raise RuntimeError(f"Post-restore JSON validation failed for '{asset_key}'")

            return {
                "success": True,
                "backup_type": "FULL_BUNDLE",
                "restored_assets": restored_assets,
                "safety_snapshot_dir": str(snapshot_dir),
                "message": f"Full system backup restored and verified ({len(restored_assets)} assets).",
            }

        except Exception as restore_err:
            logger.error(f"Bundle restore failed ({restore_err}); rolling back all targets from safety snapshot...")
            rollback_errors: List[str] = []
            try:
                if "fast_db" in target_map and self.db is not None:
                    self.db.dispose()
                if "traditional_db" in target_map and self.traditional_db is not None:
                    self.traditional_db.close()
                for rec in safety_records:
                    t_path: Path = rec["target_path"]
                    snap_path: Optional[Path] = rec["snapshot_path"]
                    try:
                        if rec["kind"] == "sqlite":
                            _cleanup_sqlite_sidecars(t_path)
                        if rec["existed"] and snap_path and snap_path.exists():
                            _atomic_copy_file(snap_path, t_path)
                        elif not rec["existed"] and t_path.exists():
                            t_path.unlink()
                    except Exception as rb_exc:
                        rollback_errors.append(f"{rec['asset_key']}: {rb_exc}")
            except Exception as outer_rb:
                rollback_errors.append(str(outer_rb))

            detail = f" Rollback errors: {'; '.join(rollback_errors)}" if rollback_errors else " All assets rolled back to pre-restore snapshot."
            return {
                "success": False,
                "rolled_back": len(rollback_errors) == 0,
                "message": f"Restore failed validation ({restore_err}).{detail}",
            }


backup_service = BackupService()
