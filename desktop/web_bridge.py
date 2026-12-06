"""
Safe Qt WebChannel Bridge for Anti Matrix Billing ERP.
Exposes specific, validated Python service methods to the JavaScript frontend.
Never allows arbitrary SQL or unrestricted system access.
"""
import os
import base64
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional, Dict, Any, List
import secrets
from PyQt5.QtCore import QObject, pyqtSlot, pyqtSignal
try:
    from PyQt5.QtCore import QStandardPaths, QUrl
except ImportError:
    QStandardPaths = None
    QUrl = None

try:
    from PyQt5.QtGui import QDesktopServices
except ImportError:
    QDesktopServices = None

from PyQt5.QtWidgets import QFileDialog, QInputDialog, QLineEdit
try:
    from PyQt5.QtPrintSupport import QPrinterInfo
except ImportError:
    QPrinterInfo = None

from services.company_service import company_service
from services.account_service import account_service
from services.catalogue_service import catalogue_service
from services.inventory_service import inventory_service
from services.billing_service import billing_service
from services.tax_service import tax_service
from services.printing_service import printing_service
from services.paper_config_service import paper_config_service
from services.bill_layout_config_service import bill_layout_service
from services.voucher_print_service import voucher_print_service
from services.voucher_numbering_service import voucher_numbering_service
from services.gst_tax_config_service import gst_tax_config_service
from services.inventory_config_service import inventory_config_service
from services.backup_service import backup_service
from services.reporting_service import reporting_service
from services.migration_service import migration_service
from services.data_import_engine import DataImportMigrationEngine
from services.demo_product_service import demo_product_service
from services.mobile_scanner_service import mobile_scanner_service
from services.supplier_service import supplier_service
from services.purchase_service import purchase_service
from services.accounting_service import accounting_service
from services.ocr_service import ocr_service
from services.barcode_service import barcode_service
from db.database import db_manager
from core.configuration import config
from core.logging_config import logger


def _parse_decimal_json(raw: str) -> Any:
    """Parse JSON payloads safely with float tokens decoded as exact Decimal."""
    return json.loads(raw, parse_float=Decimal)

