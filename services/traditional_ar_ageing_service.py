"""
Traditional Accounts Receivable (AR) Ageing & Receivables Reporting Service.
Phase 2F.2C-4.5 — Anti-Matrix Billing V2 Core Architecture.

Provides enterprise-grade, strictly read-only AR Ageing reports, customer outstandings,
overdue classifications, customer ledger statements, and GL subledger reconciliation.
"""

import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, List, Optional, Union
from sqlalchemy import select, and_, or_, func
from sqlalchemy.orm import Session

from db.traditional_database import (
    traditional_db_manager,
    TraditionalDatabaseManager,
)
from db.traditional_models import (
    Company,
    Branch,
    Account,
    AccountGroup,
    AccountGroupMapping,
    SaleInvoice,
    SaleReturn,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
)
from services.traditional_accounting_service import (
    TraditionalAccountingService,
    debtor_account_filter,
    round_money,
)
from services.traditional_payment_service import (
    TraditionalPaymentService,
    COMMITTED_RETURN_STATUSES,
    _normalize_date,
)
from core.logging_config import logger


# ==============================================================================
# Helper Date Functions
# ==============================================================================

def _parse_date_obj(d_str: Optional[str]) -> Optional[datetime.date]:
    """Parses DD-MM-YYYY or YYYY-MM-DD into a datetime.date object."""
    norm = _normalize_date(d_str)
    if not norm:
        return None
    try:
        return datetime.date.fromisoformat(norm[:10])
    except Exception:
        return None


def _format_iso(d: datetime.date) -> str:
    """Formats datetime.date to YYYY-MM-DD."""
    return d.isoformat()


# ==============================================================================
# Traditional AR Ageing Service
# ==============================================================================

