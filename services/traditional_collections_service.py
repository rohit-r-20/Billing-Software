"""
Traditional Collections Service — Operational Accounts Receivable Follow-up Engine
Anti-Matrix Billing V2 / Alpha Billing V2 Core Architecture (Phase 2F.2C-4.8 Gate B2)

Strict Architectural Rules:
1. Strictly operational: A Promise to Pay is NOT cash, NOT a receipt, and NOT an accounting entry.
2. Zero mutation of General Ledger, AR balances, invoice payment statuses, or credit exposure.
3. Reuses authoritative AR and payment engines:
   - TraditionalARAgeingService.get_overdue_receivables()
   - TraditionalPaymentService.get_customer_invoice_outstanding()
4. Multi-invoice commitments use normalized promise_to_pay_invoices.
5. Rescheduling chains preserve complete historical commitments without in-place overwrites.
6. Receipt reconciliation requires verified POSTED CustomerReceipt records.
7. Full tenant isolation (company_id, branch_id) on all operations.
"""

from __future__ import annotations

import uuid
import json
from decimal import Decimal
from datetime import datetime, date
from typing import Optional, Dict, Any, List, Set, Tuple

from sqlalchemy import select, and_, or_, func, text, update as sa_update
from sqlalchemy.orm import Session

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    CollectionActivity,
    PromiseToPay,
    PromiseToPayInvoice,
    PromiseStatusHistory,
    PromiseStatus,
    AuditLog,
    utc_now,
)
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_ar_ageing_service import TraditionalARAgeingService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_accounting_service import TraditionalAccountingService


# ------------------------------------------------------------------------------
# Domain Exceptions
# ------------------------------------------------------------------------------

class CollectionsError(Exception):
    """Base exception for collections module errors."""
    pass


class CollectionsValidationError(CollectionsError, ValueError):
    """Raised when validation of collections data fails."""
    pass


class PromiseNotFoundError(CollectionsError, ValueError):
    """Raised when a requested promise-to-pay record is not found."""
    pass


class InvalidPromiseStateTransitionError(CollectionsError, ValueError):
    """Raised when an invalid lifecycle transition is attempted on a promise."""
    pass


class CircularRescheduleError(CollectionsError, ValueError):
    """Raised when a rescheduling chain would create a cyclic dependency."""
    pass


class ReceiptReconciliationError(CollectionsError, ValueError):
    """Raised when a promise cannot be reconciled with a customer receipt."""
    pass


class PartialReceiptError(ReceiptReconciliationError):
    """Raised when receipt amount is insufficient to fulfill the promise commitment."""
    pass


# ------------------------------------------------------------------------------
# Valid Enumerations & Metadata
# ------------------------------------------------------------------------------

class ActivityType:
    CALL = "CALL"
    VISIT = "VISIT"
    EMAIL = "EMAIL"
    SMS = "SMS"
    WHATSAPP = "WHATSAPP"
    NOTE = "NOTE"
    REMINDER_NOTICE = "REMINDER_NOTICE"
    DEMAND_LETTER = "DEMAND_LETTER"

    ALL = {CALL, VISIT, EMAIL, SMS, WHATSAPP, NOTE, REMINDER_NOTICE, DEMAND_LETTER}


class ContactMethod:
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    VISIT = "VISIT"
    SMS = "SMS"
    WHATSAPP = "WHATSAPP"
    LETTER = "LETTER"
    PORTAL = "PORTAL"
    NOTE = "NOTE"

    ALL = {PHONE, EMAIL, VISIT, SMS, WHATSAPP, LETTER, PORTAL, NOTE}


class FollowUpOutcome:
    PROMISE_TO_PAY = "PROMISE_TO_PAY"
    CALL_BACK = "CALL_BACK"
    DISPUTE = "DISPUTE"
    NO_ANSWER = "NO_ANSWER"
    ESCALATED = "ESCALATED"
    RESOLVED = "RESOLVED"
    REFUSED_PAYMENT = "REFUSED_PAYMENT"

    ALL = {PROMISE_TO_PAY, CALL_BACK, DISPUTE, NO_ANSWER, ESCALATED, RESOLVED, REFUSED_PAYMENT}


def _normalize_date(d_str: Optional[str]) -> Optional[str]:
    """
    Normalizes YYYY-MM-DD or DD-MM-YYYY dates into YYYY-MM-DD,
    strictly validating calendar correctness (rejecting invalid leap years,
    out-of-range days, out-of-range months, and malformed strings).
    Raises CollectionsValidationError on invalid dates.
    """
    if not d_str or not str(d_str).strip():
        return None
    s = str(d_str).strip()

    # 1. Try strict YYYY-MM-DD parsing
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        pass

    # 2. Try strict DD-MM-YYYY parsing
    try:
        dt = datetime.strptime(s, "%d-%m-%Y")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        pass

    # 3. Try ISO datetime with timestamp / optional UTC Zulu
    try:
        clean_s = s.replace("Z", "+00:00") if s.endswith("Z") else s
        dt = datetime.fromisoformat(clean_s)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        pass

    raise CollectionsValidationError(
        f"Invalid calendar date '{d_str}'. Expected valid YYYY-MM-DD or DD-MM-YYYY date."
    )


def _today_str() -> str:
    """Returns today's date in YYYY-MM-DD format (UTC)."""
    return utc_now().strftime("%Y-%m-%d")


# ------------------------------------------------------------------------------
# TraditionalCollectionsService Implementation
# ------------------------------------------------------------------------------

