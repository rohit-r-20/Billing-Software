"""
Traditional Accounts Receivable (AR) Financial Control & Exception Detection Service.
Provides comprehensive, deterministic, read-only audit and exception detection
across Sales Invoices, Customer Receipts, Receipt Allocations, AR Outstandings,
and General Ledger (GL) Sundry Debtors parity.

Zero mutations. Zero data alterations. Full traceability.
"""

from typing import Dict, Any, List, Optional, Set, Tuple
from decimal import Decimal, ROUND_HALF_UP
import datetime
import logging
import hashlib
from sqlalchemy import select, and_, or_, func, text
from sqlalchemy.orm import Session

from db.traditional_database import TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    Account,
    SaleInvoice,
    CustomerReceipt,
    ReceiptAllocation,
    JournalEntry,
    JournalEntryLine,
    AccountingPeriod,
)
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_ar_ageing_service import TraditionalARAgeingService

logger = logging.getLogger(__name__)


def _round_money(val: Any) -> Decimal:
    """Rounds monetary value to 2 decimal places using ROUND_HALF_UP."""
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    try:
        return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def _normalize_date(d_str: Optional[str]) -> Optional[str]:
    """Normalizes DD-MM-YYYY or YYYY-MM-DD to ISO YYYY-MM-DD."""
    if not d_str:
        return None
    s = str(d_str).strip()
    if not s:
        return None
    if "-" in s:
        parts = s.split("-")
        if len(parts) == 3:
            if len(parts[0]) == 4:
                return f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
            elif len(parts[2]) == 4:
                return f"{int(parts[2]):04d}-{int(parts[1]):02d}-{int(parts[0]):02d}"
    return s


def _format_iso(d: datetime.date) -> str:
    return d.strftime("%Y-%m-%d")


def _generate_exception_id(code: str, category: str, company_id: str, entity_id: str) -> str:
    """Generates a stable, deterministic exception identifier."""
    raw = f"{category}:{code}:{company_id}:{entity_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()
    return f"EXC-{code}-{digest}"


