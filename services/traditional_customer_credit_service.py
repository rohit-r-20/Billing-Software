"""
Traditional Billing Customer Credit Management & Receivables Risk Controls Service.
Phase 2F.2C-4.7 Core Architecture.

Implements customer credit profiles, authoritative credit exposure calculation,
dynamic risk classification, billing-time credit policy enforcement, controlled overrides,
and auditable event logging.
"""

import uuid
import threading
from decimal import Decimal
from typing import Optional, Dict, Any, List, Union
from datetime import datetime, date, timedelta

from sqlalchemy import select, and_, or_, func, inspect
from sqlalchemy.orm import Session

from db.traditional_database import traditional_db_manager, TraditionalDatabaseManager
from db.traditional_models import (
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    CustomerCreditProfile,
    AuditLog,
    User,
    Role,
    utc_now,
)
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService, _normalize_date
from core.logging_config import logger


class CreditPolicyBreachError(ValueError):
    """Raised when a credit sale breaches customer credit policy and cannot proceed."""
    def __init__(self, message: str, policy_result: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.policy_result = policy_result or {}


class UnauthorizedOverrideError(PermissionError):
    """Raised when an override is attempted by an unauthorized role or with invalid credentials."""
    pass


class TraditionalCustomerCreditService:
    """
    Central domain service for Customer Credit Management & Receivables Risk Controls.
    Enforces credit limits, credit terms, credit eligibility, administrative holds,
    and auditability across Traditional Sales workflows.
    """

    DEFAULT_NEAR_LIMIT_THRESHOLD = Decimal("85.00")  # 85% utilization
    DEFAULT_OVERDUE_RESTRICTION_DAYS = 60           # 60 days past credit terms

    def __init__(
        self,
        db_manager: Optional[TraditionalDatabaseManager] = None,
        payment_service: Optional[TraditionalPaymentService] = None,
        accounting_service: Optional[TraditionalAccountingService] = None,
        ar_ageing_service: Optional[TraditionalARAgeingService] = None,
    ):
        self.db = db_manager or traditional_db_manager
        self.payment_service = payment_service or TraditionalPaymentService(db_manager=self.db)
        self.accounting_service = accounting_service or TraditionalAccountingService(db_manager=self.db)
        self.ar_ageing_service = ar_ageing_service or TraditionalARAgeingService(
            db_manager=self.db,
            accounting_service=self.accounting_service,
            payment_service=self.payment_service,
        )
        self._credit_lock = threading.RLock()
        self._has_credit_table: Optional[bool] = None

    @staticmethod
    def _is_debtor_account(acc: Optional[Account]) -> bool:
        if not acc:
            return False
        at = (acc.account_type or "").strip()
        return at in ("Debtor", "Both") or "debtor" in at.lower() or "customer" in at.lower()

    # --------------------------------------------------------------------------
    # 1. Customer Credit Profile Management
    # --------------------------------------------------------------------------

    def get_customer_credit_profile(
        self,
        company_id: str,
        customer_account_id: str,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves the customer's credit profile.
        If no explicit profile is persisted, returns a deterministic safe default:
        eligible=True, credit_limit=0.00, is_unlimited=False, credit_days=0, hold=False, mode='WARNING'.
        """
        if not company_id or not customer_account_id:
            raise ValueError("company_id and customer_account_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            acc = sess.scalar(
                select(Account).where(
                    and_(Account.company_id == company_id, Account.id == customer_account_id)
                )
            )
            if not acc:
                raise ValueError(f"Account '{customer_account_id}' not found in company '{company_id}'.")
            if not self._is_debtor_account(acc):
                raise ValueError(f"Account '{acc.name}' ({acc.code}) is not a Debtor account.")

            # Check if customer_credit_profiles table exists in target database
            if self._has_credit_table is None or not self._has_credit_table:
                try:
                    insp = inspect(sess.connection())
                    self._has_credit_table = insp.has_table("customer_credit_profiles")
                except Exception:
                    self._has_credit_table = False

            profile = None
            if self._has_credit_table:
                profile = sess.scalar(
                    select(CustomerCreditProfile).where(
                        and_(
                            CustomerCreditProfile.company_id == company_id,
                            CustomerCreditProfile.customer_account_id == customer_account_id,
                        )
                    )
                )

            if profile:
                return {
                    "id": profile.id,
                    "company_id": profile.company_id,
                    "customer_account_id": profile.customer_account_id,
                    "customer_code": acc.code,
                    "customer_name": acc.name,
                    "is_credit_eligible": bool(profile.is_credit_eligible),
                    "credit_limit": str(profile.credit_limit),
                    "is_unlimited": bool(profile.is_unlimited),
                    "credit_days": int(profile.credit_days),
                    "is_credit_hold": bool(profile.is_credit_hold),
                    "hold_reason": profile.hold_reason or "",
                    "enforcement_mode": profile.enforcement_mode or "WARNING",
                    "is_persisted": True,
                    "created_at": profile.created_at.isoformat() if profile.created_at else None,
                    "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
                }

            # Deterministic default profile
            return {
                "id": None,
                "company_id": company_id,
                "customer_account_id": customer_account_id,
                "customer_code": acc.code,
                "customer_name": acc.name,
                "is_credit_eligible": True,
                "credit_limit": "0.00",
                "is_unlimited": False,
                "credit_days": 0,
                "is_credit_hold": False,
                "hold_reason": "",
                "enforcement_mode": "WARNING",
                "is_persisted": False,
                "created_at": None,
                "updated_at": None,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def set_customer_credit_profile(
        self,
        company_id: str,
        customer_account_id: str,
        profile_data: Dict[str, Any],
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Creates or updates a customer's credit profile with complete validation and audit logging.
        """
        if not company_id or not customer_account_id:
            raise ValueError("company_id and customer_account_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            acc = sess.scalar(
                select(Account).where(
                    and_(Account.company_id == company_id, Account.id == customer_account_id)
                )
            )
            if not acc:
                raise ValueError(f"Account '{customer_account_id}' not found in company '{company_id}'.")
            if not self._is_debtor_account(acc):
                raise ValueError(f"Account '{acc.name}' ({acc.code}) is not a Debtor account.")

            # Validate enforcement mode
            raw_mode = str(profile_data.get("enforcement_mode") or "WARNING").strip().upper()
            valid_modes = {"INFORMATIONAL", "WARNING", "CONTROLLED_OVERRIDE", "HARD_BLOCK"}
            if raw_mode not in valid_modes:
                raise ValueError(f"Invalid enforcement_mode '{raw_mode}'. Must be one of {valid_modes}.")

            # Validate credit limit
            is_unlimited = bool(profile_data.get("is_unlimited", False))
            raw_limit = profile_data.get("credit_limit", "0.00")
            try:
                credit_limit = Decimal(str(raw_limit))
                if credit_limit < Decimal("0.00"):
                    raise ValueError("Credit limit cannot be negative.")
            except Exception as e:
                raise ValueError(f"Invalid credit limit '{raw_limit}': {e}")

            if is_unlimited:
                credit_limit = Decimal("0.00")

            # Validate credit days
            try:
                credit_days = int(profile_data.get("credit_days", 0))
                if credit_days < 0:
                    raise ValueError("Credit days cannot be negative.")
            except Exception as e:
                raise ValueError(f"Invalid credit_days: {e}")

            is_credit_eligible = bool(profile_data.get("is_credit_eligible", True))
            is_credit_hold = bool(profile_data.get("is_credit_hold", False))
            hold_reason = str(profile_data.get("hold_reason") or "").strip() or None

            if is_credit_hold and not hold_reason:
                raise ValueError("A reason is mandatory when placing a customer on credit hold.")

            # Query existing profile
            profile = sess.scalar(
                select(CustomerCreditProfile).where(
                    and_(
                        CustomerCreditProfile.company_id == company_id,
                        CustomerCreditProfile.customer_account_id == customer_account_id,
                    )
                )
            )

            is_new = profile is None
            prev_hold = profile.is_credit_hold if profile else False
            prev_limit = str(profile.credit_limit) if profile else "0.00"

            if is_new:
                profile = CustomerCreditProfile(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    customer_account_id=customer_account_id,
                    is_credit_eligible=is_credit_eligible,
                    credit_limit=credit_limit,
                    is_unlimited=is_unlimited,
                    credit_days=credit_days,
                    is_credit_hold=is_credit_hold,
                    hold_reason=hold_reason,
                    enforcement_mode=raw_mode,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                sess.add(profile)
            else:
                profile.is_credit_eligible = is_credit_eligible
                profile.credit_limit = credit_limit
                profile.is_unlimited = is_unlimited
                profile.credit_days = credit_days
                profile.is_credit_hold = is_credit_hold
                profile.hold_reason = hold_reason
                profile.enforcement_mode = raw_mode
                profile.updated_at = utc_now()

            sess.flush()

            # Record audit log event
            audit_event = "CREDIT_PROFILE_CREATED" if is_new else "CREDIT_PROFILE_UPDATED"
            if not is_new and is_credit_hold != prev_hold:
                audit_event = "CREDIT_HOLD_APPLIED" if is_credit_hold else "CREDIT_HOLD_RELEASED"

            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type=audit_event,
                entity_type="CUSTOMER_CREDIT_PROFILE",
                entity_id=profile.id,
                payload_json=f'{{"customer_account_id": "{customer_account_id}", "customer_code": "{acc.code}", '
                             f'"credit_limit": "{credit_limit}", "prev_limit": "{prev_limit}", '
                             f'"is_unlimited": {str(is_unlimited).lower()}, "credit_days": {credit_days}, '
                             f'"is_credit_eligible": {str(is_credit_eligible).lower()}, '
                             f'"is_credit_hold": {str(is_credit_hold).lower()}, '
                             f'"hold_reason": "{hold_reason or ""}", "enforcement_mode": "{raw_mode}"}}',
                created_at=utc_now(),
            )
            sess.add(audit)

            return {
                "id": profile.id,
                "company_id": profile.company_id,
                "customer_account_id": profile.customer_account_id,
                "customer_code": acc.code,
                "customer_name": acc.name,
                "is_credit_eligible": profile.is_credit_eligible,
                "credit_limit": str(profile.credit_limit),
                "is_unlimited": profile.is_unlimited,
                "credit_days": profile.credit_days,
                "is_credit_hold": profile.is_credit_hold,
                "hold_reason": profile.hold_reason or "",
                "enforcement_mode": profile.enforcement_mode,
                "is_persisted": True,
                "created_at": profile.created_at.isoformat(),
                "updated_at": profile.updated_at.isoformat(),
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 2. Authoritative Credit Exposure Calculation
    # --------------------------------------------------------------------------

    def calculate_customer_credit_exposure(
        self,
        company_id: str,
        customer_account_id: str,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Calculates authoritative customer credit exposure:
        1. Gross Outstanding = sum of outstanding amounts across all non-cancelled sales invoices.
        2. Unallocated Advances = sum of unallocated receipt amounts from POSTED customer receipts.
        3. Current Net Exposure = max(0.00, Gross Outstanding - Unallocated Advances).
        4. Available Credit = Credit Limit - Current Net Exposure (or UNLIMITED).
        5. Utilization % = (Current Net Exposure / Credit Limit) * 100 (or 0.0 if unlimited/zero).
        6. Deterministic Risk Classification based on hold, eligibility, overdue balance, and limit.
        """
        if not company_id or not customer_account_id:
            raise ValueError("company_id and customer_account_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            profile = self.get_customer_credit_profile(company_id, customer_account_id, session=sess)
            acc = sess.scalar(
                select(Account).where(
                    and_(Account.company_id == company_id, Account.id == customer_account_id)
                )
            )
            if not acc:
                raise ValueError(f"Account '{customer_account_id}' not found.")

            norm_as_of = _normalize_date(as_of_date) if as_of_date else None
            credit_days = profile["credit_days"]

            # 1. Query non-cancelled sales invoices
            inv_query = select(SaleInvoice).where(
                and_(
                    SaleInvoice.company_id == company_id,
                    SaleInvoice.account_id == customer_account_id,
                    SaleInvoice.status != "CANCELLED",
                    SaleInvoice.status != "VOID",
                )
            )
            invoices = sess.scalars(inv_query).all()

            gross_outstanding = Decimal("0.00")
            overdue_restricted_amount = Decimal("0.00")
            active_invoices_count = 0
            overdue_invoices_count = 0

            ref_date = datetime.strptime(norm_as_of, "%Y-%m-%d").date() if norm_as_of else utc_now().date()

            for inv in invoices:
                out_data = self.payment_service.get_customer_invoice_outstanding(
                    company_id=company_id,
                    invoice_id=inv.id,
                    as_of_date=as_of_date,
                    session=sess,
                )
                bal = Decimal(str(out_data["outstanding_amount"]))
                if bal > Decimal("0.00"):
                    gross_outstanding += bal
                    active_invoices_count += 1

                    # Check overdue against invoice due date
                    inv_date_str = _normalize_date(inv.vch_date)
                    if inv_date_str:
                        inv_d = datetime.strptime(inv_date_str, "%Y-%m-%d").date()
                        due_d = inv_d + timedelta(days=credit_days)
                        if ref_date > due_d:
                            days_overdue = (ref_date - due_d).days
                            if days_overdue >= self.DEFAULT_OVERDUE_RESTRICTION_DAYS:
                                overdue_restricted_amount += bal
                                overdue_invoices_count += 1

            # 2. Query active unallocated customer advance receipts
            rcpt_query = select(CustomerReceipt).where(
                and_(
                    CustomerReceipt.company_id == company_id,
                    CustomerReceipt.customer_account_id == customer_account_id,
                    CustomerReceipt.status == "POSTED",
                    CustomerReceipt.unallocated_amount > Decimal("0.00"),
                )
            )
            receipts = sess.scalars(rcpt_query).all()
            unallocated_advances = Decimal("0.00")

            for r in receipts:
                r_date = _normalize_date(r.receipt_date)
                if norm_as_of and r_date and r_date > norm_as_of:
                    continue
                unallocated_advances += Decimal(str(r.unallocated_amount))

            # 3. Compute net exposure
            current_net_exposure = max(Decimal("0.00"), gross_outstanding - unallocated_advances)

            # 4. Compute available credit & utilization
            is_unlimited = profile["is_unlimited"]
            credit_limit = Decimal(profile["credit_limit"])

            if is_unlimited:
                available_credit = None
                available_credit_str = "UNLIMITED"
                utilization_percent = 0.0
            else:
                available_credit = credit_limit - current_net_exposure
                available_credit_str = str(available_credit)
                if credit_limit > Decimal("0.00"):
                    util_dec = (current_net_exposure / credit_limit) * Decimal("100.0")
                    utilization_percent = float(min(Decimal("100.00"), util_dec.quantize(Decimal("0.01"))))
                else:
                    utilization_percent = 0.0

            # 5. Deterministic risk classification
            risk_status = self._derive_risk_status(
                profile=profile,
                current_net_exposure=current_net_exposure,
                credit_limit=credit_limit,
                is_unlimited=is_unlimited,
                utilization_percent=utilization_percent,
                overdue_amount=overdue_restricted_amount,
            )

            return {
                "company_id": company_id,
                "customer_account_id": customer_account_id,
                "customer_code": acc.code,
                "customer_name": acc.name,
                "credit_limit": str(credit_limit),
                "is_unlimited": is_unlimited,
                "credit_days": credit_days,
                "is_credit_eligible": profile["is_credit_eligible"],
                "is_credit_hold": profile["is_credit_hold"],
                "hold_reason": profile["hold_reason"],
                "enforcement_mode": profile["enforcement_mode"],
                "gross_invoice_outstanding": str(gross_outstanding),
                "unallocated_advances": str(unallocated_advances),
                "current_net_exposure": str(current_net_exposure),
                "available_credit": available_credit_str,
                "utilization_percent": utilization_percent,
                "risk_status": risk_status,
                "active_invoices_count": active_invoices_count,
                "overdue_invoices_count": overdue_invoices_count,
                "overdue_restricted_amount": str(overdue_restricted_amount),
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def _derive_risk_status(
        self,
        profile: Dict[str, Any],
        current_net_exposure: Decimal,
        credit_limit: Decimal,
        is_unlimited: bool,
        utilization_percent: float,
        overdue_amount: Decimal,
    ) -> str:
        """
        Deterministic Risk Classification Hierarchy:
        1. CREDIT_HOLD: Customer administratively locked.
        2. CASH_ONLY: Customer explicitly marked ineligible for credit.
        3. OVERDUE_RESTRICTED: Customer has invoices overdue beyond threshold.
        4. CREDIT_EXCEEDED: Net exposure exceeds credit limit.
        5. CREDIT_LIMIT_REACHED: Net exposure exactly equals positive limit.
        6. CREDIT_NEAR_LIMIT: Utilization >= 85%.
        7. CREDIT_AVAILABLE: Utilization < 85%.
        8. UNLIMITED_CREDIT: Explicitly configured unlimited credit without holds.
        """
        if profile.get("is_credit_hold"):
            return "CREDIT_HOLD"
        if not profile.get("is_credit_eligible"):
            return "CASH_ONLY"
        if overdue_amount > Decimal("0.00"):
            return "OVERDUE_RESTRICTED"
        if is_unlimited:
            return "UNLIMITED_CREDIT"
        if current_net_exposure > credit_limit:
            return "CREDIT_EXCEEDED"
        if credit_limit > Decimal("0.00") and current_net_exposure == credit_limit:
            return "CREDIT_LIMIT_REACHED"
        if credit_limit > Decimal("0.00") and Decimal(str(utilization_percent)) >= self.DEFAULT_NEAR_LIMIT_THRESHOLD:
            return "CREDIT_NEAR_LIMIT"
        return "CREDIT_AVAILABLE"

    # --------------------------------------------------------------------------
    # 3. Credit Policy Evaluation at Checkout
    # --------------------------------------------------------------------------

    def evaluate_sale_credit_policy(
        self,
        company_id: str,
        customer_account_id: str,
        proposed_amount: Union[Decimal, float, int, str],
        is_credit_sale: bool = True,
        override_user_id: Optional[str] = None,
        override_reason: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Authoritative transaction-boundary credit policy evaluation.
        Evaluates proposed credit invoice against customer credit limits, eligibility, holds,
        and supervisor overrides.
        """
        with self._credit_lock:
            def _execute(sess: Session) -> Dict[str, Any]:
                # 1. Cash sales are completely exempt
                if not is_credit_sale:
                    return {
                        "is_allowed": True,
                        "decision": "APPROVED",
                        "reason": "Cash sale is exempt from customer credit policy.",
                        "risk_status": "EXEMPT",
                        "current_exposure": "0.00",
                        "available_credit": "N/A",
                        "projected_exposure": "0.00",
                        "projected_available": "N/A",
                        "enforcement_mode": "INFORMATIONAL",
                    }

                # 2. Calculate current authoritative exposure within the active transaction
                exp = self.calculate_customer_credit_exposure(
                    company_id=company_id,
                    customer_account_id=customer_account_id,
                    session=sess,
                )

                proposed_dec = Decimal(str(proposed_amount))
                current_net = Decimal(exp["current_net_exposure"])
                is_unlimited = exp["is_unlimited"]
                credit_limit = Decimal(exp["credit_limit"])
                projected_exposure = current_net + proposed_dec
                mode = exp["enforcement_mode"]

                projected_available = None if is_unlimited else (credit_limit - projected_exposure)
                projected_available_str = "UNLIMITED" if is_unlimited else str(projected_available)

                # Check Condition A: Administrative Credit Hold
                if exp["is_credit_hold"]:
                    return {
                        "is_allowed": False,
                        "decision": "BLOCKED",
                        "reason": f"Customer '{exp['customer_name']}' is on credit hold: {exp['hold_reason'] or 'Administrative lock'}.",
                        "risk_status": "CREDIT_HOLD",
                        "current_exposure": str(current_net),
                        "available_credit": exp["available_credit"],
                        "projected_exposure": str(projected_exposure),
                        "projected_available": projected_available_str,
                        "enforcement_mode": mode,
                    }

                # Check Condition B: Ineligible for Credit (Cash Only)
                if not exp["is_credit_eligible"]:
                    return {
                        "is_allowed": False,
                        "decision": "BLOCKED",
                        "reason": f"Customer '{exp['customer_name']}' is configured for Cash Only billing.",
                        "risk_status": "CASH_ONLY",
                        "current_exposure": str(current_net),
                        "available_credit": exp["available_credit"],
                        "projected_exposure": str(projected_exposure),
                        "projected_available": projected_available_str,
                        "enforcement_mode": mode,
                    }

                # Check Condition C: Overdue Restriction
                if exp["risk_status"] == "OVERDUE_RESTRICTED":
                    overdue_amt = exp["overdue_restricted_amount"]
                    if mode == "HARD_BLOCK":
                        return {
                            "is_allowed": False,
                            "decision": "BLOCKED",
                            "reason": f"Customer has overdue balance of ₹{overdue_amt} exceeding credit terms.",
                            "risk_status": "OVERDUE_RESTRICTED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }
                    elif mode == "CONTROLLED_OVERRIDE":
                        valid_override, override_err = self._validate_override_permission(
                            sess, company_id, override_user_id, override_reason
                        )
                        if valid_override:
                            return {
                                "is_allowed": True,
                                "decision": "OVERRIDE_APPROVED",
                                "reason": f"Overdue restriction overridden by supervisor: {override_reason}",
                                "risk_status": "OVERDUE_RESTRICTED",
                                "current_exposure": str(current_net),
                                "available_credit": exp["available_credit"],
                                "projected_exposure": str(projected_exposure),
                                "projected_available": projected_available_str,
                                "enforcement_mode": mode,
                            }
                        return {
                            "is_allowed": False,
                            "decision": "REQUIRES_OVERRIDE",
                            "reason": f"Customer has overdue balance of ₹{overdue_amt}. Supervisor override required: {override_err}",
                            "risk_status": "OVERDUE_RESTRICTED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }
                    elif mode == "WARNING":
                        return {
                            "is_allowed": True,
                            "decision": "WARNED",
                            "reason": f"Warning: Customer has overdue balance of ₹{overdue_amt}.",
                            "risk_status": "OVERDUE_RESTRICTED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }

                # Check Condition D: Credit Limit Exceeded
                if not is_unlimited and projected_exposure > credit_limit:
                    excess = projected_exposure - credit_limit
                    if mode == "HARD_BLOCK":
                        return {
                            "is_allowed": False,
                            "decision": "BLOCKED",
                            "reason": f"Sale of ₹{proposed_dec} exceeds available credit of ₹{exp['available_credit']} by ₹{excess}. Projected exposure: ₹{projected_exposure} (Limit: ₹{credit_limit}).",
                            "risk_status": "CREDIT_EXCEEDED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }
                    elif mode == "CONTROLLED_OVERRIDE":
                        valid_override, override_err = self._validate_override_permission(
                            sess, company_id, override_user_id, override_reason
                        )
                        if valid_override:
                            return {
                                "is_allowed": True,
                                "decision": "OVERRIDE_APPROVED",
                                "reason": f"Credit limit breach overridden by supervisor: {override_reason}",
                                "risk_status": "CREDIT_EXCEEDED",
                                "current_exposure": str(current_net),
                                "available_credit": exp["available_credit"],
                                "projected_exposure": str(projected_exposure),
                                "projected_available": projected_available_str,
                                "enforcement_mode": mode,
                            }
                        return {
                            "is_allowed": False,
                            "decision": "REQUIRES_OVERRIDE",
                            "reason": f"Sale of ₹{proposed_dec} exceeds available credit of ₹{exp['available_credit']} by ₹{excess}. Supervisor override required: {override_err}",
                            "risk_status": "CREDIT_EXCEEDED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }
                    elif mode == "WARNING":
                        return {
                            "is_allowed": True,
                            "decision": "WARNED",
                            "reason": f"Warning: Sale of ₹{proposed_dec} exceeds available credit of ₹{exp['available_credit']} by ₹{excess}.",
                            "risk_status": "CREDIT_EXCEEDED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }
                    elif mode == "INFORMATIONAL":
                        return {
                            "is_allowed": True,
                            "decision": "APPROVED",
                            "reason": f"Sale exceeds limit by ₹{excess} (Informational Mode).",
                            "risk_status": "CREDIT_EXCEEDED",
                            "current_exposure": str(current_net),
                            "available_credit": exp["available_credit"],
                            "projected_exposure": str(projected_exposure),
                            "projected_available": projected_available_str,
                            "enforcement_mode": mode,
                        }

                # Condition E: Standard Approval
                return {
                    "is_allowed": True,
                    "decision": "APPROVED",
                    "reason": "Customer credit policy requirements satisfied.",
                    "risk_status": exp["risk_status"],
                    "current_exposure": str(current_net),
                    "available_credit": exp["available_credit"],
                    "projected_exposure": str(projected_exposure),
                    "projected_available": projected_available_str,
                    "enforcement_mode": mode,
                }

            if session is not None:
                return _execute(session)
            with self.db.read_session_scope() as sess:
                return _execute(sess)

    def _validate_override_permission(
        self,
        session: Session,
        company_id: str,
        user_id: Optional[str],
        reason: Optional[str],
    ) -> tuple[bool, str]:
        """
        Validates server-side that user has authorization (Administrator or Store Manager)
        and has provided an explicit reason (minimum 5 characters).
        """
        if not user_id:
            return False, "Missing override user_id."
        if not reason or len(str(reason).strip()) < 5:
            return False, "Override reason must be at least 5 characters long."

        user = session.scalar(
            select(User).where(and_(User.company_id == company_id, User.id == user_id))
        )
        if not user:
            return False, f"User '{user_id}' not found in company '{company_id}'."

        role_name = getattr(user, "role_name", None) or user.username

        allowed_roles = {"Administrator", "Store Manager", "Manager", "Admin"}
        if role_name not in allowed_roles and user.username.upper() not in ("ADMIN", "ADMINISTRATOR"):
            return False, f"User '{user.username}' with role '{role_name}' lacks credit override authorization."

        return True, "Authorized."

    # --------------------------------------------------------------------------
    # 4. Credit Override Audit Logging
    # --------------------------------------------------------------------------

    def record_credit_override(
        self,
        company_id: str,
        user_id: str,
        customer_account_id: str,
        voucher_number: str,
        proposed_amount: Decimal,
        reason: str,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Records an auditable supervisor credit override event in AuditLog."""
        def _execute(sess: Session) -> Dict[str, Any]:
            valid, err = self._validate_override_permission(sess, company_id, user_id, reason)
            if not valid:
                raise UnauthorizedOverrideError(err)

            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="CREDIT_OVERRIDE_GRANTED",
                entity_type="SALE_INVOICE",
                entity_id=None,
                payload_json=f'{{"customer_account_id": "{customer_account_id}", '
                             f'"voucher_number": "{voucher_number}", '
                             f'"amount": "{proposed_amount}", "reason": "{reason.strip()}"}}',
                created_at=utc_now(),
            )
            sess.add(audit)
            return {"success": True, "audit_id": audit.id}

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 5. Company-Wide Credit Risk Summary
    # --------------------------------------------------------------------------

    def get_credit_risk_summary(
        self,
        company_id: str,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Generates aggregate company credit risk summary across all debtors.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            customers = sess.scalars(
                select(Account).where(
                    and_(
                        Account.company_id == company_id,
                        or_(
                            Account.account_type.in_(["Debtor", "Both"]),
                            Account.account_type.ilike("%debtor%"),
                            Account.account_type.ilike("%customer%"),
                        ),
                        Account.is_active == True,
                    )
                ).order_by(Account.name.asc())
            ).all()

            counts = {
                "CREDIT_HOLD": 0,
                "CASH_ONLY": 0,
                "OVERDUE_RESTRICTED": 0,
                "CREDIT_EXCEEDED": 0,
                "CREDIT_LIMIT_REACHED": 0,
                "CREDIT_NEAR_LIMIT": 0,
                "CREDIT_AVAILABLE": 0,
                "UNLIMITED_CREDIT": 0,
            }
            total_exposure = Decimal("0.00")
            total_limit = Decimal("0.00")
            customer_reports = []

            for cust in customers:
                exp = self.calculate_customer_credit_exposure(
                    company_id=company_id,
                    customer_account_id=cust.id,
                    session=sess,
                )
                r_status = exp["risk_status"]
                counts[r_status] = counts.get(r_status, 0) + 1
                total_exposure += Decimal(exp["current_net_exposure"])
                if not exp["is_unlimited"]:
                    total_limit += Decimal(exp["credit_limit"])
                customer_reports.append(exp)

            return {
                "company_id": company_id,
                "total_debtor_accounts": len(customers),
                "total_credit_limit": str(total_limit),
                "total_exposure": str(total_exposure),
                "risk_counts": counts,
                "credit_hold_count": counts["CREDIT_HOLD"],
                "overdue_restricted_count": counts["OVERDUE_RESTRICTED"],
                "credit_exceeded_count": counts["CREDIT_EXCEEDED"],
                "near_limit_count": counts["CREDIT_NEAR_LIMIT"],
                "customers": customer_reports,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)
