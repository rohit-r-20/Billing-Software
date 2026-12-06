#!/usr/bin/env python3
"""
Anti Matrix Commercial Billing & POS System
Entry Point for Desktop ERP Application.
"""
import sys
import os
from pathlib import Path

# Auto-delegate to local project virtual environment if run via system python
_project_dir = Path(__file__).resolve().parent
_venv_python = _project_dir / ".venv" / "bin" / "python"
if _venv_python.exists() and sys.executable != str(_venv_python):
    try:
        import PyQt5
    except ImportError:
        os.execv(str(_venv_python), [str(_venv_python)] + sys.argv)

# Configure Chromium command-line flags for QtWebEngine before Qt initialization.
# Standard desktop execution preserves the native Chromium sandbox.
# The sandbox bypass (--no-sandbox) is restricted to specialized environments
# (such as containerized CI or unprivileged virtualization) and can be activated
# by setting QTWEBENGINE_DISABLE_SANDBOX=1 or by passing --no-sandbox in QTWEBENGINE_CHROMIUM_FLAGS.
existing_flags = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
_low_mem_flags = [
    '--disable-logging',
    '--js-flags=--max-old-space-size=192',
    '--disk-cache-size=10485760',
    '--media-cache-size=1048576',
]
if os.getenv('QTWEBENGINE_DISABLE_SANDBOX') == '1' and '--no-sandbox' not in existing_flags:
    existing_flags = f'{existing_flags} --no-sandbox'.strip()
for _f in _low_mem_flags:
    if _f.split('=')[0] not in existing_flags:
        existing_flags = f'{existing_flags} {_f}'.strip()
os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = existing_flags

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QMessageBox

from core.configuration import config
from core.logging_config import logger
from db.database import db_manager
from desktop.main_window import MainWindow


def main():
    logger.info(f"Starting {config.APP_DISPLAY_NAME} v{config.VERSION} [{config.get_database_env()}]...")

    # 0. Startup Configuration Validation
    cfg_diag = config.validate_configuration()
    if not cfg_diag["valid"]:
        for err in cfg_diag["errors"]:
            logger.critical(f"Startup configuration error: {err}")
        print(f"\n[FATAL CONFIGURATION ERROR]:", file=sys.stderr)
        for err in cfg_diag["errors"]:
            print(f"  - {err}", file=sys.stderr)
        sys.exit(1)
    if cfg_diag["warnings"]:
        for warn in cfg_diag["warnings"]:
            logger.warning(f"Configuration warning: {warn}")

    # Enable High DPI display scaling for modern 4K/Retina screens
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setOrganizationName(config.VENDOR_NAME)

    # 1. Connection Health Check (Decoupled from DDL migrations)
    health = db_manager.check_health()
    if health.get("healthy"):
        logger.info(
            f"Database connected: {health.get('dialect')} ({health.get('database')}.{health.get('schema')}) "
            f"latency: {health.get('latency_ms')}ms [{health.get('url_masked')}]"
        )
        try:
            from services.company_service import company_service
            admin_info = company_service.provision_initial_administrator()
            if admin_info.get("created"):
                logger.info("Provisioned initial administrator account for primary company.")
        except Exception as e:
            logger.debug(f"Initial administrator provisioning note: {e}")
    else:
        logger.error(f"Database connection error: {health.get('error')}")
        # Note: Do not abort ungracefully; allow UI to present diagnostic connection screen if offline

    # 2. Traditional Billing Database Initialization (Local SQLite only: initializes fresh DBs, never auto-upgrades existing DBs)
    try:
        from db.traditional_database import traditional_db_manager
        if traditional_db_manager.is_sqlite:
            logger.info("Verifying Traditional Billing SQLite database schema readiness...")
            traditional_db_manager.ensure_initialized()
            logger.info("Traditional Billing SQLite schema verified at head.")
        else:
            logger.info("Traditional Billing target is PostgreSQL; automatic migrations deferred.")
    except Exception as e:
        logger.critical(f"Traditional Billing initialization error: {e}")
        print(f"\n[FATAL DATABASE INITIALIZATION ERROR]: {e}", file=sys.stderr)
        if os.getenv("QT_QPA_PLATFORM", "").lower() != "offscreen":
            try:
                QMessageBox.critical(
                    None,
                    "Database Initialization Error",
                    f"Traditional Billing database failed to initialize:\n{e}",
                )
            except Exception:
                pass
        sys.exit(1)

    # 3. Launch Main Desktop Window in Maximized State
    try:
        window = MainWindow()
        window.showMaximized()
        sys.exit(app.exec_())
    except Exception as e:
        logger.critical(f"Unhandled desktop error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
