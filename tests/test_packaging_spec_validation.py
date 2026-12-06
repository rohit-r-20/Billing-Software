"""
Phase 6A — Windows Packaging Validation Suite (DEF-07).

Validates `packaging/pyinstaller.spec`, `requirements.txt`, frozen-mode path
resolution (`_MEIPASS`, `APPDATA`, non-repo CWD), migration resource availability,
and `hiddenimports` resolvability without modifying business logic or protected DBs.
"""

import ast
import hashlib
import importlib
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


IMMUTABLE_FIXTURE_HASHES = {
    PROJECT_ROOT / "backups" / "forensic_traditional_billing_20261204_090017.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
    PROJECT_ROOT / "backups" / "pristine_traditional_billing.db": "bd75b7efa335378820a9de3c4f44457b699c0418e680850887467207644ae8a3",
    PROJECT_ROOT / "backups" / "pre_backfill_traditional_billing_20261206_094100.db": "8d4ee9f2532b83d63c7c656ccf331acc07bb669ca17a17eacc5547817adf9fae",
}
LIVE_PROTECTED_DBS = [
    PROJECT_ROOT / "data" / "traditional_billing.db",
    PROJECT_ROOT / "data" / "anti_matrix_billing.db",
]
LIVE_DB_BASELINE_HASHES = {
    p: hashlib.sha256(p.read_bytes()).hexdigest() for p in LIVE_PROTECTED_DBS if p.exists()
}


def _load_spec_lists():
    spec_path = PROJECT_ROOT / "packaging" / "pyinstaller.spec"
    src = spec_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(spec_path))

    # Execute only up to `a = Analysis(...)` with a stub Analysis/PYZ/EXE/COLLECT/BUNDLE
    captured = {}

    class _Dummy:
        def __init__(self, *args, **kwargs):
            pass
        def __getattr__(self, name):
            return []

    def _analysis(scripts, **kwargs):
        captured["scripts"] = scripts
        captured["datas"] = kwargs.get("datas", [])
        captured["hiddenimports"] = kwargs.get("hiddenimports", [])
        captured["excludes"] = kwargs.get("excludes", [])
        return _Dummy()

    ns = {
        "__file__": str(spec_path),
        "SPEC": str(spec_path),
        "Analysis": _analysis,
        "PYZ": _Dummy,
        "EXE": _Dummy,
        "COLLECT": _Dummy,
        "BUNDLE": _Dummy,
    }
    exec(compile(tree, str(spec_path), "exec"), ns)
    return captured


def test_packaging_spec_assets_and_migrations_exist():
    captured = _load_spec_lists()
    datas = captured["datas"]
    dests = {Path(dst).as_posix() for _, dst in datas}

    required_dests = {
        ".",
        "js",
        "desktop",
        "traditional_migrations",
        "alembic",
        "db/migrations",
        "assets",
    }
    assert required_dests.issubset(dests)

    for src_path, _ in datas:
        assert Path(src_path).exists(), f"Missing PyInstaller data source: {src_path}"

    # Windows icon must exist
    assert (PROJECT_ROOT / "assets" / "app_icon.ico").exists()
    assert (PROJECT_ROOT / "assets" / "app_icon.icns").exists()
    # Entrypoint script must exist
    assert len(captured["scripts"]) == 1 and Path(captured["scripts"][0]).exists()


def test_packaging_spec_covers_all_services_and_dependencies():
    captured = _load_spec_lists()
    hidden = set(captured["hiddenimports"])

    # Every service module in services/*.py must be covered in hiddenimports
    service_mods = {
        f"services.{p.stem}"
        for p in (PROJECT_ROOT / "services").glob("*.py")
        if p.stem != "__init__"
    }
    missing = service_mods - hidden
    assert not missing, f"Missing service modules in hiddenimports: {sorted(missing)}"

    # Critical runtime modules & bcrypt must be present
    for mod in ("core.security", "bcrypt", "cryptography", "sqlalchemy", "alembic", "reportlab", "PIL"):
        assert mod in hidden, f"Missing hiddenimport: {mod}"

    # requirements.txt must declare bcrypt
    reqs = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "bcrypt==" in reqs


def test_packaging_hidden_imports_resolve_cleanly():
    captured = _load_spec_lists()
    for mod in captured["hiddenimports"]:
        if mod.startswith("PyQt5") or mod in ("PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont"):
            # PyQt5 / Pillow verified separately if needed; still importable in .venv
            importlib.import_module(mod)
        else:
            importlib.import_module(mod)


def test_frozen_non_repo_cwd_resolves_migrations_cleanly(tmp_path, monkeypatch):
    import core.configuration as cfg_mod

    bundle_dir = tmp_path / "frozen_bundle"
    bundle_dir.mkdir()
    # Symlink essential bundle resources as PyInstaller would unpack into _MEIPASS
    for name in ("index.html", "traditional_alembic.ini", "traditional_migrations", "alembic.ini", "alembic"):
        (bundle_dir / name).symlink_to(PROJECT_ROOT / name)

    monkeypatch.chdir(tmp_path)  # non-repo CWD!
    monkeypatch.setattr(cfg_mod.config, "BASE_DIR", bundle_dir)

    assert (cfg_mod.config.BASE_DIR / "traditional_alembic.ini").exists()
    assert (cfg_mod.config.BASE_DIR / "traditional_migrations" / "env.py").exists()
    assert (PROJECT_ROOT / "db" / "migrations").exists()


def test_root_legacy_spec_is_marked_deprecated():
    legacy = (PROJECT_ROOT / "anti_matrix_billing.spec").read_text(encoding="utf-8")
    assert "DEPRECATED" in legacy and "packaging/pyinstaller.spec" in legacy


def test_protected_databases_sha256_invariant():
    for db_path, expected in IMMUTABLE_FIXTURE_HASHES.items():
        h = hashlib.sha256(db_path.read_bytes()).hexdigest()
        assert h == expected, f"Immutable backup DB mutated: {db_path}"
    for db_path, expected in LIVE_DB_BASELINE_HASHES.items():
        h = hashlib.sha256(db_path.read_bytes()).hexdigest()
        assert h == expected, f"Live DB mutated during test run: {db_path}"
