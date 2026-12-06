"""
Traditional Billing Separate Quotation Service (Stage 2).

Manages standalone sales quotations (`DRAFT`, `SENT`, `ACCEPTED`, `REJECTED`,
`EXPIRED`, `CONVERTED`) in the Traditional Billing SQLite/PostgreSQL schema.

Guarantees:
- Quotations never modify stock balances, GL journals, customer AR balances, or payments.
- Exact Decimal arithmetic (`ROUND_HALF_UP`) for line amounts, discounts, GST & round-off.
- Immutable `acceptance_snapshot_json` captured on acceptance and preserved after conversion.
- Atomic, idempotent, concurrency-safe conversion into a real `SaleInvoice` via
  `TraditionalProductService.save_sale_invoice(..., strict_price=False, session=session)`
  with full transaction rollback on any failure.
"""

import json
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from sqlalchemy import select, and_, or_, func, update, inspect
from sqlalchemy.orm import Session, joinedload

from core.logging_config import logger
from db.traditional_database import TraditionalDatabaseManager, traditional_db_manager
from db.traditional_models import (
    Account,
    AuditLog,
    Branch,
    Company,
    Item,
    Quotation,
    QuotationItem,
    User,
    VoucherSequence,
    utc_now,
)
from services.traditional_product_service import (
    RelationalSchemaMissingError,
    TraditionalProductService,
)


QUOTATION_STATUSES = ("DRAFT", "SENT", "ACCEPTED", "REJECTED", "EXPIRED", "CONVERTED")
EDITABLE_STATUSES = ("DRAFT", "SENT")
VALID_CUSTOMER_TYPES = ("Debtor", "Both", "Sundry Debtors", "Customer")


class QuotationError(ValueError):
    """Base error for Traditional Quotation workflows."""


class QuotationValidationError(QuotationError):
    """Raised on invalid input or tenant reference."""


class QuotationNotFoundError(QuotationError):
    """Raised when a quotation is missing or outside tenant scope."""


class QuotationStateError(QuotationError):
    """Raised when an invalid status transition or edit is attempted."""


class DuplicateConversionError(QuotationStateError):
    """Raised when attempting to convert an already-converted quotation."""