from services.traditional_company_service import TraditionalCompanyService
from services.traditional_user_service import TraditionalUserService
from services.traditional_product_service import TraditionalProductService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_dashboard_service import TraditionalDashboardService
from services.traditional_auth_service import (
    TraditionalAuthService,
    TraditionalSession,
    session_registry as traditional_session_registry,
    RECOGNIZED_SYSTEM_ROLES,
)
from services.traditional_setup_token import (
    get_canonical_setup_token_path,
    verify_setup_token,
    consume_setup_token,
)
from services.traditional_recovery_service import TraditionalRecoveryService
from services.traditional_recovery_token import (
    get_canonical_recovery_token_path,
    verify_recovery_token,
    consume_recovery_token,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_financial_reconciliation_service import TraditionalFinancialReconciliationService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_ar_control_service import TraditionalARControlService
from services.traditional_customer_credit_service import (
    TraditionalCustomerCreditService,
    CreditPolicyBreachError,
)
from services.traditional_collections_service import (
    TraditionalCollectionsService,
    CollectionsValidationError,
    ReceiptReconciliationError,
    PartialReceiptError,
)
from services.traditional_quotation_service import TraditionalQuotationService
from db.traditional_database import traditional_db_manager


class BackendBridge(QObject):
    # Signals to send notifications or async events back to UI
    notification_signal = pyqtSignal(str)
    backup_status_signal = pyqtSignal(str)
    mobile_scan_signal = pyqtSignal(str, str)
    mobile_status_signal = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self._authenticated_session: Optional[Dict[str, Any]] = None
        # Traditional Billing session and services.
        # Do NOT trigger automatic schema migrations here; startup checks or explicit cutover handle schema readiness.
        self._traditional_session: Optional[TraditionalSession] = None
        self._traditional_auth_service = TraditionalAuthService(traditional_db_manager, traditional_session_registry)
        self._traditional_company_service = TraditionalCompanyService(traditional_db_manager)
        self._traditional_user_service = TraditionalUserService(traditional_db_manager, traditional_session_registry)
        # Lazy-loaded Traditional domain services (initialized on demand per module for 2 GB RAM efficiency)
        self._lazy_trad_product_service = None
        self._lazy_trad_customer_service = None
        self._lazy_trad_dashboard_service = None
        self._lazy_trad_recovery_service = None
        self._lazy_trad_accounting_service = None
        self._lazy_trad_payment_service = None
        self._lazy_trad_recon_service = None
        self._lazy_trad_ar_ageing_service = None
        self._lazy_trad_ar_control_service = None
        self._lazy_trad_customer_credit_service = None
        self._lazy_trad_collections_service = None
        self._lazy_trad_quotation_service = None
        self._lazy_data_import_engine = None
        # Register mobile scanner callbacks
        mobile_scanner_service.scan_callback = self._on_mobile_scan
        mobile_scanner_service.status_callback = self._on_mobile_status

    @property
    def _traditional_accounting_service(self):
        if self._lazy_trad_accounting_service is None:
            self._lazy_trad_accounting_service = TraditionalAccountingService(traditional_db_manager)
        return self._lazy_trad_accounting_service

    @_traditional_accounting_service.setter
    def _traditional_accounting_service(self, val):
        self._lazy_trad_accounting_service = val

    @property
    def _traditional_payment_service(self):
        if self._lazy_trad_payment_service is None:
            self._lazy_trad_payment_service = TraditionalPaymentService(
                traditional_db_manager, accounting_service=self._traditional_accounting_service
            )
        return self._lazy_trad_payment_service

    @_traditional_payment_service.setter
    def _traditional_payment_service(self, val):
        self._lazy_trad_payment_service = val

    @property
    def _traditional_recon_service(self):
        if self._lazy_trad_recon_service is None:
            self._lazy_trad_recon_service = TraditionalFinancialReconciliationService(
                db_manager=traditional_db_manager,
                accounting_service=self._traditional_accounting_service,
                payment_service=self._traditional_payment_service,
            )
        return self._lazy_trad_recon_service

    @_traditional_recon_service.setter
    def _traditional_recon_service(self, val):
        self._lazy_trad_recon_service = val

    @property
    def _traditional_ar_ageing_service(self):
        if self._lazy_trad_ar_ageing_service is None:
            self._lazy_trad_ar_ageing_service = TraditionalARAgeingService(
                db_manager=traditional_db_manager,
                accounting_service=self._traditional_accounting_service,
                payment_service=self._traditional_payment_service,
            )
        return self._lazy_trad_ar_ageing_service

    @_traditional_ar_ageing_service.setter
    def _traditional_ar_ageing_service(self, val):
        self._lazy_trad_ar_ageing_service = val

    @property
    def _traditional_ar_control_service(self):
        if self._lazy_trad_ar_control_service is None:
            self._lazy_trad_ar_control_service = TraditionalARControlService(
                db_manager=traditional_db_manager,
                payment_service=self._traditional_payment_service,
                accounting_service=self._traditional_accounting_service,
                ar_ageing_service=self._traditional_ar_ageing_service,
            )
        return self._lazy_trad_ar_control_service

    @_traditional_ar_control_service.setter
    def _traditional_ar_control_service(self, val):
        self._lazy_trad_ar_control_service = val

    @property
    def _traditional_customer_credit_service(self):
        if self._lazy_trad_customer_credit_service is None:
            self._lazy_trad_customer_credit_service = TraditionalCustomerCreditService(
                db_manager=traditional_db_manager,
                payment_service=self._traditional_payment_service,
                accounting_service=self._traditional_accounting_service,
                ar_ageing_service=self._traditional_ar_ageing_service,
            )
        return self._lazy_trad_customer_credit_service

    @_traditional_customer_credit_service.setter
    def _traditional_customer_credit_service(self, val):
        self._lazy_trad_customer_credit_service = val

    @property
    def _traditional_product_service(self):
        if self._lazy_trad_product_service is None:
            svc = TraditionalProductService(traditional_db_manager)
            svc._customer_credit_service = self._traditional_customer_credit_service
            self._lazy_trad_product_service = svc
        return self._lazy_trad_product_service

    @_traditional_product_service.setter
    def _traditional_product_service(self, val):
        self._lazy_trad_product_service = val

    @property
    def _traditional_customer_service(self):
        if self._lazy_trad_customer_service is None:
            self._lazy_trad_customer_service = TraditionalCustomerService(traditional_db_manager)
        return self._lazy_trad_customer_service

    @_traditional_customer_service.setter
    def _traditional_customer_service(self, val):
        self._lazy_trad_customer_service = val

    @property
    def _traditional_dashboard_service(self):
        if self._lazy_trad_dashboard_service is None:
            self._lazy_trad_dashboard_service = TraditionalDashboardService(traditional_db_manager)
        return self._lazy_trad_dashboard_service

    @_traditional_dashboard_service.setter
    def _traditional_dashboard_service(self, val):
        self._lazy_trad_dashboard_service = val

    @property
    def _traditional_recovery_service(self):
        if self._lazy_trad_recovery_service is None:
            self._lazy_trad_recovery_service = TraditionalRecoveryService(traditional_db_manager)
        return self._lazy_trad_recovery_service

    @_traditional_recovery_service.setter
    def _traditional_recovery_service(self, val):
        self._lazy_trad_recovery_service = val

    @property
    def _traditional_collections_service(self):
        if self._lazy_trad_collections_service is None:
            self._lazy_trad_collections_service = TraditionalCollectionsService(
                db_manager=traditional_db_manager,
                payment_service=self._traditional_payment_service,
                ar_ageing_service=self._traditional_ar_ageing_service,
                customer_credit_service=self._traditional_customer_credit_service,
                accounting_service=self._traditional_accounting_service,
            )
        return self._lazy_trad_collections_service

    @_traditional_collections_service.setter
    def _traditional_collections_service(self, val):
        self._lazy_trad_collections_service = val

    @property
    def _traditional_quotation_service(self):
        if self._lazy_trad_quotation_service is None:
            self._lazy_trad_quotation_service = TraditionalQuotationService(
                db_manager=traditional_db_manager,
                product_service=self._traditional_product_service,
            )
        return self._lazy_trad_quotation_service

    @_traditional_quotation_service.setter
    def _traditional_quotation_service(self, val):
        self._lazy_trad_quotation_service = val

    @property
    def _data_import_engine(self):
        if self._lazy_data_import_engine is None:
            self._lazy_data_import_engine = DataImportMigrationEngine()
        return self._lazy_data_import_engine

    @_data_import_engine.setter
    def _data_import_engine(self, val):
        self._lazy_data_import_engine = val

    def _require_traditional_session(self) -> TraditionalSession:
        """Verify that an active, non-expired Traditional Billing session exists."""
        if not self._traditional_session:
            # Check if active authenticated Fast Billing session can supply credentials
            if self._authenticated_session:
                auth_at_str = self._authenticated_session.get("authenticated_at")
                if auth_at_str:
                    try:
                        auth_at = datetime.fromisoformat(auth_at_str)
                        if (datetime.now(timezone.utc) - auth_at).total_seconds() > 24 * 3600:
                            self._authenticated_session = None
                            raise PermissionError("Session expired: Authenticated session has expired. Please sign in again.")
                    except (ValueError, TypeError):
                        pass
                tok = self._authenticated_session.get("session_id") or secrets.token_urlsafe(32)
                reg_sess = traditional_session_registry.get_session(tok)
                if not reg_sess:
                    tok = traditional_session_registry.create_session(
                        user_id=self._authenticated_session.get("user_id", "SYS_USER"),
                        company_id=self._authenticated_session.get("company_id", ""),
                        branch_id=self._authenticated_session.get("branch_id", ""),
                        role_name=self._authenticated_session.get("role", "User"),
                        username=self._authenticated_session.get("username", "user"),
                        display_name=self._authenticated_session.get("display_name")
                    )
                    reg_sess = traditional_session_registry.get_session(tok)
                self._traditional_session = reg_sess
                return reg_sess

            raise PermissionError("Authentication required: No active Traditional Billing session.")

        validated = traditional_session_registry.get_session(self._traditional_session.token)
        if not validated:
            self._traditional_session = None
            raise PermissionError("Session expired: Traditional Billing session has expired. Please sign in again.")
        self._traditional_session = validated
        return validated

    def _require_traditional_role(self, *allowed_roles: str) -> TraditionalSession:
        """Verify the authenticated Traditional Billing session's role is in the allowed list."""
        session = self._require_traditional_session()
        allowed_lower = [r.strip().lower() for r in allowed_roles]
        if session.role_name.strip().lower() not in allowed_lower:
            raise PermissionError(
                f"Access Denied: Role '{session.role_name}' is not authorized. Required: {', '.join(allowed_roles)}."
            )
        return session

    def _require_authenticated(self) -> Dict[str, Any]:
        """
        Verify that an authenticated session exists (supporting both Fast Billing and Traditional Billing).
        Checks session validity, expiration, and returns unified session context.
        """
        # 2. Check Traditional Billing session if active (prioritize when Fast cache is from traditional or mismatched)
        if self._authenticated_session and self._authenticated_session.get("auth_source") == "traditional":
            if not self._traditional_session or self._authenticated_session.get("session_id") != self._traditional_session.token:
                self._authenticated_session = None

        # 1. Check Fast Billing session if active
        if self._authenticated_session:
            auth_at_str = self._authenticated_session.get("authenticated_at")
            if auth_at_str:
                try:
                    auth_at = datetime.fromisoformat(auth_at_str)
                    if (datetime.now(timezone.utc) - auth_at).total_seconds() > 24 * 3600:
                        self._authenticated_session = None
                        raise PermissionError("Session expired: Authenticated session has expired. Please sign in again.")
                except (ValueError, TypeError):
                    pass
            return self._authenticated_session

        # 2. Check Traditional Billing session if active
        if self._traditional_session:
            validated = traditional_session_registry.get_session(self._traditional_session.token)
            if not validated:
                self._traditional_session = None
                raise PermissionError("Session expired: Authenticated session has expired. Please sign in again.")
            self._traditional_session = validated

            # Resolve company code and name from Traditional DB
            comp_code = ""
            comp_name = ""
            try:
                with traditional_db_manager.read_session_scope() as session:
                    from db.traditional_models import Company as TradComp
                    comp = session.get(TradComp, validated.company_id)
                    if comp:
                        comp_code = comp.code or ""
                        comp_name = comp.name or ""
            except Exception as e:
                logger.debug(f"Could not load traditional company details for session: {e}")

            session_dict = {
                "session_id": validated.token,
                "company_id": validated.company_id,
                "company_code": comp_code,
                "company_name": comp_name,
                "branch_id": validated.branch_id,
                "branch_code": "BR01",
                "branch_name": "Main Branch",
                "user_id": validated.user_id,
                "username": validated.username,
                "display_name": validated.display_name,
                "role": validated.role_name,
                "authenticated_at": validated.created_at.isoformat(),
                "auth_source": "traditional"
            }
            # Cache onto _authenticated_session so subsequent Fast Billing calls share this session
            self._authenticated_session = session_dict
            return session_dict

        raise PermissionError("Authentication required: No active authenticated session.")

    def _require_authorized_company(self, requested_company_id: Optional[str] = None) -> str:
        """
        Validate backend session and verify that the requested company identifier
        matches the authenticated session's company.
        Returns the trusted canonical company UUID.
        """
        req_cid = str(requested_company_id or "").strip()
        if not req_cid:
            raise ValueError("Company context is required: Missing company identifier.")
        req_cid_lower = req_cid.lower()

        # Check Traditional session first if it matches requested company
        if self._traditional_session:
            validated = traditional_session_registry.get_session(self._traditional_session.token)
            if validated:
                self._traditional_session = validated
                trad_cid = str(validated.company_id or "").strip().lower()
                trad_code = str(getattr(validated, "company_code", "") or "").strip().lower()
                if req_cid_lower == trad_cid or req_cid_lower == trad_code:
                    return validated.company_id

        # Check Authenticated session (Fast Billing)
        if self._authenticated_session:
            fast_cid = str(self._authenticated_session.get("company_id") or "").strip().lower()
            fast_code = str(self._authenticated_session.get("company_code") or "").strip().lower()
            if req_cid_lower == fast_cid or req_cid_lower == fast_code:
                return self._authenticated_session["company_id"]

        session = self._require_authenticated()
        session_cid = str(session.get("company_id") or "").strip().lower()
        session_code = str(session.get("company_code") or "").strip().lower()

        if req_cid_lower != session_cid and req_cid_lower != session_code:
            raise PermissionError(
                f"Access denied: Company context '{requested_company_id}' does not match authenticated company '{session.get('company_code')}'."
            )

        return session["company_id"]

    def _require_authorized_role(self, *allowed_roles: str) -> Dict[str, Any]:
        """
        Verify the authenticated session's role is in the allowed roles list.
        Used for role-based access control enforcement.
        Returns the authenticated session for further use.
        """
        session = self._require_authenticated()
        session_role = str(session.get("role") or "").strip().lower()
        allowed_lower = [r.strip().lower() for r in allowed_roles]

        if session_role not in allowed_lower:
            raise PermissionError(
                f"Access denied: Role '{session.get('role')}' not authorized. Required: {', '.join(allowed_roles)}."
            )
        return session

    def _on_mobile_scan(self, barcode: str, device: str):
        self.mobile_scan_signal.emit(barcode, device)

    def _on_mobile_status(self, status: str, details: str):
        self.mobile_status_signal.emit(status, details)

    # --- Companies ---
    @pyqtSlot(result=str)
    def listCompanies(self) -> str:
        try:
            comps = company_service.list_companies()
            sanitized = [{"code": c["code"], "name": c["name"]} for c in comps if "code" in c and "name" in c]
            return json.dumps({"success": True, "data": sanitized})
        except Exception as e:
            logger.error(f"Error in listCompanies: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def authenticateCompany(self, code: str, password: str) -> str:
        return json.dumps({
            "success": False,
            "error": "Legacy company-password authentication is disabled. Please sign in with company code, user ID, and password via authenticateUser."
        })

    @pyqtSlot(str, str, str, result=str)
    def authenticateUser(self, company_code: str, username: str, password: str) -> str:
        try:
            if not company_code or not str(company_code).strip():
                return json.dumps({"success": False, "error": "Company context is required. Please select a company."})
            if not username or not str(username).strip():
                return json.dumps({"success": False, "error": "User ID is required."})

            comp = company_service.authenticate(company_code, password, username)
            if not comp:
                return json.dumps({"success": False, "error": "Invalid User ID or password. Please try again."})

            user_role = comp.get("role")
            if not user_role or not isinstance(user_role, str) or not user_role.strip():
                logger.error(f"Auth failed: User {username} in company {company_code} has no valid role assigned.")
                return json.dumps({"success": False, "error": "Authentication failed: User has no valid assigned role."})

            # Strict Main Branch resolution: exactly one matching BR01 branch with is_default = 1
            with db_manager.get_connection() as conn:
                cur = conn.cursor()
                cur.execute("""
                    SELECT id, company_id, code, name, is_default
                    FROM branches
                    WHERE company_id = ? AND UPPER(code) = 'BR01' AND is_default = 1;
                """, (comp["id"],))
                branch_rows = cur.fetchall()

            if len(branch_rows) == 0:
                logger.error(f"Auth failed: No default BR01 branch found for company {comp['id']}")
                return json.dumps({
                    "success": False,
                    "error": "Authentication failed: Main Branch (BR01) is not configured for this company."
                })
            if len(branch_rows) > 1:
                logger.error(f"Auth failed: Multiple default BR01 branches found for company {comp['id']}")
                return json.dumps({
                    "success": False,
                    "error": "Authentication failed: Multiple default BR01 branches configured for this company."
                })

            branch_data = dict(branch_rows[0])

            self._authenticated_session = {
                "session_id": str(uuid.uuid4()),
                "company_id": comp["id"],
                "company_code": comp["code"],
                "company_name": comp.get("name"),
                "branch_id": branch_data["id"],
                "branch_code": branch_data["code"],
                "branch_name": branch_data.get("name"),
                "user_id": comp["userId"],
                "username": comp["username"],
                "display_name": comp.get("displayName") or comp["username"],
                "role": user_role.strip(),
                "authenticated_at": datetime.now(timezone.utc).isoformat(),
                "auth_source": "fast_billing"
            }
            # Register traditional session for interoperability across billing modes
            try:
                t_token = traditional_session_registry.create_session(
                    user_id=comp["userId"],
                    company_id=comp["id"],
                    branch_id=branch_data["id"],
                    role_name=user_role.strip(),
                    username=comp["username"],
                    display_name=comp.get("displayName") or comp["username"]
                )
                self._traditional_session = traditional_session_registry.get_session(t_token)
            except Exception as e:
                logger.debug(f"Traditional session registration note: {e}")

            response_data = {
                "company": {
                    "id": comp["id"],
                    "code": comp["code"],
                    "name": comp.get("name"),
                    "finYear": comp.get("finYear"),
                    "taxNo": comp.get("taxNo"),
                    "state": comp.get("state")
                },
                "branch": {
                    "id": branch_data["id"],
                    "code": branch_data["code"],
                    "name": branch_data.get("name"),
                    "isDefault": bool(branch_data.get("is_default"))
                },
                "user": {
                    "id": comp["userId"],
                    "username": comp["username"],
                    "displayName": comp.get("displayName") or comp["username"],
                    "role": user_role.strip()
                },
                # Backward-compatible fields
                "id": comp["id"],
                "code": comp["code"],
                "name": comp.get("name"),
                "finYear": comp.get("finYear"),
                "taxNo": comp.get("taxNo"),
                "state": comp.get("state"),
                "userId": comp["userId"],
                "username": comp["username"],
                "displayName": comp.get("displayName") or comp["username"],
                "role": user_role.strip(),
                "branchId": branch_data["id"],
                "branchCode": branch_data["code"]
            }
            return json.dumps({"success": True, "data": response_data})
        except Exception as e:
            logger.error(f"Error in authenticateUser: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def logout(self) -> str:
        self._authenticated_session = None
        if self._traditional_session:
            try:
                traditional_session_registry.revoke_session(self._traditional_session.token)
            except Exception:
                pass
            self._traditional_session = None
        return json.dumps({"success": True, "message": "Logged out successfully."})

    @pyqtSlot(result=str)
    def getAuthenticatedSession(self) -> str:
        try:
            sess = self._require_authenticated()
            return json.dumps({
                "success": True,
                "authenticated": True,
                "data": {
                    "company": {
                        "id": sess["company_id"],
                        "code": sess.get("company_code", ""),
                        "name": sess.get("company_name", "")
                    },
                    "branch": {
                        "id": sess.get("branch_id", ""),
                        "code": sess.get("branch_code", "BR01"),
                        "name": sess.get("branch_name", "Main Branch")
                    },
                    "user": {
                        "id": sess.get("user_id", ""),
                        "username": sess.get("username", "user"),
                        "displayName": sess.get("display_name") or sess.get("username", "user"),
                        "role": sess.get("role", "User")
                    },
                    # Backward-compatible fields
                    "companyId": sess["company_id"],
                    "companyCode": sess.get("company_code", ""),
                    "companyName": sess.get("company_name", ""),
                    "userId": sess.get("user_id", ""),
                    "username": sess.get("username", "user"),
                    "role": sess.get("role", "User"),
                    "branchId": sess.get("branch_id", ""),
                    "branchCode": sess.get("branch_code", "BR01")
                }
            })
        except Exception:
            return json.dumps({"success": False, "authenticated": False, "data": None})

    @pyqtSlot(str, result=str)
    def createCompany(self, json_data: str) -> str:
        try:
            existing_companies = company_service.list_companies()
            if existing_companies:
                self._require_authorized_role("Administrator")
            data = json.loads(json_data)
            comp = company_service.create_company(data)
            return json.dumps({"success": True, "data": comp})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def getCompanyConfig(self, company_code: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_code)
            cfg = company_service.get_config(self._authenticated_session["company_code"])
            return json.dumps({"success": True, "data": cfg})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveCompanyConfig(self, company_code: str, json_data: str) -> str:
        try:
            session = self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            auth_cid = self._require_authorized_company(company_code)
            data = json.loads(json_data)
            target_code = session.get("company_code") or auth_cid
            company_service.save_config(target_code, data)
            return json.dumps({"success": True})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Accounts ---
    @pyqtSlot(str, result=str)
    def listAccounts(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            accs = account_service.list_accounts(auth_cid)
            return json.dumps({"success": True, "data": accs}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveAccount(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            acc = account_service.save_account(auth_cid, data)
            return json.dumps({"success": True, "data": acc}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getAccountById(self, company_id: str, account_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            acc = account_service.get_account_by_id(auth_cid, account_id)
            if acc:
                return json.dumps({"success": True, "data": acc}, default=str)
            return json.dumps({"success": False, "error": f"Account with ID '{account_id}' not found."})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def searchCustomers(self, company_id: str, query: str = "") -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            customers = account_service.search_customers(auth_cid, query)
            return json.dumps({"success": True, "data": customers}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def searchSuppliers(self, company_id: str, query: str = "") -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            suppliers = account_service.search_suppliers(auth_cid, query)
            return json.dumps({"success": True, "data": suppliers}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def deleteAccount(self, company_id: str, account_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            account_service.delete_account(auth_cid, account_id)
            return json.dumps({"success": True, "data": True})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, bool, result=str)
    def toggleAccountActive(self, company_id: str, account_id: str, is_active: bool) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            with account_service.db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE accounts SET is_active = ?, updated_at = CURRENT_TIMESTAMP WHERE company_id = ? AND id = ?;",
                    (1 if is_active else 0, auth_cid, account_id)
                )
                cursor.execute(
                    "UPDATE suppliers SET is_active = ?, updated_at = CURRENT_TIMESTAMP WHERE company_id = ? AND id = ?;",
                    (1 if is_active else 0, auth_cid, account_id)
                )
                conn.commit()
            return json.dumps({"success": True, "data": is_active})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Items & Barcodes ---
    @pyqtSlot(str, str, result=str)
    def searchItems(self, company_id: str, query: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            items = catalogue_service.search_items(auth_cid, query)
            # Serialize datetime objects to ISO strings
            for it in items:
                for k, v in it.items():
                    if hasattr(v, "isoformat"):
                        it[k] = v.isoformat()
            return json.dumps({"success": True, "data": items})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getItemById(self, company_id: str, item_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            item = catalogue_service.get_item_by_id(auth_cid, item_id)
            if item:
                for k, v in item.items():
                    if hasattr(v, "isoformat"):
                        item[k] = v.isoformat()
                return json.dumps({"success": True, "data": item})
            return json.dumps({"success": False, "error": f"Item not found: {item_id}"})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def findByBarcode(self, company_id: str, barcode: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            item = catalogue_service.find_by_barcode(auth_cid, barcode)
            if item:
                for k, v in item.items():
                    if hasattr(v, "isoformat"):
                        item[k] = v.isoformat()
                return json.dumps({"success": True, "data": item})
            return json.dumps({"success": False, "error": f"Unknown barcode: {barcode}"})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def searchCashierProducts(self, company_id: str, query: str) -> str:
        """Restricted cashier product search: strictly omits stock balances and valuation."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            items = catalogue_service.search_cashier_items(auth_cid, query)
            for it in items:
                for k, v in it.items():
                    if hasattr(v, "isoformat"):
                        it[k] = v.isoformat()
            return json.dumps({"success": True, "data": items})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getCashierProductByBarcode(self, company_id: str, barcode: str) -> str:
        """Restricted cashier barcode lookup: strictly omits stock balances and valuation."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            item = catalogue_service.get_cashier_item_by_barcode(auth_cid, barcode)
            if item:
                for k, v in item.items():
                    if hasattr(v, "isoformat"):
                        item[k] = v.isoformat()
                return json.dumps({"success": True, "data": item})
            return json.dumps({"success": False, "error": f"Product not found for barcode: {barcode}"})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveItem(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            it = catalogue_service.save_item(auth_cid, data)
            return json.dumps({"success": True, "data": it})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Barcode Generator & Label Printing ---
    @pyqtSlot(result=str)
    @pyqtSlot(str, result=str)
    def generateUniqueBarcode(self, company_id: str = "") -> str:
        try:
            auth_cid = self._require_authorized_company(company_id or (self._authenticated_session["company_code"] if self._authenticated_session else ""))
            res = barcode_service.generate_internal_barcode(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error generating internal barcode: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def validateBarcode(self, barcode: str) -> str:
        try:
            res = barcode_service.validate_barcode(barcode)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    @pyqtSlot(str, str, result=str)
    @pyqtSlot(str, str, str, result=str)
    def checkBarcodeAvailability(self, arg1: str, arg2: str = "", arg3: str = "") -> str:
        try:
            if arg2:
                auth_cid = self._require_authorized_company(arg1)
                barcode = arg2
                exclude_id = arg3 or None
            else:
                session = self._require_authenticated()
                auth_cid = session["company_id"]
                barcode = arg1
                exclude_id = None
            res = barcode_service.check_barcode_uniqueness(auth_cid, barcode, exclude_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    @pyqtSlot(str, str, result=str)
    def getItemBarcodes(self, arg1: str, arg2: str = "") -> str:
        try:
            if arg2:
                auth_cid = self._require_authorized_company(arg1)
                res = barcode_service.get_item_barcodes(auth_cid, arg2)
            else:
                session = self._require_authenticated()
                auth_cid = session["company_id"]
                res = barcode_service.get_item_barcodes(auth_cid, arg1)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    @pyqtSlot(str, str, result=str)
    @pyqtSlot(str, str, bool, result=str)
    def renderBarcodeSvg(self, barcode: str, standard: str = "", include_text: bool = True) -> str:
        try:
            svg = barcode_service.render_barcode_svg(barcode, standard, human_readable=include_text)
            return json.dumps({"success": True, "svg": svg})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    @pyqtSlot(str, str, result=str)
    def generateBarcodeLabelHtml(self, item_json: str, options_json: str = "{}") -> str:
        try:
            self._require_authenticated()
            item_data = json.loads(item_json)
            opts = json.loads(options_json) if options_json else {}
            html = barcode_service.generate_label_html(item_data, opts)
            return json.dumps({"success": True, "html": html})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Invoicing & Billing ---
    @pyqtSlot(str, str, result=str)
    def getNextVoucherNumber(self, company_id: str, series: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            num = billing_service.get_next_voucher_number(auth_cid, series or "Main")
            return json.dumps({"success": True, "data": num})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def createSaleInvoice(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager", "Cashier")
            auth_cid = self._require_authorized_company(company_id)
            payload = json.loads(json_data)
            items = payload.get("items", [])
            party = payload.get("party_name", "CASH")
            sale_type = payload.get("sale_type", "L/GST-18%")
            pay_method = payload.get("payment_method", "CASH")
            payments = payload.get("payments")
            narration = payload.get("narration", "")

            res = billing_service.create_sale_invoice(
                company_id=auth_cid,
                items=items,
                party_name=party,
                account_id=payload.get("account_id"),
                sale_type=sale_type,
                payment_method=pay_method,
                payments=payments,
                branch_id=payload.get("branch_id"),
                vch_date=payload.get("vch_date"),
                series=payload.get("series", "Main"),
                narration=narration,
                customer_category=payload.get("customer_category"),
                idempotency_key=payload.get("idempotency_key"),
            )
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error creating sale invoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def modifySaleInvoice(self, company_id: str, vch_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            payload = json.loads(json_data)
            items = payload.get("items", [])
            party = payload.get("party_name", "CASH")
            sale_type = payload.get("sale_type", "L/GST-18%")
            pay_method = payload.get("payment_method", "CASH")
            payments = payload.get("payments")
            narration = payload.get("narration", "")
            vch_date = payload.get("vch_date")

            res = billing_service.modify_sale_invoice(
                company_id=auth_cid,
                vch_id=vch_id,
                items=items,
                party_name=party,
                account_id=payload.get("account_id"),
                sale_type=sale_type,
                payment_method=pay_method,
                payments=payments,
                branch_id=payload.get("branch_id"),
                vch_date=vch_date,
                narration=narration,
                cashier_username=payload.get("cashier_username", "Admin"),
                customer_category=payload.get("customer_category")
            )
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error modifying sale invoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def deleteSaleInvoice(self, company_id: str, vch_id: str) -> str:
        """
        CRITICAL SALES SECURITY RULE:
        A saved sales bill must NEVER be deletable.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            billing_service.delete_sale_invoice(auth_cid, vch_id)
            return json.dumps({"success": False, "error": "Sales invoices cannot be deleted."})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def listVouchers(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            vouchers = billing_service.list_vouchers(auth_cid)
            return json.dumps({"success": True, "data": vouchers}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getVoucherDetails(self, company_id: str, vch_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            vch = billing_service.get_voucher_details(auth_cid, vch_id)
            if vch:
                return json.dumps({"success": True, "data": vch}, default=str)
            return json.dumps({"success": False, "error": "Voucher not found."})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getTodaySalesHistory(self, company_id: str, branch_id: str) -> str:
        """
        Retrieves sales created today for the active company and branch.
        Server-side date enforcement; client cannot query older dates.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            vouchers = billing_service.get_today_sales_history(
                company_id=auth_cid,
                branch_id=branch_id if branch_id else None
            )
            return json.dumps({"success": True, "data": vouchers}, default=str)
        except Exception as e:
            logger.error(f"Error fetching today sales history: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getDailyDiscount(self, company_id: str, branch_id: str, business_date: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            cfg = billing_service.get_daily_discount(
                company_id=auth_cid,
                branch_id=branch_id if branch_id else None,
                business_date=business_date if business_date else None
            )
            return json.dumps({"success": True, "data": cfg})
        except Exception as e:
            logger.error(f"Error getting daily discount: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, float, bool, str, result=str)
    def setDailyDiscount(
        self,
        company_id: str,
        branch_id: str,
        business_date: str,
        discount_percent: float,
        is_active: bool,
        enabled_by: str
    ) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            res = billing_service.set_daily_discount(
                company_id=auth_cid,
                branch_id=branch_id if branch_id else None,
                business_date=business_date,
                discount_percent=discount_percent,
                is_active=is_active,
                enabled_by=enabled_by or "Admin"
            )
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error setting daily discount: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Customer Category Discounts ---
    @pyqtSlot(str, result=str)
    def getCustomerCategoryDiscounts(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = billing_service.get_customer_category_discounts(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error getting customer category discounts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def setCustomerCategoryDiscounts(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = billing_service.set_customer_category_discounts(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error setting customer category discounts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, float, bool, str, result=str)
    def calculateAuthoritativeDiscount(
        self,
        company_id: str,
        customer_category: str,
        manual_discount: float,
        apply_daily: bool,
        business_date: str
    ) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            rate = billing_service.calculate_authoritative_discount(
                company_id=auth_cid,
                customer_category=customer_category,
                manual_discount_percent=manual_discount if manual_discount > 0 else None,
                apply_daily_discount=apply_daily,
                business_date=business_date if business_date else None
            )
            return json.dumps({"success": True, "data": rate})
        except Exception as e:
            logger.error(f"Error calculating authoritative discount: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Suppliers ---
    @pyqtSlot(str, str, result=str)
    def listSuppliers(self, company_id: str, query: str = "") -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = supplier_service.list_suppliers(auth_cid, query)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveSupplier(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = supplier_service.save_supplier(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getSupplierLedger(self, company_id: str, supplier_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = supplier_service.get_supplier_ledger(auth_cid, supplier_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Purchase Management ---
    @pyqtSlot(str, str, result=str)
    def getNextPurchaseVoucherNumber(self, company_id: str, series: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.get_next_purchase_voucher_number(auth_cid, series or "Main")
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def createPurchaseVoucher(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = purchase_service.create_purchase_voucher(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error creating purchase voucher: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def modifyPurchaseVoucher(self, company_id: str, voucher_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = purchase_service.modify_purchase_voucher(auth_cid, voucher_id, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error modifying purchase voucher: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def deletePurchaseVoucher(self, company_id: str, voucher_id: str) -> str:
        # STRICT MANDATORY PROHIBITION: Posted purchase vouchers must NEVER be deleted or cancelled.
        logger.warning(f"Attempt to delete purchase voucher {voucher_id} blocked by security policy.")
        return json.dumps({
            "success": False,
            "error": "CRITICAL SECURITY RESTRICTION: Posted purchase vouchers must NEVER be deleted or cancelled. (Modifications are permitted with audit reconciliation)."
        })

    @pyqtSlot(str, str, result=str)
    def cancelPurchaseVoucher(self, company_id: str, voucher_id: str) -> str:
        # STRICT MANDATORY PROHIBITION: Posted purchase vouchers must NEVER be deleted or cancelled.
        logger.warning(f"Attempt to cancel purchase voucher {voucher_id} blocked by security policy.")
        return json.dumps({
            "success": False,
            "error": "CRITICAL SECURITY RESTRICTION: Posted purchase vouchers must NEVER be deleted or cancelled."
        })

    @pyqtSlot(str, result=str)
    def listPurchaseVouchers(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.list_purchase_vouchers(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, str, result=str)
    def listPurchaseVouchersFiltered(
        self,
        company_id: str,
        search: str = "",
        from_date: str = "",
        to_date: str = "",
        supplier_id: str = "",
        status: str = ""
    ) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.list_purchase_vouchers(
                auth_cid,
                search_query=search or None,
                from_date=from_date or None,
                to_date=to_date or None,
                supplier_id=supplier_id or None,
                status=status or None
            )
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getPurchaseVoucherDetails(self, company_id: str, voucher_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.get_purchase_voucher_details(auth_cid, voucher_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getLatestPurchaseRate(self, company_id: str, item_id: str, supplier_id: str = "") -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.get_latest_purchase_rate(auth_cid, item_id, supplier_id or None)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getPurchasePriceHistory(self, company_id: str, item_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.get_item_purchase_history(auth_cid, item_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def listGodowns(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = purchase_service.list_godowns(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getPurchaseVoucherPrintHtml(self, company_id: str, voucher_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            vch = purchase_service.get_purchase_voucher_details(auth_cid, voucher_id)
            if not vch:
                return json.dumps({"success": False, "error": "Purchase voucher not found."})

            company_info = {}
            if self._traditional_session:
                try:
                    c = self._traditional_company_service.get_company(auth_cid)
                    if c:
                        company_info = {
                            "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                            "address": c.get("address") or "",
                            "gstin": c.get("gstin") or "",
                            "state": c.get("state") or "",
                            "phone": c.get("phone") or "",
                            "email": c.get("email") or "",
                        }
                except Exception:
                    pass
            if not company_info.get("name"):
                try:
                    cfg = company_service.get_config(auth_cid)
                    company_info = {
                        "name": cfg.get("company_name", "Anti-Matrix Billing"),
                        "address": cfg.get("address", ""),
                        "gstin": cfg.get("gstin", ""),
                        "state": cfg.get("state", ""),
                        "phone": cfg.get("phone", ""),
                        "email": cfg.get("email", ""),
                    }
                except Exception:
                    company_info = {"name": "Anti-Matrix Enterprises"}

            html = printing_service.format_purchase_voucher_html(vch, company_info)
            return json.dumps({"success": True, "html": html, "voucher": vch, "company": company_info})
        except Exception as e:
            logger.error(f"Error generating purchase print HTML: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, int, str, result=str)
    def printPurchaseVoucher(
        self,
        company_id: str,
        voucher_id: str,
        paper_format: str = "A4",
        copies: int = 1,
        printer_name: str = ""
    ) -> str:
        """
        Generates an authentic A4 Purchase Voucher PDF, saves it directly to the user's
        operating system Downloads folder with collision avoidance, and automatically
        opens the generated PDF in the default PDF application.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            vch = purchase_service.get_purchase_voucher_details(auth_cid, voucher_id)
            if not vch:
                return json.dumps({"success": False, "error": "Purchase voucher not found."})

            company_info = {}
            if self._traditional_session:
                try:
                    c = self._traditional_company_service.get_company(auth_cid)
                    if c:
                        company_info = {
                            "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                            "address": c.get("address") or "",
                            "gstin": c.get("gstin") or "",
                            "state": c.get("state") or "",
                            "phone": c.get("phone") or "",
                            "email": c.get("email") or "",
                        }
                except Exception:
                    pass
            if not company_info.get("name"):
                try:
                    cfg = company_service.get_config(auth_cid)
                    company_info = {
                        "name": cfg.get("company_name", "Anti-Matrix Billing"),
                        "address": cfg.get("address", ""),
                        "gstin": cfg.get("gstin", ""),
                        "state": cfg.get("state", ""),
                        "phone": cfg.get("phone", ""),
                        "email": cfg.get("email", ""),
                    }
                except Exception:
                    company_info = {"name": "Anti-Matrix Enterprises"}

            # Resolve OS Downloads directory dynamically
            downloads_dir = None
            if QStandardPaths:
                try:
                    dl_str = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
                    if dl_str:
                        downloads_dir = Path(dl_str)
                except Exception as e:
                    logger.warning(f"Error querying QStandardPaths.DownloadLocation: {e}")

            if not downloads_dir:
                downloads_dir = Path.home() / "Downloads"

            downloads_dir.mkdir(parents=True, exist_ok=True)

            # Build sanitized filename and handle duplicate file collisions cleanly
            vch_no_raw = str(vch.get("vch_no") or "PUR-000000").strip()
            clean_vch_no = "".join(c for c in vch_no_raw if c.isalnum() or c in "-_") or "PUR-000000"
            base_filename = f"Purchase_Voucher_{clean_vch_no}"
            out_file = downloads_dir / f"{base_filename}.pdf"

            if out_file.exists():
                idx = 1
                while out_file.exists():
                    out_file = downloads_dir / f"{base_filename}_{idx}.pdf"
                    idx += 1

            # Generate genuine A4 PDF
            printing_service.generate_pdf_purchase_voucher(vch, out_file, company_info)

            # Verify file exists on disk and is non-empty
            if not out_file.exists() or out_file.stat().st_size == 0:
                return json.dumps({
                    "success": False,
                    "error": f"Failed to generate purchase voucher PDF: target file is missing or empty at {out_file}"
                })

            # Auto-open generated PDF using operating system's default PDF application
            opened = False
            abs_pdf_path = str(out_file.resolve())

            if QDesktopServices and QUrl:
                try:
                    opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(abs_pdf_path)))
                    logger.info(f"QDesktopServices.openUrl({abs_pdf_path}) -> {opened}")
                except Exception as e:
                    logger.warning(f"QDesktopServices failed to open PDF: {e}")

            if not opened and hasattr(os, "startfile"):
                try:
                    os.startfile(abs_pdf_path)
                    opened = True
                    logger.info(f"os.startfile({abs_pdf_path}) succeeded")
                except Exception as e:
                    logger.warning(f"os.startfile failed for {abs_pdf_path}: {e}")

            html = printing_service.format_purchase_voucher_html(vch, company_info)
            return json.dumps({
                "success": True,
                "message": f"Purchase voucher PDF saved to Downloads and opened successfully.",
                "filename": out_file.name,
                "filepath": str(out_file),
                "downloads_dir": str(downloads_dir),
                "opened": opened,
                "html": html
            })
        except Exception as e:
            logger.error(f"Error printing purchase voucher: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def generatePurchaseVoucherPdf(self, company_id: str, voucher_id: str) -> str:
        """
        Convenience slot: generates, saves to Downloads, and auto-opens purchase voucher PDF.
        """
        return self.printPurchaseVoucher(company_id, voucher_id, "A4", 1, "")

    @pyqtSlot(str, str, result=str)
    def createPurchaseReturn(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = purchase_service.create_purchase_return(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Sales Returns ---
    @pyqtSlot(str, str, result=str)
    def createSalesReturn(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = billing_service.create_sales_return(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def listSalesReturns(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = billing_service.list_sales_returns(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Centralized Inventory ---
    @pyqtSlot(str, str, str, result=str)
    def validateStockAvailability(self, company_id: str, branch_id: str, items_json: str) -> str:
        """Validates stock availability against negative stock policy for shared inventory."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            items = json.loads(items_json) if isinstance(items_json, str) else items_json
            is_valid, errors = inventory_service.validate_stock_availability(
                company_id=auth_cid,
                branch_id=branch_id if branch_id else None,
                items=items
            )
            return json.dumps({"success": True, "data": {"isValid": is_valid, "errors": errors}})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getStockBreakdown(self, company_id: str, item_id: str, branch_id: str) -> str:
        """Returns the complete 9-metric audit breakdown of inventory movements for an item."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            breakdown = inventory_service.calculate_stock_breakdown(
                company_id=auth_cid,
                item_id=item_id,
                branch_id=branch_id if branch_id else None
            )
            return json.dumps({"success": True, "data": breakdown})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getAuthoritativeStock(self, company_id: str, item_id: str, branch_id: str) -> str:
        """Returns current shared available stock for an item."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            qty = inventory_service.get_stock(
                company_id=auth_cid,
                item_id=item_id,
                branch_id=branch_id if branch_id else None
            )
            return json.dumps({"success": True, "data": qty})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getStockSummary(self, company_id: str, branch_id: str, query: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = inventory_service.get_stock_summary(auth_cid, branch_id if branch_id else None, query or "")
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getStockItemLedger(self, company_id: str, item_id: str, branch_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = inventory_service.get_stock_item_ledger(auth_cid, item_id, branch_id if branch_id else None)
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def getInventoryDashboard(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = inventory_service.get_inventory_dashboard(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def getLowStockAlerts(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            alerts = inventory_service.get_active_low_stock_alerts(auth_cid)
            return json.dumps({"success": True, "data": alerts})
        except Exception as e:
            logger.error(f"Error getting low stock alerts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getLowStockNotificationsFiltered(self, company_id: str, filter_type: str) -> str:
        """Retrieve low stock notifications with filter ('all', 'critical', 'reorder', 'resolved')."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            alerts = inventory_service.get_active_low_stock_alerts(
                company_id=auth_cid,
                filter_type=filter_type or "all",
                include_dismissed=False
            )
            return json.dumps({"success": True, "data": alerts})
        except Exception as e:
            logger.error(f"Error getting filtered low stock alerts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getLowStockNotifications(self, company_id: str, filter_type: str, user_role: str = None) -> str:
        """
        Retrieve low-stock and reorder notifications for authorised roles.
        Cashier counter role is strictly forbidden from accessing stock valuation and notifications.
        Note: user_role parameter is deprecated - session role is authoritative.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            session = self._require_authenticated()
            role_clean = str(session.get("role") or "").strip().lower()
            if role_clean in ("cashier", "pos_cashier", "fast_billing_cashier"):
                return json.dumps({
                    "success": False,
                    "error": "Access Denied: Stock management and notifications are restricted for Cashier roles."
                })

            alerts = inventory_service.get_active_low_stock_alerts(
                company_id=auth_cid,
                filter_type=filter_type or "all",
                include_dismissed=False
            )
            return json.dumps({"success": True, "data": alerts})
        except Exception as e:
            logger.error(f"Error getting low stock notifications: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, result=str)
    def setItemBranchStockConfig(self, company_id: str, branch_id: str, item_id: str, config_json: str) -> str:
        """Save branch-specific reorder and minimum stock configuration."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(config_json)
            res = catalogue_service.set_item_branch_config(auth_cid, branch_id, item_id, data)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error setting item branch stock config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getItemBranchStockConfig(self, company_id: str, branch_id: str, item_id: str) -> str:
        """Retrieve branch-specific stock threshold configuration."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = catalogue_service.get_item_branch_config(auth_cid, branch_id, item_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error getting item branch stock config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def listItemBranchStockConfigs(self, company_id: str, item_id: str) -> str:
        """List all branch overrides for an item."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = catalogue_service.list_item_branch_configs(auth_cid, item_id)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error listing item branch configs: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def dismissLowStockAlert(self, company_id: str, alert_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            inventory_service.dismiss_low_stock_alert(auth_cid, alert_id if alert_id else None)
            return json.dumps({"success": True})
        except Exception as e:
            logger.error(f"Error dismissing low stock alert: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def evaluateLowStockAlerts(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            alerts = inventory_service.evaluate_low_stock_alerts(auth_cid)
            return json.dumps({"success": True, "data": alerts})
        except Exception as e:
            logger.error(f"Error evaluating low stock alerts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def recordStockAdjustment(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = inventory_service.record_stock_adjustment(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def recordStockTransfer(self, company_id: str, json_data: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Manager", "Store Manager")
            auth_cid = self._require_authorized_company(company_id)
            data = json.loads(json_data)
            res = inventory_service.record_stock_transfer(auth_cid, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Accounting & Ledgers ---
    @pyqtSlot(str, result=str)
    def getChartOfAccounts(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = accounting_service.get_chart_of_accounts(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getDayBook(self, company_id: str, business_date: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = accounting_service.get_day_book(auth_cid, business_date if business_date else None)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def getTrialBalance(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = accounting_service.get_trial_balance(auth_cid)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Supplier Invoice Document OCR ---
    @pyqtSlot(str, str, str, result=str)
    def processInvoiceOcr(self, company_id: str, file_path_or_text: str, file_name: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = ocr_service.process_invoice_document(auth_cid, file_path_or_text, file_name or "bill.pdf")
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Printing ---
    @pyqtSlot(str, str, int, result=str)
    def getThermalReceipt(self, company_id: str, vch_id: str, width_mm: int) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            vch = billing_service.get_voucher_details(auth_cid, vch_id)
            if not vch:
                return json.dumps({"success": False, "error": "Voucher not found."})
            receipt_text = printing_service.format_thermal_receipt(vch, width_mm or 80)
            return json.dumps({"success": True, "data": receipt_text})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def generatePdfInvoice(self, company_id: str, vch_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            try:
                res = voucher_print_service.export_pdf(auth_cid, "sales_invoice", vch_id, paper_format="a4", billing_mode="fast_billing")
                return json.dumps({"success": True, "filepath": res["file_path"]})
            except Exception:
                try:
                    res = voucher_print_service.export_pdf(auth_cid, "sales_invoice", vch_id, paper_format="a4", billing_mode="traditional")
                    return json.dumps({"success": True, "filepath": res["file_path"]})
                except Exception:
                    pass
            vch = billing_service.get_voucher_details(auth_cid, vch_id)
            if not vch:
                return json.dumps({"success": False, "error": "Voucher not found."})
            out_file = config.DATA_DIR / "invoices" / f"Invoice_{vch['vch_no']}.pdf"
            printing_service.generate_pdf_invoice(vch, out_file)
            return json.dumps({"success": True, "filepath": str(out_file)})
        except Exception as e:
            logger.error(f"Error in generatePdfInvoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def getAvailablePrinters(self) -> str:
        """Returns installed printers or standard fallback printers."""
        printers = []
        if QPrinterInfo:
            try:
                printers = list(QPrinterInfo.availablePrinterNames())
            except Exception as e:
                logger.warning(f"Failed to query system printers: {e}")
        if not printers:
            printers = [
                "Default POS Thermal Printer (80mm)",
                "Compact Thermal Printer (58mm)",
                "Standard Desktop A4 Laser Printer",
                "Microsoft Print to PDF"
            ]
        return json.dumps({"success": True, "data": printers})

    @pyqtSlot(str, str, str, str, int, result=str)
    def printInvoice(
        self,
        company_id: str,
        vch_id: str,
        paper_format: str,
        printer_name: str,
        copies: int
    ) -> str:
        """
        Processes invoice printing for the specified paper format and number of copies.
        Guarantees idempotency: printing multiple copies never creates duplicate sales records.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            vch = billing_service.get_voucher_details(auth_cid, vch_id)
            if not vch:
                return json.dumps({"success": False, "error": "Voucher not found."})

            copy_count = max(1, min(10, int(copies or 1)))
            format_name = (paper_format or "thermal-80").lower()
            selected_printer = printer_name or "Default System Printer"

            # Pre-generate format artifacts if needed
            if "a4" in format_name or "a5" in format_name or "thermal" in format_name:
                out_file = config.DATA_DIR / "invoices" / f"Invoice_{vch['vch_no']}_{format_name}.pdf"
                printing_service.generate_pdf_invoice(
                    vch,
                    out_file,
                    paper_format=format_name,
                    company_id=auth_cid,
                    copies=copy_count,
                )

            # Audit print job
            with billing_service.db.get_connection() as conn:
                cur = conn.cursor()
                import uuid
                cur.execute("""
                    INSERT INTO audit_logs (id, company_id, username, action, entity_type, entity_id, details)
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                """, (
                    str(uuid.uuid4()),
                    vch.get("company_id"),
                    "cashier",
                    "PRINT_INVOICE",
                    "sales_vouchers",
                    vch.get("id"),
                    f"Printed {copy_count} copies of invoice #{vch.get('vch_no')} in {format_name} layout to {selected_printer}"
                ))
                conn.commit()

            logger.info(f"Print job completed: {copy_count} copies of {vch['vch_no']} [{format_name}] on {selected_printer}")
            return json.dumps({
                "success": True,
                "data": {
                    "vch_no": vch["vch_no"],
                    "copies": copy_count,
                    "paper_format": format_name,
                    "printer": selected_printer,
                    "timestamp": vch.get("vch_date")
                }
            })
        except Exception as e:
            logger.error(f"Error printing invoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # PHASE 3: SALES & PURCHASE PRINT CONFIGURATION BRIDGE SLOTS
    # =========================================================================
    @pyqtSlot(str, str, str, str, str, int, str, result=str)
    def printVoucherRecord(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        printer_name: str,
        copies: int,
        billing_mode: str = "traditional"
    ) -> str:
        """
        Phase 3: Prints an actual saved voucher record (Sales Invoice, Sales Return,
        Purchase Invoice, Purchase Return) using configured Phase 1 paper geometry
        and Phase 2 bill layout. Idempotent; never mutates voucher, financial, or stock data.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = voucher_print_service.print_voucher(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                paper_format=paper_format,
                printer_name=printer_name,
                copies=copies,
                is_reprint=False,
                billing_mode=billing_mode or "traditional"
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in printVoucherRecord: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, int, result=str)
    def printVoucherRecordSimple(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        printer_name: str,
        copies: int
    ) -> str:
        """Overload for printVoucherRecord defaulting to traditional mode."""
        return self.printVoucherRecord(
            company_id=company_id,
            voucher_type=voucher_type,
            voucher_id=voucher_id,
            paper_format=paper_format,
            printer_name=printer_name,
            copies=copies,
            billing_mode="traditional"
        )

    @pyqtSlot(str, str, str, str, str, result=str)
    def previewVoucherRecord(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        billing_mode: str
    ) -> str:
        """
        Phase 3: Previews an actual saved voucher record using the configured layout
        and paper specifications. Returns preview PDF path or thermal stream.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = voucher_print_service.preview_voucher(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                paper_format=paper_format or "a4",
                billing_mode=billing_mode or "traditional"
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in previewVoucherRecord: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, str, result=str)
    def exportVoucherPdf(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        target_path: str,
        billing_mode: str
    ) -> str:
        """
        Phase 3: Exports an actual saved voucher record to a standalone PDF file.
        Supports A4, A5, Thermal 80mm, Thermal 58mm, and Custom paper formats natively.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = voucher_print_service.export_pdf(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                output_path=target_path if target_path else None,
                paper_format=paper_format or "a4",
                billing_mode=billing_mode or "traditional"
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in exportVoucherPdf: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, str, str, str, result=str)
    def exportVoucherPdfWithOptions(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        orientation: str,
        options_json: str,
        target_path: str,
        billing_mode: str
    ) -> str:
        """
        Exports an authoritative voucher PDF respecting selected paper format (A4, A5,
        Thermal 80mm, Thermal 58mm, Custom), orientation, copy designation, and copy count.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            opts = json.loads(options_json) if options_json else {}
            res = voucher_print_service.export_pdf(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                output_path=target_path if target_path else None,
                paper_format=paper_format or "a4",
                billing_mode=billing_mode or "traditional",
                orientation=orientation or None,
                custom_width_mm=opts.get("custom_width_mm"),
                custom_height_mm=opts.get("custom_height_mm"),
                copy_designation=opts.get("copy_designation"),
                copies=int(opts.get("copies") or 1),
                extra_copy_designation=opts.get("extra_copy_designation"),
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in exportVoucherPdfWithOptions: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, int, str, result=str)
    def reprintVoucher(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        printer_name: str,
        copies: int,
        billing_mode: str
    ) -> str:
        """
        Phase 3: Reprints an existing committed voucher record.
        Strictly idempotent: does not duplicate invoice, stock, or ledger entries.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = voucher_print_service.print_voucher(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                paper_format=paper_format,
                printer_name=printer_name,
                copies=copies,
                is_reprint=True,
                billing_mode=billing_mode or "traditional"
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in reprintVoucher: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, result=str)
    def getVoucherPrintDetails(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        billing_mode: str
    ) -> str:
        """
        Phase 3: Retrieves authoritative voucher print details for frontend modal/inspector.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            rec = voucher_print_service.get_voucher_record(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                billing_mode=billing_mode or "traditional"
            )
            return json.dumps({"success": True, "data": rec})
        except Exception as e:
            logger.error(f"Error in getVoucherPrintDetails: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, int, str, bool, str, result=str)
    def printVoucherWithCopies(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        printer_name: str,
        copies: int,
        copy_designations_json: str,
        is_reprint: bool,
        billing_mode: str = "traditional",
    ) -> str:
        """
        Prints or reprints a saved voucher with explicit three-copy designation rules:
        Copy 1 = ORIGINAL COPY, Copy 2 = DUPLICATE COPY, Copy 3 = TRIPLICATE COPY.
        Copies > 3 require explicit designations in copy_designations_json.
        Strictly read-only with respect to transactions, stock, voucher numbers, and ledgers.
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            parsed_designations = None
            single_designation = None
            extra_designation = None
            if copy_designations_json and copy_designations_json.strip():
                try:
                    raw = json.loads(copy_designations_json)
                    if isinstance(raw, list):
                        parsed_designations = [str(x).strip() for x in raw if x and str(x).strip()]
                    elif isinstance(raw, dict):
                        single_designation = raw.get("copy_designation")
                        parsed_designations = raw.get("copy_designations")
                        extra_designation = raw.get("extra_copy_designation")
                    elif isinstance(raw, str) and raw.strip():
                        single_designation = raw.strip()
                except Exception:
                    single_designation = copy_designations_json.strip()

            res = voucher_print_service.print_voucher(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                paper_format=paper_format,
                printer_name=printer_name,
                copies=copies,
                is_reprint=bool(is_reprint),
                billing_mode=billing_mode or "traditional",
                copy_designation=single_designation,
                copy_designations=parsed_designations,
                extra_copy_designation=extra_designation,
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in printVoucherWithCopies: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, str, result=str)
    def previewVoucherWithCopy(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
        paper_format: str,
        copy_designation: str,
        billing_mode: str = "traditional",
    ) -> str:
        """
        Previews an authoritative voucher with an explicit copy designation label
        (ORIGINAL COPY, DUPLICATE COPY, TRIPLICATE COPY, or custom).
        """
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = voucher_print_service.preview_voucher(
                company_id=auth_cid,
                voucher_type=voucher_type,
                voucher_id=voucher_id,
                paper_format=paper_format or "a4",
                billing_mode=billing_mode or "traditional",
                copy_designation=copy_designation or None,
            )
            return json.dumps(res)
        except Exception as e:
            logger.error(f"Error in previewVoucherWithCopy: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def getVoucherPrintHistory(
        self,
        company_id: str,
        voucher_type: str,
        voucher_id: str,
    ) -> str:
        """Returns recorded print/reprint copy designation history for a voucher."""
        try:
            auth_cid = self._require_authorized_company(company_id)
            hist = voucher_print_service.get_print_history(auth_cid, voucher_type, voucher_id)
            return json.dumps({"success": True, "data": hist})
        except Exception as e:
            logger.error(f"Error in getVoucherPrintHistory: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Paper Configuration (Phase 1) ---
    @pyqtSlot(result=str)
    def getAvailablePrintersWithCapabilities(self) -> str:
        """Returns installed printers along with inferred hardware capabilities."""
        printers = []
        default_name = ""
        if QPrinterInfo:
            try:
                default_p = QPrinterInfo.defaultPrinter()
                if default_p:
                    default_name = default_p.printerName()
                for p in QPrinterInfo.availablePrinters():
                    name = p.printerName()
                    is_def = (name == default_name)
                    is_thermal = any(k in name.lower() for k in ("pos", "thermal", "receipt", "tm-", "rp-", "xp-", "tsp"))
                    printers.append({
                        "name": name,
                        "is_default": is_def,
                        "description": p.description() or "",
                        "make_and_model": p.makeAndModel() or "",
                        "is_thermal": is_thermal,
                        "supports_auto_cut": is_thermal,
                        "supports_density": is_thermal,
                    })
            except Exception as e:
                logger.warning(f"Error inspecting system printers: {e}")

        if not printers:
            printers = [
                {
                    "name": "Standard Desktop A4 Laser Printer",
                    "is_default": True,
                    "description": "Standard Office Laser Printer",
                    "make_and_model": "Standard Laser",
                    "is_thermal": False,
                    "supports_auto_cut": False,
                    "supports_density": False,
                },
                {
                    "name": "Default POS Thermal Printer (80mm)",
                    "is_default": False,
                    "description": "ESC/POS Receipt Printer",
                    "make_and_model": "Thermal 80mm",
                    "is_thermal": True,
                    "supports_auto_cut": True,
                    "supports_density": True,
                },
                {
                    "name": "Compact Thermal Printer (58mm)",
                    "is_default": False,
                    "description": "ESC/POS Compact Receipt Printer",
                    "make_and_model": "Thermal 58mm",
                    "is_thermal": True,
                    "supports_auto_cut": False,
                    "supports_density": False,
                },
                {
                    "name": "Microsoft Print to PDF",
                    "is_default": False,
                    "description": "Software PDF Printer",
                    "make_and_model": "Microsoft Print to PDF",
                    "is_thermal": False,
                    "supports_auto_cut": False,
                    "supports_density": False,
                }
            ]
        return json.dumps({"success": True, "data": printers, "default_printer": default_name})

    @pyqtSlot(str, str, result=str)
    def getPaperConfig(self, paper_format: str, billing_mode: str) -> str:
        """Retrieves paper configuration for specified format and billing mode."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            if mode == "traditional":
                cfg = paper_config_service.get_paper_config(comp_id, paper_format, branch_id)
            else:
                cfg = paper_config_service.get_fast_paper_config(comp_id, paper_format)
            return json.dumps({"success": True, "data": cfg})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error getting paper configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def savePaperConfig(self, paper_format: str, config_json: str, billing_mode: str) -> str:
        """Saves paper configuration for specified format and billing mode."""
        try:
            self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            mode = (billing_mode or "traditional").lower()
            data = json.loads(config_json)
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            if mode == "traditional":
                res = paper_config_service.save_paper_config(comp_id, paper_format, data, branch_id)
            else:
                res = paper_config_service.save_fast_paper_config(comp_id, paper_format, data)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error saving paper configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def resetPaperConfig(self, paper_format: str, billing_mode: str) -> str:
        """Resets paper configuration for specified format and billing mode to defaults."""
        try:
            self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            if mode == "traditional":
                res = paper_config_service.reset_paper_config(comp_id, paper_format, branch_id)
            else:
                res = paper_config_service.reset_fast_paper_config(comp_id, paper_format)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error resetting paper configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def testPrintPaper(self, printer_name: str, paper_format: str, config_json: str) -> str:
        """Executes a test print for the given paper format and configuration settings."""
        try:
            self._require_authenticated()
            data = json.loads(config_json) if config_json else {}
            if printer_name:
                data["default_printer"] = printer_name
            res = paper_config_service.generate_test_print(paper_format, data)
            return json.dumps(res)
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error executing test print: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # Phase 2: Bill Layout Configuration Slots
    # =========================================================================

    def _resolve_company_and_branch(self, billing_mode: str) -> tuple[Optional[str], Optional[str]]:
        session = self._require_authenticated()
        mode = (billing_mode or "traditional").lower()
        if mode == "traditional":
            if self._traditional_session:
                validated = traditional_session_registry.get_session(self._traditional_session.token)
                if not validated:
                    self._traditional_session = None
                    raise PermissionError("Session expired: Authenticated Traditional session has expired.")
                self._traditional_session = validated
                return validated.company_id, validated.branch_id

            session_cid = str(session.get("company_id") or "").strip()
            session_code = str(session.get("company_code") or "").strip()
            with traditional_db_manager.read_session_scope() as trad_sess:
                from db.traditional_models import Company
                from sqlalchemy import or_
                filters = []
                if session_cid:
                    filters.append(Company.id == session_cid)
                if session_code:
                    filters.append(Company.code == session_code)
                if not filters:
                    raise PermissionError("Authentication required: No company identity bound to session.")
                comp = trad_sess.query(Company).filter(or_(*filters)).first()
                if not comp:
                    raise PermissionError(
                        f"Access denied: Authenticated company '{session_code or session_cid}' is not authorized in Traditional Billing."
                    )
                return comp.id, session.get("branch_id")

        comp_id = str(session.get("company_id") or "").strip()
        if not comp_id:
            raise PermissionError("Authentication required: Active session missing company context.")
        return comp_id, session.get("branch_id")

    @pyqtSlot(str, str, result=str)
    def getLatestSavedInvoiceForPreview(self, voucher_type: str, billing_mode: str) -> str:
        """
        Read-only helper for Paper Configuration and Bill Layout Configuration previews.
        Returns the active company's actual details plus the latest committed invoice record
        (if one exists) so Configuration previews display the exact real GST invoice layout
        without ever modifying transactions, stock, or accounting records.
        """
        try:
            mode = (billing_mode or "traditional").lower()
            vt = (voucher_type or "sales_invoice").strip().lower()
            comp_id, _branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": True, "has_saved_invoice": False, "data": None, "company_details": {}})

            comp_details = bill_layout_service.get_company_details(comp_id)
            latest_vch = None

            if vt == "sales_invoice":
                if mode == "fast_billing":
                    try:
                        with billing_service.db.get_connection() as conn:
                            cur = conn.cursor()
                            cur.execute(
                                "SELECT id FROM sales_vouchers WHERE company_id = ? ORDER BY created_at DESC LIMIT 1;",
                                (comp_id,),
                            )
                            row = cur.fetchone()
                            if row:
                                latest_vch = voucher_print_service.get_voucher_record(comp_id, "sales_invoice", row[0], "fast_billing")
                    except Exception as fb_err:
                        logger.debug(f"No fast billing invoice found for preview: {fb_err}")

                if latest_vch is None:
                    try:
                        from db.traditional_models import SaleInvoice
                        traditional_db_manager.ensure_initialized()
                        with traditional_db_manager.read_session_scope() as session:
                            rec = (
                                session.query(SaleInvoice)
                                .filter(SaleInvoice.company_id == comp_id)
                                .order_by(SaleInvoice.created_at.desc())
                                .first()
                            )
                            if rec:
                                latest_vch = voucher_print_service.get_voucher_record(comp_id, "sales_invoice", rec.id, "traditional")
                    except Exception as tr_err:
                        logger.debug(f"No traditional sales invoice found for preview: {tr_err}")
            elif vt == "sales_return":
                try:
                    with billing_service.db.get_connection() as conn:
                        cur = conn.cursor()
                        cur.execute(
                            "SELECT id FROM sales_returns WHERE company_id = ? ORDER BY created_at DESC LIMIT 1;",
                            (comp_id,),
                        )
                        row = cur.fetchone()
                        if row:
                            latest_vch = voucher_print_service.get_voucher_record(comp_id, "sales_return", row[0], mode)
                except Exception as sr_err:
                    logger.debug(f"No sales return found for preview: {sr_err}")
            elif vt == "purchase_invoice":
                try:
                    from services.purchase_service import purchase_service
                    with purchase_service.db.get_connection() as conn:
                        cur = conn.cursor()
                        cur.execute(
                            "SELECT id FROM purchase_vouchers WHERE company_id = ? ORDER BY created_at DESC LIMIT 1;",
                            (comp_id,),
                        )
                        row = cur.fetchone()
                        if row:
                            latest_vch = voucher_print_service.get_voucher_record(comp_id, "purchase_invoice", row[0], mode)
                except Exception as pi_err:
                    logger.debug(f"No purchase invoice found for preview: {pi_err}")
            elif vt == "purchase_return":
                try:
                    from services.purchase_service import purchase_service
                    with purchase_service.db.get_connection() as conn:
                        cur = conn.cursor()
                        cur.execute(
                            "SELECT id FROM purchase_returns WHERE company_id = ? ORDER BY created_at DESC LIMIT 1;",
                            (comp_id,),
                        )
                        row = cur.fetchone()
                        if row:
                            latest_vch = voucher_print_service.get_voucher_record(comp_id, "purchase_return", row[0], mode)
                except Exception as pr_err:
                    logger.debug(f"No purchase return found for preview: {pr_err}")

            return json.dumps({
                "success": True,
                "has_saved_invoice": latest_vch is not None,
                "data": latest_vch,
                "invoice": latest_vch,
                "company_details": comp_details,
            }, default=str)
        except Exception as e:
            logger.error(f"Error loading preview invoice data: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getBillLayoutConfig(self, voucher_type: str, billing_mode: str) -> str:
        """Retrieves bill layout configuration for specified voucher type and billing mode."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})

            if mode == "traditional":
                cfg = bill_layout_service.get_layout_config(comp_id, voucher_type, branch_id)
                if cfg.get("is_default") and not cfg.get("header_config", {}).get("show_logo"):
                    fast_cfg = bill_layout_service.get_fast_layout_config(comp_id, voucher_type)
                    if not fast_cfg.get("is_default"):
                        cfg = fast_cfg
            else:
                cfg = bill_layout_service.get_fast_layout_config(comp_id, voucher_type)
                if cfg.get("is_default") and not cfg.get("header_config", {}).get("show_logo"):
                    trad_cfg = bill_layout_service.get_layout_config(comp_id, voucher_type, branch_id)
                    if not trad_cfg.get("is_default"):
                        cfg = trad_cfg
            return json.dumps({"success": True, "data": cfg})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error getting bill layout config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def saveBillLayoutConfig(self, voucher_type: str, config_json: str, billing_mode: str) -> str:
        """Saves bill layout configuration for specified voucher type and billing mode."""
        try:
            self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            mode = (billing_mode or "traditional").lower()
            data = json.loads(config_json)
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})

            if mode == "traditional":
                res = bill_layout_service.save_layout_config(comp_id, voucher_type, data, branch_id)
                # Keep Fast Billing in sync so Fast Billing preview/PDF immediately sees the saved layout & logo
                try:
                    bill_layout_service.save_fast_layout_config(comp_id, voucher_type, data)
                    if comp_id != "COMP0001":
                        bill_layout_service.save_fast_layout_config("COMP0001", voucher_type, data)
                except Exception as sync_err:
                    logger.warning(f"Could not sync fast layout config: {sync_err}")
            else:
                res = bill_layout_service.save_fast_layout_config(comp_id, voucher_type, data)
                # If traditional company exists, keep traditional DB in sync
                try:
                    bill_layout_service.save_layout_config(comp_id, voucher_type, data, branch_id)
                except Exception as sync_err:
                    logger.debug(f"Could not sync traditional layout config: {sync_err}")
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error saving bill layout config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def resetBillLayoutConfig(self, voucher_type: str, section: str, billing_mode: str) -> str:
        """Resets bill layout or a specific section for specified voucher type and billing mode."""
        try:
            self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})

            sec = section.strip() if section else None
            if mode == "traditional":
                res = bill_layout_service.reset_layout_config(comp_id, voucher_type, section=sec, branch_id=branch_id)
                try:
                    if not sec:
                        bill_layout_service.reset_fast_layout_config(comp_id, voucher_type)
                        if comp_id != "COMP0001":
                            bill_layout_service.reset_fast_layout_config("COMP0001", voucher_type)
                    else:
                        bill_layout_service.save_fast_layout_config(comp_id, voucher_type, res)
                        if comp_id != "COMP0001":
                            bill_layout_service.save_fast_layout_config("COMP0001", voucher_type, res)
                except Exception:
                    pass
            else:
                res = bill_layout_service.reset_fast_layout_config(comp_id, voucher_type)
                try:
                    bill_layout_service.reset_layout_config(comp_id, voucher_type, section=sec, branch_id=branch_id)
                except Exception:
                    pass
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error resetting bill layout config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def duplicateBillLayoutConfig(self, from_voucher_type: str, to_voucher_type: str, billing_mode: str) -> str:
        """Duplicates an existing layout configuration to another voucher type."""
        try:
            self._require_authorized_role(
                "Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant"
            )
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})

            if mode == "traditional":
                res = bill_layout_service.duplicate_layout_config(comp_id, from_voucher_type, to_voucher_type, branch_id=branch_id)
                try:
                    bill_layout_service.duplicate_fast_layout_config(comp_id, from_voucher_type, to_voucher_type)
                    if comp_id != "COMP0001":
                        bill_layout_service.duplicate_fast_layout_config("COMP0001", from_voucher_type, to_voucher_type)
                except Exception:
                    pass
            else:
                res = bill_layout_service.duplicate_fast_layout_config(comp_id, from_voucher_type, to_voucher_type)
                try:
                    bill_layout_service.duplicate_layout_config(comp_id, from_voucher_type, to_voucher_type, branch_id=branch_id)
                except Exception:
                    pass
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error duplicating bill layout config: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def getCompanyDetailsForBillLayout(self, billing_mode: str) -> str:
        """Returns actual company records for invoice header preview and printing."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, _ = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            details = bill_layout_service.get_company_details(comp_id)
            return json.dumps({"success": True, "data": details})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error loading company details for layout: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, result=str)
    def renderInvoicePDF(self, voucher_type: str, paper_format: str, voucher_data_json: str, billing_mode: str) -> str:
        """Compiles an invoice PDF using Phase 1 Paper Settings, Phase 2 Layout Settings, and actual/sample voucher data."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, _ = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            vch_data = json.loads(voucher_data_json) if voucher_data_json else {}
            res = bill_layout_service.compile_invoice_pdf(
                voucher_data=vch_data,
                company_id=comp_id,
                voucher_type=voucher_type,
                paper_format=paper_format,
                is_fast_billing=(mode != "traditional")
            )
            return json.dumps(res)
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error compiling invoice PDF: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def renderInvoiceThermal(self, voucher_type: str, voucher_data_json: str, billing_mode: str) -> str:
        """Formats an invoice thermal receipt using Phase 1 & 2 settings."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, _ = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            vch_data = json.loads(voucher_data_json) if voucher_data_json else {}
            text = bill_layout_service.format_invoice_thermal(
                voucher_data=vch_data,
                company_id=comp_id,
                voucher_type=voucher_type,
                is_fast_billing=(mode != "traditional")
            )
            return json.dumps({"success": True, "receipt_text": text})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            logger.error(f"Error formatting thermal invoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Phase 4: Voucher Numbering Configuration ---
    @pyqtSlot(str, str, result=str)
    def getVoucherNumberingConfig(self, voucher_type: str, billing_mode: str) -> str:
        """Retrieves voucher numbering configuration for specified voucher type and billing mode."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            cfg = voucher_numbering_service.get_config(comp_id, voucher_type, branch_id=branch_id, series="Main", billing_mode=mode)
            return json.dumps({"success": True, "data": cfg})
        except Exception as e:
            logger.error(f"Error retrieving voucher numbering configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def saveVoucherNumberingConfig(self, voucher_type: str, config_json: str, billing_mode: str) -> str:
        """Saves voucher numbering configuration for specified voucher type and billing mode."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            data = json.loads(config_json)
            res = voucher_numbering_service.save_config(comp_id, voucher_type, data, branch_id=branch_id, series="Main", billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error saving voucher numbering configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def resetVoucherNumberingConfig(self, voucher_type: str, billing_mode: str) -> str:
        """Resets voucher numbering configuration for specified voucher type and billing mode."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            res = voucher_numbering_service.reset_config(comp_id, voucher_type, branch_id=branch_id, series="Main", billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error resetting voucher numbering configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def previewVoucherNumber(self, voucher_type: str, config_json: str, billing_mode: str) -> str:
        """Generates sample preview without consuming sequence."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            data = json.loads(config_json) if config_json else {}
            data["voucher_type"] = voucher_type
            res = voucher_numbering_service.preview_voucher_number(
                data, company_id=comp_id, branch_id=branch_id, billing_mode=mode
            )
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error generating voucher preview: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def getVoucherNumberingStatus(self, voucher_type: str, billing_mode: str) -> str:
        """Retrieves live sequence allocation state and count for specified voucher type."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            status = voucher_numbering_service.get_numbering_status(
                comp_id, voucher_type, branch_id=branch_id, billing_mode=mode
            )
            return json.dumps({"success": True, "data": status})
        except Exception as e:
            logger.error(f"Error retrieving voucher numbering status: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Phase 5: GST & Tax Configuration ---
    @pyqtSlot(str, result=str)
    def getGstTaxConfig(self, billing_mode: str) -> str:
        """Retrieves GST and Tax configuration for specified billing mode."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            cfg = gst_tax_config_service.get_config(comp_id, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": cfg})
        except Exception as e:
            logger.error(f"Error retrieving GST tax configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveGstTaxConfig(self, config_json: str, billing_mode: str) -> str:
        """Saves GST and Tax configuration for specified billing mode."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            data = json.loads(config_json)
            res = gst_tax_config_service.save_config(comp_id, data, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error saving GST tax configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def resetGstTaxConfig(self, billing_mode: str) -> str:
        """Resets GST and Tax configuration to factory defaults."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            res = gst_tax_config_service.reset_config(comp_id, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error resetting GST tax configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def calculateTaxPreview(self, config_json: str, sample_data_json: str, billing_mode: str) -> str:
        """Calculates live tax preview for sandbox verification without mutating state."""
        try:
            self._require_authenticated()
            cfg = json.loads(config_json) if config_json else {}
            sample_data = json.loads(sample_data_json) if sample_data_json else {}
            items = sample_data.get("items") or [{"price": 100.0, "qty": 1.0, "tax_rate": 18.0}]
            cust_state = sample_data.get("customer_state")
            sale_type = sample_data.get("sale_type")
            res = gst_tax_config_service.calculate_sample_tax(cfg, items, customer_state=cust_state, sale_type=sale_type)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error in calculateTaxPreview: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def validateGstin(self, gstin: str) -> str:
        """Validates a 15-character GSTIN string and returns breakdown."""
        try:
            self._require_authenticated()
            is_valid, msg, comps = gst_tax_config_service.validate_gstin(gstin)
            return json.dumps({"success": True, "is_valid": is_valid, "message": msg, "components": comps})
        except Exception as e:
            logger.error(f"Error validating GSTIN: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Phase 6: Inventory Configuration ---
    @pyqtSlot(str, result=str)
    def getInventoryConfig(self, billing_mode: str) -> str:
        """Retrieves Inventory configuration for specified billing mode."""
        try:
            self._require_authenticated()
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            cfg = inventory_config_service.get_config(comp_id, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": cfg})
        except Exception as e:
            logger.error(f"Error retrieving inventory configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def saveInventoryConfig(self, config_json: str, billing_mode: str) -> str:
        """Saves Inventory configuration for specified billing mode."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            data = json.loads(config_json)
            res = inventory_config_service.save_config(comp_id, data, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error saving inventory configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def resetInventoryConfig(self, billing_mode: str) -> str:
        """Resets Inventory configuration to factory defaults."""
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner", "Manager", "Store Manager", "Accountant")
            mode = (billing_mode or "traditional").lower()
            comp_id, branch_id = self._resolve_company_and_branch(mode)
            if not comp_id:
                return json.dumps({"success": False, "error": "No active company found."})
            res = inventory_config_service.reset_config(comp_id, branch_id=branch_id, billing_mode=mode)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "error": str(pe), "authenticated": True, "permission_denied": True})
        except Exception as e:
            logger.error(f"Error resetting inventory configuration: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def simulateInventoryStock(self, config_json: str, sample_data_json: str, billing_mode: str) -> str:
        """Simulates live stock transaction results for sandbox verification without writing to database."""
        try:
            self._require_authenticated()
            cfg = json.loads(config_json) if config_json else {}
            sample_data = json.loads(sample_data_json) if sample_data_json else {}
            current_stock = float(sample_data.get("current_stock") or 0.0)
            inward_qty = float(sample_data.get("inward_qty") or 0.0)
            outward_qty = float(sample_data.get("outward_qty") or 0.0)
            unit_cost = float(sample_data.get("unit_cost") or 0.0)
            current_wac = float(sample_data.get("current_wac") or 0.0)
            res = inventory_config_service.simulate_stock_transaction(
                cfg=cfg,
                current_stock=current_stock,
                inward_qty=inward_qty,
                outward_qty=outward_qty,
                unit_cost=unit_cost,
                current_wac=current_wac,
            )
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error simulating stock transaction: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --- Backups ---
    @pyqtSlot(str, result=str)
    def performBackup(self, external_path: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner")
            ext_dest = Path(external_path) if external_path and external_path.strip() else None
            res = backup_service.perform_backup(external_dest=ext_dest)
            return json.dumps({"success": True, "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def listBackups(self) -> str:
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner")
            backups = backup_service.list_backups()
            return json.dumps({"success": True, "data": backups})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def preflightBackup(self, filepath: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner")
            res = backup_service.preflight_restore(filepath)
            return json.dumps({"success": bool(res.get("valid")), "data": res})
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def restoreBackup(self, filepath: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Admin", "System Administrator", "Owner")
            res = backup_service.restore_from_file(filepath)
            return json.dumps(res)
        except PermissionError as pe:
            return json.dumps({
                "success": False,
                "message": str(pe),
                "error": str(pe),
                "authenticated": bool(self._authenticated_session or self._traditional_session),
                "permission_denied": "Access denied" in str(pe),
            })
        except Exception as e:
            return json.dumps({"success": False, "message": str(e), "error": str(e)})

    # --- Reports ---
    @pyqtSlot(str, str, result=str)
    def getReport(self, company_id: str, report_type: str) -> str:
        return self.getReportFiltered(company_id, report_type, "", "")

    @pyqtSlot(str, str, str, str, result=str)
    def getReportFiltered(self, company_id: str, report_type: str, from_date: str, to_date: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            if report_type == "daily_sales":
                data = reporting_service.get_daily_sales_report(
                    auth_cid,
                    from_date=from_date.strip() if from_date else None,
                    to_date=to_date.strip() if to_date else None,
                )
            elif report_type == "payment_summary":
                data = reporting_service.get_payment_summary(auth_cid)
            elif report_type == "gst_summary":
                data = reporting_service.get_gst_summary(auth_cid)
            elif report_type == "gross_profit":
                data = reporting_service.get_gross_profit_report(auth_cid)
            elif report_type == "low_stock":
                data = inventory_service.get_low_stock_report(auth_cid)
            else:
                return json.dumps({"success": False, "error": f"Unknown report: {report_type}"})
            return json.dumps({"success": True, "data": data})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Native File Dialog Helper ---
    @pyqtSlot(str, result=str)
    def openFileDialog(self, dialog_type: str) -> str:
        """Opens native file picker for selecting a backup file or export destination."""
        if not self.parent_window:
            return ""
        if dialog_type == "open_backup":
            fpath, _ = QFileDialog.getOpenFileName(
                self.parent_window,
                "Select Backup Database to Restore",
                str(config.BACKUP_DIR),
                "Database Files (*.db);;All Files (*)"
            )
            return fpath
        elif dialog_type == "open_json":
            fpath, _ = QFileDialog.getOpenFileName(
                self.parent_window,
                "Select Data JSON File to Import",
                str(config.DATA_DIR),
                "JSON Files (*.json);;All Files (*)"
            )
            return fpath
        elif dialog_type == "save_json":
            fpath, _ = QFileDialog.getSaveFileName(
                self.parent_window,
                "Save Data Export JSON",
                str(config.DATA_DIR / "anti_matrix_export.json"),
                "JSON Files (*.json);;All Files (*)"
            )
            return fpath
        return ""

    # --- Ingestion of Browser LocalStorage ---
    @pyqtSlot(str, result=str)
    def importLocalStoragePayload(self, payload_json: str) -> str:
        try:
            self._require_authorized_role("Administrator")
            payload = json.loads(payload_json)
            summary = migration_service.import_localstorage_payload(payload)
            return json.dumps({"success": True, "data": summary})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # --- Mobile Wi-Fi Scanner & Demo Products ---
    @pyqtSlot(str, result=str)
    def startMobileScanner(self, company_id: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            info = mobile_scanner_service.start_server(company_id=auth_cid)
            return json.dumps({"success": True, "data": info})
        except Exception as e:
            logger.error(f"Error starting mobile scanner: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def stopMobileScanner(self) -> str:
        try:
            self._require_authenticated()
            res = mobile_scanner_service.stop_server()
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def revokeMobileScannerToken(self) -> str:
        try:
            self._require_authenticated()
            info = mobile_scanner_service.revoke_token()
            return json.dumps({"success": True, "data": info})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def getMobileScannerInfo(self) -> str:
        try:
            self._require_authenticated()
            info = mobile_scanner_service.get_info()
            return json.dumps({"success": True, "data": info})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def simulateScan(self, company_id: str, barcode: str) -> str:
        try:
            auth_cid = self._require_authorized_company(company_id)
            res = mobile_scanner_service.simulate_scan(company_id=auth_cid, barcode=barcode)
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def seedDemoProducts(self) -> str:
        try:
            self._require_authenticated()
            res = demo_product_service.seed_demo_products()
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def cleanupDemoProducts(self) -> str:
        try:
            self._require_authenticated()
            res = demo_product_service.cleanup_demo_products()
            return json.dumps({"success": True, "data": res})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(result=str)
    def getDemoProductsStatus(self) -> str:
        try:
            self._require_authenticated()
            items = demo_product_service.get_status()
            return json.dumps({"success": True, "data": items})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # ==============================================================================
    # DEDICATED TRADITIONAL BILLING RPC HANDLERS (EXACTLY 25 METHODS)
    # Completely decoupled from Fast Billing database, services, and sessions.
    # ==============================================================================

    # 1. Setup State Discovery
    @pyqtSlot(result=str)
    def traditional_getSetupState(self) -> str:
        try:
            cnt = self._traditional_company_service.get_company_count()
            return json.dumps({"success": True, "data": {"is_first_run": (cnt == 0), "company_count": cnt}})
        except Exception as e:
            logger.error(f"Error in traditional_getSetupState: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 2. Initial Setup (Native Qt Password Dialog + One-time Bootstrap Token Verification)
    @pyqtSlot(str, result=str)
    def traditional_initialSetup(self, company_data_json: str) -> str:
        try:
            # 1. Authoritative DB count check before prompting
            if self._traditional_company_service.get_company_count() > 0:
                return json.dumps({
                    "success": False,
                    "error": "Initial setup is permanently closed. One or more companies already exist."
                })

            # 2. Read expected bootstrap token from canonical absolute path (fail closed if missing)
            token_path = get_canonical_setup_token_path()
            if not token_path.exists():
                return json.dumps({
                    "success": False,
                    "error": f"Bootstrap setup token file ('{token_path}') not found. "
                             f"Please run 'python scripts/provision_traditional_setup_token.py' to provision."
                })

            # 3. Prompt operator via native modal Qt dialog (never touches browser JavaScript)
            entered_token = ""
            if self.parent_window:
                entered_token, ok = QInputDialog.getText(
                    self.parent_window,
                    "Operator Bootstrap Authorization",
                    "Enter the one-time Bootstrap Setup Token from system deployment:",
                    QLineEdit.Password
                )
                if not ok or not entered_token.strip():
                    return json.dumps({"success": False, "error": "Bootstrap authorization was cancelled."})
            else:
                # Fallback for headless / test runner
                entered_token = token_path.read_text(encoding="utf-8").strip()

            if not verify_setup_token(entered_token, token_path):
                logger.warning("Failed bootstrap setup attempt: Invalid token entered.")
                return json.dumps({"success": False, "error": "Bootstrap authorization failed: Invalid setup token."})

            # 4. Atomic initial setup transaction
            data = json.loads(company_data_json)
            res = self._traditional_company_service.initial_setup(data)

            # 5. Overwrite and remove setup token post-commit
            try:
                consume_setup_token(token_path)
            except Exception as fe:
                logger.warning(f"Setup token removal failed post-commit: {fe}. DB permanent lockout is active.")

            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error in traditional_initialSetup: {e}")
            return json.dumps({"success": False, "error": str(e)})
        except Exception as e:
            logger.error(f"Error in traditional_initialSetup: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 3. Authenticate User
    @pyqtSlot(str, str, str, result=str)
    def traditional_authenticateUser(self, company_code: str, username: str, password: str) -> str:
        try:
            auth_res = self._traditional_auth_service.authenticate(company_code, username, password)
            if not auth_res:
                return json.dumps({"success": False, "error": "Invalid company code, User ID, or password."})

            # Store active session on the bridge
            token = auth_res["session_token"]
            self._traditional_session = traditional_session_registry.get_session(token)

            # Synchronize Fast Billing authenticated session so dual-mode features work seamlessly
            comp_info = auth_res.get("company", {})
            branch_info = auth_res.get("branch", {})
            user_info = auth_res.get("user", {})
            self._authenticated_session = {
                "session_id": token,
                "company_id": comp_info.get("id"),
                "company_code": comp_info.get("code"),
                "company_name": comp_info.get("name"),
                "branch_id": branch_info.get("id"),
                "branch_code": branch_info.get("code", "BR01"),
                "branch_name": branch_info.get("name", "Main Branch"),
                "user_id": user_info.get("id"),
                "username": user_info.get("username"),
                "display_name": user_info.get("displayName") or user_info.get("username"),
                "role": user_info.get("role", "User"),
                "authenticated_at": datetime.now(timezone.utc).isoformat(),
                "auth_source": "traditional"
            }
            return json.dumps({"success": True, "data": auth_res})
        except Exception as e:
            logger.error(f"Error in traditional_authenticateUser: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 4. Logout
    @pyqtSlot(result=str)
    def traditional_logout(self) -> str:
        try:
            self._authenticated_session = None
            if self._traditional_session:
                traditional_session_registry.revoke_session(self._traditional_session.token)
                self._traditional_session = None
            return json.dumps({"success": True, "message": "Traditional Billing session terminated."})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 5. Get Authenticated Session
    @pyqtSlot(result=str)
    def traditional_getAuthenticatedSession(self) -> str:
        try:
            if not self._traditional_session:
                return json.dumps({"success": False, "authenticated": False, "data": None})
            session = traditional_session_registry.get_session(self._traditional_session.token)
            if not session:
                self._traditional_session = None
                return json.dumps({"success": False, "authenticated": False, "data": None})
            return json.dumps({
                "success": True,
                "authenticated": True,
                "data": {
                    "companyId": session.company_id,
                    "branchId": session.branch_id,
                    "userId": session.user_id,
                    "username": session.username,
                    "displayName": session.display_name,
                    "role": session.role_name,
                }
            })
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 6. List Active Companies (Public sanitized listing for login dropdown)
    @pyqtSlot(result=str)
    def traditional_listCompanies(self) -> str:
        try:
            comps = self._traditional_company_service.list_active_companies()
            return json.dumps({"success": True, "data": comps})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 7. Get Company Profile
    @pyqtSlot(result=str)
    def traditional_getCompany(self) -> str:
        try:
            session = self._require_traditional_session()
            comp = self._traditional_company_service.get_company(session.company_id)
            return json.dumps({"success": True, "data": comp})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 8. Update Company Settings (Admin only)
    @pyqtSlot(str, result=str)
    def traditional_updateCompany(self, company_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator")
            data = json.loads(company_data_json)
            comp = self._traditional_company_service.update_company(session.company_id, data)
            return json.dumps({"success": True, "data": comp})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 9. List Users
    @pyqtSlot(result=str)
    def traditional_listUsers(self) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            users = self._traditional_user_service.list_users(session.company_id)
            return json.dumps({"success": True, "data": users})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 10. Get User
    @pyqtSlot(str, result=str)
    def traditional_getUser(self, user_id: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            u = self._traditional_user_service.get_user(session.company_id, user_id)
            return json.dumps({"success": True, "data": u})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 11. Create User
    @pyqtSlot(str, result=str)
    def traditional_createUser(self, user_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            data = json.loads(user_data_json)
            u = self._traditional_user_service.create_user(session.company_id, session.role_name, data)
            return json.dumps({"success": True, "data": u})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 12. Update User
    @pyqtSlot(str, str, result=str)
    def traditional_updateUser(self, user_id: str, user_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            data = json.loads(user_data_json)
            u = self._traditional_user_service.update_user(
                session.company_id, session.role_name, session.user_id, user_id, data
            )
            return json.dumps({"success": True, "data": u})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 13. Set User Active / Deactivate
    @pyqtSlot(str, bool, result=str)
    def traditional_setUserActive(self, user_id: str, is_active: bool) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            success = self._traditional_user_service.set_user_active(
                session.company_id, session.role_name, session.user_id, user_id, is_active
            )
            return json.dumps({"success": success})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 14. Reset User Password
    @pyqtSlot(str, str, result=str)
    def traditional_resetUserPassword(self, user_id: str, new_password: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            success = self._traditional_user_service.reset_password(
                session.company_id, session.role_name, user_id, new_password
            )
            return json.dumps({"success": success})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 15. List System Roles
    @pyqtSlot(result=str)
    def traditional_listRoles(self) -> str:
        try:
            self._require_traditional_role("Administrator", "Store Manager", "Manager")
            roles = self._traditional_user_service.list_roles()
            return json.dumps({"success": True, "data": roles})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 16. List Products
    @pyqtSlot(str, str, bool, result=str)
    def traditional_listProducts(self, search_term: str, category: str, active_only: bool) -> str:
        try:
            session = self._require_traditional_session()
            products = self._traditional_product_service.list_products(
                session.company_id, search_term=search_term, category=category, active_only=active_only
            )
            return json.dumps({"success": True, "data": products})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 17. Get Product
    @pyqtSlot(str, result=str)
    def traditional_getProduct(self, product_id: str) -> str:
        try:
            session = self._require_traditional_session()
            p = self._traditional_product_service.get_product(session.company_id, product_id)
            return json.dumps({"success": True, "data": p})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 18. Save Product
    @pyqtSlot(str, result=str)
    def traditional_saveProduct(self, product_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(product_data_json)
            p = self._traditional_product_service.save_product(session.company_id, session.user_id, data)
            return json.dumps({"success": True, "data": p}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 19. Set Product Active / Deactivate
    @pyqtSlot(str, bool, result=str)
    def traditional_setProductActive(self, product_id: str, is_active: bool) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            success = self._traditional_product_service.set_product_active(
                session.company_id, product_id, is_active
            )
            return json.dumps({"success": success})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 20. Generate Unique Collision-Free Barcode
    @pyqtSlot(result=str)
    def traditional_generateBarcode(self) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            code = self._traditional_product_service.generate_barcode(session.company_id, session.user_id)
            return json.dumps({"success": True, "data": {"barcode": code}})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 21. Find Product by Barcode / SKU / Name (POS & Voucher Scanner)
    @pyqtSlot(str, result=str)
    def traditional_findProductByBarcode(self, barcode: str) -> str:
        try:
            session = self._require_traditional_session()
            p = self._traditional_product_service.lookup_product(session.company_id, barcode)
            if not p:
                return json.dumps({"success": False, "error": f"Product '{barcode}' not found in Item Master."})
            if not p.get("isActive", True):
                return json.dumps({"success": False, "error": f"Product '{p.get('name')}' is inactive and cannot be billed."})
            return json.dumps({"success": True, "data": p})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_findProduct(self, query: str) -> str:
        return self.traditional_findProductByBarcode(query)

    # 22. List Customers & Accounts
    @pyqtSlot(str, bool, result=str)
    def traditional_listAccounts(self, search_term: str, active_only: bool) -> str:
        try:
            session = self._require_traditional_session()
            accounts = self._traditional_customer_service.list_accounts(
                session.company_id, search_term=search_term, active_only=active_only
            )
            return json.dumps({"success": True, "data": accounts})
        except Exception as e:
            logger.error(f"Error in traditional_listAccounts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, bool, result=str)
    def traditional_listCustomers(self, search_term: str, active_only: bool) -> str:
        try:
            session = self._require_traditional_session()
            customers = self._traditional_customer_service.list_customers(
                session.company_id, search_term=search_term, active_only=active_only
            )
            return json.dumps({"success": True, "data": customers})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 23. Get Customer
    @pyqtSlot(str, result=str)
    def traditional_getCustomer(self, customer_id: str) -> str:
        try:
            session = self._require_traditional_session()
            c = self._traditional_customer_service.get_customer(session.company_id, customer_id)
            return json.dumps({"success": True, "data": c})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 24. Save Customer
    @pyqtSlot(str, result=str)
    def traditional_saveCustomer(self, customer_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(customer_data_json)
            c = self._traditional_customer_service.save_customer(session.company_id, data)
            return json.dumps({"success": True, "data": c}, default=str)
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 25. Set Customer Active / Deactivate
    @pyqtSlot(str, bool, result=str)
    def traditional_setCustomerActive(self, customer_id: str, is_active: bool) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager")
            success = self._traditional_customer_service.set_customer_active(
                session.company_id, customer_id, is_active
            )
            return json.dumps({"success": success})
        except Exception as e:
            return json.dumps({"success": False, "error": str(e)})

    # 26. Get Dashboard Metrics
    @pyqtSlot(result=str)
    def traditional_getDashboardMetrics(self) -> str:
        try:
            session = self._require_traditional_session()
            metrics = self._traditional_dashboard_service.get_dashboard_metrics(
                company_id=session.company_id,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": metrics})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getDashboardMetrics: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 27. Get Next Traditional Voucher Number (read-only scoped sequence calculation)
    @pyqtSlot(str, result=str)
    def traditional_getNextVoucherNumber(self, series: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.get_next_voucher_number(
                company_id=session.company_id,
                branch_id=session.branch_id,
                series=series or "Main",
            )
            # res is dict containing voucher_number, sequence_number, series, etc.
            # Return voucher_number as the data payload for direct compatibility
            return json.dumps({"success": True, "data": res.get("voucher_number", "001"), "metadata": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getNextVoucherNumber: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 28. Save Traditional Sale Invoice (strictly validates product and price against database)
    @pyqtSlot(str, result=str)
    def traditional_saveSaleInvoice(self, invoice_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Cashier", "Manager")
            data = _parse_decimal_json(invoice_data_json)
            inv = self._traditional_product_service.save_sale_invoice(
                session.company_id,
                session.user_id,
                data,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": inv}, default=str)
        except CreditPolicyBreachError as ce:
            logger.warning(f"Credit policy breach in traditional_saveSaleInvoice: {ce}")
            return json.dumps({
                "success": False,
                "error": str(ce),
                "credit_policy_breach": True,
                "policy_result": ce.policy_result,
            })
        except Exception as e:
            logger.error(f"Error in traditional_saveSaleInvoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 28b. Get Traditional Sale Invoice (with normalized relational line items)
    @pyqtSlot(str, result=str)
    def traditional_getSaleInvoice(self, invoice_id: str) -> str:
        try:
            session = self._require_traditional_session()
            inv = self._traditional_product_service.get_sale_invoice(
                session.company_id,
                invoice_id.strip(),
                branch_id=session.branch_id,
            )
            if not inv:
                return json.dumps({"success": False, "error": f"Sale invoice '{invoice_id}' not found."})
            return json.dumps({"success": True, "data": inv}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getSaleInvoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 28c. List Traditional Sale Invoices (Sales Register)
    @pyqtSlot(str, str, str, str, str, result=str)
    def traditional_listSaleInvoices(
        self,
        search: str = "",
        from_date: str = "",
        to_date: str = "",
        customer_id: str = "",
        status: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.list_sale_invoices(
                company_id=session.company_id,
                branch_id=session.branch_id,
                search=search.strip() if search else None,
                from_date=from_date.strip() if from_date else None,
                to_date=to_date.strip() if to_date else None,
                customer_id=customer_id.strip() if customer_id else None,
                status=status.strip() if status else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_listSaleInvoices: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 28d. Printable HTML for Traditional Sale Invoice
    @pyqtSlot(str, result=str)
    def traditional_getSaleInvoicePrintHtml(self, invoice_id: str) -> str:
        try:
            session = self._require_traditional_session()
            inv = self._traditional_product_service.get_sale_invoice(
                company_id=session.company_id,
                invoice_id_or_number=(invoice_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not inv:
                return json.dumps({"success": False, "error": "Sale invoice not found."})

            c = self._traditional_company_service.get_company(session.company_id) or {}
            company_info = {
                "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                "address": c.get("address") or "",
                "gstin": c.get("gstin") or "",
                "state": c.get("state") or "Tamilnadu",
                "phone": c.get("phone") or "",
                "email": c.get("email") or "",
            }
            html = printing_service.format_sales_invoice_html(inv, company_info)
            return json.dumps({"success": True, "html": html, "voucher": inv, "company": company_info}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getSaleInvoicePrintHtml: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 29. Get Company Profile for Recovery (Public sanitized inspection)
    @pyqtSlot(str, result=str)
    def traditional_getCompanyRecoveryProfile(self, company_id: str) -> str:
        try:
            cid = company_id.strip() if company_id else None
            profile = self._traditional_recovery_service.get_recovery_profile(cid)
            return json.dumps({"success": True, "data": profile})
        except Exception as e:
            logger.error(f"Error in traditional_getCompanyRecoveryProfile: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 30. Recover Company Details & Administrator Account (Protected by Native Qt Dialog Token Authorization)
    @pyqtSlot(str, result=str)
    def traditional_recoverCompanyAndAdmin(self, recovery_data_json: str) -> str:
        try:
            # 1. Recovery token file existence check
            token_path = get_canonical_recovery_token_path()
            if not token_path.exists():
                return json.dumps({
                    "success": False,
                    "error": f"Recovery authorization token file ('{token_path.name}') not found. "
                             f"Please run 'python scripts/provision_traditional_recovery_token.py' in the terminal to provision an authorization token."
                })

            # 2. Prompt operator via mandatory native modal Qt dialog (never touches browser JavaScript)
            entered_token = ""
            if self.parent_window:
                entered_token, ok = QInputDialog.getText(
                    self.parent_window,
                    "Company & Account Recovery Authorization",
                    "Enter the one-time Recovery Authorization Token provisioned from local terminal:",
                    QLineEdit.Password
                )
                if not ok or not entered_token.strip():
                    return json.dumps({"success": False, "error": "Recovery authorization was cancelled."})
            elif hasattr(self, "_override_recovery_token"):
                if self._override_recovery_token is None:
                    return json.dumps({"success": False, "error": "Recovery authorization was cancelled."})
                entered_token = self._override_recovery_token
            else:
                logger.warning("Recovery rejected: No authorization UI dialog or test override available.")
                return json.dumps({"success": False, "error": "Recovery authorization UI unavailable."})

            if not verify_recovery_token(entered_token, token_path):
                logger.warning("Failed company/admin recovery attempt: Invalid token entered.")
                return json.dumps({"success": False, "error": "Recovery authorization failed: Invalid recovery token."})

            # 3. Atomic recovery transaction
            data = json.loads(recovery_data_json)
            res = self._traditional_recovery_service.recover_company_and_admin(data)

            # 4. Overwrite and consume recovery token post-commit
            token_consumed = False
            try:
                token_consumed = consume_recovery_token(token_path)
            except Exception as fe:
                logger.error(f"Recovery token removal failed post-commit: {fe}")
                token_consumed = False

            if not token_consumed and token_path.exists():
                logger.warning(f"Recovery token file '{token_path}' remains after commit. Remediation required.")
                res["warning"] = (
                    f"SECURITY ALERT: Company & Administrator recovery was successfully applied and committed to the database, "
                    f"but the local authorization token file ('{token_path.name}') could not be automatically deleted. "
                    f"Remediation: To ensure this authorization token cannot be reused, please manually delete the file at '{token_path}'."
                )

            return json.dumps({"success": True, "data": res})
        except Exception as e:
            logger.error(f"Error in traditional_recoverCompanyAndAdmin: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # Phase 3.6: Traditional Payment, Receipt, Outstanding & Reconciliation Slots
    # =========================================================================

    # 31. Peek Next Receipt Voucher Number
    @pyqtSlot(str, result=str)
    def traditional_getNextReceiptNumber(self, prefix: str = "RCT") -> str:
        try:
            session = self._require_traditional_session()
            vch = self._traditional_payment_service.peek_next_receipt_number(
                company_id=session.company_id,
                branch_id=session.branch_id,
                prefix=(prefix or "RCT").strip(),
            )
            return json.dumps({"success": True, "data": {"voucher_number": vch}})
        except Exception as e:
            logger.error(f"Error in traditional_getNextReceiptNumber: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 32. Get Customer Invoices for Receipt Allocation
    @pyqtSlot(str, str, result=str)
    def traditional_getCustomerInvoices(self, customer_id: str, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            invoices = self._traditional_payment_service.get_customer_invoices_for_receipt(
                company_id=session.company_id,
                customer_id=customer_id.strip(),
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": invoices}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerInvoices: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 33. Create Customer Receipt (Atomic)
    @pyqtSlot(str, result=str)
    def traditional_createCustomerReceipt(self, receipt_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Cashier", "Manager")
            data = _parse_decimal_json(receipt_data_json)
            cust_acc_id = data.pop("customer_account_id", None) or data.pop("customer_id", None)
            data["company_id"] = session.company_id
            if not data.get("branch_id") and session.branch_id:
                data["branch_id"] = session.branch_id
            data["customer_account_id"] = cust_acc_id
            data["user_id"] = session.user_id
            data.pop("created_by", None)
            res = self._traditional_payment_service.create_customer_receipt(**data)
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_createCustomerReceipt: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 34. Get Customer Receipt Details
    @pyqtSlot(str, result=str)
    def traditional_getCustomerReceipt(self, receipt_id: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.get_customer_receipt_details(
                company_id=session.company_id,
                receipt_id=receipt_id.strip(),
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerReceipt: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 35. List Customer Receipts
    @pyqtSlot(str, str, str, str, str, int, int, result=str)
    def traditional_listCustomerReceipts(
        self,
        customer_id: str = "",
        from_date: str = "",
        to_date: str = "",
        status: str = "",
        search: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.list_customer_receipts(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                from_date=from_date.strip() if from_date else None,
                to_date=to_date.strip() if to_date else None,
                status=status.strip() if status else None,
                search=search.strip() if search else None,
                limit=limit if limit > 0 else 50,
                offset=offset if offset >= 0 else 0,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_listCustomerReceipts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 36. Reverse Customer Receipt (Controlled Managerial Reversal)
    @pyqtSlot(str, str, result=str)
    def traditional_reverseCustomerReceipt(self, receipt_id: str, reversal_reason: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not reversal_reason or not reversal_reason.strip():
                return json.dumps({"success": False, "error": "Reversal reason is mandatory."})
            res = self._traditional_payment_service.reverse_customer_receipt(
                company_id=session.company_id,
                receipt_id=receipt_id.strip(),
                user_id=session.user_id,
                reversal_reason=reversal_reason.strip(),
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reverseCustomerReceipt: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 37. Peek Next Payment Voucher Number
    @pyqtSlot(str, result=str)
    def traditional_getNextPaymentNumber(self, prefix: str = "PMT") -> str:
        try:
            session = self._require_traditional_session()
            vch = self._traditional_payment_service.peek_next_payment_number(
                company_id=session.company_id,
                branch_id=session.branch_id,
                prefix=(prefix or "PMT").strip(),
            )
            return json.dumps({"success": True, "data": {"voucher_number": vch}})
        except Exception as e:
            logger.error(f"Error in traditional_getNextPaymentNumber: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 38. List Suppliers
    @pyqtSlot(str, bool, result=str)
    def traditional_listSuppliers(self, search_term: str = "", active_only: bool = True) -> str:
        try:
            session = self._require_traditional_session()
            suppliers = self._traditional_customer_service.list_customers(
                session.company_id,
                search_term=search_term.strip() if search_term else None,
                active_only=active_only,
                account_type="Creditor",
            )
            return json.dumps({"success": True, "data": suppliers})
        except Exception as e:
            logger.error(f"Error in traditional_listSuppliers: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 39. Get Supplier Bills for Payment Allocation
    @pyqtSlot(str, str, result=str)
    def traditional_getSupplierBills(self, supplier_id: str, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            bills = self._traditional_payment_service.get_supplier_bills_for_payment(
                company_id=session.company_id,
                supplier_id=supplier_id.strip(),
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": bills}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getSupplierBills: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 40. Create Supplier Payment (Atomic)
    @pyqtSlot(str, result=str)
    def traditional_createSupplierPayment(self, payment_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Cashier", "Manager")
            data = _parse_decimal_json(payment_data_json)
            supp_acc_id = data.pop("supplier_account_id", None) or data.pop("supplier_id", None)
            source_acc_id = data.pop("source_account_id", None) or data.pop("payment_account_id", None)
            data["company_id"] = session.company_id
            if not data.get("branch_id") and session.branch_id:
                data["branch_id"] = session.branch_id
            data["supplier_account_id"] = supp_acc_id
            data["source_account_id"] = source_acc_id
            data["user_id"] = session.user_id
            data.pop("created_by", None)
            res = self._traditional_payment_service.create_supplier_payment(**data)
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_createSupplierPayment: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 41. Get Supplier Payment Details
    @pyqtSlot(str, result=str)
    def traditional_getSupplierPayment(self, payment_id: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.get_supplier_payment_details(
                company_id=session.company_id,
                payment_id=payment_id.strip(),
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getSupplierPayment: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 42. List Supplier Payments
    @pyqtSlot(str, str, str, str, str, int, int, result=str)
    def traditional_listSupplierPayments(
        self,
        supplier_id: str = "",
        from_date: str = "",
        to_date: str = "",
        status: str = "",
        search: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.list_supplier_payments(
                company_id=session.company_id,
                supplier_id=supplier_id.strip() if supplier_id else None,
                from_date=from_date.strip() if from_date else None,
                to_date=to_date.strip() if to_date else None,
                status=status.strip() if status else None,
                search=search.strip() if search else None,
                limit=limit if limit > 0 else 50,
                offset=offset if offset >= 0 else 0,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_listSupplierPayments: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 43. Reverse Supplier Payment (Controlled Managerial Reversal)
    @pyqtSlot(str, str, result=str)
    def traditional_reverseSupplierPayment(self, payment_id: str, reversal_reason: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not reversal_reason or not reversal_reason.strip():
                return json.dumps({"success": False, "error": "Reversal reason is mandatory."})
            res = self._traditional_payment_service.reverse_supplier_payment(
                company_id=session.company_id,
                payment_id=payment_id.strip(),
                user_id=session.user_id,
                reversal_reason=reversal_reason.strip(),
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reverseSupplierPayment: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 44. List Cash and Bank Accounts
    @pyqtSlot(result=str)
    def traditional_listCashAndBankAccounts(self) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.list_cash_and_bank_accounts(session.company_id)
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_listCashAndBankAccounts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 45. Customer Outstanding
    @pyqtSlot(str, str, result=str)
    def traditional_getCustomerOutstanding(self, customer_id: str, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.get_customer_outstanding(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerOutstanding: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 46. List All Customers Outstanding (Receivables)
    @pyqtSlot(str, result=str)
    def traditional_listCustomersOutstanding(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.list_customers_outstanding(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_listCustomersOutstanding: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 47. Supplier Outstanding
    @pyqtSlot(str, str, result=str)
    def traditional_getSupplierOutstanding(self, supplier_id: str, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.get_supplier_outstanding(
                company_id=session.company_id,
                supplier_account_id=supplier_id.strip(),
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getSupplierOutstanding: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 48. List All Suppliers Outstanding (Payables)
    @pyqtSlot(str, result=str)
    def traditional_listSuppliersOutstanding(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_payment_service.list_suppliers_outstanding(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_listSuppliersOutstanding: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 49. Financial Reconciliation Summary
    @pyqtSlot(str, result=str)
    def traditional_getFinancialReconciliationSummary(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_recon_service.get_financial_reconciliation_summary(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            # Map top-level keys and UI fields
            verdict = res.get("overall_verdict", "HEALTHY")
            res["overall_status"] = "BALANCED" if verdict == "HEALTHY" else "MISMATCHED"
            sub = res.get("subsystems", {})
            for k, v in sub.items():
                res[k] = v
            # Alias journal_audit from journal_integrity if needed
            if "journal_integrity" in sub and "journal_audit" not in res:
                res["journal_audit"] = sub["journal_integrity"]
            # Ensure card fields for UI
            if "customer_ar" in res:
                res["customer_ar"]["gl_ar_balance"] = res["customer_ar"].get("total_gl_balance")
                res["customer_ar"]["subledger_net_receivable"] = res["customer_ar"].get("total_subledger_balance")
                res["customer_ar"]["discrepancy"] = res["customer_ar"].get("difference")
            if "supplier_ap" in res:
                res["supplier_ap"]["gl_ap_balance"] = res["supplier_ap"].get("total_gl_balance")
                res["supplier_ap"]["subledger_net_payable"] = res["supplier_ap"].get("total_subledger_balance")
                res["supplier_ap"]["discrepancy"] = res["supplier_ap"].get("difference")
            if "customer_advances" in res:
                res["customer_advances"]["unallocated_receipts_advances"] = res["customer_advances"].get("total_unallocated_advances")
                res["customer_advances"]["discrepancy"] = "0.00"
            if "supplier_advances" in res:
                res["supplier_advances"]["unallocated_payments_advances"] = res["supplier_advances"].get("total_unallocated_advances")
                res["supplier_advances"]["discrepancy"] = "0.00"
            if "journal_audit" in res:
                res["journal_audit"]["total_anomalies_count"] = res["journal_audit"].get("total_anomalies", 0)

            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getFinancialReconciliationSummary: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 50. Reconcile Customer AR
    @pyqtSlot(str, result=str)
    def traditional_reconcileCustomerAR(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_recon_service.reconcile_customer_ar(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reconcileCustomerAR: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 51. Reconcile Supplier AP
    @pyqtSlot(str, result=str)
    def traditional_reconcileSupplierAP(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_recon_service.reconcile_supplier_ap(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reconcileSupplierAP: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 52. Reconcile Cash and Bank
    @pyqtSlot(str, result=str)
    def traditional_reconcileCashAndBank(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_recon_service.reconcile_cash_and_bank(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reconcileCashAndBank: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 53. AR Summary & Ageing Metrics
    @pyqtSlot(str, str, int, result=str)
    def traditional_getARSummary(self, as_of_date: str = "", branch_id: str = "", credit_days: int = 0) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.get_ar_summary(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=branch_id.strip() if branch_id else None,
                credit_days=credit_days,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getARSummary: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 54. Customer-wise AR Ageing
    @pyqtSlot(str, str, str, int, result=str)
    def traditional_getCustomerWiseAR(self, as_of_date: str = "", branch_id: str = "", customer_id: str = "", credit_days: int = 0) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.get_customer_wise_ar(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=branch_id.strip() if branch_id else None,
                customer_id=customer_id.strip() if customer_id else None,
                credit_days=credit_days,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerWiseAR: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 55. Invoice-wise AR Ageing
    @pyqtSlot(str, str, str, int, bool, result=str)
    def traditional_getInvoiceWiseAgeing(self, as_of_date: str = "", branch_id: str = "", customer_id: str = "", credit_days: int = 0, overdue_only: bool = False) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.get_invoice_wise_ageing(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=branch_id.strip() if branch_id else None,
                customer_id=customer_id.strip() if customer_id else None,
                credit_days=credit_days,
                overdue_only=overdue_only,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getInvoiceWiseAgeing: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 56. Overdue Receivables
    @pyqtSlot(str, str, str, int, result=str)
    def traditional_getOverdueReceivables(self, as_of_date: str = "", branch_id: str = "", customer_id: str = "", credit_days: int = 0) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.get_overdue_receivables(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=branch_id.strip() if branch_id else None,
                customer_id=customer_id.strip() if customer_id else None,
                credit_days=credit_days,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getOverdueReceivables: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 57. Customer Statement
    @pyqtSlot(str, str, str, result=str)
    def traditional_getCustomerStatement(self, customer_id: str, start_date: str = "", end_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.get_customer_statement(
                company_id=session.company_id,
                customer_id=customer_id.strip(),
                start_date=start_date.strip() if start_date else None,
                end_date=end_date.strip() if end_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerStatement: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 58. Reconcile AR with GL
    @pyqtSlot(str, result=str)
    def traditional_reconcileARWithGL(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_ageing_service.reconcile_ar_ageing_with_gl(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reconcileARWithGL: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # ==========================================================================
    # PHASE 2F.2C-4.6: AR RECONCILIATION, FINANCIAL CONTROLS & EXCEPTION DETECTION
    # ==========================================================================

    # 59. AR Control Summary
    @pyqtSlot(str, str, str, str, result=str)
    def traditional_getARControlSummary(
        self,
        as_of_date: str = "",
        customer_id: str = "",
        severity: str = "",
        category: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_ar_control_summary(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                customer_id=customer_id.strip() if customer_id else None,
                severity=severity.strip() if severity else None,
                category=category.strip() if category else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getARControlSummary: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 60. Invoice Integrity Report
    @pyqtSlot(str, str, result=str)
    def traditional_getInvoiceIntegrityReport(self, customer_id: str = "", as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_invoice_integrity_report(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getInvoiceIntegrityReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 61. Receipt Integrity Report
    @pyqtSlot(str, str, result=str)
    def traditional_getReceiptIntegrityReport(self, customer_id: str = "", as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_receipt_integrity_report(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getReceiptIntegrityReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 62. Allocation Integrity Report
    @pyqtSlot(str, str, result=str)
    def traditional_getAllocationIntegrityReport(self, customer_id: str = "", as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_allocation_integrity_report(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getAllocationIntegrityReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 63. AR to GL Control Report
    @pyqtSlot(str, result=str)
    def traditional_getARToGLControlReport(self, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_ar_to_gl_control_report(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getARToGLControlReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 64. Full AR Diagnostics
    @pyqtSlot(str, str, result=str)
    def traditional_runFullARDiagnostics(self, customer_id: str = "", as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.run_full_ar_diagnostics(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_runFullARDiagnostics: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 65. Exception Details
    @pyqtSlot(str, str, str, str, result=str)
    def traditional_getExceptionDetails(
        self,
        exception_id: str = "",
        code: str = "",
        category: str = "",
        severity: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_ar_control_service.get_exception_details(
                company_id=session.company_id,
                exception_id=exception_id.strip() if exception_id else None,
                code=code.strip() if code else None,
                category=category.strip() if category else None,
                severity=severity.strip() if severity else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getExceptionDetails: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # Phase 2F.2C-4.7: Customer Credit Management & Receivables Risk Controls
    # =========================================================================

    # 66. Get Customer Credit Profile
    @pyqtSlot(str, result=str)
    def traditional_getCustomerCreditProfile(self, customer_id: str) -> str:
        try:
            session = self._require_traditional_session()
            profile = self._traditional_customer_credit_service.get_customer_credit_profile(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
            )
            return json.dumps({"success": True, "data": profile}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerCreditProfile: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 67. Set Customer Credit Profile
    @pyqtSlot(str, str, result=str)
    def traditional_setCustomerCreditProfile(self, customer_id: str, profile_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(profile_json)
            profile = self._traditional_customer_credit_service.set_customer_credit_profile(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
                profile_data=data,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": profile}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_setCustomerCreditProfile: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 68. Get Customer Credit Exposure
    @pyqtSlot(str, str, result=str)
    def traditional_getCustomerCreditExposure(self, customer_id: str, as_of_date: str = "") -> str:
        try:
            session = self._require_traditional_session()
            exp = self._traditional_customer_credit_service.calculate_customer_credit_exposure(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
                as_of_date=as_of_date.strip() if as_of_date else None,
            )
            return json.dumps({"success": True, "data": exp}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerCreditExposure: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 69. Evaluate Sale Credit Policy
    @pyqtSlot(str, str, bool, str, result=str)
    def traditional_evaluateSaleCreditPolicy(
        self,
        customer_id: str,
        proposed_amount: str,
        is_credit_sale: bool = True,
        override_reason: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            eval_res = self._traditional_customer_credit_service.evaluate_sale_credit_policy(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
                proposed_amount=proposed_amount.strip(),
                is_credit_sale=is_credit_sale,
                override_user_id=session.user_id if override_reason else None,
                override_reason=override_reason.strip() if override_reason else None,
            )
            return json.dumps({"success": True, "data": eval_res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_evaluateSaleCreditPolicy: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 70. Get Company Credit Risk Summary
    @pyqtSlot(result=str)
    def traditional_getCreditRiskSummary(self) -> str:
        try:
            session = self._require_traditional_session()
            summary = self._traditional_customer_credit_service.get_credit_risk_summary(
                company_id=session.company_id,
            )
            return json.dumps({"success": True, "data": summary}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCreditRiskSummary: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # Phase 2F.2C-4.8: Collections Management & Receivables Follow-up (Slots 71–87)
    # =========================================================================

    def _resolve_collections_branch(self, session: Any, requested_branch: Optional[str] = None) -> Optional[str]:
        """
        Enforces branch isolation for Collections IPC slots (M-4).
        - Administrator: May query across all branches (None) or request a specific branch.
        - Non-Administrator with branch_id: Strictly bound to session.branch_id.
          Rejects branch substitution attempts (requested_branch != session.branch_id).
        - Non-Administrator without branch_id: Uses requested_branch if provided, else None.
        """
        role_lower = str(getattr(session, "role_name", "") or "").strip().lower()
        session_branch = getattr(session, "branch_id", None)
        req = requested_branch.strip() if requested_branch and str(requested_branch).strip() else None

        if session_branch and role_lower != "administrator":
            if req and req != session_branch:
                raise ValueError(f"Access denied: cannot operate on branch '{req}'. Session is bound to branch '{session_branch}'.")
            return session_branch
        return req

    # 71. Get Collections Worklist
    @pyqtSlot(str, str, str, str, int, int, result=str)
    def traditional_getCollectionsWorklist(
        self,
        filter_type: str = "ALL",
        as_of_date: str = "",
        branch_id: str = "",
        assigned_user_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            effective_branch = self._resolve_collections_branch(session, branch_id)
            worklist = self._traditional_collections_service.get_collections_worklist(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
                assigned_user_id=assigned_user_id.strip() if assigned_user_id else None,
                filter_type=filter_type.strip().upper() if filter_type else "ALL",
                limit=max(1, min(limit, 200)),
                offset=max(0, offset),
            )
            return json.dumps({"success": True, "data": worklist}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCollectionsWorklist: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 72. Get Collections Summary (KPI Cards)
    @pyqtSlot(str, str, result=str)
    def traditional_getCollectionsSummary(
        self,
        as_of_date: str = "",
        branch_id: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            effective_branch = self._resolve_collections_branch(session, branch_id)
            summary = self._traditional_collections_service.get_collections_summary(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": summary}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCollectionsSummary: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 73. Record Collection Activity
    @pyqtSlot(str, result=str)
    def traditional_recordCollectionActivity(self, activity_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(activity_json) if isinstance(activity_json, str) else activity_json
            if not isinstance(data, dict):
                raise ValueError("activity_json must be a valid JSON object.")

            cust_id = (data.get("customer_id") or data.get("customer_account_id") or "").strip()
            if not cust_id:
                raise ValueError("customer_id is required.")

            effective_branch = self._resolve_collections_branch(session, data.get("branch_id"))

            # Extract or build promise_payload if provided
            promise_payload = data.get("promise_payload")
            if not promise_payload and data.get("promise_amount") and data.get("promise_date"):
                promise_payload = {
                    "promised_amount": data.get("promise_amount"),
                    "promise_date": data.get("promise_date"),
                    "invoice_id": data.get("invoice_id"),
                }

            # Author identity is strictly derived from authenticated session
            res = self._traditional_collections_service.record_collection_activity(
                company_id=session.company_id,
                customer_account_id=cust_id,
                activity_type=data.get("activity_type", "CALL"),
                contact_method=data.get("contact_method", "PHONE"),
                outcome=data.get("outcome", "CALL_BACK"),
                branch_id=effective_branch,
                contact_person=data.get("contact_person"),
                contact_phone=data.get("contact_phone"),
                notes=data.get("notes"),
                activity_date=data.get("activity_date"),
                next_followup_date=data.get("next_followup_date"),
                invoice_id=data.get("invoice_id"),
                invoice_reference=data.get("invoice_reference"),
                assigned_user_id=data.get("assigned_user_id") or session.user_id,
                recorded_by_user_id=session.user_id,
                promise_payload=promise_payload,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_recordCollectionActivity: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 74. Get Customer Activities
    @pyqtSlot(str, int, int, result=str)
    def traditional_getCustomerActivities(
        self,
        customer_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            if not customer_id or not customer_id.strip():
                raise ValueError("customer_id is required.")
            effective_branch = self._resolve_collections_branch(session)
            acts = self._traditional_collections_service.get_customer_activities(
                company_id=session.company_id,
                customer_id=customer_id.strip(),
                limit=max(1, min(limit, 200)),
                offset=max(0, offset),
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": acts}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerActivities: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 75. Get Invoice Activities
    @pyqtSlot(str, int, int, result=str)
    def traditional_getInvoiceActivities(
        self,
        invoice_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            if not invoice_id or not invoice_id.strip():
                raise ValueError("invoice_id is required.")
            effective_branch = self._resolve_collections_branch(session)
            acts = self._traditional_collections_service.get_invoice_activities(
                company_id=session.company_id,
                invoice_id=invoice_id.strip(),
                limit=max(1, min(limit, 200)),
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": acts}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getInvoiceActivities: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 76. Create Promise to Pay
    @pyqtSlot(str, result=str)
    def traditional_createPromiseToPay(self, promise_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(promise_json) if isinstance(promise_json, str) else promise_json
            if not isinstance(data, dict):
                raise ValueError("promise_json must be a valid JSON object.")

            cust_id = (data.get("customer_id") or data.get("customer_account_id") or "").strip()
            if not cust_id:
                raise ValueError("customer_id is required.")

            effective_branch = self._resolve_collections_branch(session, data.get("branch_id"))

            ptp = self._traditional_collections_service.create_promise_to_pay(
                company_id=session.company_id,
                customer_account_id=cust_id,
                promised_amount=data.get("promised_amount"),
                promise_date=data.get("promise_date"),
                branch_id=effective_branch,
                invoice_id=data.get("invoice_id"),
                invoice_allocations=data.get("invoice_allocations"),
                activity_id=data.get("activity_id"),
                notes=data.get("notes"),
                assigned_user_id=data.get("assigned_user_id") or session.user_id,
                created_by_user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": ptp}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_createPromiseToPay: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 77. Get Promise Details
    @pyqtSlot(str, result=str)
    def traditional_getPromiseDetails(self, promise_id: str) -> str:
        try:
            session = self._require_traditional_session()
            if not promise_id or not promise_id.strip():
                raise ValueError("promise_id is required.")
            effective_branch = self._resolve_collections_branch(session)
            ptp = self._traditional_collections_service.get_promise_details(
                company_id=session.company_id,
                promise_id=promise_id.strip(),
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": ptp}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getPromiseDetails: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 78. Get Customer Promises
    @pyqtSlot(str, str, int, int, result=str)
    def traditional_getCustomerPromises(
        self,
        customer_id: str,
        status: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        try:
            session = self._require_traditional_session()
            if not customer_id or not customer_id.strip():
                raise ValueError("customer_id is required.")
            effective_branch = self._resolve_collections_branch(session)
            promises = self._traditional_collections_service.get_customer_promises(
                company_id=session.company_id,
                customer_id=customer_id.strip(),
                status=status.strip().upper() if status else None,
                limit=max(1, min(limit, 200)),
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": promises}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getCustomerPromises: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 79. Reschedule Promise
    @pyqtSlot(str, str, str, result=str)
    def traditional_reschedulePromise(
        self,
        promise_id: str,
        new_promise_date: str,
        reason: str,
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not promise_id or not promise_id.strip():
                raise ValueError("promise_id is required.")
            if not new_promise_date or not new_promise_date.strip():
                raise ValueError("new_promise_date is required.")
            if not reason or not reason.strip():
                raise ValueError("reason is required for rescheduling.")

            effective_branch = self._resolve_collections_branch(session)
            res = self._traditional_collections_service.reschedule_promise(
                company_id=session.company_id,
                promise_id=promise_id.strip(),
                new_promise_date=new_promise_date.strip(),
                reason=reason.strip(),
                branch_id=effective_branch,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reschedulePromise: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 80. Cancel Promise
    @pyqtSlot(str, str, result=str)
    def traditional_cancelPromise(
        self,
        promise_id: str,
        reason: str,
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not promise_id or not promise_id.strip():
                raise ValueError("promise_id is required.")
            if not reason or not reason.strip():
                raise ValueError("reason is required for cancellation.")

            effective_branch = self._resolve_collections_branch(session)
            res = self._traditional_collections_service.cancel_promise(
                company_id=session.company_id,
                promise_id=promise_id.strip(),
                reason=reason.strip(),
                branch_id=effective_branch,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_cancelPromise: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 81. Detect Broken Promises (Read-Only)
    @pyqtSlot(str, str, result=str)
    def traditional_detectBrokenPromises(
        self,
        as_of_date: str = "",
        branch_id: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            effective_branch = self._resolve_collections_branch(session, branch_id)
            broken = self._traditional_collections_service.detect_broken_promises(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
            )
            return json.dumps({"success": True, "data": broken}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_detectBrokenPromises: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 82. Evaluate and Mark Broken Promises
    @pyqtSlot(str, str, result=str)
    def traditional_evaluateAndMarkBrokenPromises(
        self,
        as_of_date: str = "",
        branch_id: str = "",
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            effective_branch = self._resolve_collections_branch(session, branch_id)
            res = self._traditional_collections_service.evaluate_and_mark_broken_promises(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_evaluateAndMarkBrokenPromises: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 83. Reconcile Promise with Receipt
    @pyqtSlot(str, str, result=str)
    def traditional_reconcilePromiseWithReceipt(
        self,
        promise_id: str,
        receipt_id: str,
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not promise_id or not promise_id.strip():
                raise ValueError("promise_id is required.")
            if not receipt_id or not receipt_id.strip():
                raise ValueError("receipt_id is required.")

            effective_branch = self._resolve_collections_branch(session)
            res = self._traditional_collections_service.reconcile_promise_with_receipt(
                company_id=session.company_id,
                promise_id=promise_id.strip(),
                receipt_id=receipt_id.strip(),
                branch_id=effective_branch,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reconcilePromiseWithReceipt: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 84. Sync Promises on Receipt Lifecycle
    @pyqtSlot(str, str, result=str)
    def traditional_syncPromisesOnReceiptLifecycle(
        self,
        customer_id: str = "",
        as_of_date: str = "",
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            effective_branch = self._resolve_collections_branch(session)
            res = self._traditional_collections_service.sync_promises_on_receipt_lifecycle(
                company_id=session.company_id,
                customer_id=customer_id.strip() if customer_id else None,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
                user_id=session.user_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_syncPromisesOnReceiptLifecycle: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 85. Get Follow-ups Due
    @pyqtSlot(str, str, str, result=str)
    def traditional_getFollowupsDue(
        self,
        as_of_date: str = "",
        branch_id: str = "",
        assigned_user_id: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            effective_branch = self._resolve_collections_branch(session, branch_id)
            due = self._traditional_collections_service.get_followups_due(
                company_id=session.company_id,
                target_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
                assigned_user_id=assigned_user_id.strip() if assigned_user_id else None,
            )
            return json.dumps({"success": True, "data": due}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getFollowupsDue: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 86. Get Overdue Follow-ups
    @pyqtSlot(str, str, str, result=str)
    def traditional_getOverdueFollowups(
        self,
        as_of_date: str = "",
        branch_id: str = "",
        assigned_user_id: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            effective_branch = self._resolve_collections_branch(session, branch_id)
            od = self._traditional_collections_service.get_overdue_followups(
                company_id=session.company_id,
                as_of_date=as_of_date.strip() if as_of_date else None,
                branch_id=effective_branch,
                assigned_user_id=assigned_user_id.strip() if assigned_user_id else None,
            )
            return json.dumps({"success": True, "data": od}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_getOverdueFollowups: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # 87. Reassign Collection Case
    @pyqtSlot(str, str, str, result=str)
    def traditional_reassignCollectionCase(
        self,
        customer_id: str,
        new_assigned_user_id: str,
        reason: str = "",
    ) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            if not customer_id or not customer_id.strip():
                raise ValueError("customer_id is required.")
            if not new_assigned_user_id or not new_assigned_user_id.strip():
                raise ValueError("new_assigned_user_id is required.")

            effective_branch = self._resolve_collections_branch(session)
            res = self._traditional_collections_service.reassign_collection_case(
                company_id=session.company_id,
                customer_account_id=customer_id.strip(),
                new_assigned_user_id=new_assigned_user_id.strip(),
                branch_id=effective_branch,
                reassigned_by_user_id=session.user_id,
                notes=reason.strip() if reason else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except Exception as e:
            logger.error(f"Error in traditional_reassignCollectionCase: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --------------------------------------------------------------------------
    # Traditional Billing Purchase MVP Slots
    # --------------------------------------------------------------------------

    @pyqtSlot(str, result=str)
    def traditional_getNextPurchaseVoucherNumber(self, series: str = "Main") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.get_next_purchase_voucher_number(
                company_id=session.company_id,
                branch_id=session.branch_id,
                series=series or "Main",
            )
            return json.dumps({"success": True, "data": res.get("voucher_number", "PUR-000001"), "metadata": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getNextPurchaseVoucherNumber: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_createPurchaseVoucher(self, purchase_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Cashier", "Manager")
            data = _parse_decimal_json(purchase_data_json)
            res = self._traditional_product_service.save_purchase_voucher(
                company_id=session.company_id,
                user_id=session.user_id,
                purchase_data=data,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_createPurchaseVoucher: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, result=str)
    def traditional_listPurchaseVouchers(
        self,
        search: str = "",
        from_date: str = "",
        to_date: str = "",
        supplier_id: str = "",
        status: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.list_purchase_vouchers(
                company_id=session.company_id,
                branch_id=session.branch_id,
                search=search.strip() if search else None,
                from_date=from_date.strip() if from_date else None,
                to_date=to_date.strip() if to_date else None,
                supplier_id=supplier_id.strip() if supplier_id else None,
                status=status.strip() if status else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_listPurchaseVouchers: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_getPurchaseVoucherDetails(self, voucher_id: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.get_purchase_voucher_details(
                company_id=session.company_id,
                voucher_id=(voucher_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not res:
                return json.dumps({"success": False, "error": f"Purchase voucher '{voucher_id}' not found."})
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchaseVoucherDetails: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_getLatestPurchaseRate(self, item_id: str, supplier_id: str = "") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.get_latest_purchase_rate(
                company_id=session.company_id,
                item_id=(item_id or "").strip(),
                supplier_id=supplier_id.strip() if supplier_id else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getLatestPurchaseRate: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_getPurchasePriceHistory(self, item_id: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_product_service.get_item_purchase_history(
                company_id=session.company_id,
                item_id=(item_id or "").strip(),
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchasePriceHistory: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_getPurchaseVoucherPrintHtml(self, voucher_id: str) -> str:
        try:
            session = self._require_traditional_session()
            vch = self._traditional_product_service.get_purchase_voucher_details(
                company_id=session.company_id,
                voucher_id=(voucher_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not vch:
                return json.dumps({"success": False, "error": "Purchase voucher not found."})

            c = self._traditional_company_service.get_company(session.company_id) or {}
            company_info = {
                "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                "address": c.get("address") or "",
                "gstin": c.get("gstin") or "",
                "state": c.get("state") or "Tamilnadu",
                "phone": c.get("phone") or "",
                "email": c.get("email") or "",
            }
            html = printing_service.format_purchase_voucher_html(vch, company_info)
            return json.dumps({"success": True, "html": html, "voucher": vch, "company": company_info}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchaseVoucherPrintHtml: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_saveSupplier(self, supplier_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            data = _parse_decimal_json(supplier_data_json)
            if not isinstance(data, dict):
                raise ValueError("Supplier payload must be a JSON object.")
            raw_type = str(data.get("account_type") or data.get("accountType") or "").strip().capitalize()
            if raw_type not in ("Creditor", "Both"):
                data["account_type"] = "Creditor"
            res = self._traditional_customer_service.save_customer(session.company_id, data)
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_saveSupplier: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # --------------------------------------------------------------------------
    # Traditional Billing Separate Quotation Module Slots (Stage 2)
    # --------------------------------------------------------------------------

    @pyqtSlot(str, result=str)
    def traditional_getNextQuotationNumber(self, series: str = "Main") -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_quotation_service.get_next_quotation_number(
                company_id=session.company_id,
                branch_id=session.branch_id,
                series=series or "Main",
            )
            return json.dumps({"success": True, "data": res.get("quotation_number", "QTN-000001"), "metadata": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getNextQuotationNumber: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_saveQuotation(self, quotation_data_json: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager", "Cashier")
            data = _parse_decimal_json(quotation_data_json)
            edit_id = data.pop("edit_id", None) if isinstance(data, dict) else None
            res = self._traditional_quotation_service.save_quotation(
                company_id=session.company_id,
                user_id=session.user_id,
                quotation_data=data,
                branch_id=session.branch_id,
                quotation_id=edit_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_saveQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, result=str)
    def traditional_listQuotations(
        self,
        search: str = "",
        status: str = "",
        customer_id: str = "",
        from_date: str = "",
        to_date: str = "",
    ) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_quotation_service.list_quotations(
                company_id=session.company_id,
                branch_id=session.branch_id,
                search=search.strip() if search else None,
                status=status.strip() if status else None,
                customer_id=customer_id.strip() if customer_id else None,
                from_date=from_date.strip() if from_date else None,
                to_date=to_date.strip() if to_date else None,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_listQuotations: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_getQuotation(self, quotation_id: str) -> str:
        try:
            session = self._require_traditional_session()
            res = self._traditional_quotation_service.get_quotation(
                company_id=session.company_id,
                quotation_id_or_number=(quotation_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not res:
                return json.dumps({"success": False, "error": f"Quotation '{quotation_id}' not found."})
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_sendQuotation(self, quotation_id: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager", "Cashier")
            res = self._traditional_quotation_service.send_quotation(
                company_id=session.company_id,
                quotation_id=(quotation_id or "").strip(),
                user_id=session.user_id,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_sendQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_acceptQuotation(self, quotation_id: str, accepted_by: str = "") -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            res = self._traditional_quotation_service.accept_quotation(
                company_id=session.company_id,
                quotation_id=(quotation_id or "").strip(),
                accepted_by=accepted_by.strip() if accepted_by else None,
                user_id=session.user_id,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_acceptQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_rejectQuotation(self, quotation_id: str, reason: str = "") -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            res = self._traditional_quotation_service.reject_quotation(
                company_id=session.company_id,
                quotation_id=(quotation_id or "").strip(),
                reason=reason or "",
                user_id=session.user_id,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_rejectQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_expireQuotation(self, quotation_id: str) -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager")
            res = self._traditional_quotation_service.expire_quotation(
                company_id=session.company_id,
                quotation_id=(quotation_id or "").strip(),
                user_id=session.user_id,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_expireQuotation: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_convertQuotationToSaleInvoice(self, quotation_id: str, options_json: str = "{}") -> str:
        try:
            session = self._require_traditional_role("Administrator", "Store Manager", "Manager", "Cashier")
            opts = _parse_decimal_json(options_json) if options_json and options_json.strip() else {}
            res = self._traditional_quotation_service.convert_quotation_to_sale_invoice(
                company_id=session.company_id,
                quotation_id=(quotation_id or "").strip(),
                user_id=session.user_id,
                conversion_options=opts,
                branch_id=session.branch_id,
            )
            return json.dumps({"success": True, "data": res}, default=str)
        except CreditPolicyBreachError as ce:
            return json.dumps({
                "success": False,
                "error": str(ce),
                "credit_policy_breach": True,
                "policy_result": ce.policy_result,
            })
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_convertQuotationToSaleInvoice: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_getQuotationPrintHtml(self, quotation_id: str) -> str:
        try:
            session = self._require_traditional_session()
            q = self._traditional_quotation_service.get_quotation(
                company_id=session.company_id,
                quotation_id_or_number=(quotation_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not q:
                return json.dumps({"success": False, "error": "Quotation not found."})

            c = self._traditional_company_service.get_company(session.company_id) or {}
            company_info = {
                "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                "address": c.get("address") or "",
                "gstin": c.get("gstin") or "",
                "state": c.get("state") or "Tamilnadu",
                "phone": c.get("phone") or "",
                "email": c.get("email") or "",
            }
            html = printing_service.format_quotation_html(q, company_info)
            return json.dumps({"success": True, "html": html, "quotation": q, "company": company_info}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getQuotationPrintHtml: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, int, str, result=str)
    def traditional_printQuotationPdf(
        self,
        quotation_id: str,
        paper_format: str = "A4",
        copies: int = 1,
        printer_name: str = "",
    ) -> str:
        """Generates a Quotation/Estimate PDF directly into Downloads from Traditional Quotation data."""
        try:
            session = self._require_traditional_session()
            q = self._traditional_quotation_service.get_quotation(
                company_id=session.company_id,
                quotation_id_or_number=(quotation_id or "").strip(),
                branch_id=session.branch_id,
            )
            if not q:
                return json.dumps({"success": False, "error": "Quotation not found."})

            c = self._traditional_company_service.get_company(session.company_id) or {}
            company_info = {
                "name": c.get("name") or c.get("legal_name") or "Anti-Matrix Billing",
                "address": c.get("address") or "",
                "gstin": c.get("gstin") or "",
                "state": c.get("state") or "Tamilnadu",
                "phone": c.get("phone") or "",
                "email": c.get("email") or "",
            }

            downloads_dir = None
            if QStandardPaths:
                try:
                    dl_str = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
                    if dl_str:
                        downloads_dir = Path(dl_str)
                except Exception as e:
                    logger.warning(f"Error querying QStandardPaths.DownloadLocation: {e}")

            if not downloads_dir:
                downloads_dir = Path.home() / "Downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)

            q_no_raw = str(q.get("quotation_number") or "QTN-000001").strip()
            clean_q_no = "".join(ch for ch in q_no_raw if ch.isalnum() or ch in "-_") or "QTN-000001"
            base_filename = f"Quotation_{clean_q_no}"
            out_file = downloads_dir / f"{base_filename}.pdf"
            if out_file.exists():
                idx = 1
                while out_file.exists():
                    out_file = downloads_dir / f"{base_filename}_{idx}.pdf"
                    idx += 1

            printing_service.generate_pdf_quotation(
                q,
                out_file,
                company_info=company_info,
                paper_format=paper_format or "A4",
            )
            if not out_file.exists() or out_file.stat().st_size == 0:
                return json.dumps({"success": False, "error": f"Generated quotation PDF missing or empty: {out_file}"})

            opened = False
            if os.getenv("QT_QPA_PLATFORM", "").lower() != "offscreen":
                abs_pdf_path = str(out_file.resolve())
                if QDesktopServices and QUrl:
                    try:
                        opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(abs_pdf_path)))
                    except Exception as e:
                        logger.warning(f"QDesktopServices failed to open Quotation PDF: {e}")
                if not opened and hasattr(os, "startfile"):
                    try:
                        os.startfile(abs_pdf_path)
                        opened = True
                    except Exception as e:
                        logger.warning(f"os.startfile failed for Quotation PDF: {e}")

            html = printing_service.format_quotation_html(q, company_info)
            return json.dumps({
                "success": True,
                "message": f"Quotation PDF saved to Downloads: {out_file.name}",
                "filename": out_file.name,
                "filepath": str(out_file),
                "downloads_dir": str(downloads_dir),
                "opened": opened,
                "html": html,
            }, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_printQuotationPdf: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # DATA IMPORT & MIGRATION CENTRE (RBAC & Company-Isolated IPC Slots)
    # =========================================================================

    def _require_migration_access(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        session = self._require_authorized_role("Administrator", "Store Manager", "Manager")
        if batch_id:
            b = self._data_import_engine.get_batch_state(batch_id)
            self._require_authorized_company(b.get("destination_company_id"))
        return session

    @pyqtSlot(result=str)
    def migration_getOverview(self) -> str:
        try:
            session = self._require_migration_access()
            data = self._data_import_engine.get_overview()
            sess_cid = str(session.get("company_id") or "").strip().lower()
            data["previous_migrations"] = [
                b for b in data.get("previous_migrations", [])
                if str(b.get("destination_company_id") or "").strip().lower() == sess_cid
            ]
            if data.get("active_batch") and str(data["active_batch"].get("destination_company_id") or "").strip().lower() != sess_cid:
                data["active_batch"] = data["previous_migrations"][0] if data["previous_migrations"] else None
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_getOverview: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_createSession(self, config_json: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cfg = json.loads(config_json) if config_json else {}
            if cfg.get("destination_company_id"):
                self._require_authorized_company(cfg["destination_company_id"])
            data = self._data_import_engine.create_session(cfg)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_createSession: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_getBatchState(self, batch_id: str) -> str:
        try:
            self._require_migration_access(batch_id)
            data = self._data_import_engine.get_batch_state(batch_id)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_getBatchState: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, str, result=str)
    def migration_uploadAndAnalyzeFile(
        self, batch_id: str, filename: str, category: str, sheet_name: str, file_b64: str
    ) -> str:
        try:
            self._require_migration_access(batch_id)
            max_b64_len = ((25 * 1024 * 1024 + 2) // 3) * 4 + 64
            if len(file_b64 or "") > max_b64_len:
                raise ValueError("Encoded upload payload exceeds maximum 25 MB limit before decoding.")
            raw_bytes = base64.b64decode(file_b64 or "", validate=True)
            data = self._data_import_engine.upload_and_analyze_file(
                batch_id=batch_id,
                filename=filename,
                file_bytes=raw_bytes,
                category=category,
                sheet_name=sheet_name or None,
            )
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_uploadAndAnalyzeFile: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, result=str)
    def migration_updateFieldMapping(self, batch_id: str, file_id: str, mapping_json: str) -> str:
        try:
            self._require_migration_access(batch_id)
            cfg = json.loads(mapping_json) if mapping_json else {}
            data = self._data_import_engine.update_field_mapping(batch_id, file_id, cfg)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_updateFieldMapping: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, str, str, result=str)
    def migration_saveMappingTemplate(self, name: str, source_software: str, category: str, mapping_json: str) -> str:
        try:
            self._require_migration_access()
            mapping = json.loads(mapping_json) if mapping_json else {}
            data = self._data_import_engine.save_mapping_template(name, source_software, category, mapping)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_saveMappingTemplate: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_listMappingTemplates(self, category: str = "") -> str:
        try:
            self._require_migration_access()
            data = self._data_import_engine.list_mapping_templates(category or None)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_listMappingTemplates: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_validateAndPreview(self, batch_id: str) -> str:
        try:
            self._require_migration_access(batch_id)
            data = self._data_import_engine.validate_and_preview(batch_id)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_validateAndPreview: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_runDryRun(self, batch_id: str) -> str:
        try:
            self._require_migration_access(batch_id)
            data = self._data_import_engine.run_dry_run(batch_id)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_runDryRun: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, bool, result=str)
    def migration_executeImport(self, batch_id: str, owner_confirmed: bool) -> str:
        try:
            session = self._require_migration_access(batch_id)
            uid = str(session.get("user_id") or session.get("username") or "MIGRATION_ADMIN")
            data = self._data_import_engine.execute_import(
                batch_id=batch_id, owner_confirmed=bool(owner_confirmed), user_id=uid
            )
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_executeImport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_getReconciliationReport(self, batch_id: str) -> str:
        try:
            self._require_migration_access(batch_id)
            b = self._data_import_engine.get_batch_state(batch_id)
            return json.dumps({"success": True, "data": b.get("reconciliation_report") or {}})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_getReconciliationReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def migration_exportErrorReport(self, batch_id: str) -> str:
        try:
            self._require_migration_access(batch_id)
            data = self._data_import_engine.export_error_report(batch_id)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_exportErrorReport: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(int, result=str)
    def migration_cleanupTempArtifacts(self, max_age_days: int = 30) -> str:
        try:
            self._require_migration_access()
            data = self._data_import_engine.cleanup_expired_staging(max_age_days=max_age_days)
            return json.dumps({"success": True, "data": data})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in migration_cleanupTempArtifacts: {e}")
            return json.dumps({"success": False, "error": str(e)})

    # =========================================================================
    # TRADITIONAL SALES RETURN IPC SLOTS (DEF-08 Isolation)
    # =========================================================================

    @pyqtSlot(str, str, result=str)
    def traditional_getSaleInvoiceForReturn(self, company_id: str, invoice_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.get_sale_invoice_for_return(cid, invoice_id)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getSaleInvoiceForReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_createSalesReturn(self, company_id: str, payload_json: str) -> str:
        try:
            session = self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            payload = _parse_decimal_json(payload_json or "{}")
            uid = str(session.get("user_id") or session.get("username") or "")
            branch_id = payload.get("branch_id") or session.get("branch_id")
            data = self._traditional_product_service.create_sales_return(
                cid, uid, payload, branch_id=branch_id
            )
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_createSalesReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_getSalesReturn(self, company_id: str, return_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.get_sales_return(cid, return_id)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getSalesReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_listSalesReturns(self, company_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.list_sales_returns(cid)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_listSalesReturns: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_getPurchaseVoucherForReturn(self, company_id: str, voucher_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.get_purchase_voucher_for_return(cid, voucher_id)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchaseVoucherForReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_createPurchaseReturn(self, company_id: str, payload_json: str) -> str:
        try:
            session = self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            payload = _parse_decimal_json(payload_json or "{}")
            uid = str(session.get("user_id") or session.get("username") or "")
            branch_id = payload.get("branch_id") or session.get("branch_id")
            data = self._traditional_product_service.create_purchase_return(
                cid, uid, payload, branch_id=branch_id
            )
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_createPurchaseReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_getPurchaseReturn(self, company_id: str, return_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.get_purchase_return(cid, return_id)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchaseReturn: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, result=str)
    def traditional_listPurchaseReturns(self, company_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            data = self._traditional_product_service.list_purchase_returns(cid)
            return json.dumps({"success": True, "data": data}, default=str)
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_listPurchaseReturns: {e}")
            return json.dumps({"success": False, "error": str(e)})

    @pyqtSlot(str, str, result=str)
    def traditional_getPurchaseReturnPrintHtml(self, company_id: str, return_id: str) -> str:
        try:
            self._require_authorized_role("Administrator", "Store Manager", "Manager")
            cid = self._require_authorized_company(company_id)
            from services.voucher_print_service import VoucherPrintService
            vps = VoucherPrintService(db_manager=self._traditional_product_service.db)
            res = vps.preview_voucher(cid, "purchase_return", return_id, paper_format="a4", billing_mode="traditional")
            return json.dumps({"success": True, "html": res.get("html", ""), "data": res})
        except PermissionError as pe:
            return json.dumps({"success": False, "authenticated": False, "error": str(pe)})
        except Exception as e:
            logger.error(f"Error in traditional_getPurchaseReturnPrintHtml: {e}")
            return json.dumps({"success": False, "error": str(e)})