class TraditionalARAgeingService:
    """
    Centralized Accounts Receivable (AR) Ageing & Reporting Service for Traditional Billing.
    Enforces mathematically exact Decimal calculations, authoritative subledger allocations,
    deterministic ageing bucket boundaries, and subledger-to-GL parity.
    """

    def __init__(
        self,
        db_manager: Optional[TraditionalDatabaseManager] = None,
        accounting_service: Optional[TraditionalAccountingService] = None,
        payment_service: Optional[TraditionalPaymentService] = None,
    ):
        self.db = db_manager or traditional_db_manager
        self.accounting_service = accounting_service or TraditionalAccountingService(db_manager=self.db)
        self.payment_service = payment_service or TraditionalPaymentService(
            db_manager=self.db, accounting_service=self.accounting_service
        )

    # --------------------------------------------------------------------------
    # Date & Ageing Helpers
    # --------------------------------------------------------------------------

    def calculate_due_date(self, vch_date_str: str, credit_days: int = 0) -> str:
        """
        Calculates invoice due date based on invoice date and credit period.
        Due Date = vch_date + timedelta(days=credit_days).
        Defaults to vch_date if credit_days is 0.
        """
        d = _parse_date_obj(vch_date_str)
        if not d:
            return vch_date_str or _format_iso(datetime.date.today())
        if credit_days > 0:
            d = d + datetime.timedelta(days=int(credit_days))
        return _format_iso(d)

    def calculate_days_overdue(
        self,
        due_date_str: str,
        as_of_date_str: Optional[str] = None,
    ) -> int:
        """
        Calculates overdue days as of cutoff date: (as_of_date - due_date).days.
        Negative or zero indicates not yet due.
        """
        due_d = _parse_date_obj(due_date_str)
        if not due_d:
            return 0
        as_of_d = _parse_date_obj(as_of_date_str) or datetime.date.today()
        return (as_of_d - due_d).days

    def classify_ageing_bucket(self, days_overdue: int) -> Dict[str, str]:
        """
        Classifies overdue days into deterministic standard ageing buckets:
        - CURRENT: <= 0 days
        - 1_TO_30: 1 to 30 days
        - 31_TO_60: 31 to 60 days
        - 61_TO_90: 61 to 90 days
        - OVER_90: >= 91 days
        """
        if days_overdue <= 0:
            return {"bucket": "CURRENT", "label": "Current / Not Yet Due"}
        elif 1 <= days_overdue <= 30:
            return {"bucket": "1_TO_30", "label": "1–30 Days Overdue"}
        elif 31 <= days_overdue <= 60:
            return {"bucket": "31_TO_60", "label": "31–60 Days Overdue"}
        elif 61 <= days_overdue <= 90:
            return {"bucket": "61_TO_90", "label": "61–90 Days Overdue"}
        else:
            return {"bucket": "OVER_90", "label": "90+ Days Overdue"}

    # --------------------------------------------------------------------------
    # Report 1: AR Summary Report
    # --------------------------------------------------------------------------

    def get_ar_summary(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        credit_days: int = 0,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Calculates high-level AR summary report:
        Total receivables, customer counts, invoice counts, and breakdown by ageing buckets.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        invoices_data = self.get_invoice_wise_ageing(
            company_id=company_id,
            as_of_date=as_of_date,
            branch_id=branch_id,
            credit_days=credit_days,
            overdue_only=False,
            session=session,
        )

        invoices = invoices_data.get("invoices", [])

        total_receivable = Decimal("0.00")
        current_amount = Decimal("0.00")
        bucket_1_to_30 = Decimal("0.00")
        bucket_31_to_60 = Decimal("0.00")
        bucket_61_to_90 = Decimal("0.00")
        bucket_over_90 = Decimal("0.00")
        total_overdue = Decimal("0.00")

        customers_with_balance = set()
        outstanding_invoice_count = 0

        for inv in invoices:
            bal = Decimal(str(inv["outstanding_amount"]))
            if bal > Decimal("0.00"):
                total_receivable += bal
                outstanding_invoice_count += 1
                if inv.get("customer_id"):
                    customers_with_balance.add(inv["customer_id"])

                b = inv["ageing_bucket"]
                if b == "CURRENT":
                    current_amount += bal
                elif b == "1_TO_30":
                    bucket_1_to_30 += bal
                    total_overdue += bal
                elif b == "31_TO_60":
                    bucket_31_to_60 += bal
                    total_overdue += bal
                elif b == "61_TO_90":
                    bucket_61_to_90 += bal
                    total_overdue += bal
                elif b == "OVER_90":
                    bucket_over_90 += bal
                    total_overdue += bal

        cutoff_display = _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today())

        overdue_inv_count = sum(1 for inv in invoices if inv.get("days_overdue", 0) > 0 and Decimal(str(inv.get("outstanding_amount", "0"))) > Decimal("0"))

        return {
            "company_id": company_id,
            "as_of_date": cutoff_display,
            "credit_days": credit_days,
            "total_receivables": str(total_receivable),
            "total_invoices_count": len(invoices),
            "outstanding_invoices_count": outstanding_invoice_count,
            "customers_count": len(customers_with_balance),
            "current_amount": str(current_amount),
            "current": str(current_amount),
            "bucket_1_to_30_amount": str(bucket_1_to_30),
            "days_1_to_30": str(bucket_1_to_30),
            "bucket_31_to_60_amount": str(bucket_31_to_60),
            "days_31_to_60": str(bucket_31_to_60),
            "bucket_61_to_90_amount": str(bucket_61_to_90),
            "days_61_to_90": str(bucket_61_to_90),
            "bucket_over_90_amount": str(bucket_over_90),
            "over_90_days": str(bucket_over_90),
            "total_overdue_amount": str(total_overdue),
            "total_overdue": str(total_overdue),
            "overdue_invoices_count": overdue_inv_count,
        }

    # --------------------------------------------------------------------------
    # Report 2: Customer-wise AR Report
    # --------------------------------------------------------------------------

    def get_customer_wise_ar(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        credit_days: int = 0,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Calculates customer-level AR report:
        For each customer debtor with outstanding balance, breaks down receivables into ageing buckets.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        inv_report = self.get_invoice_wise_ageing(
            company_id=company_id,
            as_of_date=as_of_date,
            branch_id=branch_id,
            customer_id=customer_id,
            credit_days=credit_days,
            overdue_only=False,
            session=session,
        )

        invoices = inv_report.get("invoices", [])
        customer_map: Dict[str, Dict[str, Any]] = {}

        for inv in invoices:
            bal = Decimal(str(inv["outstanding_amount"]))
            if bal <= Decimal("0.00"):
                continue

            cid = inv.get("customer_id") or "UNKNOWN"
            if cid not in customer_map:
                customer_map[cid] = {
                    "customer_id": cid,
                    "customer_code": inv.get("customer_code", ""),
                    "customer_name": inv.get("customer_name") or inv.get("party_name") or "Unknown",
                    "phone": inv.get("phone", ""),
                    "gstin": inv.get("gstin", ""),
                    "total_outstanding": Decimal("0.00"),
                    "current_amount": Decimal("0.00"),
                    "bucket_1_to_30_amount": Decimal("0.00"),
                    "bucket_31_to_60_amount": Decimal("0.00"),
                    "bucket_61_to_90_amount": Decimal("0.00"),
                    "bucket_over_90_amount": Decimal("0.00"),
                    "total_overdue_amount": Decimal("0.00"),
                    "invoice_count": 0,
                    "oldest_invoice_date": inv["vch_date"],
                    "max_days_overdue": inv["days_overdue"],
                }

            c_entry = customer_map[cid]
            c_entry["total_outstanding"] += bal
            c_entry["invoice_count"] += 1

            b = inv["ageing_bucket"]
            if b == "CURRENT":
                c_entry["current_amount"] += bal
            elif b == "1_TO_30":
                c_entry["bucket_1_to_30_amount"] += bal
                c_entry["total_overdue_amount"] += bal
            elif b == "31_TO_60":
                c_entry["bucket_31_to_60_amount"] += bal
                c_entry["total_overdue_amount"] += bal
            elif b == "61_TO_90":
                c_entry["bucket_61_to_90_amount"] += bal
                c_entry["total_overdue_amount"] += bal
            elif b == "OVER_90":
                c_entry["bucket_over_90_amount"] += bal
                c_entry["total_overdue_amount"] += bal

            # Track oldest date and max overdue
            if inv["days_overdue"] > c_entry["max_days_overdue"]:
                c_entry["max_days_overdue"] = inv["days_overdue"]
            if _normalize_date(inv["vch_date"]) and _normalize_date(c_entry["oldest_invoice_date"]):
                if _normalize_date(inv["vch_date"]) < _normalize_date(c_entry["oldest_invoice_date"]):
                    c_entry["oldest_invoice_date"] = inv["vch_date"]

        # Also query debtor balances from accounting_service
        try:
            rec_report = self.accounting_service.get_receivables_report(
                company_id=company_id,
                branch_id=branch_id,
                as_of_date=as_of_date,
                session=session,
            )
            for r in rec_report.get("customers", []):
                r_cid = r["customer_id"]
                if customer_id and r_cid != customer_id:
                    continue
                if r_cid not in customer_map:
                    customer_map[r_cid] = {
                        "customer_id": r_cid,
                        "customer_code": r.get("customer_code", ""),
                        "customer_name": r.get("customer_name", "Customer"),
                        "phone": r.get("phone", ""),
                        "gstin": r.get("gstin", ""),
                        "total_outstanding": Decimal("0.00"),
                        "current_amount": Decimal("0.00"),
                        "bucket_1_to_30_amount": Decimal("0.00"),
                        "bucket_31_to_60_amount": Decimal("0.00"),
                        "bucket_61_to_90_amount": Decimal("0.00"),
                        "bucket_over_90_amount": Decimal("0.00"),
                        "total_overdue_amount": Decimal("0.00"),
                        "invoice_count": 0,
                        "oldest_invoice_date": "",
                        "max_days_overdue": 0,
                    }
                customer_map[r_cid]["total_billed"] = Decimal(str(r.get("total_billed", 0)))
                customer_map[r_cid]["total_paid"] = Decimal(str(r.get("total_paid", 0)))
                customer_map[r_cid]["net_receivable"] = Decimal(str(r.get("outstanding_amount", 0)))
                customer_map[r_cid]["balance_type"] = r.get("balance_type", "Dr")
        except Exception as e:
            logger.warning(f"Could not load accounting receivables report: {e}")

        def _calc_advances(sess: Session):
            adv_stmt = select(CustomerReceipt.customer_account_id, func.sum(CustomerReceipt.unallocated_amount)).where(
                and_(
                    CustomerReceipt.company_id == company_id,
                    CustomerReceipt.status.notin_(["CANCELLED", "REVERSED"]),
                )
            )
            if branch_id:
                adv_stmt = adv_stmt.where(CustomerReceipt.branch_id == branch_id)
            if as_of_date:
                adv_stmt = adv_stmt.where(CustomerReceipt.receipt_date <= as_of_date)
            adv_stmt = adv_stmt.group_by(CustomerReceipt.customer_account_id)
            for c_id, adv_sum in sess.execute(adv_stmt).all():
                if c_id in customer_map:
                    customer_map[c_id]["unallocated_advance"] = Decimal(str(adv_sum or 0))
                elif not customer_id or c_id == customer_id:
                    acc = sess.scalar(select(Account).where(Account.id == c_id))
                    customer_map[c_id] = {
                        "customer_id": c_id,
                        "customer_code": acc.code if acc else "",
                        "customer_name": acc.name if acc else "Customer",
                        "phone": acc.phone if acc else "",
                        "gstin": acc.gstin if acc else "",
                        "total_outstanding": Decimal("0.00"),
                        "current_amount": Decimal("0.00"),
                        "bucket_1_to_30_amount": Decimal("0.00"),
                        "bucket_31_to_60_amount": Decimal("0.00"),
                        "bucket_61_to_90_amount": Decimal("0.00"),
                        "bucket_over_90_amount": Decimal("0.00"),
                        "total_overdue_amount": Decimal("0.00"),
                        "invoice_count": 0,
                        "oldest_invoice_date": "",
                        "max_days_overdue": 0,
                        "total_billed": Decimal("0.00"),
                        "total_paid": Decimal(str(adv_sum or 0)),
                        "unallocated_advance": Decimal(str(adv_sum or 0)),
                        "net_receivable": -Decimal(str(adv_sum or 0)),
                        "balance_type": "Cr",
                    }

        if session is not None:
            _calc_advances(session)
        else:
            with self.db.read_session_scope() as sess:
                _calc_advances(sess)

        # Serialize results
        customers_list = []
        total_receivable = Decimal("0.00")

        for c in sorted(customer_map.values(), key=lambda x: x["customer_name"]):
            billed = c.get("total_billed", c["total_outstanding"])
            paid = c.get("total_paid", Decimal("0.00"))
            adv = c.get("unallocated_advance", Decimal("0.00"))
            net_rec = c.get("net_receivable", c["total_outstanding"] - adv)
            b_type = c.get("balance_type", "Dr" if net_rec >= Decimal("0.00") else "Cr")

            total_receivable += c["total_outstanding"]
            customers_list.append({
                "customer_id": c["customer_id"],
                "customer_code": c["customer_code"],
                "customer_name": c["customer_name"],
                "phone": c["phone"],
                "gstin": c["gstin"],
                "total_billed": str(billed),
                "total_paid": str(paid),
                "unallocated_advance": str(adv),
                "net_receivable": str(net_rec),
                "balance_type": b_type,
                "total_outstanding": str(c["total_outstanding"]),
                "current_amount": str(c["current_amount"]),
                "current": str(c["current_amount"]),
                "bucket_1_to_30_amount": str(c["bucket_1_to_30_amount"]),
                "days_1_to_30": str(c["bucket_1_to_30_amount"]),
                "bucket_31_to_60_amount": str(c["bucket_31_to_60_amount"]),
                "days_31_to_60": str(c["bucket_31_to_60_amount"]),
                "bucket_61_to_90_amount": str(c["bucket_61_to_90_amount"]),
                "days_61_to_90": str(c["bucket_61_to_90_amount"]),
                "bucket_over_90_amount": str(c["bucket_over_90_amount"]),
                "over_90_days": str(c["bucket_over_90_amount"]),
                "total_overdue_amount": str(c["total_overdue_amount"]),
                "total_overdue": str(c["total_overdue_amount"]),
                "invoice_count": c["invoice_count"],
                "oldest_invoice_date": c["oldest_invoice_date"],
                "max_days_overdue": c["max_days_overdue"],
            })

        cutoff_display = _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today())

        return {
            "company_id": company_id,
            "as_of_date": cutoff_display,
            "credit_days": credit_days,
            "customers": customers_list,
            "total_customers_count": len(customers_list),
            "total_receivables": str(total_receivable),
        }

    # --------------------------------------------------------------------------
    # Report 3 & 4: Invoice-wise Ageing & Overdue Receivables
    # --------------------------------------------------------------------------

    def get_invoice_wise_ageing(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        credit_days: int = 0,
        overdue_only: bool = False,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves detailed invoice-level AR ageing list:
        Calculates live historical outstandings, due date, overdue days, and ageing bucket.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session):
            norm_as_of = _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today())

            stmt = select(SaleInvoice, Account).outerjoin(
                Account, Account.id == SaleInvoice.account_id
            ).where(
                and_(
                    SaleInvoice.company_id == company_id,
                    SaleInvoice.status.notin_(["CANCELLED", "VOID", "REVERSED"]),
                )
            )

            if branch_id:
                stmt = stmt.where(SaleInvoice.branch_id == branch_id)
            if customer_id:
                stmt = stmt.where(SaleInvoice.account_id == customer_id)

            stmt = stmt.order_by(SaleInvoice.vch_date.asc(), SaleInvoice.sequence_number.asc())
            rows = sess.execute(stmt).all()

            results = []
            total_receivables = Decimal("0.00")

            for inv, acc in rows:
                inv_date_norm = _normalize_date(inv.vch_date)
                # Historical eligibility: invoice must have been issued on or before as-of cutoff
                if norm_as_of and inv_date_norm and inv_date_norm > norm_as_of:
                    continue

                out_data = self.payment_service.get_customer_invoice_outstanding(
                    company_id=company_id,
                    invoice_id=inv.id,
                    as_of_date=as_of_date,
                    session=sess,
                )

                outstanding = Decimal(str(out_data["outstanding_amount"]))
                if outstanding <= Decimal("0.00"):
                    continue

                due_date = self.calculate_due_date(inv.vch_date, credit_days=credit_days)
                days_overdue = self.calculate_days_overdue(due_date, as_of_date_str=as_of_date)
                bucket_info = self.classify_ageing_bucket(days_overdue)

                if overdue_only and days_overdue <= 0:
                    continue

                total_receivables += outstanding
                results.append({
                    "invoice_id": inv.id,
                    "voucher_number": inv.voucher_number,
                    "invoice_number": inv.voucher_number,
                    "voucher_id": inv.voucher_id,
                    "vch_date": inv.vch_date,
                    "due_date": due_date,
                    "days_overdue": days_overdue,
                    "ageing_bucket": bucket_info["bucket"],
                    "bucket": bucket_info["bucket"],
                    "ageing_bucket_label": bucket_info["label"],
                    "customer_id": inv.account_id,
                    "customer_code": acc.code if acc else "",
                    "customer_name": acc.name if acc else inv.party_name,
                    "phone": acc.phone if acc else "",
                    "gstin": acc.gstin if acc else "",
                    "party_name": inv.party_name,
                    "payment_method": inv.payment_method,
                    "grand_total": str(inv.grand_total),
                    "total_amount": str(inv.grand_total),
                    "total_allocated": str(out_data["total_allocated"]),
                    "settled_amount": str(out_data["total_allocated"]),
                    "total_discount": str(out_data["total_discount"]),
                    "outstanding_amount": str(outstanding),
                    "is_settled": False,
                    "payment_status": out_data["payment_status"],
                    "status": inv.status,
                })

            return {
                "company_id": company_id,
                "as_of_date": norm_as_of,
                "credit_days": credit_days,
                "overdue_only": overdue_only,
                "total_invoices_count": len(results),
                "total_receivables": str(total_receivables),
                "invoices": results,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_overdue_receivables(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        branch_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        credit_days: int = 0,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Focused view retrieving strictly overdue sales invoices (days_overdue > 0 and outstanding > 0).
        """
        res = self.get_invoice_wise_ageing(
            company_id=company_id,
            as_of_date=as_of_date,
            branch_id=branch_id,
            customer_id=customer_id,
            credit_days=credit_days,
            overdue_only=True,
            session=session,
        )
        res["total_overdue_amount"] = res.get("total_receivables", "0.00")
        return res

    # --------------------------------------------------------------------------
    # Report 5: Customer Statement Foundation
    # --------------------------------------------------------------------------

    def get_customer_statement(
        self,
        company_id: str,
        customer_id: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Generates authoritative customer statement of account.
        Reuses General Ledger statement from TraditionalAccountingService for mathematical parity.
        """
        if not company_id or not customer_id:
            raise ValueError("company_id and customer_id are required.")

        def _execute(sess: Session):
            customer = sess.scalar(
                select(Account).where(and_(Account.company_id == company_id, Account.id == customer_id))
            )
            if not customer:
                raise ValueError(f"Customer account '{customer_id}' not found for company '{company_id}'.")

            # 1. Fetch GL chronological statement
            gl_statement = self.accounting_service.get_general_ledger(
                company_id=company_id,
                account_id=customer_id,
                start_date=start_date,
                end_date=end_date,
                session=sess,
            )

            # 2. Fetch unsettled invoices as of end_date
            invoices_res = self.get_invoice_wise_ageing(
                company_id=company_id,
                customer_id=customer_id,
                as_of_date=end_date,
                overdue_only=False,
                session=sess,
            )

            # 3. Fetch unallocated advance receipts as of end_date
            advances_res = sess.scalars(
                select(CustomerReceipt).where(
                    and_(
                        CustomerReceipt.company_id == company_id,
                        CustomerReceipt.customer_account_id == customer_id,
                        CustomerReceipt.status == "POSTED",
                        CustomerReceipt.unallocated_amount > Decimal("0.00"),
                    )
                )
            ).all()

            norm_end = _normalize_date(end_date) if end_date else None
            if norm_end:
                advances_res = [r for r in advances_res if _normalize_date(r.receipt_date) and _normalize_date(r.receipt_date) <= norm_end]

            total_advances = sum((Decimal(str(r.unallocated_amount)) for r in advances_res), Decimal("0.00"))
            total_unpaid_invoices = Decimal(str(invoices_res.get("total_receivables", "0.00")))
            net_subledger_ar = total_unpaid_invoices - total_advances

            gl_closing = Decimal(str(gl_statement["closing_balance"]))
            gl_tag = gl_statement["closing_balance_type"]
            net_gl_debtor = gl_closing if gl_tag == "Dr" else -gl_closing

            reconciled = (net_subledger_ar == net_gl_debtor)

            entries = gl_statement.get("entries", [])
            return {
                "company_id": company_id,
                "customer_id": customer.id,
                "customer_code": customer.code,
                "customer_name": customer.name,
                "phone": customer.phone,
                "gstin": customer.gstin,
                "start_date": start_date,
                "end_date": end_date,
                "opening_balance": gl_statement["opening_balance"],
                "opening_balance_type": gl_statement["opening_balance_type"],
                "period_debit": gl_statement["period_debit"],
                "period_credit": gl_statement["period_credit"],
                "closing_balance": gl_statement["closing_balance"],
                "closing_balance_type": gl_statement["closing_balance_type"],
                "transactions_count": len(entries),
                "transactions": entries,
                "entries": entries,
                "total_unpaid_invoices": str(total_unpaid_invoices),
                "total_unallocated_advances": str(total_advances),
                "net_subledger_receivable": str(net_subledger_ar),
                "net_gl_debtor_balance": str(net_gl_debtor),
                "is_reconciled": reconciled,
                "unpaid_invoices": invoices_res.get("invoices", []),
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # Subledger vs. General Ledger AR Reconciliation
    # --------------------------------------------------------------------------

    def reconcile_ar_ageing_with_gl(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Conducts strict read-only reconciliation between AR Ageing subledger and General Ledger control accounts.
        Subledger Net AR = Total Unpaid Invoices - Total Unallocated Advances - Total Unapplied Return Credits.
        GL Control AR = Sum of closing balances of all Sundry Debtors.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session):
            # 1. Total AR subledger invoices
            ar_summary = self.get_ar_summary(company_id=company_id, as_of_date=as_of_date, session=sess)
            total_invoice_outstanding = Decimal(str(ar_summary["total_receivables"]))

            # 2. Total unallocated customer advances
            adv_query = select(CustomerReceipt).where(
                and_(
                    CustomerReceipt.company_id == company_id,
                    CustomerReceipt.status == "POSTED",
                    CustomerReceipt.unallocated_amount > Decimal("0.00"),
                )
            )
            advances = sess.scalars(adv_query).all()
            norm_as_of = _normalize_date(as_of_date) if as_of_date else None
            if norm_as_of:
                advances = [r for r in advances if _normalize_date(r.receipt_date) and _normalize_date(r.receipt_date) <= norm_as_of]

            total_advances = sum((Decimal(str(r.unallocated_amount)) for r in advances), Decimal("0.00"))

            # 3. Total unapplied sales return credits for Debtor accounts only (B2.4)
            # Walk-in CASH returns store the CASH ledger id (account_type='Cash') on SaleReturn.account_id
            # and credit Cash GL rather than Sundry Debtors GL, so they must not be deducted from Debtor AR.
            ret_query = (
                select(SaleReturn)
                .join(
                    Account,
                    and_(
                        Account.id == SaleReturn.account_id,
                        Account.company_id == company_id,
                    ),
                )
                .where(
                    and_(
                        SaleReturn.company_id == company_id,
                        SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
                        debtor_account_filter(),
                        Account.is_active == True,
                    )
                )
            )
            returns = sess.scalars(ret_query).all()
            if norm_as_of:
                returns = [r for r in returns if _normalize_date(r.return_date) and _normalize_date(r.return_date) <= norm_as_of]

            total_unapplied_credits = Decimal("0.00")
            for sr in returns:
                c_status = self.payment_service.get_sales_return_credit_status(
                    company_id=company_id,
                    return_id=sr.id,
                    as_of_date=as_of_date,
                    session=sess,
                )
                total_unapplied_credits += Decimal(str(c_status.get("available_credit", "0.00")))

            subledger_net_receivable = total_invoice_outstanding - total_advances - total_unapplied_credits

            # 4. GL Debtors total
            gl_report = self.accounting_service.get_receivables_report(
                company_id=company_id,
                as_of_date=as_of_date,
                session=sess,
            )
            gl_receivable_total = Decimal(str(gl_report.get("total_receivable", "0.00")))
            discrepancy = subledger_net_receivable - gl_receivable_total

            is_balanced = (discrepancy == Decimal("0.00"))

            return {
                "status": "BALANCED" if is_balanced else "MISMATCHED",
                "company_id": company_id,
                "as_of_date": _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today()),
                "total_invoice_outstanding": str(total_invoice_outstanding),
                "total_unallocated_advances": str(total_advances),
                "total_unapplied_return_credits": str(total_unapplied_credits),
                "subledger_net_receivable": str(subledger_net_receivable),
                "subledger_net_receivables": str(subledger_net_receivable),
                "gl_receivable_total": str(gl_receivable_total),
                "gl_sundry_debtors_balance": str(gl_receivable_total),
                "discrepancy": str(discrepancy),
                "difference": str(discrepancy),
                "customers_count": len(gl_report.get("customers", [])),
                "is_balanced": is_balanced,
                "anomalies": [] if is_balanced else [f"Discrepancy of {discrepancy} between subledger and GL."],
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)