class TraditionalQuotationService:
    """Service layer for separate Traditional Billing Quotations and Sales conversion."""

    def __init__(
        self,
        db_manager: Optional[TraditionalDatabaseManager] = None,
        product_service: Optional[TraditionalProductService] = None,
    ):
        self.db = db_manager or traditional_db_manager
        self.product_service = product_service or TraditionalProductService(db_manager=self.db)

    @staticmethod
    def _dec2(val: Any, default: str = "0.00", field_name: str = "Amount") -> Decimal:
        if val is None or str(val).strip() == "":
            return Decimal(default)
        try:
            return Decimal(str(val).strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError, TypeError) as e:
            raise QuotationValidationError(f"Invalid numeric value for '{field_name}': {val}") from e

    @staticmethod
    def _dec3(val: Any, default: str = "0.000", field_name: str = "Quantity") -> Decimal:
        if val is None or str(val).strip() == "":
            return Decimal(default)
        try:
            return Decimal(str(val).strip()).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError, TypeError) as e:
            raise QuotationValidationError(f"Invalid quantity for '{field_name}': {val}") from e

    @staticmethod
    def _norm_date_iso(val: Optional[str]) -> str:
        s = str(val or "").strip()
        parts = s.split("-")
        if len(parts) == 3 and len(parts[2]) == 4 and len(parts[0]) <= 2:
            return f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
        return s

    @staticmethod
    def _extract_trailing_int(text: Any) -> Optional[int]:
        if text is None:
            return None
        s = str(text).strip()
        if not s:
            return None
        if s.isdigit():
            return int(s)
        m = re.search(r"(\d+)$", s)
        return int(m.group(1)) if m else None

    @staticmethod
    def _ensure_schema(session: Session) -> None:
        inspector = inspect(session.connection())
        for req in ("quotations", "quotation_items"):
            if not inspector.has_table(req):
                raise RelationalSchemaMissingError(
                    f"Database schema prerequisite missing: Table '{req}' does not exist. "
                    "Please apply migration 018_add_quotations."
                )

    def _resolve_validated_branch(
        self, session: Session, company_id: str, branch_id: Optional[str] = None
    ) -> str:
        clean_bid = str(branch_id or "").strip()
        if clean_bid:
            br = session.scalar(
                select(Branch).where(and_(Branch.company_id == company_id, Branch.id == clean_bid))
            )
            if not br:
                raise QuotationValidationError(
                    f"Branch '{clean_bid}' does not belong to company '{company_id}'."
                )
            return br.id
        br = session.scalar(
            select(Branch).where(Branch.company_id == company_id).order_by(Branch.created_at.asc())
        )
        if not br:
            raise QuotationValidationError(f"No active branch found for company '{company_id}'.")
        return br.id

    def _to_dict(self, q: Quotation, include_items: bool = True) -> Dict[str, Any]:
        items_list: List[Dict[str, Any]] = []
        if include_items:
            sorted_lines = sorted(q.items or [], key=lambda x: (x.sn or 0, x.id))
            for idx, it in enumerate(sorted_lines, start=1):
                items_list.append({
                    "id": it.id,
                    "quotation_id": it.quotation_id,
                    "item_id": it.item_id,
                    "sn": it.sn or idx,
                    "name": it.item_name,
                    "item_name": it.item_name,
                    "barcode": it.barcode or "",
                    "hsn": it.hsn or "",
                    "qty": str(self._dec3(it.quantity)),
                    "quantity": str(self._dec3(it.quantity)),
                    "unit": it.unit or "Pcs.",
                    "rate": str(self._dec2(it.rate)),
                    "price": str(self._dec2(it.rate)),
                    "discount_percent": str(self._dec2(it.discount_percent)),
                    "discount_amount": str(self._dec2(it.discount_amount)),
                    "taxable_amount": str(self._dec2(it.taxable_amount)),
                    "amount": str(self._dec2(it.taxable_amount)),
                    "tax_rate": str(self._dec2(it.tax_rate)),
                    "cgst_amount": str(self._dec2(it.cgst_amount)),
                    "sgst_amount": str(self._dec2(it.sgst_amount)),
                    "igst_amount": str(self._dec2(it.igst_amount)),
                    "line_total": str(self._dec2(it.line_total)),
                })

        cgst = self._dec2(q.cgst_amount)
        sgst = self._dec2(q.sgst_amount)
        igst = self._dec2(q.igst_amount)
        tax_total = (cgst + sgst + igst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        snapshot = None
        if q.acceptance_snapshot_json:
            try:
                snapshot = json.loads(q.acceptance_snapshot_json)
            except Exception:
                snapshot = None

        return {
            "id": q.id,
            "company_id": q.company_id,
            "branch_id": q.branch_id,
            "financial_year": q.financial_year,
            "series": q.series,
            "sequence_number": q.sequence_number,
            "quotation_number": q.quotation_number,
            "vch_no": q.quotation_number,
            "quotation_date": q.quotation_date,
            "valid_until": q.valid_until or "",
            "account_id": q.account_id,
            "party_name": q.party_name,
            "customer_category": q.customer_category or "Direct Customer",
            "sale_type": q.sale_type,
            "payment_terms": q.payment_terms or "CASH",
            "payment_method": q.payment_terms or "CASH",
            "reference_no": q.reference_no or "",
            "narration": q.narration or "",
            "subtotal": str(self._dec2(q.subtotal)),
            "discount_total": str(self._dec2(q.discount_total)),
            "taxable_amount": str(self._dec2(q.taxable_amount)),
            "cgst_amount": str(cgst),
            "sgst_amount": str(sgst),
            "igst_amount": str(igst),
            "tax_amount": str(tax_total),
            "round_off_amount": str(self._dec2(q.round_off_amount)),
            "round_off": str(self._dec2(q.round_off_amount)),
            "grand_total": str(self._dec2(q.grand_total)),
            "status": q.status,
            "sent_at": q.sent_at.isoformat() if q.sent_at else None,
            "accepted_at": q.accepted_at.isoformat() if q.accepted_at else None,
            "accepted_by": q.accepted_by or "",
            "acceptance_snapshot": snapshot,
            "rejected_at": q.rejected_at.isoformat() if q.rejected_at else None,
            "rejection_reason": q.rejection_reason or "",
            "expired_at": q.expired_at.isoformat() if q.expired_at else None,
            "converted_invoice_id": q.converted_invoice_id,
            "converted_invoice_number": q.converted_invoice_number or "",
            "converted_at": q.converted_at.isoformat() if q.converted_at else None,
            "created_by": q.created_by,
            "created_at": q.created_at.isoformat() if q.created_at else None,
            "updated_at": q.updated_at.isoformat() if q.updated_at else None,
            "items": items_list if include_items else [],
            "line_items_count": len(q.items or []) if include_items else None,
        }

    def get_next_quotation_number(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        series: str = "Main",
        quotation_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read-only preview of the next sequential Quotation number (`QTN-000001`)."""
        if not company_id:
            raise QuotationValidationError("company_id is required.")
        clean_series = str(series or "Main").strip() or "Main"
        seq_series = f"QTN_{clean_series}"

        with self.db.read_session_scope() as session:
            self._ensure_schema(session)
            resolved_bid = self._resolve_validated_branch(session, company_id, branch_id)
            comp = session.scalar(select(Company).where(Company.id == company_id))
            fy = self.product_service.derive_financial_year(
                quotation_date, fallback_fy=comp.fin_year if comp else None
            )

            seq_row = session.scalar(
                select(VoucherSequence).where(
                    and_(
                        VoucherSequence.company_id == company_id,
                        VoucherSequence.branch_id == resolved_bid,
                        VoucherSequence.financial_year == fy,
                        VoucherSequence.series == seq_series,
                    )
                )
            )
            cur_seq = seq_row.current_number if seq_row else 0
            max_q_seq = session.scalar(
                select(func.max(Quotation.sequence_number)).where(
                    and_(
                        Quotation.company_id == company_id,
                        Quotation.branch_id == resolved_bid,
                        Quotation.financial_year == fy,
                        Quotation.series == clean_series,
                    )
                )
            ) or 0
            next_seq = max(cur_seq, max_q_seq, 0) + 1
            padding = seq_row.padding if seq_row and seq_row.padding else 6
            prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else "QTN-"
            qtn_no = f"{prefix}{next_seq:0{padding}d}"
            while session.scalar(
                select(Quotation.id).where(
                    and_(Quotation.company_id == company_id, Quotation.quotation_number == qtn_no)
                )
            ):
                next_seq += 1
                qtn_no = f"{prefix}{next_seq:0{padding}d}"

            return {
                "quotation_number": qtn_no,
                "vch_no": qtn_no,
                "sequence_number": next_seq,
                "series": clean_series,
                "financial_year": fy,
                "branch_id": resolved_bid,
            }

    def save_quotation(
        self,
        company_id: str,
        user_id: Optional[str],
        quotation_data: Dict[str, Any],
        branch_id: Optional[str] = None,
        quotation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Creates or edits a standalone Traditional Quotation (`DRAFT` or `SENT`).
        Rejects edits on `ACCEPTED`, `REJECTED`, `EXPIRED`, or `CONVERTED` quotations.
        Never mutates stock, GL journals, AR, or payments.
        """
        if not company_id:
            raise QuotationValidationError("company_id is required.")
        if not isinstance(quotation_data, dict):
            raise QuotationValidationError("quotation_data must be a dict.")

        raw_items = quotation_data.get("items") or []
        if not isinstance(raw_items, list) or len(raw_items) == 0:
            raise QuotationValidationError("Quotation must contain at least one line item.")

        q_date = str(
            quotation_data.get("quotation_date")
            or quotation_data.get("vch_date")
            or utc_now().strftime("%Y-%m-%d")
        ).strip()
        valid_until = str(quotation_data.get("valid_until") or "").strip() or None
        series = str(quotation_data.get("series") or "Main").strip() or "Main"
        seq_series = f"QTN_{series}"
        sale_type = str(quotation_data.get("sale_type") or "L/GST-18%").strip() or "L/GST-18%"
        pay_terms = str(
            quotation_data.get("payment_terms") or quotation_data.get("payment_method") or "CASH"
        ).strip().upper() or "CASH"
        if pay_terms not in ("CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE", "CREDIT"):
            raise QuotationValidationError(f"Unsupported payment terms '{pay_terms}'.")

        raw_idemp = quotation_data.get("idempotency_key")
        clean_idemp = str(raw_idemp).strip() if raw_idemp and str(raw_idemp).strip() else None
        edit_id = str(quotation_id or quotation_data.get("id") or "").strip() or None

        with self.db.session_scope() as session:
            self._ensure_schema(session)
            comp = session.scalar(select(Company).where(Company.id == company_id))
            if not comp:
                raise QuotationValidationError(f"Company '{company_id}' not found.")

            resolved_bid = self._resolve_validated_branch(
                session, company_id, branch_id or quotation_data.get("branch_id")
            )
            fy = str(
                quotation_data.get("financial_year")
                or self.product_service.derive_financial_year(q_date, fallback_fy=comp.fin_year)
            ).strip()

            # Idempotency check on new quotation creation
            if clean_idemp and not edit_id:
                existing_q = session.scalar(
                    select(Quotation)
                    .options(joinedload(Quotation.items))
                    .where(
                        and_(
                            Quotation.company_id == company_id,
                            Quotation.idempotency_key == clean_idemp,
                        )
                    )
                )
                if existing_q:
                    res = self._to_dict(existing_q, include_items=True)
                    res["is_idempotent_replay"] = True
                    return res

            # Validate optional customer account
            acc_id = str(quotation_data.get("account_id") or "").strip() or None
            cust_acc = None
            if acc_id:
                cust_acc = session.scalar(
                    select(Account).where(and_(Account.company_id == company_id, Account.id == acc_id))
                )
                if not cust_acc:
                    raise QuotationValidationError(f"Customer account '{acc_id}' not found in company '{company_id}'.")
                if not cust_acc.is_active:
                    raise QuotationValidationError(f"Customer '{cust_acc.name}' is inactive.")
                if str(cust_acc.account_type or "").strip().upper() not in ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER"):
                    raise QuotationValidationError(
                        f"Account '{cust_acc.name}' ({cust_acc.account_type}) is not a Customer account."
                    )

            party_name = str(quotation_data.get("party_name") or "").strip() or (cust_acc.name if cust_acc else "CASH")
            if pay_terms == "CREDIT" and not acc_id:
                raise QuotationValidationError("Credit quotation terms require selecting a registered customer.")

            # Validate line items & compute exact Decimal totals (allowing quoted custom rate)
            validated_items = self.product_service.validate_invoice_items(
                company_id, raw_items, strict_price=False, session=session
            )
            totals = self.product_service.calculate_invoice_totals(validated_items, sale_type=sale_type)
            is_interstate = bool(totals.get("is_interstate", False))
            hdr_tax_rate = self._dec2(totals.get("tax_rate_percent"), "0.00", "tax_rate")

            # Compute gross / discount totals accurately across lines
            gross_sum = Decimal("0.00")
            disc_sum = Decimal("0.00")
            for vit in validated_items:
                gross_sum += self._dec2(vit.get("gross_amount"))
                disc_sum += self._dec2(vit.get("discount_amount"))
            gross_sum = gross_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            disc_sum = disc_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            # Resolve user FK safely
            valid_uid = None
            if user_id:
                u_obj = session.scalar(
                    select(User.id).where(and_(User.company_id == company_id, User.id == user_id))
                )
                if u_obj:
                    valid_uid = u_obj

            if edit_id:
                q = session.scalar(
                    select(Quotation)
                    .options(joinedload(Quotation.items))
                    .where(
                        and_(
                            Quotation.company_id == company_id,
                            Quotation.id == edit_id,
                        )
                    )
                )
                if not q:
                    raise QuotationNotFoundError(f"Quotation '{edit_id}' not found.")
                if q.status not in EDITABLE_STATUSES:
                    raise QuotationStateError(
                        f"Cannot edit quotation '{q.quotation_number}' in status '{q.status}'."
                    )
                q.quotation_date = q_date
                q.valid_until = valid_until
                q.account_id = acc_id
                q.party_name = party_name
                q.customer_category = str(quotation_data.get("customer_category") or q.customer_category or "Direct Customer")
                q.sale_type = totals["sale_type"]
                q.payment_terms = pay_terms
                q.reference_no = str(quotation_data.get("reference_no") or "").strip() or None
                q.narration = str(quotation_data.get("narration") or "").strip() or None
                q.subtotal = gross_sum
                q.discount_total = disc_sum
                q.taxable_amount = self._dec2(totals["taxable_amount"])
                q.cgst_amount = self._dec2(totals["cgst_amount"])
                q.sgst_amount = self._dec2(totals["sgst_amount"])
                q.igst_amount = self._dec2(totals["igst_amount"])
                q.round_off_amount = self._dec2(totals["round_off_amount"])
                q.grand_total = self._dec2(totals["grand_total"])
                q.updated_at = utc_now()

                # Replace line items cleanly
                q.items.clear()
                session.flush()
                event_type = "QUOTATION_UPDATED"
            else:
                # Allocate isolated sequential QTN number
                seq_q = select(VoucherSequence).where(
                    and_(
                        VoucherSequence.company_id == company_id,
                        VoucherSequence.branch_id == resolved_bid,
                        VoucherSequence.financial_year == fy,
                        VoucherSequence.series == seq_series,
                    )
                )
                if not self.db.is_sqlite:
                    seq_q = seq_q.with_for_update()
                seq_row = session.scalar(seq_q)
                cur_seq = seq_row.current_number if seq_row else 0
                max_q_seq = session.scalar(
                    select(func.max(Quotation.sequence_number)).where(
                        and_(
                            Quotation.company_id == company_id,
                            Quotation.branch_id == resolved_bid,
                            Quotation.financial_year == fy,
                            Quotation.series == series,
                        )
                    )
                ) or 0
                alloc_seq = max(cur_seq, max_q_seq, 0) + 1
                padding = seq_row.padding if seq_row and seq_row.padding else 6
                prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else "QTN-"
                qtn_no = f"{prefix}{alloc_seq:0{padding}d}"
                while session.scalar(
                    select(Quotation.id).where(
                        and_(Quotation.company_id == company_id, Quotation.quotation_number == qtn_no)
                    )
                ):
                    alloc_seq += 1
                    qtn_no = f"{prefix}{alloc_seq:0{padding}d}"

                if not seq_row:
                    seq_row = VoucherSequence(
                        id=str(uuid.uuid4()),
                        company_id=company_id,
                        branch_id=resolved_bid,
                        financial_year=fy,
                        series=seq_series,
                        current_number=alloc_seq,
                        prefix=prefix,
                        padding=padding,
                        created_at=utc_now(),
                        updated_at=utc_now(),
                    )
                    session.add(seq_row)
                else:
                    seq_row.current_number = alloc_seq
                    seq_row.updated_at = utc_now()
                session.flush()

                init_status = "SENT" if quotation_data.get("mark_sent") else "DRAFT"
                q = Quotation(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    branch_id=resolved_bid,
                    financial_year=fy,
                    series=series,
                    sequence_number=alloc_seq,
                    quotation_number=qtn_no,
                    quotation_date=q_date,
                    valid_until=valid_until,
                    account_id=acc_id,
                    party_name=party_name,
                    customer_category=str(quotation_data.get("customer_category") or "Direct Customer"),
                    sale_type=totals["sale_type"],
                    payment_terms=pay_terms,
                    reference_no=str(quotation_data.get("reference_no") or "").strip() or None,
                    narration=str(quotation_data.get("narration") or "").strip() or None,
                    subtotal=gross_sum,
                    discount_total=disc_sum,
                    taxable_amount=self._dec2(totals["taxable_amount"]),
                    cgst_amount=self._dec2(totals["cgst_amount"]),
                    sgst_amount=self._dec2(totals["sgst_amount"]),
                    igst_amount=self._dec2(totals["igst_amount"]),
                    round_off_amount=self._dec2(totals["round_off_amount"]),
                    grand_total=self._dec2(totals["grand_total"]),
                    status=init_status,
                    sent_at=utc_now() if init_status == "SENT" else None,
                    idempotency_key=clean_idemp,
                    created_by=valid_uid,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                session.add(q)
                session.flush()
                event_type = "QUOTATION_CREATED"

            # Insert line items
            for idx, vit in enumerate(validated_items, start=1):
                taxable = self._dec2(vit["amount"])
                if hdr_tax_rate > Decimal("0.00"):
                    if is_interstate:
                        l_igst = (taxable * (hdr_tax_rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        l_cgst = Decimal("0.00")
                        l_sgst = Decimal("0.00")
                    else:
                        half = hdr_tax_rate / Decimal("2")
                        l_cgst = (taxable * (half / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        l_sgst = (taxable * (half / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        l_igst = Decimal("0.00")
                else:
                    l_cgst = Decimal("0.00")
                    l_sgst = Decimal("0.00")
                    l_igst = Decimal("0.00")

                q_item = QuotationItem(
                    id=str(uuid.uuid4()),
                    quotation_id=q.id,
                    item_id=vit.get("item_id"),
                    sn=idx,
                    item_name=vit["name"],
                    barcode=vit.get("barcode"),
                    hsn=vit.get("hsn") or None,
                    quantity=self._dec3(vit["qty"]),
                    unit=vit.get("unit") or "Pcs.",
                    rate=self._dec2(vit["price"]),
                    discount_percent=self._dec2(vit.get("discount_percent")),
                    discount_amount=self._dec2(vit.get("discount_amount")),
                    taxable_amount=taxable,
                    tax_rate=hdr_tax_rate,
                    cgst_amount=l_cgst,
                    sgst_amount=l_sgst,
                    igst_amount=l_igst,
                    line_total=(taxable + l_cgst + l_sgst + l_igst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                    created_at=utc_now(),
                )
                session.add(q_item)
            session.flush()
            session.refresh(q)

            session.add(
                AuditLog(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    user_id=valid_uid,
                    event_type=event_type,
                    entity_type="QUOTATION",
                    entity_id=q.id,
                    payload_json=json.dumps({
                        "quotation_number": q.quotation_number,
                        "status": q.status,
                        "grand_total": str(q.grand_total),
                        "idempotency_key": clean_idemp,
                    }),
                    created_at=utc_now(),
                )
            )
            session.flush()
            res = self._to_dict(q, include_items=True)
            res["is_idempotent_replay"] = False
            return res

    def _get_locked_quotation(
        self, session: Session, company_id: str, quotation_id: str, branch_id: Optional[str] = None
    ) -> Quotation:
        stmt = select(Quotation).options(joinedload(Quotation.items)).where(
            and_(
                Quotation.company_id == company_id,
                or_(Quotation.id == quotation_id.strip(), Quotation.quotation_number == quotation_id.strip()),
            )
        )
        if branch_id and str(branch_id).strip():
            stmt = stmt.where(Quotation.branch_id == str(branch_id).strip())
        q = session.scalar(stmt)
        if not q:
            raise QuotationNotFoundError(f"Quotation '{quotation_id}' not found.")
        return q

    def send_quotation(
        self,
        company_id: str,
        quotation_id: str,
        user_id: Optional[str] = None,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Records sending a quotation (`DRAFT` -> `SENT`)."""
        with self.db.session_scope() as session:
            self._ensure_schema(session)
            q = self._get_locked_quotation(session, company_id, quotation_id, branch_id)
            if q.status == "SENT":
                return self._to_dict(q, include_items=True)
            if q.status != "DRAFT":
                raise QuotationStateError(f"Cannot mark quotation '{q.quotation_number}' as SENT from status '{q.status}'.")
            q.status = "SENT"
            q.sent_at = utc_now()
            q.updated_at = utc_now()
            session.add(AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="QUOTATION_SENT",
                entity_type="QUOTATION",
                entity_id=q.id,
                payload_json=json.dumps({"quotation_number": q.quotation_number}),
                created_at=utc_now(),
            ))
            session.flush()
            return self._to_dict(q, include_items=True)

    def accept_quotation(
        self,
        company_id: str,
        quotation_id: str,
        accepted_by: Optional[str] = None,
        acceptance_date: Optional[str] = None,
        user_id: Optional[str] = None,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Records customer acceptance and freezes an immutable commercial snapshot."""
        with self.db.session_scope() as session:
            self._ensure_schema(session)
            q = self._get_locked_quotation(session, company_id, quotation_id, branch_id)
            if q.status == "ACCEPTED":
                return self._to_dict(q, include_items=True)
            if q.status not in ("DRAFT", "SENT"):
                raise QuotationStateError(
                    f"Cannot accept quotation '{q.quotation_number}' in status '{q.status}'."
                )
            if acceptance_date and q.valid_until:
                if self._norm_date_iso(acceptance_date) > self._norm_date_iso(q.valid_until):
                    raise QuotationStateError(
                        f"Quotation '{q.quotation_number}' expired on {q.valid_until} and cannot be accepted."
                    )

            snap = self._to_dict(q, include_items=True)
            snap.pop("acceptance_snapshot", None)
            snap["snapshot_captured_at"] = utc_now().isoformat()
            q.status = "ACCEPTED"
            q.accepted_at = utc_now()
            q.accepted_by = str(accepted_by or q.party_name or "Customer").strip()
            q.acceptance_snapshot_json = json.dumps(snap)
            q.updated_at = utc_now()

            session.add(AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="QUOTATION_ACCEPTED",
                entity_type="QUOTATION",
                entity_id=q.id,
                payload_json=json.dumps({
                    "quotation_number": q.quotation_number,
                    "accepted_by": q.accepted_by,
                    "grand_total": str(q.grand_total),
                }),
                created_at=utc_now(),
            ))
            session.flush()
            return self._to_dict(q, include_items=True)

    def reject_quotation(
        self,
        company_id: str,
        quotation_id: str,
        reason: str = "",
        user_id: Optional[str] = None,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Records customer rejection (`DRAFT`/`SENT` -> `REJECTED`)."""
        with self.db.session_scope() as session:
            self._ensure_schema(session)
            q = self._get_locked_quotation(session, company_id, quotation_id, branch_id)
            if q.status not in ("DRAFT", "SENT"):
                raise QuotationStateError(
                    f"Cannot reject quotation '{q.quotation_number}' in status '{q.status}'."
                )
            q.status = "REJECTED"
            q.rejected_at = utc_now()
            q.rejection_reason = str(reason or "").strip() or "Customer declined quotation"
            q.updated_at = utc_now()
            session.add(AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="QUOTATION_REJECTED",
                entity_type="QUOTATION",
                entity_id=q.id,
                payload_json=json.dumps({"quotation_number": q.quotation_number, "reason": q.rejection_reason}),
                created_at=utc_now(),
            ))
            session.flush()
            return self._to_dict(q, include_items=True)

    def expire_quotation(
        self,
        company_id: str,
        quotation_id: str,
        user_id: Optional[str] = None,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Marks an unaccepted quotation as `EXPIRED` (`DRAFT`/`SENT` -> `EXPIRED`)."""
        with self.db.session_scope() as session:
            self._ensure_schema(session)
            q = self._get_locked_quotation(session, company_id, quotation_id, branch_id)
            if q.status not in ("DRAFT", "SENT"):
                raise QuotationStateError(
                    f"Cannot mark quotation '{q.quotation_number}' as EXPIRED from status '{q.status}'."
                )
            q.status = "EXPIRED"
            q.expired_at = utc_now()
            q.updated_at = utc_now()
            session.add(AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="QUOTATION_EXPIRED",
                entity_type="QUOTATION",
                entity_id=q.id,
                payload_json=json.dumps({"quotation_number": q.quotation_number}),
                created_at=utc_now(),
            ))
            session.flush()
            return self._to_dict(q, include_items=True)

    def convert_quotation_to_sale_invoice(
        self,
        company_id: str,
        quotation_id: str,
        user_id: str,
        conversion_options: Optional[Dict[str, Any]] = None,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Atomically converts an `ACCEPTED` Quotation into a real `SaleInvoice` inside one
        database transaction:
        - Acquires atomic conditional claim on `(id, status='ACCEPTED', converted_invoice_id IS NULL)`
          to prevent concurrent/duplicate conversions cleanly.
        - Reuses `TraditionalProductService.save_sale_invoice(..., strict_price=False, session=session)`
          against the immutable `acceptance_snapshot_json` commercial terms.
        - Preserves original quotation values and links `converted_invoice_id`.
        - Rolls back completely on any failure (stock, credit, closed period, mid-TX error).
        """
        if not company_id or not quotation_id:
            raise QuotationValidationError("company_id and quotation_id are required.")
        opts = conversion_options or {}
        conv_idemp = str(opts.get("idempotency_key") or "").strip() or None
        clean_qid = str(quotation_id).strip()
        clean_bid = str(branch_id or "").strip() or None

        with self.db.session_scope() as session:
            self._ensure_schema(session)

            # Atomic write-lock conditional claim: wins SQLite write lock before reading status
            claim_where = [
                Quotation.company_id == company_id,
                or_(Quotation.id == clean_qid, Quotation.quotation_number == clean_qid),
                Quotation.status == "ACCEPTED",
                Quotation.converted_invoice_id.is_(None),
            ]
            if clean_bid:
                claim_where.append(Quotation.branch_id == clean_bid)

            claim_res = session.execute(
                update(Quotation)
                .where(and_(*claim_where))
                .values(updated_at=utc_now())
            )
            if claim_res.rowcount != 1:
                # Inspect current state for idempotent replay or explicit rejection
                existing_q = session.scalar(
                    select(Quotation)
                    .options(joinedload(Quotation.items))
                    .where(
                        and_(
                            Quotation.company_id == company_id,
                            or_(Quotation.id == clean_qid, Quotation.quotation_number == clean_qid),
                        )
                    )
                )
                if not existing_q or (clean_bid and existing_q.branch_id != clean_bid):
                    raise QuotationNotFoundError(f"Quotation '{quotation_id}' not found.")
                if existing_q.status == "CONVERTED" or existing_q.converted_invoice_id:
                    if conv_idemp and existing_q.conversion_idempotency_key == conv_idemp:
                        inv_dict = self.product_service.get_sale_invoice(
                            company_id, existing_q.converted_invoice_id, branch_id=existing_q.branch_id
                        )
                        return {
                            "quotation": self._to_dict(existing_q, include_items=True),
                            "invoice": inv_dict,
                            "is_idempotent_replay": True,
                        }
                    raise DuplicateConversionError(
                        f"Quotation '{existing_q.quotation_number}' has already been converted "
                        f"to Sales Invoice '{existing_q.converted_invoice_number or existing_q.converted_invoice_id}'."
                    )
                raise QuotationStateError(
                    f"Cannot convert quotation '{existing_q.quotation_number}' in status '{existing_q.status}'. "
                    "Only ACCEPTED quotations can be converted."
                )

            q = self._get_locked_quotation(session, company_id, clean_qid, clean_bid)

            # Use immutable accepted snapshot so quoted commercial terms are never silently altered
            snapshot = None
            if q.acceptance_snapshot_json:
                try:
                    snapshot = json.loads(q.acceptance_snapshot_json)
                except Exception:
                    snapshot = None

            source_items = (snapshot.get("items") if isinstance(snapshot, dict) else None) or [
                {
                    "item_id": it.item_id,
                    "name": it.item_name,
                    "qty": str(it.quantity),
                    "unit": it.unit,
                    "price": str(it.rate),
                    "discount_percent": str(it.discount_percent or "0.00"),
                    "discount_amount": str(it.discount_amount or "0.00"),
                }
                for it in sorted(q.items or [], key=lambda x: (x.sn or 0, x.id))
            ]

            pm = str(
                opts.get("payment_method")
                or (snapshot.get("payment_terms") if isinstance(snapshot, dict) else None)
                or q.payment_terms
                or "CASH"
            ).strip().upper()
            vch_date = str(opts.get("vch_date") or utc_now().strftime("%d-%m-%Y")).strip()
            narration = str(
                opts.get("narration")
                or f"Converted from Quotation {q.quotation_number}"
            ).strip()

            invoice_payload = {
                "party_name": (snapshot.get("party_name") if isinstance(snapshot, dict) else None) or q.party_name,
                "account_id": (snapshot.get("account_id") if isinstance(snapshot, dict) else None) or q.account_id,
                "customer_category": (snapshot.get("customer_category") if isinstance(snapshot, dict) else None) or q.customer_category,
                "sale_type": (snapshot.get("sale_type") if isinstance(snapshot, dict) else None) or q.sale_type,
                "payment_method": pm,
                "series": str(opts.get("series") or "Main").strip() or "Main",
                "vch_date": vch_date,
                "narration": narration,
                "idempotency_key": f"QTN_CONV:{q.id}",
                "credit_override": opts.get("credit_override"),
                "bank_account_id": opts.get("bank_account_id"),
                "items": source_items,
            }

            # Reuses existing Traditional Sales creation service inside our single atomic transaction
            inv_res = self.product_service.save_sale_invoice(
                company_id=company_id,
                user_id=user_id,
                invoice_data=invoice_payload,
                branch_id=q.branch_id,
                deduct_stock=opts.get("deduct_stock"),
                post_gl=opts.get("post_gl"),
                strict_price=False,
                session=session,
            )

            valid_uid = None
            if user_id:
                u_obj = session.scalar(select(User.id).where(and_(User.company_id == company_id, User.id == user_id)))
                if u_obj:
                    valid_uid = u_obj

            q.status = "CONVERTED"
            q.converted_invoice_id = inv_res["id"]
            q.converted_invoice_number = inv_res["voucher_number"]
            q.converted_at = utc_now()
            q.converted_by = valid_uid
            q.conversion_idempotency_key = conv_idemp
            q.updated_at = utc_now()

            session.add(
                AuditLog(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    user_id=valid_uid,
                    event_type="QUOTATION_CONVERTED",
                    entity_type="QUOTATION",
                    entity_id=q.id,
                    payload_json=json.dumps({
                        "quotation_number": q.quotation_number,
                        "converted_invoice_id": inv_res["id"],
                        "converted_invoice_number": inv_res["voucher_number"],
                        "grand_total": str(q.grand_total),
                        "conversion_idempotency_key": conv_idemp,
                    }),
                    created_at=utc_now(),
                )
            )
            session.flush()
            session.refresh(q)
            return {
                "quotation": self._to_dict(q, include_items=True),
                "invoice": inv_res,
                "is_idempotent_replay": False,
            }

    def get_quotation(
        self,
        company_id: str,
        quotation_id_or_number: str,
        branch_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Reads a quotation by ID or quotation_number scoped to company and optional branch."""
        clean_cid = str(company_id or "").strip()
        clean_target = str(quotation_id_or_number or "").strip()
        if not clean_cid or not clean_target:
            return None

        with self.db.read_session_scope() as session:
            self._ensure_schema(session)
            stmt = select(Quotation).options(joinedload(Quotation.items)).where(
                and_(
                    Quotation.company_id == clean_cid,
                    or_(Quotation.id == clean_target, Quotation.quotation_number == clean_target),
                )
            )
            if branch_id and str(branch_id).strip():
                stmt = stmt.where(Quotation.branch_id == str(branch_id).strip())
            q = session.scalar(stmt)
            return self._to_dict(q, include_items=True) if q else None

    def list_quotations(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        search: Optional[str] = None,
        status: Optional[str] = None,
        customer_id: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Lists Traditional Quotations with tenant/branch isolation and filters."""
        clean_cid = str(company_id or "").strip()
        if not clean_cid:
            raise QuotationValidationError("company_id is required.")

        with self.db.read_session_scope() as session:
            self._ensure_schema(session)
            stmt = select(Quotation).where(Quotation.company_id == clean_cid)
            if branch_id and str(branch_id).strip():
                stmt = stmt.where(Quotation.branch_id == str(branch_id).strip())
            if status and str(status).strip():
                stmt = stmt.where(func.upper(Quotation.status) == str(status).strip().upper())
            if customer_id and str(customer_id).strip():
                stmt = stmt.where(Quotation.account_id == str(customer_id).strip())
            if from_date and str(from_date).strip():
                stmt = stmt.where(Quotation.quotation_date >= str(from_date).strip())
            if to_date and str(to_date).strip():
                stmt = stmt.where(Quotation.quotation_date <= str(to_date).strip())
            if search and str(search).strip():
                st = f"%{str(search).strip()}%"
                stmt = stmt.where(
                    or_(
                        Quotation.quotation_number.ilike(st),
                        Quotation.party_name.ilike(st),
                    )
                )

            stmt = stmt.order_by(Quotation.created_at.desc(), Quotation.sequence_number.desc()).limit(limit).offset(offset)
            rows = session.scalars(stmt).all()
            return [self._to_dict(q, include_items=False) for q in rows]


traditional_quotation_service = TraditionalQuotationService()