class TraditionalCollectionsService:
    """
    Operational Collections Management and Receivables Follow-up service.
    Coordinates overdue collection workflows, activity logging, promise-to-pay
    lifecycles, receipt reconciliation, and collector assignments.
    """

    def __init__(
        self,
        db_manager: TraditionalDatabaseManager,
        payment_service: Optional[TraditionalPaymentService] = None,
        ar_ageing_service: Optional[TraditionalARAgeingService] = None,
        customer_credit_service: Optional[TraditionalCustomerCreditService] = None,
        accounting_service: Optional[TraditionalAccountingService] = None,
    ):
        self.db = db_manager
        if payment_service is None and db_manager is not None:
            self.payment_service = TraditionalPaymentService(
                db_manager=db_manager,
                accounting_service=accounting_service,
            )
        else:
            self.payment_service = payment_service
        self.ar_ageing_service = ar_ageing_service
        self.customer_credit_service = customer_credit_service
        self.accounting_service = accounting_service

    # ==========================================================================
    # Validation Helpers
    # ==========================================================================

    def _validate_customer(self, session: Session, company_id: str, customer_id: str) -> Account:
        if not customer_id:
            raise CollectionsValidationError("customer_account_id is required.")
        customer = session.scalar(
            select(Account).where(and_(Account.company_id == company_id, Account.id == customer_id))
        )
        if not customer:
            raise CollectionsValidationError(f"Customer account '{customer_id}' not found in company '{company_id}'.")
        return customer

    def _validate_invoice(
        self, session: Session, company_id: str, invoice_id: str, customer_id: Optional[str] = None
    ) -> SaleInvoice:
        if not invoice_id:
            raise CollectionsValidationError("invoice_id is required.")
        invoice = session.scalar(
            select(SaleInvoice).where(and_(SaleInvoice.company_id == company_id, SaleInvoice.id == invoice_id))
        )
        if not invoice:
            raise CollectionsValidationError(f"Sale invoice '{invoice_id}' not found in company '{company_id}'.")
        if customer_id and invoice.account_id != customer_id:
            raise CollectionsValidationError(
                f"Invoice '{invoice.voucher_number}' belongs to account '{invoice.account_id}', not '{customer_id}'."
            )
        return invoice

    def _validate_eligible_invoice_for_promise(
        self,
        session: Session,
        company_id: str,
        invoice_id: str,
        customer_id: str,
        promised_amount: Decimal,
        branch_id: Optional[str] = None,
    ) -> SaleInvoice:
        """
        Authoritative validation of invoice eligibility for Promise-to-Pay creation (M-5).
        Rejects:
        - Non-existent invoices.
        - Cross-company or customer-mismatched invoices.
        - Cross-branch invoices if branch_id is specified.
        - CANCELLED or VOID invoices.
        - Settled or zero-outstanding invoices (<= 0.00).
        - Promised amounts exceeding current outstanding balance.
        """
        inv = self._validate_invoice(session, company_id, invoice_id, customer_id)
        if branch_id and inv.branch_id and inv.branch_id != branch_id:
            raise CollectionsValidationError(
                f"Invoice '{inv.voucher_number}' belongs to branch '{inv.branch_id}', not '{branch_id}'."
            )

        inv_status = str(inv.status or "").strip().upper()
        if inv_status in ("CANCELLED", "VOID"):
            raise CollectionsValidationError(
                f"Cannot create promise to pay for {inv_status} invoice '{inv.voucher_number}'."
            )

        pay_svc = self.payment_service
        if not pay_svc:
            pay_svc = TraditionalPaymentService(
                db_manager=self.db,
                accounting_service=self.accounting_service,
            )

        out_info = pay_svc.get_customer_invoice_outstanding(
            company_id=company_id,
            invoice_id=invoice_id,
            session=session,
        )
        out_amt = Decimal(str(out_info.get("outstanding_amount", "0.00")))
        is_settled = bool(out_info.get("is_settled", False))

        if out_amt <= Decimal("0.00") or is_settled:
            raise CollectionsValidationError(
                f"Invoice '{inv.voucher_number}' has zero or settled outstanding balance (outstanding: {out_amt}). Cannot create promise to pay."
            )
        if promised_amount > out_amt:
            raise CollectionsValidationError(
                f"Promised amount {promised_amount} exceeds current invoice outstanding {out_amt} for '{inv.voucher_number}'."
            )
        return inv

    def _validate_user(
        self, session: Session, company_id: str, user_id: Optional[str], field_name: str = "assigned_user_id"
    ) -> Optional[User]:
        if not user_id:
            return None
        user = session.scalar(
            select(User).where(and_(User.company_id == company_id, User.id == user_id))
        )
        if not user:
            raise CollectionsValidationError(f"{field_name} '{user_id}' not found in company '{company_id}'.")
        return user

    def _lock_promise(self, session: Session, company_id: str, promise_id: str) -> Optional[PromiseToPay]:
        """Loads a PromiseToPay row with row-level lock on PostgreSQL (SQLite uses BEGIN IMMEDIATE)."""
        query = select(PromiseToPay).where(
            and_(PromiseToPay.company_id == company_id, PromiseToPay.id == promise_id)
        )
        if not self.db.is_sqlite:
            query = query.with_for_update()
        return session.scalar(query)

    def _lock_receipt(self, session: Session, company_id: str, receipt_id: str) -> Optional[CustomerReceipt]:
        """Loads a CustomerReceipt row with row-level lock on PostgreSQL (SQLite uses BEGIN IMMEDIATE)."""
        query = select(CustomerReceipt).where(
            and_(CustomerReceipt.company_id == company_id, CustomerReceipt.id == receipt_id)
        )
        if not self.db.is_sqlite:
            query = query.with_for_update()
        return session.scalar(query)

    def _evaluate_receipt_for_promise(
        self,
        sess: Session,
        company_id: str,
        promise: PromiseToPay,
        receipt: CustomerReceipt,
    ) -> Decimal:
        """
        Validates customer, receipt status, allocation matching, and unconsumed receipt capacity
        so a single receipt cannot double-count or resolve multiple independent promises.
        Returns the qualifying unconsumed monetary amount or raises ReceiptReconciliationError / PartialReceiptError.
        """
        if receipt.customer_account_id != promise.customer_account_id:
            raise ReceiptReconciliationError(
                f"Receipt belongs to customer '{receipt.customer_account_id}', but promise belongs to '{promise.customer_account_id}'."
            )

        if receipt.status != "POSTED":
            raise ReceiptReconciliationError(
                f"Cannot reconcile with receipt in status '{receipt.status}'. Only POSTED receipts are eligible."
            )

        kept_q = (
            select(PromiseToPay)
            .where(
                and_(
                    PromiseToPay.company_id == company_id,
                    PromiseToPay.resolved_receipt_id == receipt.id,
                    PromiseToPay.status == PromiseStatus.KEPT,
                    PromiseToPay.id != promise.id,
                )
            )
            .order_by(PromiseToPay.id.asc())
        )
        if not self.db.is_sqlite:
            kept_q = kept_q.with_for_update()
        other_kept = sess.scalars(kept_q).all()

        # Any prior account-level reconciliation consumes the receipt as a whole.
        prior_account_level = next((o for o in other_kept if not o.invoice_id and not o.promise_invoices), None)
        if prior_account_level:
            raise ReceiptReconciliationError(
                f"Receipt '{receipt.voucher_number}' has already been used to resolve promise '{prior_account_level.id}'."
            )

        consumed_total = Decimal("0.00")
        consumed_by_invoice: Dict[str, Decimal] = {}
        for o in other_kept:
            if o.invoice_id:
                used = Decimal(str(o.promised_amount or "0.00")).quantize(Decimal("0.01"))
                consumed_by_invoice[o.invoice_id] = consumed_by_invoice.get(o.invoice_id, Decimal("0.00")) + used
                consumed_total += used
            elif o.promise_invoices:
                for pi in o.promise_invoices:
                    used = Decimal(str(pi.allocated_amount or "0.00")).quantize(Decimal("0.01"))
                    consumed_by_invoice[pi.invoice_id] = consumed_by_invoice.get(pi.invoice_id, Decimal("0.00")) + used
                    consumed_total += used

        receipt_total = Decimal(str(receipt.total_amount or "0.00")).quantize(Decimal("0.01"))
        remaining_receipt_total = max(Decimal("0.00"), receipt_total - consumed_total)

        if promise.invoice_id:
            raw_alloc = sess.scalar(
                select(func.sum(ReceiptAllocation.allocated_amount)).where(
                    and_(
                        ReceiptAllocation.receipt_id == receipt.id,
                        ReceiptAllocation.invoice_id == promise.invoice_id,
                    )
                )
            )
            raw_alloc_dec = Decimal(str(raw_alloc or "0.00")).quantize(Decimal("0.01"))
            if raw_alloc_dec <= Decimal("0.00"):
                raise ReceiptReconciliationError(
                    f"Receipt '{receipt.voucher_number}' has zero allocation to the promised invoice '{promise.invoice_id}'."
                )

            already_used_inv = consumed_by_invoice.get(promise.invoice_id, Decimal("0.00"))
            avail_inv = max(Decimal("0.00"), raw_alloc_dec - already_used_inv)
            qualifying_amount = min(avail_inv, remaining_receipt_total)
            if qualifying_amount <= Decimal("0.00"):
                raise ReceiptReconciliationError(
                    f"Receipt '{receipt.voucher_number}' allocation for invoice '{promise.invoice_id}' has already been consumed by existing reconciled promises."
                )
        elif promise.promise_invoices:
            alloc_rows = sess.scalars(
                select(ReceiptAllocation).where(ReceiptAllocation.receipt_id == receipt.id)
            ).all()
            alloc_map: Dict[str, Decimal] = {}
            for row in alloc_rows:
                alloc_map[row.invoice_id] = alloc_map.get(row.invoice_id, Decimal("0.00")) + Decimal(
                    str(row.allocated_amount or "0.00")
                ).quantize(Decimal("0.01"))

            raw_sum = sum(
                (alloc_map.get(p_inv.invoice_id, Decimal("0.00")) for p_inv in promise.promise_invoices),
                Decimal("0.00"),
            )
            if raw_sum <= Decimal("0.00"):
                raise ReceiptReconciliationError(
                    f"Receipt '{receipt.voucher_number}' has zero allocation to any of the promised invoices."
                )

            matched_sum = Decimal("0.00")
            for p_inv in promise.promise_invoices:
                inv_alloc = alloc_map.get(p_inv.invoice_id, Decimal("0.00"))
                inv_avail = max(Decimal("0.00"), inv_alloc - consumed_by_invoice.get(p_inv.invoice_id, Decimal("0.00")))
                inv_req = Decimal(str(p_inv.allocated_amount or "0.00")).quantize(Decimal("0.01"))
                matched_sum += min(inv_req, inv_avail)

            qualifying_amount = min(matched_sum, remaining_receipt_total)
            if qualifying_amount <= Decimal("0.00"):
                raise ReceiptReconciliationError(
                    f"Receipt '{receipt.voucher_number}' allocations for the promised invoices have already been consumed."
                )
        else:
            # Account-level promises cannot reuse a receipt already committed to another promise.
            if other_kept:
                raise ReceiptReconciliationError(
                    f"Receipt '{receipt.voucher_number}' has already been resolved against existing promise(s) and cannot be reused."
                )
            qualifying_amount = receipt_total

        if qualifying_amount < Decimal(str(promise.promised_amount)).quantize(Decimal("0.01")):
            raise PartialReceiptError(
                f"Receipt qualifying amount ({qualifying_amount}) is less than promised amount ({promise.promised_amount}). Partial payments do not fulfill the promise."
            )
        return qualifying_amount

    def _record_audit_log(
        self,
        session: Session,
        company_id: str,
        user_id: Optional[str],
        event_type: str,
        entity_type: str,
        entity_id: str,
        payload: Dict[str, Any],
    ) -> None:
        """Safely records an audit log entry in the current transaction."""
        audit = AuditLog(
            id=str(uuid.uuid4()),
            company_id=company_id,
            user_id=user_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            payload_json=json.dumps(payload, default=str),
            created_at=utc_now(),
        )
        session.add(audit)

    # ==========================================================================
    # Domain 1: Collections Dashboard & Worklist
    # ==========================================================================

    def get_collections_worklist(
        self,
        company_id: str,
        filter_type: str = "ALL",
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        assigned_user_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves the operational collections worklist combining authoritative
        overdue receivables with scheduled follow-ups and active promises to pay.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> Dict[str, Any]:
            # 1. Authoritative overdue receivables query
            overdue_items = []
            if self.ar_ageing_service:
                ar_data = self.ar_ageing_service.get_overdue_receivables(
                    company_id=company_id,
                    as_of_date=norm_date,
                    branch_id=branch_id,
                    session=sess,
                )
                overdue_items = ar_data.get("invoices", [])

            # Index overdue items by customer_id
            customer_overdue_map: Dict[str, Dict[str, Any]] = {}
            for item in overdue_items:
                cust_id = item.get("customer_id") or item.get("customer_account_id") or item.get("account_id")
                if not cust_id:
                    continue
                if cust_id not in customer_overdue_map:
                    customer_overdue_map[cust_id] = {
                        "customer_id": cust_id,
                        "customer_code": item.get("customer_code", ""),
                        "customer_name": item.get("customer_name") or item.get("party_name", ""),
                        "total_overdue": Decimal("0.00"),
                        "max_days_overdue": 0,
                        "invoice_count": 0,
                        "invoices": [],
                    }
                entry = customer_overdue_map[cust_id]
                amt = Decimal(str(item.get("outstanding_amount", "0.00")))
                entry["total_overdue"] += amt
                entry["invoice_count"] += 1
                days = int(item.get("days_overdue", 0))
                if days > entry["max_days_overdue"]:
                    entry["max_days_overdue"] = days
                entry["invoices"].append(item)

            # 2. Query scheduled follow-ups
            followup_query = select(CollectionActivity).where(
                and_(
                    CollectionActivity.company_id == company_id,
                    CollectionActivity.next_followup_date.isnot(None),
                )
            )
            if branch_id:
                followup_query = followup_query.where(CollectionActivity.branch_id == branch_id)
            if assigned_user_id:
                followup_query = followup_query.where(CollectionActivity.assigned_user_id == assigned_user_id)

            activities = sess.scalars(followup_query.order_by(CollectionActivity.next_followup_date.asc())).all()

            # Group scheduled follow-ups by customer
            cust_followup_activities: Dict[str, List[CollectionActivity]] = {}
            cust_latest_activity: Dict[str, CollectionActivity] = {}
            for act in activities:
                cid = act.customer_account_id
                if cid not in cust_followup_activities:
                    cust_followup_activities[cid] = []
                cust_followup_activities[cid].append(act)

                # Keep track of most recently recorded activity for last_activity metadata
                if cid not in cust_latest_activity or (
                    (act.activity_date or "") > (cust_latest_activity[cid].activity_date or "")
                ):
                    cust_latest_activity[cid] = act

            # Determine operational follow-up per customer (prioritizing overdue over upcoming)
            cust_active_followup: Dict[str, Tuple[str, Optional[str], Optional[CollectionActivity]]] = {}
            for cid, fu_list in cust_followup_activities.items():
                overdue_fus = [f for f in fu_list if f.next_followup_date and f.next_followup_date < norm_date]
                if overdue_fus:
                    earliest_od = min(overdue_fus, key=lambda f: f.next_followup_date)
                    cust_active_followup[cid] = ("OVERDUE", earliest_od.next_followup_date, earliest_od)
                    continue

                today_fus = [f for f in fu_list if f.next_followup_date == norm_date]
                if today_fus:
                    cust_active_followup[cid] = ("DUE_TODAY", norm_date, today_fus[0])
                    continue

                upcoming_fus = [f for f in fu_list if f.next_followup_date and f.next_followup_date > norm_date]
                if upcoming_fus:
                    earliest_up = min(upcoming_fus, key=lambda f: f.next_followup_date)
                    cust_active_followup[cid] = ("UPCOMING", earliest_up.next_followup_date, earliest_up)
                    continue

                cust_active_followup[cid] = ("NONE", None, None)

            # 3. Query active promises to pay
            ptp_query = select(PromiseToPay).where(
                and_(
                    PromiseToPay.company_id == company_id,
                    PromiseToPay.status.in_([PromiseStatus.PENDING, PromiseStatus.BROKEN]),
                )
            )
            if branch_id:
                ptp_query = ptp_query.where(PromiseToPay.branch_id == branch_id)
            if assigned_user_id:
                ptp_query = ptp_query.where(PromiseToPay.assigned_user_id == assigned_user_id)

            promises = sess.scalars(ptp_query.order_by(PromiseToPay.promise_date.asc())).all()

            cust_active_promises: Dict[str, List[PromiseToPay]] = {}
            for p in promises:
                cid = p.customer_account_id
                if cid not in cust_active_promises:
                    cust_active_promises[cid] = []
                cust_active_promises[cid].append(p)

            # 4. Synthesize worklist rows
            all_customer_ids = set(customer_overdue_map.keys()) | set(cust_active_followup.keys()) | set(cust_active_promises.keys())

            # Load account details for missing entries
            missing_cust_ids = all_customer_ids - set(customer_overdue_map.keys())
            if missing_cust_ids:
                accounts = sess.scalars(
                    select(Account).where(and_(Account.company_id == company_id, Account.id.in_(missing_cust_ids)))
                ).all()
                for acc in accounts:
                    customer_overdue_map[acc.id] = {
                        "customer_id": acc.id,
                        "customer_code": acc.code,
                        "customer_name": acc.name,
                        "total_overdue": Decimal("0.00"),
                        "max_days_overdue": 0,
                        "invoice_count": 0,
                        "invoices": [],
                    }

            worklist_rows = []
            for cust_id, od_info in customer_overdue_map.items():
                fu_info = cust_active_followup.get(cust_id)
                followup_status, next_date, act = fu_info if fu_info else ("NONE", None, None)
                latest_act = cust_latest_activity.get(cust_id) or act
                ptp_list = cust_active_promises.get(cust_id, [])

                # Check promise status
                pending_ptp = next((p for p in ptp_list if p.status == PromiseStatus.PENDING), None)
                broken_ptp = next((p for p in ptp_list if p.status == PromiseStatus.BROKEN), None)

                # Check if pending promise has date < norm_date (read-only broken flag)
                is_broken = broken_ptp is not None or (pending_ptp is not None and pending_ptp.promise_date < norm_date)

                # Filter condition evaluation
                include = True
                if filter_type == "OVERDUE":
                    include = od_info["total_overdue"] > Decimal("0.00")
                elif filter_type == "FOLLOWUPS_DUE_TODAY":
                    include = followup_status == "DUE_TODAY"
                elif filter_type == "OVERDUE_FOLLOWUPS":
                    include = followup_status == "OVERDUE"
                elif filter_type == "PENDING_PROMISES":
                    include = pending_ptp is not None and pending_ptp.promise_date >= norm_date
                elif filter_type == "BROKEN_PROMISES":
                    include = is_broken
                elif filter_type == "MY_ASSIGNMENTS":
                    include = bool(
                        assigned_user_id and (
                            (act and act.assigned_user_id == assigned_user_id) or
                            (latest_act and latest_act.assigned_user_id == assigned_user_id) or
                            (pending_ptp and pending_ptp.assigned_user_id == assigned_user_id)
                        )
                    )

                if include:
                    # Optional customer credit profile risk
                    risk_status = "NORMAL"
                    if self.customer_credit_service:
                        try:
                            risk_info = self.customer_credit_service.calculate_customer_credit_exposure(
                                company_id=company_id, customer_account_id=cust_id, as_of_date=norm_date, session=sess
                            )
                            risk_status = risk_info.get("risk_status", "NORMAL")
                        except Exception:
                            risk_status = "NORMAL"

                    assigned_uid = (
                        act.assigned_user_id if (act and act.assigned_user_id)
                        else (latest_act.assigned_user_id if (latest_act and latest_act.assigned_user_id)
                        else (pending_ptp.assigned_user_id if pending_ptp else None))
                    )
                    assigned_uname = (
                        act.assigned_user.username if (act and act.assigned_user)
                        else (latest_act.assigned_user.username if (latest_act and latest_act.assigned_user) else None)
                    )

                    worklist_rows.append({
                        "customer_id": cust_id,
                        "customer_code": od_info["customer_code"],
                        "customer_name": od_info["customer_name"],
                        "total_overdue": str(od_info["total_overdue"]),
                        "max_days_overdue": od_info["max_days_overdue"],
                        "overdue_invoice_count": od_info["invoice_count"],
                        "risk_status": risk_status,
                        "next_followup_date": next_date,
                        "followup_status": followup_status,
                        "last_activity_date": latest_act.activity_date if latest_act else None,
                        "last_activity_type": latest_act.activity_type if latest_act else None,
                        "last_activity_outcome": latest_act.outcome if latest_act else None,
                        "assigned_user_id": assigned_uid,
                        "assigned_username": assigned_uname,
                        "active_promise": {
                            "id": pending_ptp.id,
                            "promised_amount": str(pending_ptp.promised_amount),
                            "promise_date": pending_ptp.promise_date,
                            "status": "OVERDUE" if (pending_ptp.promise_date < norm_date) else pending_ptp.status,
                            "reschedule_count": pending_ptp.reschedule_count,
                        } if pending_ptp else None,
                        "has_broken_promise": is_broken,
                        "invoices": od_info["invoices"],
                    })

            # Sort: Priority given to OVERDUE follow-ups, then DUE_TODAY, then highest overdue amount
            def _sort_key(row):
                f_rank = {"OVERDUE": 0, "DUE_TODAY": 1, "UPCOMING": 2, "NONE": 3}.get(row["followup_status"], 4)
                return (f_rank, -Decimal(row["total_overdue"]))

            worklist_rows.sort(key=_sort_key)

            total_records = len(worklist_rows)
            paginated = worklist_rows[offset : offset + limit]

            return {
                "as_of_date": norm_date,
                "filter_type": filter_type,
                "total_records": total_records,
                "limit": limit,
                "offset": offset,
                "rows": paginated,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_collections_summary(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Calculates operational portfolio KPI summary metrics.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> Dict[str, Any]:
            # 1. Total overdue amount from authoritative AR engine
            total_overdue = Decimal("0.00")
            overdue_cust_count = 0
            if self.ar_ageing_service:
                ar_data = self.ar_ageing_service.get_overdue_receivables(
                    company_id=company_id, as_of_date=norm_date, branch_id=branch_id, session=sess
                )
                total_overdue = Decimal(str(ar_data.get("total_overdue_amount", "0.00")))
                unique_custs = {
                    (inv.get("customer_id") or inv.get("customer_account_id"))
                    for inv in ar_data.get("invoices", [])
                    if (inv.get("customer_id") or inv.get("customer_account_id"))
                }
                overdue_cust_count = len(unique_custs)

            # 2. Follow-ups counts
            f_base = select(CollectionActivity).where(
                and_(CollectionActivity.company_id == company_id, CollectionActivity.next_followup_date.isnot(None))
            )
            if branch_id:
                f_base = f_base.where(CollectionActivity.branch_id == branch_id)

            due_today_conditions = [
                CollectionActivity.company_id == company_id,
                CollectionActivity.next_followup_date == norm_date,
            ]
            if branch_id:
                due_today_conditions.append(CollectionActivity.branch_id == branch_id)

            due_today_count = sess.scalar(
                select(func.count(CollectionActivity.id)).where(and_(*due_today_conditions))
            ) or 0

            overdue_fu_conditions = [
                CollectionActivity.company_id == company_id,
                CollectionActivity.next_followup_date < norm_date,
            ]
            if branch_id:
                overdue_fu_conditions.append(CollectionActivity.branch_id == branch_id)

            overdue_followup_count = sess.scalar(
                select(func.count(CollectionActivity.id)).where(and_(*overdue_fu_conditions))
            ) or 0

            # 3. Promises stats
            p_base = select(PromiseToPay).where(PromiseToPay.company_id == company_id)
            if branch_id:
                p_base = p_base.where(PromiseToPay.branch_id == branch_id)

            all_promises = sess.scalars(p_base).all()

            pending_count = 0
            pending_amount = Decimal("0.00")
            broken_count = 0
            broken_amount = Decimal("0.00")
            kept_count = 0
            kept_amount = Decimal("0.00")

            for p in all_promises:
                if p.status == PromiseStatus.PENDING:
                    if p.promise_date < norm_date:
                        broken_count += 1
                        broken_amount += p.promised_amount
                    else:
                        pending_count += 1
                        pending_amount += p.promised_amount
                elif p.status == PromiseStatus.BROKEN:
                    broken_count += 1
                    broken_amount += p.promised_amount
                elif p.status == PromiseStatus.KEPT:
                    kept_count += 1
                    kept_amount += (p.resolved_amount or p.promised_amount)

            # PTP Success Rate %
            resolved_total = kept_count + broken_count
            success_rate = (
                round(float((Decimal(kept_count) / Decimal(resolved_total)) * 100), 1)
                if resolved_total > 0
                else 0.0
            )

            return {
                "as_of_date": norm_date,
                "total_overdue_amount": str(total_overdue),
                "total_overdue_customers_count": overdue_cust_count,
                "followups_due_today_count": due_today_count,
                "overdue_followups_count": overdue_followup_count,
                "pending_promises_count": pending_count,
                "pending_promises_amount": str(pending_amount),
                "broken_promises_count": broken_count,
                "broken_promises_amount": str(broken_amount),
                "kept_promises_count": kept_count,
                "kept_promises_amount": str(kept_amount),
                "ptp_success_rate_percent": success_rate,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # ==========================================================================
    # Domain 2: Collection Activities
    # ==========================================================================

    def record_collection_activity(
        self,
        company_id: str,
        customer_account_id: str,
        activity_type: str,
        contact_method: str,
        outcome: str,
        notes: Optional[str] = None,
        activity_date: Optional[str] = None,
        next_followup_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        invoice_id: Optional[str] = None,
        invoice_reference: Optional[str] = None,
        contact_person: Optional[str] = None,
        contact_phone: Optional[str] = None,
        assigned_user_id: Optional[str] = None,
        recorded_by_user_id: Optional[str] = None,
        promise_payload: Optional[Dict[str, Any]] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Records an operational collection follow-up activity.
        If outcome is PROMISE_TO_PAY and promise_payload is provided, atomically
        creates and links the associated PromiseToPay record in the same transaction.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")
        if not customer_account_id:
            raise CollectionsValidationError("customer_account_id is required.")

        clean_type = str(activity_type or "").strip().upper()
        if clean_type not in ActivityType.ALL:
            raise CollectionsValidationError(f"Invalid activity_type '{activity_type}'. Valid: {sorted(ActivityType.ALL)}")

        clean_method = str(contact_method or "").strip().upper()
        if clean_method not in ContactMethod.ALL:
            raise CollectionsValidationError(f"Invalid contact_method '{contact_method}'. Valid: {sorted(ContactMethod.ALL)}")

        clean_outcome = str(outcome or "").strip().upper()
        if clean_outcome not in FollowUpOutcome.ALL:
            raise CollectionsValidationError(f"Invalid outcome '{outcome}'. Valid: {sorted(FollowUpOutcome.ALL)}")

        act_date = _normalize_date(activity_date) or _today_str()
        next_date = _normalize_date(next_followup_date)

        if next_date and next_date < act_date:
            raise CollectionsValidationError(f"next_followup_date ({next_date}) cannot be prior to activity_date ({act_date}).")

        def _execute(sess: Session) -> Dict[str, Any]:
            # Validate customer
            cust = self._validate_customer(sess, company_id, customer_account_id)

            # Validate optional invoice
            inv = None
            if invoice_id:
                inv = self._validate_invoice(sess, company_id, invoice_id, customer_account_id)
                if branch_id and inv.branch_id and inv.branch_id != branch_id:
                    raise CollectionsValidationError(f"Invoice belongs to branch '{inv.branch_id}', not '{branch_id}'.")

            # Validate users
            self._validate_user(sess, company_id, assigned_user_id, "assigned_user_id")
            self._validate_user(sess, company_id, recorded_by_user_id, "recorded_by_user_id")

            # Duplicate submission protection: check if identical activity logged in past 5 seconds
            five_seconds_ago = utc_now().timestamp() - 5.0
            existing_dupe = sess.scalar(
                select(CollectionActivity).where(
                    and_(
                        CollectionActivity.company_id == company_id,
                        CollectionActivity.customer_account_id == customer_account_id,
                        CollectionActivity.activity_type == clean_type,
                        CollectionActivity.contact_method == clean_method,
                        CollectionActivity.outcome == clean_outcome,
                        CollectionActivity.recorded_by_user_id == recorded_by_user_id,
                        CollectionActivity.activity_date == act_date,
                    )
                ).order_by(CollectionActivity.created_at.desc())
            )
            if existing_dupe and existing_dupe.created_at.timestamp() >= five_seconds_ago:
                return self._activity_to_dict(existing_dupe)

            act_id = str(uuid.uuid4())
            activity = CollectionActivity(
                id=act_id,
                company_id=company_id,
                branch_id=branch_id,
                customer_account_id=customer_account_id,
                invoice_id=invoice_id,
                invoice_reference=invoice_reference or (inv.voucher_number if inv else None),
                activity_type=clean_type,
                contact_method=clean_method,
                contact_person=contact_person,
                contact_phone=contact_phone,
                outcome=clean_outcome,
                notes=notes,
                activity_date=act_date,
                activity_timestamp=utc_now(),
                next_followup_date=next_date,
                assigned_user_id=assigned_user_id,
                recorded_by_user_id=recorded_by_user_id,
            )
            sess.add(activity)
            sess.flush()

            # Atomically create promise if outcome is PROMISE_TO_PAY and payload provided
            created_promise = None
            if clean_outcome == FollowUpOutcome.PROMISE_TO_PAY and promise_payload:
                created_promise = self.create_promise_to_pay(
                    company_id=company_id,
                    customer_account_id=customer_account_id,
                    promised_amount=promise_payload["promised_amount"],
                    promise_date=promise_payload["promise_date"],
                    notes=promise_payload.get("notes"),
                    branch_id=branch_id,
                    invoice_id=invoice_id or promise_payload.get("invoice_id"),
                    invoice_allocations=promise_payload.get("invoice_allocations"),
                    activity_id=act_id,
                    assigned_user_id=assigned_user_id,
                    created_by_user_id=recorded_by_user_id,
                    session=sess,
                )

            # Audit log
            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=recorded_by_user_id,
                event_type="COLLECTION_ACTIVITY_RECORDED",
                entity_type="COLLECTION_ACTIVITY",
                entity_id=act_id,
                payload={
                    "customer_id": customer_account_id,
                    "activity_type": clean_type,
                    "contact_method": clean_method,
                    "outcome": clean_outcome,
                    "activity_date": act_date,
                    "next_followup_date": next_date,
                    "promise_id": created_promise["id"] if created_promise else None,
                },
            )

            res = self._activity_to_dict(activity)
            if created_promise:
                res["linked_promise"] = created_promise
            return res

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def get_customer_activities(
        self,
        company_id: str,
        customer_id: str,
        limit: int = 50,
        offset: int = 0,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves chronological activity history for a debtor."""
        if not company_id or not customer_id:
            raise CollectionsValidationError("company_id and customer_id are required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = (
                select(CollectionActivity)
                .where(
                    and_(
                        CollectionActivity.company_id == company_id,
                        CollectionActivity.customer_account_id == customer_id,
                    )
                )
            )
            if branch_id:
                query = query.where(CollectionActivity.branch_id == branch_id)
            query = (
                query
                .order_by(CollectionActivity.activity_date.desc(), CollectionActivity.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            items = sess.scalars(query).all()
            return [self._activity_to_dict(a) for a in items]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_invoice_activities(
        self,
        company_id: str,
        invoice_id: str,
        limit: int = 50,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves activities associated with a specific invoice."""
        if not company_id or not invoice_id:
            raise CollectionsValidationError("company_id and invoice_id are required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            inv = sess.scalar(
                select(SaleInvoice).where(
                    and_(SaleInvoice.company_id == company_id, SaleInvoice.id == invoice_id)
                )
            )
            if not inv:
                raise CollectionsValidationError(f"Sale invoice '{invoice_id}' not found in company '{company_id}'.")
            if branch_id and inv.branch_id and inv.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: invoice belongs to branch '{inv.branch_id}', not '{branch_id}'.")

            query = (
                select(CollectionActivity)
                .where(
                    and_(
                        CollectionActivity.company_id == company_id,
                        CollectionActivity.invoice_id == invoice_id,
                    )
                )
            )
            if branch_id:
                query = query.where(CollectionActivity.branch_id == branch_id)
            query = (
                query
                .order_by(CollectionActivity.activity_date.desc(), CollectionActivity.created_at.desc())
                .limit(limit)
            )
            items = sess.scalars(query).all()
            return [self._activity_to_dict(a) for a in items]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def _activity_to_dict(self, act: CollectionActivity) -> Dict[str, Any]:
        return {
            "id": act.id,
            "company_id": act.company_id,
            "branch_id": act.branch_id,
            "customer_account_id": act.customer_account_id,
            "customer_name": act.customer_account.name if act.customer_account else None,
            "invoice_id": act.invoice_id,
            "invoice_reference": act.invoice_reference,
            "activity_type": act.activity_type,
            "contact_method": act.contact_method,
            "contact_person": act.contact_person,
            "contact_phone": act.contact_phone,
            "outcome": act.outcome,
            "notes": act.notes,
            "activity_date": act.activity_date,
            "activity_timestamp": act.activity_timestamp.isoformat() if act.activity_timestamp else None,
            "next_followup_date": act.next_followup_date,
            "assigned_user_id": act.assigned_user_id,
            "assigned_username": act.assigned_user.username if act.assigned_user else None,
            "recorded_by_user_id": act.recorded_by_user_id,
            "recorded_by_username": act.recorded_by_user.username if act.recorded_by_user else None,
            "created_at": act.created_at.isoformat() if act.created_at else None,
        }

    # ==========================================================================
    # Domain 3: Promises to Pay
    # ==========================================================================

    def create_promise_to_pay(
        self,
        company_id: str,
        customer_account_id: str,
        promised_amount: Any,
        promise_date: str,
        notes: Optional[str] = None,
        branch_id: Optional[str] = None,
        invoice_id: Optional[str] = None,
        invoice_allocations: Optional[List[Dict[str, Any]]] = None,
        activity_id: Optional[str] = None,
        assigned_user_id: Optional[str] = None,
        created_by_user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Creates an operational promise to pay with optional multi-invoice allocation breakdown.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")
        if not customer_account_id:
            raise CollectionsValidationError("customer_account_id is required.")

        try:
            amt_dec = Decimal(str(promised_amount)).quantize(Decimal("0.01"))
        except Exception:
            raise CollectionsValidationError(f"Invalid promised_amount '{promised_amount}'.")

        if amt_dec <= Decimal("0.00"):
            raise CollectionsValidationError(f"promised_amount must be greater than zero, got {amt_dec}.")

        norm_pdate = _normalize_date(promise_date)
        if not norm_pdate:
            raise CollectionsValidationError("Valid promise_date (YYYY-MM-DD) is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            # Validate customer
            cust = self._validate_customer(sess, company_id, customer_account_id)

            # Validate users
            self._validate_user(sess, company_id, assigned_user_id, "assigned_user_id")
            self._validate_user(sess, company_id, created_by_user_id, "created_by_user_id")

            # Validate single invoice linkage if provided (M-5)
            inv = None
            if invoice_id:
                inv = self._validate_eligible_invoice_for_promise(
                    session=sess,
                    company_id=company_id,
                    invoice_id=invoice_id,
                    customer_id=customer_account_id,
                    promised_amount=amt_dec,
                    branch_id=branch_id,
                )

            # Multi-invoice allocations validation (M-5)
            validated_allocations = []
            if invoice_allocations:
                seen_invoices: Set[str] = set()
                alloc_sum = Decimal("0.00")

                for item in invoice_allocations:
                    i_id = item.get("invoice_id")
                    if not i_id:
                        raise CollectionsValidationError("Each invoice allocation must have an 'invoice_id'.")
                    if i_id in seen_invoices:
                        raise CollectionsValidationError(f"Duplicate invoice_id '{i_id}' in allocation list.")
                    seen_invoices.add(i_id)

                    try:
                        i_amt = Decimal(str(item.get("allocated_amount", "0.00"))).quantize(Decimal("0.01"))
                    except Exception:
                        raise CollectionsValidationError(f"Invalid allocated_amount for invoice '{i_id}'.")

                    if i_amt <= Decimal("0.00"):
                        raise CollectionsValidationError(f"Allocation for invoice '{i_id}' must be positive.")

                    # Validate invoice ownership and eligibility
                    i_inv = self._validate_eligible_invoice_for_promise(
                        session=sess,
                        company_id=company_id,
                        invoice_id=i_id,
                        customer_id=customer_account_id,
                        promised_amount=i_amt,
                        branch_id=branch_id,
                    )

                    alloc_sum += i_amt
                    validated_allocations.append({
                        "invoice_id": i_id,
                        "allocated_amount": i_amt,
                        "notes": item.get("notes"),
                    })

                # Check aggregate sum
                if alloc_sum != amt_dec:
                    raise CollectionsValidationError(
                        f"Sum of invoice allocations ({alloc_sum}) must exactly equal promised_amount ({amt_dec})."
                    )

            # Idempotency / duplicate check: identical customer, amount, date created in past 5s
            five_seconds_ago = utc_now().timestamp() - 5.0
            existing_dupe = sess.scalar(
                select(PromiseToPay).where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.customer_account_id == customer_account_id,
                        PromiseToPay.promised_amount == amt_dec,
                        PromiseToPay.promise_date == norm_pdate,
                        PromiseToPay.status == PromiseStatus.PENDING,
                    )
                ).order_by(PromiseToPay.created_at.desc())
            )
            if existing_dupe and existing_dupe.created_at.timestamp() >= five_seconds_ago:
                return self._promise_to_dict(existing_dupe)

            ptp_id = str(uuid.uuid4())
            promise = PromiseToPay(
                id=ptp_id,
                company_id=company_id,
                branch_id=branch_id,
                customer_account_id=customer_account_id,
                invoice_id=invoice_id,
                activity_id=activity_id,
                promised_amount=amt_dec,
                promise_date=norm_pdate,
                status=PromiseStatus.PENDING,
                notes=notes,
                reschedule_count=0,
                assigned_user_id=assigned_user_id,
                created_by_user_id=created_by_user_id,
            )
            sess.add(promise)
            sess.flush()

            # Add multi-invoice allocations
            for alloc in validated_allocations:
                ptp_inv = PromiseToPayInvoice(
                    id=str(uuid.uuid4()),
                    promise_id=ptp_id,
                    invoice_id=alloc["invoice_id"],
                    allocated_amount=alloc["allocated_amount"],
                    notes=alloc["notes"],
                )
                sess.add(ptp_inv)

            # Record initial status history
            hist = PromiseStatusHistory(
                id=str(uuid.uuid4()),
                promise_id=ptp_id,
                from_status="NONE",
                to_status=PromiseStatus.PENDING,
                action="CREATED",
                action_by_user_id=created_by_user_id,
                action_timestamp=utc_now(),
                notes=notes or "Promise created",
            )
            sess.add(hist)

            # Audit log
            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=created_by_user_id,
                event_type="PROMISE_TO_PAY_CREATED",
                entity_type="PROMISE_TO_PAY",
                entity_id=ptp_id,
                payload={
                    "customer_id": customer_account_id,
                    "promised_amount": str(amt_dec),
                    "promise_date": norm_pdate,
                    "invoice_id": invoice_id,
                    "allocations_count": len(validated_allocations),
                },
            )

            sess.flush()
            return self._promise_to_dict(promise)

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def reschedule_promise(
        self,
        company_id: str,
        promise_id: str,
        new_promise_date: str,
        reason: str,
        new_promised_amount: Optional[Any] = None,
        branch_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Reschedules an active promise to pay.
        Preserves original commitment history by creating a new child promise
        and updating the parent status to RESCHEDULED.
        """
        if not company_id or not promise_id:
            raise CollectionsValidationError("company_id and promise_id are required.")

        norm_new_date = _normalize_date(new_promise_date)
        if not norm_new_date:
            raise CollectionsValidationError("Valid new_promise_date (YYYY-MM-DD) is required.")

        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise CollectionsValidationError("Rescheduling reason is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            orig = self._lock_promise(sess, company_id, promise_id)
            if not orig:
                raise PromiseNotFoundError(f"Promise '{promise_id}' not found in company '{company_id}'.")

            if branch_id and orig.branch_id and orig.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: cannot reschedule promise belonging to branch '{orig.branch_id}'.")

            if orig.status not in (PromiseStatus.PENDING, PromiseStatus.BROKEN) or orig.rescheduled_to_promise_id is not None:
                raise InvalidPromiseStateTransitionError(
                    f"Cannot reschedule promise with status '{orig.status}'. Only PENDING or BROKEN promises may be rescheduled."
                )

            if norm_new_date <= orig.promise_date:
                raise CollectionsValidationError(
                    f"New promise date ({norm_new_date}) must be strictly after the original date ({orig.promise_date})."
                )

            # Circular check: ensure promise_id is not in parent chain
            curr = orig
            visited = {orig.id}
            while curr.rescheduled_from_promise_id:
                if curr.rescheduled_from_promise_id in visited:
                    raise CircularRescheduleError("Circular dependency detected in rescheduling chain.")
                visited.add(curr.rescheduled_from_promise_id)
                curr = sess.scalar(
                    select(PromiseToPay).where(
                        and_(PromiseToPay.company_id == company_id, PromiseToPay.id == curr.rescheduled_from_promise_id)
                    )
                )
                if not curr:
                    break

            # Determine new promised amount
            child_amount = orig.promised_amount
            if new_promised_amount is not None:
                try:
                    child_amount = Decimal(str(new_promised_amount)).quantize(Decimal("0.01"))
                    if child_amount <= Decimal("0.00"):
                        raise ValueError()
                except Exception:
                    raise CollectionsValidationError(f"Invalid new_promised_amount '{new_promised_amount}'.")

            child_id = str(uuid.uuid4())
            child_promise = PromiseToPay(
                id=child_id,
                company_id=company_id,
                branch_id=orig.branch_id,
                customer_account_id=orig.customer_account_id,
                invoice_id=orig.invoice_id,
                promised_amount=child_amount,
                promise_date=norm_new_date,
                status=PromiseStatus.PENDING,
                notes=f"Rescheduled from {orig.promise_date}. Reason: {clean_reason}",
                rescheduled_from_promise_id=orig.id,
                reschedule_count=orig.reschedule_count + 1,
                assigned_user_id=orig.assigned_user_id,
                created_by_user_id=user_id or orig.created_by_user_id,
            )
            sess.add(child_promise)
            sess.flush()  # Flush so child_id exists in SQLite for FK constraint

            # Duplicate multi-invoice allocations if any
            for alloc in orig.promise_invoices:
                child_alloc = PromiseToPayInvoice(
                    id=str(uuid.uuid4()),
                    promise_id=child_id,
                    invoice_id=alloc.invoice_id,
                    allocated_amount=alloc.allocated_amount,
                    notes=alloc.notes,
                )
                sess.add(child_alloc)

            # Atomically transition parent promise using conditional CAS guard
            orig_status = orig.status
            upd_res = sess.execute(
                sa_update(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.id == orig.id,
                        PromiseToPay.status == orig_status,
                        PromiseToPay.rescheduled_to_promise_id.is_(None),
                    )
                )
                .values(
                    status=PromiseStatus.RESCHEDULED,
                    rescheduled_to_promise_id=child_id,
                    rescheduled_reason=clean_reason,
                    updated_at=utc_now(),
                )
            )
            if upd_res.rowcount != 1:
                raise InvalidPromiseStateTransitionError(
                    f"Concurrent modification prevented rescheduling promise '{orig.id}'."
                )
            sess.refresh(orig)

            # Record status histories
            h_parent = PromiseStatusHistory(
                id=str(uuid.uuid4()),
                promise_id=orig.id,
                from_status=orig_status,
                to_status=PromiseStatus.RESCHEDULED,
                action="RESCHEDULED",
                action_by_user_id=user_id,
                action_timestamp=utc_now(),
                notes=f"Rescheduled to {norm_new_date}. Reason: {clean_reason}",
            )
            h_child = PromiseStatusHistory(
                id=str(uuid.uuid4()),
                promise_id=child_id,
                from_status="NONE",
                to_status=PromiseStatus.PENDING,
                action="CREATED_VIA_RESCHEDULE",
                action_by_user_id=user_id,
                action_timestamp=utc_now(),
                notes=f"Created via reschedule from {orig.id}",
            )
            sess.add_all([h_parent, h_child])

            # Audit log
            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=user_id,
                event_type="PROMISE_TO_PAY_RESCHEDULED",
                entity_type="PROMISE_TO_PAY",
                entity_id=orig.id,
                payload={
                    "original_promise_id": orig.id,
                    "new_promise_id": child_id,
                    "old_date": orig.promise_date,
                    "new_date": norm_new_date,
                    "reason": clean_reason,
                    "reschedule_count": child_promise.reschedule_count,
                },
            )

            sess.flush()
            return {
                "original_promise": self._promise_to_dict(orig),
                "rescheduled_promise": self._promise_to_dict(child_promise),
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def cancel_promise(
        self,
        company_id: str,
        promise_id: str,
        reason: str,
        branch_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Cancels a promise to pay with non-repudiable audit justification.
        """
        if not company_id or not promise_id:
            raise CollectionsValidationError("company_id and promise_id are required.")

        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise CollectionsValidationError("Cancellation reason is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            promise = self._lock_promise(sess, company_id, promise_id)
            if not promise:
                raise PromiseNotFoundError(f"Promise '{promise_id}' not found in company '{company_id}'.")

            if branch_id and promise.branch_id and promise.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: cannot cancel promise belonging to branch '{promise.branch_id}'.")

            if promise.status in (PromiseStatus.CANCELLED, PromiseStatus.KEPT, PromiseStatus.RESCHEDULED):
                raise InvalidPromiseStateTransitionError(
                    f"Cannot cancel promise with status '{promise.status}'."
                )

            orig_status = promise.status
            cancel_ts = utc_now()
            upd_res = sess.execute(
                sa_update(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.id == promise.id,
                        PromiseToPay.status == orig_status,
                    )
                )
                .values(
                    status=PromiseStatus.CANCELLED,
                    cancelled_reason=clean_reason,
                    cancelled_at=cancel_ts,
                    cancelled_by_user_id=user_id,
                    updated_at=cancel_ts,
                )
            )
            if upd_res.rowcount != 1:
                raise InvalidPromiseStateTransitionError(
                    f"Concurrent modification prevented cancelling promise '{promise.id}'."
                )
            sess.refresh(promise)

            hist = PromiseStatusHistory(
                id=str(uuid.uuid4()),
                promise_id=promise.id,
                from_status=orig_status,
                to_status=PromiseStatus.CANCELLED,
                action="CANCELLED",
                action_by_user_id=user_id,
                action_timestamp=utc_now(),
                notes=clean_reason,
            )
            sess.add(hist)

            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=user_id,
                event_type="PROMISE_TO_PAY_CANCELLED",
                entity_type="PROMISE_TO_PAY",
                entity_id=promise.id,
                payload={
                    "reason": clean_reason,
                    "previous_status": orig_status,
                    "promised_amount": str(promise.promised_amount),
                    "promise_date": promise.promise_date,
                },
            )

            sess.flush()
            return self._promise_to_dict(promise)

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def get_customer_promises(
        self,
        company_id: str,
        customer_id: str,
        status: Optional[str] = None,
        limit: int = 50,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves promises for a customer, optionally filtered by status."""
        if not company_id or not customer_id:
            raise CollectionsValidationError("company_id and customer_id are required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(PromiseToPay).where(
                and_(
                    PromiseToPay.company_id == company_id,
                    PromiseToPay.customer_account_id == customer_id,
                )
            )
            if branch_id:
                query = query.where(PromiseToPay.branch_id == branch_id)
            if status:
                query = query.where(PromiseToPay.status == status.upper())
            items = sess.scalars(query.order_by(PromiseToPay.promise_date.desc(), PromiseToPay.created_at.desc()).limit(limit)).all()
            return [self._promise_to_dict(p) for p in items]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_promise_details(
        self,
        company_id: str,
        promise_id: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Retrieves comprehensive details of a single promise including items and history."""
        if not company_id or not promise_id:
            raise CollectionsValidationError("company_id and promise_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            promise = sess.scalar(
                select(PromiseToPay).where(
                    and_(PromiseToPay.company_id == company_id, PromiseToPay.id == promise_id)
                )
            )
            if not promise:
                raise PromiseNotFoundError(f"Promise '{promise_id}' not found in company '{company_id}'.")
            if branch_id and promise.branch_id and promise.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: promise belongs to branch '{promise.branch_id}', not '{branch_id}'.")
            return self._promise_to_dict(promise)

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def _promise_to_dict(self, ptp: PromiseToPay) -> Dict[str, Any]:
        invoices = [
            {
                "id": inv.id,
                "invoice_id": inv.invoice_id,
                "voucher_number": inv.invoice.voucher_number if inv.invoice else None,
                "allocated_amount": str(inv.allocated_amount),
                "notes": inv.notes,
            }
            for inv in ptp.promise_invoices
        ]
        history = [
            {
                "id": h.id,
                "from_status": h.from_status,
                "to_status": h.to_status,
                "action": h.action,
                "action_by_user_id": h.action_by_user_id,
                "action_username": h.action_by_user.username if h.action_by_user else None,
                "action_timestamp": h.action_timestamp.isoformat() if h.action_timestamp else None,
                "notes": h.notes,
            }
            for h in ptp.status_history
        ]
        return {
            "id": ptp.id,
            "company_id": ptp.company_id,
            "branch_id": ptp.branch_id,
            "customer_account_id": ptp.customer_account_id,
            "customer_name": ptp.customer_account.name if ptp.customer_account else None,
            "invoice_id": ptp.invoice_id,
            "invoice_voucher_number": ptp.invoice.voucher_number if ptp.invoice else None,
            "activity_id": ptp.activity_id,
            "promised_amount": str(ptp.promised_amount),
            "promise_date": ptp.promise_date,
            "status": ptp.status,
            "notes": ptp.notes,
            "rescheduled_from_promise_id": ptp.rescheduled_from_promise_id,
            "rescheduled_to_promise_id": ptp.rescheduled_to_promise_id,
            "rescheduled_reason": ptp.rescheduled_reason,
            "reschedule_count": ptp.reschedule_count,
            "cancelled_reason": ptp.cancelled_reason,
            "cancelled_at": ptp.cancelled_at.isoformat() if ptp.cancelled_at else None,
            "cancelled_by_user_id": ptp.cancelled_by_user_id,
            "resolved_receipt_id": ptp.resolved_receipt_id,
            "resolved_date": ptp.resolved_date,
            "resolved_amount": str(ptp.resolved_amount) if ptp.resolved_amount is not None else None,
            "resolution_notes": ptp.resolution_notes,
            "assigned_user_id": ptp.assigned_user_id,
            "assigned_username": ptp.assigned_user.username if ptp.assigned_user else None,
            "created_by_user_id": ptp.created_by_user_id,
            "created_at": ptp.created_at.isoformat() if ptp.created_at else None,
            "updated_at": ptp.updated_at.isoformat() if ptp.updated_at else None,
            "promise_invoices": invoices,
            "status_history": history,
        }

    # ==========================================================================
    # Domain 4: Promise Reconciliation with Authoritative Receipts
    # ==========================================================================

    def reconcile_promise_with_receipt(
        self,
        company_id: str,
        promise_id: str,
        receipt_id: str,
        branch_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Explicitly reconciles and fulfills a promise against an authoritative CustomerReceipt.
        Validates receipt status (must be POSTED), customer ownership, invoice allocation matching,
        and amount completeness (partial receipts do NOT fulfill).
        """
        if not company_id or not promise_id or not receipt_id:
            raise CollectionsValidationError("company_id, promise_id, and receipt_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            # Consistent lock order (CustomerReceipt -> PromiseToPay) avoids ABBA deadlocks.
            receipt = self._lock_receipt(sess, company_id, receipt_id)
            if not receipt:
                raise ReceiptReconciliationError(f"Customer receipt '{receipt_id}' not found in company '{company_id}'.")

            promise = self._lock_promise(sess, company_id, promise_id)
            if not promise:
                raise PromiseNotFoundError(f"Promise '{promise_id}' not found in company '{company_id}'.")

            if branch_id and promise.branch_id and promise.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: promise belongs to branch '{promise.branch_id}', not '{branch_id}'.")
            if branch_id and receipt.branch_id and receipt.branch_id != branch_id:
                raise CollectionsValidationError(f"Access denied: receipt belongs to branch '{receipt.branch_id}', not '{branch_id}'.")

            # Idempotent replay if already reconciled to this exact posted receipt
            if promise.status == PromiseStatus.KEPT and promise.resolved_receipt_id == receipt.id:
                if receipt.status != "POSTED":
                    raise ReceiptReconciliationError(
                        f"Cannot reconcile with receipt in status '{receipt.status}'. Only POSTED receipts are eligible."
                    )
                return self._promise_to_dict(promise)

            if promise.status not in (PromiseStatus.PENDING, PromiseStatus.BROKEN):
                raise InvalidPromiseStateTransitionError(
                    f"Only PENDING promises (or BROKEN) can be reconciled to KEPT. Current status: '{promise.status}'."
                )

            qualifying_amount = self._evaluate_receipt_for_promise(sess, company_id, promise, receipt)

            orig_status = promise.status
            res_notes = f"Reconciled with receipt {receipt.voucher_number} ({receipt.receipt_date})."
            upd_res = sess.execute(
                sa_update(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.id == promise.id,
                        PromiseToPay.status.in_([PromiseStatus.PENDING, PromiseStatus.BROKEN]),
                        PromiseToPay.resolved_receipt_id.is_(None),
                    )
                )
                .values(
                    status=PromiseStatus.KEPT,
                    resolved_receipt_id=receipt.id,
                    resolved_date=receipt.receipt_date,
                    resolved_amount=qualifying_amount,
                    resolution_notes=res_notes,
                    updated_at=utc_now(),
                )
            )
            if upd_res.rowcount != 1:
                raise InvalidPromiseStateTransitionError(
                    f"Concurrent modification prevented reconciling promise '{promise.id}'."
                )
            sess.refresh(promise)

            hist = PromiseStatusHistory(
                id=str(uuid.uuid4()),
                promise_id=promise.id,
                from_status=orig_status,
                to_status=PromiseStatus.KEPT,
                action="RECONCILED",
                action_by_user_id=user_id,
                action_timestamp=utc_now(),
                notes=promise.resolution_notes,
            )
            sess.add(hist)

            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=user_id,
                event_type="PROMISE_TO_PAY_RECONCILED",
                entity_type="PROMISE_TO_PAY",
                entity_id=promise.id,
                payload={
                    "receipt_id": receipt.id,
                    "receipt_number": receipt.voucher_number,
                    "promised_amount": str(promise.promised_amount),
                    "resolved_amount": str(qualifying_amount),
                },
            )

            sess.flush()
            return self._promise_to_dict(promise)

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def sync_promises_on_receipt_lifecycle(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Re-evaluates active and kept promises against actual verified customer receipts:
        1. Invalidation Check: If a KEPT promise's supporting receipt is now REVERSED or CANCELLED,
           the reconciliation is immediately invalidated, and the promise transitions to BROKEN or PENDING.
        2. Fulfillment Check: If a PENDING promise has matching POSTED receipts meeting or exceeding
           the commitment, transitions it to KEPT.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> Dict[str, Any]:
            invalidated_promises = []
            fulfilled_promises = []

            # ------------------------------------------------------------------
            # 1. Invalidation Check (KEPT promises whose receipt was reversed/cancelled)
            # ------------------------------------------------------------------
            kept_query = (
                select(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.status == PromiseStatus.KEPT,
                        PromiseToPay.resolved_receipt_id.isnot(None),
                    )
                )
                .order_by(PromiseToPay.id.asc())
            )
            if customer_id:
                kept_query = kept_query.where(PromiseToPay.customer_account_id == customer_id)
            if branch_id:
                kept_query = kept_query.where(PromiseToPay.branch_id == branch_id)
            if not self.db.is_sqlite:
                kept_query = kept_query.with_for_update()

            kept_promises = sess.scalars(kept_query).all()
            for p in kept_promises:
                rcpt = self._lock_receipt(sess, company_id, p.resolved_receipt_id)
                if not rcpt or rcpt.status in ("REVERSED", "CANCELLED"):
                    # Invalidate atomically!
                    new_status = PromiseStatus.BROKEN if (p.promise_date < norm_date) else PromiseStatus.PENDING
                    vch_no = rcpt.voucher_number if rcpt else "UNKNOWN"
                    rcpt_status = rcpt.status if rcpt else "DELETED"
                    inval_reason = (
                        f"Reconciliation invalidated: supporting receipt {vch_no} is {rcpt_status}."
                    )
                    prev_rcpt_id = p.resolved_receipt_id
                    upd_res = sess.execute(
                        sa_update(PromiseToPay)
                        .where(
                            and_(
                                PromiseToPay.company_id == company_id,
                                PromiseToPay.id == p.id,
                                PromiseToPay.status == PromiseStatus.KEPT,
                                PromiseToPay.resolved_receipt_id == prev_rcpt_id,
                            )
                        )
                        .values(
                            status=new_status,
                            resolved_receipt_id=None,
                            resolved_amount=None,
                            resolved_date=None,
                            resolution_notes=inval_reason,
                            updated_at=utc_now(),
                        )
                    )
                    if upd_res.rowcount != 1:
                        continue
                    sess.refresh(p)

                    h = PromiseStatusHistory(
                        id=str(uuid.uuid4()),
                        promise_id=p.id,
                        from_status=PromiseStatus.KEPT,
                        to_status=new_status,
                        action="RECONCILIATION_INVALIDATED",
                        action_by_user_id=user_id,
                        action_timestamp=utc_now(),
                        notes=inval_reason,
                    )
                    sess.add(h)

                    self._record_audit_log(
                        sess,
                        company_id=company_id,
                        user_id=user_id,
                        event_type="PROMISE_RECONCILIATION_INVALIDATED",
                        entity_type="PROMISE_TO_PAY",
                        entity_id=p.id,
                        payload={"reason": inval_reason, "new_status": new_status},
                    )
                    invalidated_promises.append(p.id)

            sess.flush()

            # ------------------------------------------------------------------
            # 2. Fulfillment Check (PENDING promises with qualifying receipts)
            # ------------------------------------------------------------------
            pending_query = (
                select(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.status == PromiseStatus.PENDING,
                    )
                )
                .order_by(PromiseToPay.promise_date.asc(), PromiseToPay.id.asc())
            )
            if customer_id:
                pending_query = pending_query.where(PromiseToPay.customer_account_id == customer_id)
            if branch_id:
                pending_query = pending_query.where(PromiseToPay.branch_id == branch_id)
            if not self.db.is_sqlite:
                pending_query = pending_query.with_for_update()

            pending_promises = sess.scalars(pending_query).all()
            for p in pending_promises:
                # Find posted receipts for this customer
                rcpt_query = (
                    select(CustomerReceipt)
                    .where(
                        and_(
                            CustomerReceipt.company_id == company_id,
                            CustomerReceipt.customer_account_id == p.customer_account_id,
                            CustomerReceipt.status == "POSTED",
                        )
                    )
                )
                if branch_id:
                    rcpt_query = rcpt_query.where(CustomerReceipt.branch_id == branch_id)
                rcpt_query = rcpt_query.order_by(CustomerReceipt.receipt_date.asc(), CustomerReceipt.id.asc())
                if not self.db.is_sqlite:
                    rcpt_query = rcpt_query.with_for_update()
                receipts = sess.scalars(rcpt_query).all()

                for rcpt in receipts:
                    # Check date alignment: receipt should be on or before promise_date
                    if _normalize_date(rcpt.receipt_date) and _normalize_date(rcpt.receipt_date) > p.promise_date:
                        continue

                    try:
                        qualifying = self._evaluate_receipt_for_promise(sess, company_id, p, rcpt)
                    except (ReceiptReconciliationError, PartialReceiptError):
                        continue

                    auto_notes = f"Auto-reconciled with receipt {rcpt.voucher_number}."
                    upd_res = sess.execute(
                        sa_update(PromiseToPay)
                        .where(
                            and_(
                                PromiseToPay.company_id == company_id,
                                PromiseToPay.id == p.id,
                                PromiseToPay.status == PromiseStatus.PENDING,
                                PromiseToPay.resolved_receipt_id.is_(None),
                            )
                        )
                        .values(
                            status=PromiseStatus.KEPT,
                            resolved_receipt_id=rcpt.id,
                            resolved_date=rcpt.receipt_date,
                            resolved_amount=qualifying,
                            resolution_notes=auto_notes,
                            updated_at=utc_now(),
                        )
                    )
                    if upd_res.rowcount != 1:
                        break
                    sess.refresh(p)
                    sess.flush()

                    h = PromiseStatusHistory(
                        id=str(uuid.uuid4()),
                        promise_id=p.id,
                        from_status=PromiseStatus.PENDING,
                        to_status=PromiseStatus.KEPT,
                        action="AUTO_RECONCILED",
                        action_by_user_id=user_id,
                        action_timestamp=utc_now(),
                        notes=auto_notes,
                    )
                    sess.add(h)

                    self._record_audit_log(
                        sess,
                        company_id=company_id,
                        user_id=user_id,
                        event_type="PROMISE_TO_PAY_AUTO_RECONCILED",
                        entity_type="PROMISE_TO_PAY",
                        entity_id=p.id,
                        payload={"receipt_id": rcpt.id, "receipt_number": rcpt.voucher_number},
                    )
                    sess.flush()
                    fulfilled_promises.append(p.id)
                    break

            sess.flush()
            return {
                "invalidated_promises_count": len(invalidated_promises),
                "invalidated_promise_ids": invalidated_promises,
                "fulfilled_promises_count": len(fulfilled_promises),
                "fulfilled_promise_ids": fulfilled_promises,
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    # ==========================================================================
    # Domain 5: Broken Promise Detection & Lifecycle
    # ==========================================================================

    def detect_broken_promises(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Read-only query identifying promises that have expired without fulfillment.
        Does not mutate database state.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(PromiseToPay).where(
                and_(
                    PromiseToPay.company_id == company_id,
                    PromiseToPay.status == PromiseStatus.PENDING,
                    PromiseToPay.promise_date < norm_date,
                )
            )
            if branch_id:
                query = query.where(PromiseToPay.branch_id == branch_id)

            promises = sess.scalars(query.order_by(PromiseToPay.promise_date.asc())).all()

            results = []
            for p in promises:
                p_dict = self._promise_to_dict(p)
                p_dict["days_overdue"] = (datetime.strptime(norm_date, "%Y-%m-%d") - datetime.strptime(p.promise_date, "%Y-%m-%d")).days
                results.append(p_dict)
            return results

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def evaluate_and_mark_broken_promises(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Controlled service operation that transitions expired PENDING promises to BROKEN.
        First runs sync_promises_on_receipt_lifecycle to ensure no unlinked receipt fulfills
        the commitment before declaring it broken.
        """
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> Dict[str, Any]:
            # 1. Sync with receipts first
            self.sync_promises_on_receipt_lifecycle(company_id, as_of_date=norm_date, branch_id=branch_id, user_id=user_id, session=sess)

            # 2. Find remaining expired PENDING promises with deterministic lock order
            query = (
                select(PromiseToPay)
                .where(
                    and_(
                        PromiseToPay.company_id == company_id,
                        PromiseToPay.status == PromiseStatus.PENDING,
                        PromiseToPay.promise_date < norm_date,
                    )
                )
            )
            if branch_id:
                query = query.where(PromiseToPay.branch_id == branch_id)
            query = query.order_by(PromiseToPay.id.asc())
            if not self.db.is_sqlite:
                query = query.with_for_update()
            expired = sess.scalars(query).all()

            broken_ids = []
            for p in expired:
                upd_res = sess.execute(
                    sa_update(PromiseToPay)
                    .where(
                        and_(
                            PromiseToPay.company_id == company_id,
                            PromiseToPay.id == p.id,
                            PromiseToPay.status == PromiseStatus.PENDING,
                            PromiseToPay.resolved_receipt_id.is_(None),
                        )
                    )
                    .values(
                        status=PromiseStatus.BROKEN,
                        updated_at=utc_now(),
                    )
                )
                if upd_res.rowcount != 1:
                    continue
                sess.refresh(p)
                note = f"Commitment date {p.promise_date} elapsed without qualifying payment as of {norm_date}."

                h = PromiseStatusHistory(
                    id=str(uuid.uuid4()),
                    promise_id=p.id,
                    from_status=PromiseStatus.PENDING,
                    to_status=PromiseStatus.BROKEN,
                    action="BROKEN_FLAGGED",
                    action_by_user_id=user_id,
                    action_timestamp=utc_now(),
                    notes=note,
                )
                sess.add(h)

                self._record_audit_log(
                    sess,
                    company_id=company_id,
                    user_id=user_id,
                    event_type="PROMISE_TO_PAY_BROKEN",
                    entity_type="PROMISE_TO_PAY",
                    entity_id=p.id,
                    payload={"promise_date": p.promise_date, "as_of_date": norm_date, "amount": str(p.promised_amount)},
                )
                broken_ids.append(p.id)

            sess.flush()
            return {
                "as_of_date": norm_date,
                "broken_promises_marked_count": len(broken_ids),
                "broken_promise_ids": broken_ids,
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    # ==========================================================================
    # Domain 6: Follow-up Scheduling & Assignment
    # ==========================================================================

    def get_followups_due(
        self,
        company_id: str,
        target_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        assigned_user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves collection activities scheduled for a specific date (defaults to today)."""
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(target_date) or _today_str()

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(CollectionActivity).where(
                and_(
                    CollectionActivity.company_id == company_id,
                    CollectionActivity.next_followup_date == norm_date,
                )
            )
            if branch_id:
                query = query.where(CollectionActivity.branch_id == branch_id)
            if assigned_user_id:
                query = query.where(CollectionActivity.assigned_user_id == assigned_user_id)

            activities = sess.scalars(query.order_by(CollectionActivity.activity_date.desc())).all()
            return [self._activity_to_dict(a) for a in activities]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_overdue_followups(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        assigned_user_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves collection activities whose follow-up date has elapsed."""
        if not company_id:
            raise CollectionsValidationError("company_id is required.")

        norm_date = _normalize_date(as_of_date) or _today_str()

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(CollectionActivity).where(
                and_(
                    CollectionActivity.company_id == company_id,
                    CollectionActivity.next_followup_date < norm_date,
                )
            )
            if branch_id:
                query = query.where(CollectionActivity.branch_id == branch_id)
            if assigned_user_id:
                query = query.where(CollectionActivity.assigned_user_id == assigned_user_id)

            activities = sess.scalars(query.order_by(CollectionActivity.next_followup_date.asc())).all()
            return [self._activity_to_dict(a) for a in activities]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def reassign_collection_case(
        self,
        company_id: str,
        customer_account_id: str,
        new_assigned_user_id: str,
        branch_id: Optional[str] = None,
        reassigned_by_user_id: Optional[str] = None,
        notes: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Reassigns responsible collector for a customer's active follow-ups and pending promises.
        """
        if not company_id or not customer_account_id or not new_assigned_user_id:
            raise CollectionsValidationError("company_id, customer_account_id, and new_assigned_user_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            # Validate customer
            cust = self._validate_customer(sess, company_id, customer_account_id)
            # Validate new assignee
            new_user = self._validate_user(sess, company_id, new_assigned_user_id, "new_assigned_user_id")

            # 1. Update pending promises
            p_query = select(PromiseToPay).where(
                and_(
                    PromiseToPay.company_id == company_id,
                    PromiseToPay.customer_account_id == customer_account_id,
                    PromiseToPay.status == PromiseStatus.PENDING,
                )
            )
            if branch_id:
                p_query = p_query.where(PromiseToPay.branch_id == branch_id)
            pending_promises = sess.scalars(p_query).all()
            for p in pending_promises:
                p.assigned_user_id = new_assigned_user_id

            # 2. Update future follow-up activities
            a_query = select(CollectionActivity).where(
                and_(
                    CollectionActivity.company_id == company_id,
                    CollectionActivity.customer_account_id == customer_account_id,
                    CollectionActivity.next_followup_date >= _today_str(),
                )
            )
            if branch_id:
                a_query = a_query.where(CollectionActivity.branch_id == branch_id)
            future_activities = sess.scalars(a_query).all()
            for a in future_activities:
                a.assigned_user_id = new_assigned_user_id

            # Audit log
            self._record_audit_log(
                sess,
                company_id=company_id,
                user_id=reassigned_by_user_id,
                event_type="COLLECTION_CASE_REASSIGNED",
                entity_type="ACCOUNT",
                entity_id=customer_account_id,
                payload={
                    "customer_name": cust.name,
                    "new_assigned_user_id": new_assigned_user_id,
                    "new_assigned_username": new_user.username if new_user else None,
                    "promises_reassigned_count": len(pending_promises),
                    "activities_reassigned_count": len(future_activities),
                    "notes": notes,
                },
            )

            sess.flush()
            return {
                "customer_account_id": customer_account_id,
                "customer_name": cust.name,
                "new_assigned_user_id": new_assigned_user_id,
                "new_assigned_username": new_user.username if new_user else None,
                "promises_reassigned_count": len(pending_promises),
                "activities_reassigned_count": len(future_activities),
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)