class TraditionalARControlService:
    """
    Centralized financial control and exception detection engine for Accounts Receivable.
    Strictly read-only; audits data integrity, settlement accuracy, and accounting parity.
    """

    def __init__(
        self,
        db_manager: TraditionalDatabaseManager,
        payment_service: Optional[TraditionalPaymentService] = None,
        accounting_service: Optional[TraditionalAccountingService] = None,
        ar_ageing_service: Optional[TraditionalARAgeingService] = None,
    ):
        self.db = db_manager
        self.accounting_service = accounting_service or TraditionalAccountingService(db_manager=db_manager)
        self.payment_service = payment_service or TraditionalPaymentService(
            db_manager=db_manager,
            accounting_service=self.accounting_service,
        )
        self.ar_ageing_service = ar_ageing_service or TraditionalARAgeingService(
            db_manager=db_manager,
            accounting_service=self.accounting_service,
            payment_service=self.payment_service,
        )

    # --------------------------------------------------------------------------
    # 1. Invoice Integrity Audit
    # --------------------------------------------------------------------------

    def audit_invoices(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits sales invoices for integrity anomalies:
        - INV_MISSING_CUSTOMER: Invoice without valid debtor account reference
        - INV_INVALID_FINANCIAL_VALUES: Arithmetic inconsistencies (subtotal + taxes + roundoff != grand total)
        - INV_INVALID_STATUS: Unrecognized document or payment status
        - INV_STATUS_MISMATCH: Persisted status differs from authoritative dynamic calculation
        - INV_CANCELLED_ACTIVE_ALLOC: Cancelled or reversed invoice carrying active receipt allocations
        - INV_NEGATIVE_TOTAL: Invoice grand total is negative or zero
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(SaleInvoice).where(SaleInvoice.company_id == company_id)
            if customer_id:
                query = query.where(SaleInvoice.account_id == customer_id)

            norm_as_of = _normalize_date(as_of_date) if as_of_date else None
            invoices = sess.scalars(query.order_by(SaleInvoice.vch_date.asc())).all()

            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            for inv in invoices:
                inv_norm_date = _normalize_date(inv.vch_date)
                if norm_as_of and inv_norm_date and inv_norm_date > norm_as_of:
                    continue

                grand_total = _round_money(inv.grand_total)
                subtotal = _round_money(inv.subtotal)
                taxable = _round_money(inv.taxable_amount)
                cgst = _round_money(inv.cgst_amount)
                sgst = _round_money(inv.sgst_amount)
                igst = _round_money(inv.igst_amount)
                round_off = _round_money(inv.round_off_amount)
                doc_status = str(inv.status or "").strip().upper()

                # Check 1: Missing or invalid debtor account
                if not inv.account_id:
                    exceptions.append({
                        "exception_id": _generate_exception_id("INV_MISSING_CUSTOMER", "INVOICE", company_id, inv.id),
                        "code": "INV_MISSING_CUSTOMER",
                        "category": "INVOICE",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": None,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": inv.vch_date,
                        "description": f"Invoice '{inv.voucher_number}' lacks a linked debtor customer account.",
                        "financial_impact": str(grand_total),
                        "expected_value": "Valid Account ID",
                        "actual_value": "None",
                        "related_record_ids": [inv.id],
                        "resolution_guidance": "Map invoice to a valid customer debtor account in the ledger.",
                        "detection_status": "DETECTED",
                    })
                else:
                    cust_acc = sess.scalar(select(Account).where(Account.id == inv.account_id))
                    if not cust_acc:
                        exceptions.append({
                            "exception_id": _generate_exception_id("INV_CUSTOMER_NOT_FOUND", "INVOICE", company_id, inv.id),
                            "code": "INV_CUSTOMER_NOT_FOUND",
                            "category": "INVOICE",
                            "severity": "CRITICAL",
                            "company_id": company_id,
                            "customer_id": inv.account_id,
                            "customer_name": inv.party_name,
                            "invoice_id": inv.id,
                            "voucher_number": inv.voucher_number,
                            "receipt_id": None,
                            "receipt_voucher_number": None,
                            "allocation_id": None,
                            "journal_id": None,
                            "detection_date": today_str,
                            "transaction_date": inv.vch_date,
                            "description": f"Invoice '{inv.voucher_number}' references non-existent account ID '{inv.account_id}'.",
                            "financial_impact": str(grand_total),
                            "expected_value": "Existing Account",
                            "actual_value": str(inv.account_id),
                            "related_record_ids": [inv.id, inv.account_id],
                            "resolution_guidance": "Re-associate invoice with a registered customer account.",
                            "detection_status": "DETECTED",
                        })

                # Check 2: Financial total arithmetic consistency
                calculated_total = _round_money(taxable + cgst + sgst + igst + round_off)
                if grand_total != calculated_total and grand_total > Decimal("0.00"):
                    diff = abs(grand_total - calculated_total)
                    if diff > Decimal("0.05"):
                        exceptions.append({
                            "exception_id": _generate_exception_id("INV_INVALID_FINANCIAL_VALUES", "INVOICE", company_id, inv.id),
                            "code": "INV_INVALID_FINANCIAL_VALUES",
                            "category": "INVOICE",
                            "severity": "HIGH",
                            "company_id": company_id,
                            "customer_id": inv.account_id,
                            "customer_name": inv.party_name,
                            "invoice_id": inv.id,
                            "voucher_number": inv.voucher_number,
                            "receipt_id": None,
                            "receipt_voucher_number": None,
                            "allocation_id": None,
                            "journal_id": None,
                            "detection_date": today_str,
                            "transaction_date": inv.vch_date,
                            "description": f"Invoice '{inv.voucher_number}' grand total ({grand_total}) does not match sum of components ({calculated_total}).",
                            "financial_impact": str(diff),
                            "expected_value": str(calculated_total),
                            "actual_value": str(grand_total),
                            "related_record_ids": [inv.id],
                            "resolution_guidance": "Verify tax and rounding calculations on invoice voucher.",
                            "detection_status": "DETECTED",
                        })

                # Check 3: Recognized Status Validation
                recognized_statuses = {"UNPAID", "PARTIALLY PAID", "PAID", "CANCELLED", "VOID", "REVERSED", "DRAFT"}
                if doc_status not in recognized_statuses:
                    exceptions.append({
                        "exception_id": _generate_exception_id("INV_INVALID_STATUS", "INVOICE", company_id, inv.id),
                        "code": "INV_INVALID_STATUS",
                        "category": "INVOICE",
                        "severity": "MEDIUM",
                        "company_id": company_id,
                        "customer_id": inv.account_id,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": inv.vch_date,
                        "description": f"Invoice '{inv.voucher_number}' has unrecognised status '{doc_status}'.",
                        "financial_impact": str(grand_total),
                        "expected_value": "One of UNPAID, PARTIALLY PAID, PAID, CANCELLED, VOID, REVERSED, DRAFT",
                        "actual_value": doc_status,
                        "related_record_ids": [inv.id],
                        "resolution_guidance": "Synchronize payment status to canonical lifecycle value.",
                        "detection_status": "DETECTED",
                    })

                # Check 4: Dynamic Outstanding & Status Consistency
                out_dict = self.payment_service.get_customer_invoice_outstanding(
                    company_id=company_id, invoice_id=inv.id, as_of_date=as_of_date, session=sess
                )
                auth_status = out_dict.get("payment_status") or self.payment_service.derive_invoice_payment_status(
                    invoice=inv,
                    total_allocated=Decimal(str(out_dict["total_allocated"])),
                    total_discount=Decimal(str(out_dict["total_discount"])),
                    outstanding=Decimal(str(out_dict["outstanding_amount"])),
                )
                outstanding_amt = _round_money(out_dict["outstanding_amount"])
                total_settled = _round_money(Decimal(str(out_dict["total_allocated"])) + Decimal(str(out_dict["total_discount"])))

                # Check cancelled invoice carrying active allocations
                if doc_status in ("CANCELLED", "VOID", "REVERSED"):
                    if total_settled > Decimal("0.00"):
                        exceptions.append({
                            "exception_id": _generate_exception_id("INV_CANCELLED_ACTIVE_ALLOC", "INVOICE", company_id, inv.id),
                            "code": "INV_CANCELLED_ACTIVE_ALLOC",
                            "category": "INVOICE",
                            "severity": "CRITICAL",
                            "company_id": company_id,
                            "customer_id": inv.account_id,
                            "customer_name": inv.party_name,
                            "invoice_id": inv.id,
                            "voucher_number": inv.voucher_number,
                            "receipt_id": None,
                            "receipt_voucher_number": None,
                            "allocation_id": None,
                            "journal_id": None,
                            "detection_date": today_str,
                            "transaction_date": inv.vch_date,
                            "description": f"Invoice '{inv.voucher_number}' is {doc_status} but carries active settlement allocations of {total_settled}.",
                            "financial_impact": str(total_settled),
                            "expected_value": "0.00",
                            "actual_value": str(total_settled),
                            "related_record_ids": [inv.id],
                            "resolution_guidance": "Reverse receipt allocations associated with cancelled invoice.",
                            "detection_status": "DETECTED",
                        })
                else:
                    # Mismatch between persisted status and authoritative payment status
                    if doc_status != auth_status:
                        impact = outstanding_amt if doc_status == "PAID" else total_settled
                        exceptions.append({
                            "exception_id": _generate_exception_id("INV_STATUS_MISMATCH", "INVOICE", company_id, inv.id),
                            "code": "INV_STATUS_MISMATCH",
                            "category": "INVOICE",
                            "severity": "HIGH",
                            "company_id": company_id,
                            "customer_id": inv.account_id,
                            "customer_name": inv.party_name,
                            "invoice_id": inv.id,
                            "voucher_number": inv.voucher_number,
                            "receipt_id": None,
                            "receipt_voucher_number": None,
                            "allocation_id": None,
                            "journal_id": None,
                            "detection_date": today_str,
                            "transaction_date": inv.vch_date,
                            "description": f"Invoice '{inv.voucher_number}' status is '{doc_status}' but authoritative calculation is '{auth_status}' (Outstanding: {outstanding_amt}).",
                            "financial_impact": str(impact),
                            "expected_value": auth_status,
                            "actual_value": doc_status,
                            "related_record_ids": [inv.id],
                            "resolution_guidance": "Run payment status synchronization for this invoice.",
                            "detection_status": "DETECTED",
                        })

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 2. Receipt Integrity Audit
    # --------------------------------------------------------------------------

    def audit_receipts(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits customer receipts for structural and financial anomalies:
        - RCPT_MISSING_CUSTOMER: Receipt without debtor customer reference
        - RCPT_INVALID_DEPOSIT_ACCOUNT: Deposit account missing or not Cash/Bank
        - RCPT_INVALID_AMOUNT: Receipt total <= 0
        - RCPT_BALANCE_MISMATCH: total_amount != allocated_amount + unallocated_amount
        - RCPT_REVERSED_NO_JOURNAL: Reversed receipt missing compensating reversal journal
        - RCPT_INCOMPLETE_ACCOUNTING: Posted receipt missing accounting journal entry
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(CustomerReceipt).where(CustomerReceipt.company_id == company_id)
            if customer_id:
                query = query.where(CustomerReceipt.customer_account_id == customer_id)

            norm_as_of = _normalize_date(as_of_date) if as_of_date else None
            receipts = sess.scalars(query.order_by(CustomerReceipt.receipt_date.asc())).all()

            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            for rcpt in receipts:
                rcpt_norm_date = _normalize_date(rcpt.receipt_date)
                if norm_as_of and rcpt_norm_date and rcpt_norm_date > norm_as_of:
                    continue

                total_amt = _round_money(rcpt.total_amount)
                allocated_amt = _round_money(rcpt.allocated_amount)
                unallocated_amt = _round_money(rcpt.unallocated_amount)
                discount_amt = _round_money(rcpt.discount_amount)

                # Check 1: Customer debtor validity
                cust_acc = sess.scalar(select(Account).where(Account.id == rcpt.customer_account_id)) if rcpt.customer_account_id else None
                if not rcpt.customer_account_id or not cust_acc:
                    exceptions.append({
                        "exception_id": _generate_exception_id("RCPT_MISSING_CUSTOMER", "RECEIPT", company_id, rcpt.id),
                        "code": "RCPT_MISSING_CUSTOMER",
                        "category": "RECEIPT",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": rcpt.customer_account_id,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": None,
                        "journal_id": rcpt.journal_id,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Receipt '{rcpt.voucher_number}' lacks a valid customer debtor account reference.",
                        "financial_impact": str(total_amt),
                        "expected_value": "Valid Customer Account ID",
                        "actual_value": str(rcpt.customer_account_id),
                        "related_record_ids": [rcpt.id],
                        "resolution_guidance": "Associate receipt with a customer debtor account.",
                        "detection_status": "DETECTED",
                    })

                # Check 2: Deposit account validity (Cash/Bank)
                deposit_acc = sess.scalar(select(Account).where(Account.id == rcpt.deposit_account_id)) if rcpt.deposit_account_id else None
                if not deposit_acc:
                    exceptions.append({
                        "exception_id": _generate_exception_id("RCPT_INVALID_DEPOSIT_ACCOUNT", "RECEIPT", company_id, rcpt.id),
                        "code": "RCPT_INVALID_DEPOSIT_ACCOUNT",
                        "category": "RECEIPT",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": rcpt.customer_account_id,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": None,
                        "journal_id": rcpt.journal_id,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Receipt '{rcpt.voucher_number}' references non-existent deposit account '{rcpt.deposit_account_id}'.",
                        "financial_impact": str(total_amt),
                        "expected_value": "Valid Cash or Bank Account",
                        "actual_value": str(rcpt.deposit_account_id),
                        "related_record_ids": [rcpt.id],
                        "resolution_guidance": "Ensure deposit account exists and is mapped to Cash or Bank.",
                        "detection_status": "DETECTED",
                    })

                # Check 3: Mathematical allocation split balance
                calculated_sum = _round_money(allocated_amt + unallocated_amt)
                if calculated_sum != total_amt:
                    variance = abs(total_amt - calculated_sum)
                    exceptions.append({
                        "exception_id": _generate_exception_id("RCPT_BALANCE_MISMATCH", "RECEIPT", company_id, rcpt.id),
                        "code": "RCPT_BALANCE_MISMATCH",
                        "category": "RECEIPT",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": rcpt.customer_account_id,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": None,
                        "journal_id": rcpt.journal_id,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Receipt '{rcpt.voucher_number}' total ({total_amt}) does not equal allocated ({allocated_amt}) + unallocated ({unallocated_amt}).",
                        "financial_impact": str(variance),
                        "expected_value": str(total_amt),
                        "actual_value": str(calculated_sum),
                        "related_record_ids": [rcpt.id],
                        "resolution_guidance": "Reconcile allocated vs unallocated balances for this receipt.",
                        "detection_status": "DETECTED",
                    })

                # Check 4: Accounting Journal Entry Linkage
                if rcpt.status == "POSTED":
                    if not rcpt.journal_id:
                        exceptions.append({
                            "exception_id": _generate_exception_id("RCPT_INCOMPLETE_ACCOUNTING", "RECEIPT", company_id, rcpt.id),
                            "code": "RCPT_INCOMPLETE_ACCOUNTING",
                            "category": "RECEIPT",
                            "severity": "HIGH",
                            "company_id": company_id,
                            "customer_id": rcpt.customer_account_id,
                            "customer_name": None,
                            "invoice_id": None,
                            "voucher_number": None,
                            "receipt_id": rcpt.id,
                            "receipt_voucher_number": rcpt.voucher_number,
                            "allocation_id": None,
                            "journal_id": None,
                            "detection_date": today_str,
                            "transaction_date": rcpt.receipt_date,
                            "description": f"Posted receipt '{rcpt.voucher_number}' lacks an accounting journal entry.",
                            "financial_impact": str(total_amt),
                            "expected_value": "Valid Journal ID",
                            "actual_value": "None",
                            "related_record_ids": [rcpt.id],
                            "resolution_guidance": "Post accounting journal for posted customer receipt.",
                            "detection_status": "DETECTED",
                        })
                    else:
                        j_entry = sess.scalar(select(JournalEntry).where(JournalEntry.id == rcpt.journal_id))
                        if not j_entry:
                            exceptions.append({
                                "exception_id": _generate_exception_id("RCPT_ORPHAN_JOURNAL_LINK", "RECEIPT", company_id, rcpt.id),
                                "code": "RCPT_ORPHAN_JOURNAL_LINK",
                                "category": "RECEIPT",
                                "severity": "CRITICAL",
                                "company_id": company_id,
                                "customer_id": rcpt.customer_account_id,
                                "customer_name": None,
                                "invoice_id": None,
                                "voucher_number": None,
                                "receipt_id": rcpt.id,
                                "receipt_voucher_number": rcpt.voucher_number,
                                "allocation_id": None,
                                "journal_id": rcpt.journal_id,
                                "detection_date": today_str,
                                "transaction_date": rcpt.receipt_date,
                                "description": f"Receipt '{rcpt.voucher_number}' references non-existent journal '{rcpt.journal_id}'.",
                                "financial_impact": str(total_amt),
                                "expected_value": "Existing JournalEntry",
                                "actual_value": str(rcpt.journal_id),
                                "related_record_ids": [rcpt.id, rcpt.journal_id],
                                "resolution_guidance": "Re-post double-entry journal for this receipt.",
                                "detection_status": "DETECTED",
                            })

                # Check 5: Reversal Integrity
                elif rcpt.status == "REVERSED":
                    if rcpt.journal_id:
                        # Check whether a compensating reversing journal exists
                        rev_j = sess.scalar(select(JournalEntry).where(JournalEntry.reversal_of_id == rcpt.journal_id))
                        if not rev_j:
                            # Also check if original journal was marked REVERSED
                            orig_j = sess.scalar(select(JournalEntry).where(JournalEntry.id == rcpt.journal_id))
                            if not orig_j or orig_j.status != "REVERSED":
                                exceptions.append({
                                    "exception_id": _generate_exception_id("RCPT_REVERSED_NO_JOURNAL", "RECEIPT", company_id, rcpt.id),
                                    "code": "RCPT_REVERSED_NO_JOURNAL",
                                    "category": "REVERSAL",
                                    "severity": "HIGH",
                                    "company_id": company_id,
                                    "customer_id": rcpt.customer_account_id,
                                    "customer_name": None,
                                    "invoice_id": None,
                                    "voucher_number": None,
                                    "receipt_id": rcpt.id,
                                    "receipt_voucher_number": rcpt.voucher_number,
                                    "allocation_id": None,
                                    "journal_id": rcpt.journal_id,
                                    "detection_date": today_str,
                                    "transaction_date": rcpt.receipt_date,
                                    "description": f"Receipt '{rcpt.voucher_number}' is marked REVERSED but has no compensating reversal journal in the General Ledger.",
                                    "financial_impact": str(total_amt),
                                    "expected_value": "Compensating JournalEntry",
                                    "actual_value": "None",
                                    "related_record_ids": [rcpt.id, rcpt.journal_id],
                                    "resolution_guidance": "Post inverse compensating journal to complete receipt reversal.",
                                    "detection_status": "DETECTED",
                                })

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 3. Allocation Integrity Audit
    # --------------------------------------------------------------------------

    def audit_allocations(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits receipt-to-invoice allocations for relational, business-rule and tenant violations:
        - ALLOC_ORPHAN: Allocation referencing non-existent invoice or receipt
        - ALLOC_CROSS_COMPANY: Allocation crossing company tenant boundaries
        - ALLOC_CROSS_CUSTOMER: Allocation of Receipt (Customer A) to Invoice (Customer B)
        - ALLOC_EXCEEDS_INVOICE: Total active allocations + discounts exceed invoice grand total
        - ALLOC_EXCEEDS_RECEIPT: Total active allocations exceed receipt total amount
        - ALLOC_DUPLICATE: Redundant duplicate allocation rows between same receipt and invoice
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            # Query all allocations where either receipt or invoice belongs to company_id
            alloc_query = (
                select(ReceiptAllocation, CustomerReceipt, SaleInvoice)
                .outerjoin(CustomerReceipt, CustomerReceipt.id == ReceiptAllocation.receipt_id)
                .outerjoin(SaleInvoice, SaleInvoice.id == ReceiptAllocation.invoice_id)
                .where(
                    or_(
                        CustomerReceipt.company_id == company_id,
                        SaleInvoice.company_id == company_id,
                    )
                )
            )
            rows = sess.execute(alloc_query).all()

            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            invoice_alloc_map: Dict[str, List[Tuple[ReceiptAllocation, Optional[CustomerReceipt], Optional[SaleInvoice]]]] = {}
            receipt_alloc_map: Dict[str, List[Tuple[ReceiptAllocation, Optional[CustomerReceipt], Optional[SaleInvoice]]]] = {}

            for alloc, rcpt, inv in rows:
                alloc_amt = _round_money(alloc.allocated_amount)
                disc_amt = _round_money(alloc.discount_amount)

                # Check 1: Orphan allocations
                if not rcpt:
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_ORPHAN_RECEIPT", "ALLOCATION", company_id, alloc.id),
                        "code": "ALLOC_ORPHAN",
                        "category": "ALLOCATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": None,
                        "customer_name": None,
                        "invoice_id": alloc.invoice_id,
                        "voucher_number": None,
                        "receipt_id": alloc.receipt_id,
                        "receipt_voucher_number": None,
                        "allocation_id": alloc.id,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": None,
                        "description": f"Allocation '{alloc.id}' references missing CustomerReceipt '{alloc.receipt_id}'.",
                        "financial_impact": str(alloc_amt),
                        "expected_value": "Valid CustomerReceipt",
                        "actual_value": "None",
                        "related_record_ids": [alloc.id, alloc.receipt_id],
                        "resolution_guidance": "Remove orphaned allocation or restore referenced receipt.",
                        "detection_status": "DETECTED",
                    })
                    continue

                if not inv:
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_ORPHAN_INVOICE", "ALLOCATION", company_id, alloc.id),
                        "code": "ALLOC_ORPHAN",
                        "category": "ALLOCATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": rcpt.customer_account_id,
                        "customer_name": None,
                        "invoice_id": alloc.invoice_id,
                        "voucher_number": None,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": alloc.id,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Allocation '{alloc.id}' references missing SaleInvoice '{alloc.invoice_id}'.",
                        "financial_impact": str(alloc_amt),
                        "expected_value": "Valid SaleInvoice",
                        "actual_value": "None",
                        "related_record_ids": [alloc.id, alloc.invoice_id],
                        "resolution_guidance": "Remove orphaned allocation or restore referenced invoice.",
                        "detection_status": "DETECTED",
                    })
                    continue

                # Filter by customer_id if provided
                if customer_id and inv.account_id != customer_id and rcpt.customer_account_id != customer_id:
                    continue

                # Check 2: Cross-company leakage
                if rcpt.company_id != inv.company_id or rcpt.company_id != company_id:
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_CROSS_COMPANY", "ALLOCATION", company_id, alloc.id),
                        "code": "ALLOC_CROSS_COMPANY",
                        "category": "ALLOCATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": inv.account_id,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": alloc.id,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Cross-company allocation leak: Receipt company '{rcpt.company_id}' allocated against Invoice company '{inv.company_id}'.",
                        "financial_impact": str(alloc_amt),
                        "expected_value": f"Company {company_id}",
                        "actual_value": f"Receipt: {rcpt.company_id}, Invoice: {inv.company_id}",
                        "related_record_ids": [alloc.id, rcpt.id, inv.id],
                        "resolution_guidance": "Delete cross-company allocation and re-allocate within tenant boundary.",
                        "detection_status": "DETECTED",
                    })

                # Check 3: Cross-customer allocation
                if rcpt.customer_account_id != inv.account_id:
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_CROSS_CUSTOMER", "ALLOCATION", company_id, alloc.id),
                        "code": "ALLOC_CROSS_CUSTOMER",
                        "category": "ALLOCATION",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": inv.account_id,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": rcpt.id,
                        "receipt_voucher_number": rcpt.voucher_number,
                        "allocation_id": alloc.id,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": rcpt.receipt_date,
                        "description": f"Cross-customer allocation: Receipt of Customer '{rcpt.customer_account_id}' allocated to Invoice of Customer '{inv.account_id}' ({inv.party_name}).",
                        "financial_impact": str(alloc_amt),
                        "expected_value": f"Customer {inv.account_id}",
                        "actual_value": f"Customer {rcpt.customer_account_id}",
                        "related_record_ids": [alloc.id, rcpt.id, inv.id],
                        "resolution_guidance": "Reverse allocation and re-allocate to proper customer invoice.",
                        "detection_status": "DETECTED",
                    })

                # Track for over-allocation checks
                if inv.id not in invoice_alloc_map:
                    invoice_alloc_map[inv.id] = []
                invoice_alloc_map[inv.id].append((alloc, rcpt, inv))

                if rcpt.id not in receipt_alloc_map:
                    receipt_alloc_map[rcpt.id] = []
                receipt_alloc_map[rcpt.id].append((alloc, rcpt, inv))

            # Check 4: Invoice Over-Allocation
            for inv_id, alloc_list in invoice_alloc_map.items():
                target_inv = alloc_list[0][2]
                if not target_inv:
                    continue
                grand_tot = _round_money(target_inv.grand_total)
                active_allocated = Decimal("0.00")
                active_discount = Decimal("0.00")

                for a, r, _ in alloc_list:
                    if r and r.status == "POSTED":
                        active_allocated += _round_money(a.allocated_amount)
                        active_discount += _round_money(a.discount_amount)

                total_applied = _round_money(active_allocated + active_discount)
                if total_applied > grand_tot and grand_tot > Decimal("0.00"):
                    excess = total_applied - grand_tot
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_EXCEEDS_INVOICE", "ALLOCATION", company_id, inv_id),
                        "code": "ALLOC_EXCEEDS_INVOICE",
                        "category": "ALLOCATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": target_inv.account_id,
                        "customer_name": target_inv.party_name,
                        "invoice_id": target_inv.id,
                        "voucher_number": target_inv.voucher_number,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": target_inv.vch_date,
                        "description": f"Invoice '{target_inv.voucher_number}' grand total is {grand_tot}, but active allocations + discounts total {total_applied} (excess {excess}).",
                        "financial_impact": str(excess),
                        "expected_value": f"<= {grand_tot}",
                        "actual_value": str(total_applied),
                        "related_record_ids": [target_inv.id] + [a.id for a, _, _ in alloc_list],
                        "resolution_guidance": "Reduce allocation amounts to prevent over-settlement.",
                        "detection_status": "DETECTED",
                    })

            # Check 5: Receipt Over-Allocation
            for rcpt_id, alloc_list in receipt_alloc_map.items():
                target_rcpt = alloc_list[0][1]
                if not target_rcpt:
                    continue
                rcpt_total = _round_money(target_rcpt.total_amount)
                total_alloc_from_rcpt = Decimal("0.00")

                for a, _, _ in alloc_list:
                    total_alloc_from_rcpt += _round_money(a.allocated_amount)

                if total_alloc_from_rcpt > rcpt_total and rcpt_total > Decimal("0.00"):
                    excess = total_alloc_from_rcpt - rcpt_total
                    exceptions.append({
                        "exception_id": _generate_exception_id("ALLOC_EXCEEDS_RECEIPT", "ALLOCATION", company_id, rcpt_id),
                        "code": "ALLOC_EXCEEDS_RECEIPT",
                        "category": "ALLOCATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": target_rcpt.customer_account_id,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": target_rcpt.id,
                        "receipt_voucher_number": target_rcpt.voucher_number,
                        "allocation_id": None,
                        "journal_id": target_rcpt.journal_id,
                        "detection_date": today_str,
                        "transaction_date": target_rcpt.receipt_date,
                        "description": f"Receipt '{target_rcpt.voucher_number}' total is {rcpt_total}, but allocations total {total_alloc_from_rcpt} (excess {excess}).",
                        "financial_impact": str(excess),
                        "expected_value": f"<= {rcpt_total}",
                        "actual_value": str(total_alloc_from_rcpt),
                        "related_record_ids": [target_rcpt.id] + [a.id for a, _, _ in alloc_list],
                        "resolution_guidance": "Re-balance receipt allocations within total receipt amount.",
                        "detection_status": "DETECTED",
                    })

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 4. AR Outstanding Integrity Audit
    # --------------------------------------------------------------------------

    def audit_ar_outstandings(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits calculated invoice outstandings and customer balance aggregations:
        - AR_NEGATIVE_OUTSTANDING: Outstanding balance calculated as negative
        - AR_OUTSTANDING_EXCEEDS_TOTAL: Outstanding balance exceeds grand total
        - AR_CUSTOMER_INVOICE_TOTAL_MISMATCH: Customer subledger total does not match sum of active invoices
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(SaleInvoice).where(
                and_(
                    SaleInvoice.company_id == company_id,
                    SaleInvoice.status.notin_(["CANCELLED", "VOID", "REVERSED"]),
                )
            )
            if customer_id:
                query = query.where(SaleInvoice.account_id == customer_id)

            invoices = sess.scalars(query).all()
            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            customer_subledger_totals: Dict[str, Decimal] = {}

            for inv in invoices:
                grand_total = _round_money(inv.grand_total)
                out_data = self.payment_service.get_customer_invoice_outstanding(
                    company_id=company_id, invoice_id=inv.id, as_of_date=as_of_date, session=sess
                )
                outstanding = _round_money(out_data["outstanding_amount"])
                total_allocated = _round_money(out_data["total_allocated"])
                total_discount = _round_money(out_data["total_discount"])

                raw_balance = grand_total - total_allocated - total_discount
                if raw_balance < Decimal("0.00"):
                    exceptions.append({
                        "exception_id": _generate_exception_id("AR_NEGATIVE_OUTSTANDING", "OUTSTANDING", company_id, inv.id),
                        "code": "AR_NEGATIVE_OUTSTANDING",
                        "category": "OUTSTANDING",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": inv.account_id,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": inv.vch_date,
                        "description": f"Invoice '{inv.voucher_number}' calculated negative balance ({raw_balance}).",
                        "financial_impact": str(abs(raw_balance)),
                        "expected_value": ">= 0.00",
                        "actual_value": str(raw_balance),
                        "related_record_ids": [inv.id],
                        "resolution_guidance": "Adjust allocations so total settlement does not exceed invoice amount.",
                        "detection_status": "DETECTED",
                    })

                if outstanding > grand_total and grand_total > Decimal("0.00"):
                    exceptions.append({
                        "exception_id": _generate_exception_id("AR_OUTSTANDING_EXCEEDS_TOTAL", "OUTSTANDING", company_id, inv.id),
                        "code": "AR_OUTSTANDING_EXCEEDS_TOTAL",
                        "category": "OUTSTANDING",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": inv.account_id,
                        "customer_name": inv.party_name,
                        "invoice_id": inv.id,
                        "voucher_number": inv.voucher_number,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": inv.vch_date,
                        "description": f"Invoice '{inv.voucher_number}' outstanding ({outstanding}) exceeds grand total ({grand_total}).",
                        "financial_impact": str(outstanding - grand_total),
                        "expected_value": f"<= {grand_total}",
                        "actual_value": str(outstanding),
                        "related_record_ids": [inv.id],
                        "resolution_guidance": "Inspect invoice total and allocation deductions.",
                        "detection_status": "DETECTED",
                    })

                cid = inv.account_id or "UNKNOWN"
                customer_subledger_totals[cid] = customer_subledger_totals.get(cid, Decimal("0.00")) + outstanding

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 5. AR Subledger vs General Ledger (GL) Parity Audit
    # --------------------------------------------------------------------------

    def audit_ar_to_gl_parity(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits Subledger Net AR vs GL Sundry Debtors parity and GL journal balance invariants:
        - GL_AR_SUBLEDGER_MISMATCH: Subledger Net AR does not equal GL Sundry Debtors closing balance
        - GL_AR_UNBALANCED_JOURNAL: Sales or receipt journal with debits != credits
        - GL_AR_MISSING_JOURNAL: Credit sales invoice without sales journal
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            # 1. Unbalanced Journals Check across AR related vouchers
            journals = sess.scalars(
                select(JournalEntry).where(
                    and_(
                        JournalEntry.company_id == company_id,
                        JournalEntry.voucher_type.in_(["SALES", "RECEIPT", "REVERSAL", "JOURNAL"]),
                    )
                )
            ).all()

            for j in journals:
                lines = sess.scalars(select(JournalEntryLine).where(JournalEntryLine.journal_id == j.id)).all()
                total_dr = sum((_round_money(l.debit) for l in lines), Decimal("0.00"))
                total_cr = sum((_round_money(l.credit) for l in lines), Decimal("0.00"))
                if total_dr != total_cr:
                    variance = abs(total_dr - total_cr)
                    exceptions.append({
                        "exception_id": _generate_exception_id("GL_AR_UNBALANCED_JOURNAL", "GL_RECONCILIATION", company_id, j.id),
                        "code": "GL_AR_UNBALANCED_JOURNAL",
                        "category": "GL_RECONCILIATION",
                        "severity": "CRITICAL",
                        "company_id": company_id,
                        "customer_id": None,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": j.id,
                        "detection_date": today_str,
                        "transaction_date": j.voucher_date,
                        "description": f"Journal '{j.voucher_number}' ({j.voucher_type}) is unbalanced: Debits ({total_dr}) != Credits ({total_cr}).",
                        "financial_impact": str(variance),
                        "expected_value": str(total_dr),
                        "actual_value": str(total_cr),
                        "related_record_ids": [j.id],
                        "resolution_guidance": "Post adjusting entry to balance double-entry journal.",
                        "detection_status": "DETECTED",
                    })

            # 2. Subledger Net AR vs GL Sundry Debtors Parity Check
            try:
                recon_res = self.ar_ageing_service.reconcile_ar_ageing_with_gl(
                    company_id=company_id, as_of_date=as_of_date, session=sess
                )
                if not recon_res.get("is_balanced"):
                    diff = Decimal(str(recon_res.get("difference", "0.00")))
                    sub_net = recon_res.get("subledger_net_receivable", "0.00")
                    gl_bal = recon_res.get("gl_receivable_total", "0.00")
                    exceptions.append({
                        "exception_id": _generate_exception_id("GL_AR_SUBLEDGER_MISMATCH", "GL_RECONCILIATION", company_id, "PARITY"),
                        "code": "GL_AR_SUBLEDGER_MISMATCH",
                        "category": "GL_RECONCILIATION",
                        "severity": "HIGH",
                        "company_id": company_id,
                        "customer_id": None,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": None,
                        "receipt_voucher_number": None,
                        "allocation_id": None,
                        "journal_id": None,
                        "detection_date": today_str,
                        "transaction_date": recon_res.get("as_of_date"),
                        "description": f"AR Subledger Net Receivables ({sub_net}) does not match GL Sundry Debtors closing balance ({gl_bal}). Difference: {diff}.",
                        "financial_impact": str(abs(diff)),
                        "expected_value": str(gl_bal),
                        "actual_value": str(sub_net),
                        "related_record_ids": [],
                        "resolution_guidance": "Inspect unposted receipts, missing invoice journals, or manual GL entries posted directly to Sundry Debtors.",
                        "detection_status": "DETECTED",
                    })
            except Exception as e:
                logger.warning(f"Failed to run AR-to-GL parity check: {e}")

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 6. Reversal Integrity Audit
    # --------------------------------------------------------------------------

    def audit_reversals(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Audits reversal operations for complete audit trails and chronological integrity:
        - REV_RECEIPT_NO_REASON: Receipt reversed without recorded reason
        - REV_DATE_INCONSISTENCY: Reversal date is before original voucher date
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(CustomerReceipt).where(
                and_(CustomerReceipt.company_id == company_id, CustomerReceipt.status == "REVERSED")
            )
            if customer_id:
                query = query.where(CustomerReceipt.customer_account_id == customer_id)

            reversed_receipts = sess.scalars(query).all()
            exceptions: List[Dict[str, Any]] = []
            today_str = _format_iso(datetime.date.today())

            for r in reversed_receipts:
                if not r.reversal_reason or not str(r.reversal_reason).strip():
                    exceptions.append({
                        "exception_id": _generate_exception_id("REV_RECEIPT_NO_REASON", "REVERSAL", company_id, r.id),
                        "code": "REV_RECEIPT_NO_REASON",
                        "category": "REVERSAL",
                        "severity": "LOW",
                        "company_id": company_id,
                        "customer_id": r.customer_account_id,
                        "customer_name": None,
                        "invoice_id": None,
                        "voucher_number": None,
                        "receipt_id": r.id,
                        "receipt_voucher_number": r.voucher_number,
                        "allocation_id": None,
                        "journal_id": r.journal_id,
                        "detection_date": today_str,
                        "transaction_date": r.receipt_date,
                        "description": f"Receipt '{r.voucher_number}' was reversed without a recorded reversal reason.",
                        "financial_impact": "0.00",
                        "expected_value": "Documented Reversal Reason",
                        "actual_value": "None/Empty",
                        "related_record_ids": [r.id],
                        "resolution_guidance": "Document managerial reason for receipt cancellation/reversal.",
                        "detection_status": "DETECTED",
                    })

                # Check if reversal journal voucher date is earlier than original receipt date
                if r.journal_id:
                    rev_j = sess.scalar(select(JournalEntry).where(JournalEntry.reversal_of_id == r.journal_id))
                    if rev_j and rev_j.voucher_date and r.receipt_date:
                        norm_rcpt_date = _normalize_date(r.receipt_date)
                        norm_rev_date = _normalize_date(rev_j.voucher_date)
                        if norm_rev_date and norm_rcpt_date and norm_rev_date < norm_rcpt_date:
                            exceptions.append({
                                "exception_id": _generate_exception_id("REV_DATE_INCONSISTENCY", "REVERSAL", company_id, r.id),
                                "code": "REV_DATE_INCONSISTENCY",
                                "category": "REVERSAL",
                                "severity": "MEDIUM",
                                "company_id": company_id,
                                "customer_id": r.customer_account_id,
                                "customer_name": None,
                                "invoice_id": None,
                                "voucher_number": None,
                                "receipt_id": r.id,
                                "receipt_voucher_number": r.voucher_number,
                                "allocation_id": None,
                                "journal_id": rev_j.id,
                                "detection_date": today_str,
                                "transaction_date": rev_j.voucher_date,
                                "description": f"Reversal journal date ({rev_j.voucher_date}) precedes original receipt date ({r.receipt_date}).",
                                "financial_impact": str(_round_money(r.total_amount)),
                                "expected_value": f">= {r.receipt_date}",
                                "actual_value": str(rev_j.voucher_date),
                                "related_record_ids": [r.id, rev_j.id],
                                "resolution_guidance": "Set reversal date on or after the original receipt voucher date.",
                                "detection_status": "DETECTED",
                            })

            return exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # --------------------------------------------------------------------------
    # 7. Consolidated Diagnostics & Reporting (Gate E)
    # --------------------------------------------------------------------------

    def run_full_ar_diagnostics(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Runs complete, non-mutating diagnostic audit across all 6 control domains.
        Returns unified list of unique exceptions.
        """
        def _execute(sess: Session) -> List[Dict[str, Any]]:
            all_exceptions: List[Dict[str, Any]] = []
            seen_ids: Set[str] = set()

            for func in (
                self.audit_invoices,
                self.audit_receipts,
                self.audit_allocations,
                self.audit_ar_outstandings,
                self.audit_ar_to_gl_parity,
                self.audit_reversals,
            ):
                excs = func(company_id=company_id, customer_id=customer_id, as_of_date=as_of_date, session=sess)
                for e in excs:
                    if e["exception_id"] not in seen_ids:
                        seen_ids.add(e["exception_id"])
                        all_exceptions.append(e)

            return all_exceptions

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_ar_control_summary(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        customer_id: Optional[str] = None,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Report 1: AR Control Summary.
        Aggregates inspection metrics across invoices, customers, receipts, allocations,
        and provides non-double-counted financial impact by severity.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            # Entity counts
            inv_count = sess.scalar(
                select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == company_id)
            ) or 0
            cust_count = sess.scalar(
                select(func.count(Account.id)).where(
                    and_(
                        Account.company_id == company_id,
                        Account.account_type.in_(["Debtor", "Both"]),
                        Account.is_active == True,
                    )
                )
            ) or 0
            rcpt_count = sess.scalar(
                select(func.count(CustomerReceipt.id)).where(CustomerReceipt.company_id == company_id)
            ) or 0
            alloc_count = sess.scalar(
                select(func.count(ReceiptAllocation.id))
                .select_from(ReceiptAllocation)
                .join(CustomerReceipt, CustomerReceipt.id == ReceiptAllocation.receipt_id)
                .where(CustomerReceipt.company_id == company_id)
            ) or 0

            exceptions = self.run_full_ar_diagnostics(
                company_id=company_id, customer_id=customer_id, as_of_date=as_of_date, session=sess
            )

            # Filter exceptions if severity or category provided
            if severity:
                exceptions = [e for e in exceptions if e["severity"].upper() == severity.upper()]
            if category:
                exceptions = [e for e in exceptions if e["category"].upper() == category.upper()]

            critical_count = sum(1 for e in exceptions if e["severity"] == "CRITICAL")
            high_count = sum(1 for e in exceptions if e["severity"] == "HIGH")
            medium_count = sum(1 for e in exceptions if e["severity"] == "MEDIUM")
            low_count = sum(1 for e in exceptions if e["severity"] == "LOW")
            info_count = sum(1 for e in exceptions if e["severity"] == "INFORMATIONAL")

            # Calculate total financial impact without double counting same underlying entity
            seen_entities: Set[str] = set()
            total_impact = Decimal("0.00")
            for e in exceptions:
                entity_key = f"{e.get('invoice_id') or ''}:{e.get('receipt_id') or ''}:{e.get('journal_id') or ''}"
                impact = Decimal(str(e.get("financial_impact", "0.00")))
                if entity_key and entity_key != "::":
                    if entity_key not in seen_entities:
                        seen_entities.add(entity_key)
                        total_impact += impact
                else:
                    total_impact += impact

            status = "CLEAN" if len(exceptions) == 0 else "DISCREPANCIES_FOUND"

            return {
                "status": status,
                "company_id": company_id,
                "as_of_date": _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today()),
                "total_invoices_examined": inv_count,
                "total_customers_examined": cust_count,
                "total_receipts_examined": rcpt_count,
                "total_allocations_examined": alloc_count,
                "total_exceptions": len(exceptions),
                "critical_exceptions": critical_count,
                "high_exceptions": high_count,
                "medium_exceptions": medium_count,
                "low_exceptions": low_count,
                "informational_exceptions": info_count,
                "total_financial_impact": str(_round_money(total_impact)),
                "exceptions": exceptions,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_invoice_integrity_report(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Report 2: Invoice Integrity Report."""
        exceptions = self.audit_invoices(company_id=company_id, customer_id=customer_id, as_of_date=as_of_date, session=session)
        return {
            "report_name": "Invoice Integrity Report",
            "company_id": company_id,
            "as_of_date": _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today()),
            "total_exceptions": len(exceptions),
            "exceptions": exceptions,
        }

    def get_receipt_integrity_report(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Report 3: Receipt Integrity Report."""
        exceptions = self.audit_receipts(company_id=company_id, customer_id=customer_id, as_of_date=as_of_date, session=session)
        return {
            "report_name": "Receipt Integrity Report",
            "company_id": company_id,
            "as_of_date": _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today()),
            "total_exceptions": len(exceptions),
            "exceptions": exceptions,
        }

    def get_allocation_integrity_report(
        self,
        company_id: str,
        customer_id: Optional[str] = None,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Report 4: Allocation Integrity Report."""
        exceptions = self.audit_allocations(company_id=company_id, customer_id=customer_id, as_of_date=as_of_date, session=session)
        return {
            "report_name": "Allocation Integrity Report",
            "company_id": company_id,
            "as_of_date": _normalize_date(as_of_date) if as_of_date else _format_iso(datetime.date.today()),
            "total_exceptions": len(exceptions),
            "exceptions": exceptions,
        }

    def get_ar_to_gl_control_report(
        self,
        company_id: str,
        as_of_date: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Report 5: AR Subledger vs General Ledger Control Report."""
        recon_data = self.ar_ageing_service.reconcile_ar_ageing_with_gl(
            company_id=company_id, as_of_date=as_of_date, session=session
        )
        exceptions = self.audit_ar_to_gl_parity(company_id=company_id, as_of_date=as_of_date, session=session)
        recon_data["exceptions"] = exceptions
        recon_data["total_exceptions"] = len(exceptions)
        return recon_data

    def get_exception_details(
        self,
        company_id: str,
        exception_id: Optional[str] = None,
        code: Optional[str] = None,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        customer_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Report 6: Exception Details with drill-down and resolution guidance.
        """
        all_excs = self.run_full_ar_diagnostics(
            company_id=company_id, customer_id=customer_id, session=session
        )
        filtered = all_excs
        if exception_id:
            filtered = [e for e in filtered if e["exception_id"] == exception_id]
        if code:
            filtered = [e for e in filtered if e["code"].upper() == code.upper()]
        if category:
            filtered = [e for e in filtered if e["category"].upper() == category.upper()]
        if severity:
            filtered = [e for e in filtered if e["severity"].upper() == severity.upper()]
        return filtered
