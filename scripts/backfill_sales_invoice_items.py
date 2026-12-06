"""
Script: backfill_sales_invoice_items.py
Milestone: Phase 2F.2B-2 — Controlled Migration Implementation & Validation
Hardened: Phase 1 Final Migration Safety Remediation

Deterministic, idempotent offline backfill script to extract historical invoice
line items from sales_invoices.items_json into normalized sales_invoice_items rows.

Preservation Guarantees:
- Never recalculates historical rates, taxes, or discounts from active product catalog.
- Preserves exact historical values from items_json snapshot.
- Does not modify or drop sales_invoices.items_json.
- Handles malformed JSON, unexpected types, partial backfills, and unknown item IDs safely.
- Preserves existing complete normalized lines (and downstream sales_return_items FKs)
  without deleting/re-inserting them on repeated execution.
- Validates all lines of an invoice before mutating rows and fails closed when
  referenced lines or malformed data prevent safe completion.
- Provides full reconciliation and diagnostic reporting.
"""

import sys
import json
import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import delete, inspect as sa_inspect, select
from db.traditional_database import traditional_db_manager
from db.traditional_models import Item, SaleInvoice, SaleInvoiceItem, SaleReturnItem, generate_uuid, utc_now

logger = logging.getLogger("backfill_sales_invoice_items")


class _InvoiceLineParseError(Exception):
    """Raised when an invoice's items_json cannot be deterministically parsed."""

    def __init__(self, reason: str, details: str):
        super().__init__(details)
        self.reason = reason
        self.details = details


def quantize_2(val: Any) -> Decimal:
    """Safely converts to Decimal with 2 decimal places."""
    if val is None or val == "":
        return Decimal("0.00")
    try:
        return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def quantize_3(val: Any) -> Decimal:
    """Safely converts to Decimal with 3 decimal places."""
    if val is None or val == "":
        return Decimal("0.000")
    try:
        return Decimal(str(val)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.000")


def _parse_decimal_strict(val: Any, places: int, default: Decimal) -> Decimal:
    """Parse numeric field into quantized Decimal, raising ValueError on non-numeric values."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        raise ValueError(f"Unexpected boolean value '{val}' for numeric field")
    q = Decimal("0.01") if places == 2 else Decimal("0.001")
    try:
        parsed = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid numeric value '{val}'") from exc
    if not parsed.is_finite():
        raise ValueError(f"Non-finite numeric value '{val}'")
    return parsed.quantize(q, rounding=ROUND_HALF_UP)


def _extract_expected_line_specs(
    inv_id: str,
    vch_no: str,
    inv_company_id: str,
    items_json: Optional[str],
    company_valid_item_ids: Set[str],
    all_catalog_item_ids: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Decimal]:
    """
    Parse an invoice's items_json into normalized line specs without mutating the DB.
    Enforces company-scoped item_id resolution while preserving soft-linked NULL
    for omitted/deleted items (UNKNOWN_ITEM_ID) and rejecting cross-company references.
    """
    if not items_json or not str(items_json).strip():
        raise _InvoiceLineParseError(
            "MISSING_ITEMS_JSON",
            "items_json column is null or empty string",
        )

    try:
        parsed_items = json.loads(items_json)
    except Exception as exc:
        raise _InvoiceLineParseError("MALFORMED_JSON", str(exc)) from exc

    if not isinstance(parsed_items, list):
        raise _InvoiceLineParseError(
            "INVALID_STRUCTURE_NOT_LIST",
            f"Expected JSON list, got {type(parsed_items).__name__}",
        )

    specs: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    lines_total_sum = Decimal("0.00")

    for idx, item_data in enumerate(parsed_items):
        if not isinstance(item_data, dict):
            raise _InvoiceLineParseError(
                "INVALID_ITEM_ROW_FORMAT",
                f"Line {idx + 1} is not a dictionary",
            )

        raw_item_id = item_data.get("item_id")
        clean_raw_item_id = str(raw_item_id).strip() if raw_item_id not in (None, "") else None
        if clean_raw_item_id:
            if clean_raw_item_id in company_valid_item_ids:
                resolved_item_id = clean_raw_item_id
            elif clean_raw_item_id in all_catalog_item_ids:
                raise _InvoiceLineParseError(
                    "CROSS_COMPANY_ITEM_ID",
                    f"Line {idx + 1} references item_id '{clean_raw_item_id}' belonging to a different company than invoice company '{inv_company_id}'",
                )
            else:
                resolved_item_id = None
                warnings.append({
                    "invoice_id": inv_id,
                    "voucher_number": vch_no,
                    "reason": "UNKNOWN_ITEM_ID",
                    "details": f"Line {idx + 1} item_id '{clean_raw_item_id}' not found in items catalog; soft-linked as NULL",
                })
        else:
            resolved_item_id = None

        try:
            sn = int(item_data.get("sn") or (idx + 1))
            raw_qty = item_data.get("qty") if item_data.get("qty") is not None else item_data.get("quantity")
            if raw_qty in (None, ""):
                raise _InvoiceLineParseError(
                    "MISSING_ITEM_QUANTITY",
                    f"Line {idx + 1} is missing qty/quantity",
                )
            quantity = _parse_decimal_strict(
                raw_qty,
                places=3,
                default=Decimal("0.000"),
            )
            if quantity <= Decimal("0.000"):
                raise _InvoiceLineParseError(
                    "INVALID_ITEM_QUANTITY",
                    f"Line {idx + 1} quantity must be positive, got {quantity}",
                )

            raw_rate = (
                item_data.get("selling_price")
                if item_data.get("selling_price") not in (None, "")
                else item_data.get("price")
                if item_data.get("price") not in (None, "")
                else item_data.get("rate")
            )
            rate = _parse_decimal_strict(raw_rate, places=2, default=Decimal("0.00"))
            discount_pct = _parse_decimal_strict(item_data.get("discount_percent"), places=2, default=Decimal("0.00"))
            discount_amount = _parse_decimal_strict(item_data.get("discount_amount"), places=2, default=Decimal("0.00"))

            # Live save_sale_invoice writes pre-discount 'gross_amount' and post-discount taxable 'amount';
            # prefer explicit post-discount taxable fields before subtracting discount_amount from gross_amount.
            raw_taxable = (
                item_data.get("taxable_amount")
                if item_data.get("taxable_amount") not in (None, "")
                else item_data.get("amount")
            )
            if raw_taxable not in (None, ""):
                taxable_amount = _parse_decimal_strict(raw_taxable, places=2, default=Decimal("0.00"))
            elif item_data.get("gross_amount") not in (None, ""):
                gross_dec = _parse_decimal_strict(item_data.get("gross_amount"), places=2, default=Decimal("0.00"))
                taxable_amount = (gross_dec - discount_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            else:
                taxable_amount = (rate * quantity - discount_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            raw_tax_rate = (
                item_data.get("tax_rate_percent")
                if item_data.get("tax_rate_percent") not in (None, "")
                else item_data.get("tax_rate")
            )
            has_explicit_tax_rate = raw_tax_rate not in (None, "")
            tax_rate = _parse_decimal_strict(raw_tax_rate, places=2, default=Decimal("0.00"))

            if tax_rate > Decimal("0.00"):
                half_rate = tax_rate / Decimal("2.0")
                cgst = (taxable_amount * half_rate / Decimal("100.0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                sgst = (taxable_amount * half_rate / Decimal("100.0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                igst = Decimal("0.00")
            else:
                cgst = Decimal("0.00")
                sgst = Decimal("0.00")
                igst = Decimal("0.00")

            raw_explicit_line_total = item_data.get("line_total")
            has_explicit_line_total = raw_explicit_line_total not in (None, "")
            explicit_line_total: Optional[Decimal] = None
            if has_explicit_line_total:
                explicit_line_total = _parse_decimal_strict(raw_explicit_line_total, places=2, default=Decimal("0.00"))
                line_total = explicit_line_total
            else:
                raw_fallback_total = item_data.get("amount")
                if raw_fallback_total not in (None, ""):
                    line_total = _parse_decimal_strict(raw_fallback_total, places=2, default=Decimal("0.00"))
                else:
                    line_total = (taxable_amount + cgst + sgst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except ValueError as exc:
            raise _InvoiceLineParseError(
                "INVALID_ITEM_VALUE",
                f"Line {idx + 1}: {exc}",
            ) from exc

        if line_total < Decimal("0.00"):
            raise _InvoiceLineParseError(
                "NEGATIVE_LINE_TOTAL",
                f"Line {idx + 1} has negative line_total {line_total}",
            )

        raw_item_name = str(item_data.get("name") or item_data.get("item_name") or "").strip()
        if not raw_item_name:
            raise _InvoiceLineParseError(
                "MISSING_ITEM_NAME",
                f"Line {idx + 1} is missing name/item_name",
            )
        item_name = raw_item_name
        barcode = str(item_data.get("barcode") or "") if item_data.get("barcode") is not None else None
        hsn = str(item_data.get("hsn") or "") if item_data.get("hsn") is not None else None
        unit = str(item_data.get("unit") or "Pcs.")
        batch_no = str(item_data.get("batch_no")) if item_data.get("batch_no") is not None else None

        lines_total_sum += line_total
        specs.append({
            "invoice_id": inv_id,
            "raw_item_id": str(raw_item_id) if raw_item_id else None,
            "item_id": resolved_item_id,
            "sn": sn,
            "idx": idx,
            "item_name": item_name,
            "barcode": barcode,
            "hsn": hsn,
            "quantity": quantity,
            "unit": unit,
            "rate": rate,
            "discount_percent": discount_pct,
            "discount_amount": discount_amount,
            "taxable_amount": taxable_amount,
            "tax_rate": tax_rate,
            "has_explicit_tax_rate": has_explicit_tax_rate,
            "has_explicit_line_total": has_explicit_line_total,
            "explicit_line_total": explicit_line_total,
            "cgst_amount": cgst,
            "sgst_amount": sgst,
            "igst_amount": igst,
            "line_total": line_total,
            "batch_no": batch_no,
        })

    return specs, warnings, lines_total_sum


def _is_invoice_backfill_complete(
    existing_rows: List[SaleInvoiceItem],
    expected_specs: List[Dict[str, Any]],
) -> Tuple[bool, Optional[str]]:
    """
    Determine whether an invoice already has complete, structurally and financially
    valid normalized lines matching items_json via deterministic 1-to-1 matching.

    Rules:
    - When source explicitly provides 'line_total', existing.line_total MUST match it
      (never fall back to taxable_amount equality alone).
    - When source omits 'line_total' (e.g., live GST/IGST invoices where voucher tax
      is applied outside items_json), require taxable_amount and rate parity plus
      internal normalized row arithmetic consistency (line_total == taxable_amount +
      cgst + sgst + igst, line_total >= taxable_amount).
    - item_id semantics: existing.item_id == None is valid when source omitted item_id
      or soft-linked an UNKNOWN_ITEM_ID missing from the catalog; when source item_id
      exists in catalog, a detached existing.item_id == None is treated as incomplete.
    """
    if not existing_rows and not expected_specs:
        return True, None
    if not existing_rows and expected_specs:
        return False, "MISSING_NORMALIZED_LINES"
    if len(existing_rows) != len(expected_specs):
        return False, f"PARTIAL_LINE_COUNT ({len(existing_rows)}/{len(expected_specs)})"

    ordered_existing = sorted(
        existing_rows,
        key=lambda r: (
            int(r.sn or 0),
            (r.item_name or "").strip(),
            str(r.item_id or ""),
            quantize_3(r.quantity),
            quantize_2(r.rate),
            quantize_2(r.taxable_amount),
            quantize_2(r.line_total),
            str(r.id),
        ),
    )
    ordered_specs = sorted(
        expected_specs,
        key=lambda s: (
            int(s["sn"]),
            (s["item_name"] or "").strip(),
            str(s["item_id"] or ""),
            s["quantity"],
            s["rate"],
            s["taxable_amount"],
            s["explicit_line_total"] if s["has_explicit_line_total"] else s["line_total"],
            int(s["idx"]),
        ),
    )

    for pos, (existing, spec) in enumerate(zip(ordered_existing, ordered_specs), start=1):
        if quantize_3(existing.quantity) != spec["quantity"]:
            return False, f"LINE_QUANTITY_MISMATCH at line {pos}"
        if (existing.item_name or "").strip() != (spec["item_name"] or "").strip():
            return False, f"LINE_ITEM_NAME_MISMATCH at line {pos}"

        if spec["item_id"] is not None:
            if existing.item_id is None or str(existing.item_id) != spec["item_id"]:
                return False, f"LINE_ITEM_ID_MISMATCH at line {pos}"
        else:
            if existing.item_id is not None:
                return False, f"LINE_UNEXPECTED_ITEM_ID at line {pos}"

        if quantize_2(existing.rate) != spec["rate"]:
            return False, f"LINE_RATE_MISMATCH at line {pos}"

        existing_taxable = quantize_2(existing.taxable_amount)
        if existing_taxable != spec["taxable_amount"]:
            return False, f"LINE_TAXABLE_MISMATCH at line {pos}"

        existing_tax_sum = (
            quantize_2(existing.cgst_amount)
            + quantize_2(existing.sgst_amount)
            + quantize_2(existing.igst_amount)
        )
        existing_post_tax = existing_taxable + existing_tax_sum
        existing_total = quantize_2(existing.line_total)
        has_valid_gst_xor_igst = (
            (quantize_2(existing.cgst_amount) + quantize_2(existing.sgst_amount) == Decimal("0.00"))
            or (quantize_2(existing.igst_amount) == Decimal("0.00"))
        )

        if spec["has_explicit_line_total"]:
            direct_match = existing_total == spec["explicit_line_total"]
            # TraditionalProductService.save_sale_invoice() writes pre-tax line_total == amount into items_json,
            # while persisting post-tax (taxable + cgst/sgst/igst) into SaleInvoiceItem.line_total.
            live_pretax_json_match = (
                spec["explicit_line_total"] == spec["taxable_amount"]
                and existing_tax_sum > Decimal("0.00")
                and has_valid_gst_xor_igst
                and existing_total > existing_taxable
                and abs(existing_total - existing_post_tax) <= Decimal("0.01")
            )
            if not (direct_match or live_pretax_json_match):
                return False, f"LINE_TOTAL_MISMATCH at line {pos}"
        else:
            if (
                existing_total < existing_taxable
                or not has_valid_gst_xor_igst
                or abs(existing_total - existing_post_tax) > Decimal("0.01")
            ):
                return False, f"LINE_TOTAL_ARITHMETIC_MISMATCH at line {pos}"

    return True, None


def _get_referenced_invoice_line_ids(session) -> Set[str]:
    """
    Return SaleInvoiceItem IDs currently referenced by sales_return_items.invoice_line_id.
    Handles pre-016 schemas where sales_return_items or invoice_line_id may not exist yet.
    """
    inspector = sa_inspect(session.connection())
    if not inspector.has_table("sales_return_items"):
        return set()
    cols = {c["name"] for c in inspector.get_columns("sales_return_items")}
    if "invoice_line_id" not in cols:
        return set()
    rows = session.execute(
        select(SaleReturnItem.invoice_line_id).where(SaleReturnItem.invoice_line_id.is_not(None))
    ).scalars().all()
    return {str(r) for r in rows if r is not None}


def backfill_sales_invoice_items(
    session,
    dry_run: bool = False,
    log_callback: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    Execute per-invoice historical sales invoice line items backfill within the provided session.

    Returns diagnostic dictionary preserving legacy keys plus granular per-invoice status:
    {
        "total_invoices": int,
        "processed": int,
        "succeeded": int,
        "quarantined": int,
        "lines_inserted": int,
        "invoices_examined": int,
        "invoices_requiring_backfill": int,
        "invoices_already_complete": int,
        "invoices_backfilled": int,
        "rows_created": int,
        "incomplete_invoices": list of dicts,
        "failures": list of dicts,
        "exceptions": list of dicts,
        "discrepancies": list of dicts,
    }
    """
    def log(msg: str) -> None:
        if log_callback:
            log_callback(msg)
        else:
            logger.info(msg)

    report: Dict[str, Any] = {
        "total_invoices": 0,
        "processed": 0,
        "succeeded": 0,
        "quarantined": 0,
        "lines_inserted": 0,
        "invoices_examined": 0,
        "invoices_requiring_backfill": 0,
        "invoices_already_complete": 0,
        "invoices_backfilled": 0,
        "rows_created": 0,
        "incomplete_invoices": [],
        "invalid_invoices": [],
        "skipped_invoices": [],
        "failures": [],
        "exceptions": [],
        "discrepancies": [],
        "parity_verified": False,
    }

    invoices = session.execute(
        select(SaleInvoice).order_by(SaleInvoice.created_at, SaleInvoice.id)
    ).scalars().all()

    report["total_invoices"] = len(invoices)
    report["invoices_examined"] = len(invoices)
    log(f"Found {len(invoices)} total sales_invoices to inspect for backfill.")

    catalog_rows = session.execute(select(Item.id, Item.company_id)).all()
    valid_items_by_company: Dict[str, Set[str]] = {}
    all_catalog_item_ids: Set[str] = set()
    for item_id_val, item_company_id in catalog_rows:
        iid_str = str(item_id_val)
        cid_str = str(item_company_id)
        all_catalog_item_ids.add(iid_str)
        valid_items_by_company.setdefault(cid_str, set()).add(iid_str)

    existing_by_invoice: Dict[str, List[SaleInvoiceItem]] = {}
    all_existing_lines = session.execute(
        select(SaleInvoiceItem).order_by(SaleInvoiceItem.invoice_id, SaleInvoiceItem.sn, SaleInvoiceItem.id)
    ).scalars().all()
    for line in all_existing_lines:
        existing_by_invoice.setdefault(str(line.invoice_id), []).append(line)

    referenced_line_ids = _get_referenced_invoice_line_ids(session)

    for inv in invoices:
        report["processed"] += 1
        inv_id = str(inv.id)
        inv_company_id = str(inv.company_id)
        vch_no = str(inv.voucher_number or "UNKNOWN")
        existing_rows = existing_by_invoice.get(inv_id, [])
        company_valid_item_ids = valid_items_by_company.get(inv_company_id, set())

        try:
            specs, warnings, lines_total_sum = _extract_expected_line_specs(
                inv_id,
                vch_no,
                inv_company_id,
                inv.items_json,
                company_valid_item_ids,
                all_catalog_item_ids,
            )
        except _InvoiceLineParseError as exc:
            report["invoices_requiring_backfill"] += 1
            report["quarantined"] += 1
            failure = {
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "reason": exc.reason,
                "details": exc.details,
                "existing_line_count": len(existing_rows),
            }
            report["exceptions"].append(failure)
            report["failures"].append(failure)
            report["invalid_invoices"].append(failure)
            report["incomplete_invoices"].append(failure)
            report["skipped_invoices"].append({
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "reason": exc.reason,
            })
            log(f"Invoice {vch_no} ({inv_id}) quarantined: {exc.reason}: {exc.details}")
            continue

        complete, incomplete_reason = _is_invoice_backfill_complete(existing_rows, specs)
        if complete:
            report["invoices_already_complete"] += 1
            report["succeeded"] += 1
            report["skipped_invoices"].append({
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "reason": "ALREADY_COMPLETE",
            })
            continue

        report["invoices_requiring_backfill"] += 1
        incomplete_info = {
            "invoice_id": inv_id,
            "voucher_number": vch_no,
            "reason": incomplete_reason,
            "existing_line_count": len(existing_rows),
            "expected_line_count": len(specs),
        }
        report["incomplete_invoices"].append(incomplete_info)

        # Protect downstream sales_return_items.invoice_line_id FKs from ON DELETE SET NULL
        protected_ids = [str(r.id) for r in existing_rows if str(r.id) in referenced_line_ids]
        if protected_ids:
            report["quarantined"] += 1
            fk_failure = {
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "reason": "PARTIAL_BACKFILL_RETURN_FK_CONFLICT",
                "details": (
                    f"Invoice has {incomplete_reason} while {len(protected_ids)} normalized "
                    "line(s) are already referenced by sales_return_items; manual reconciliation required."
                ),
                "existing_line_count": len(existing_rows),
                "expected_line_count": len(specs),
            }
            report["exceptions"].append(fk_failure)
            report["failures"].append(fk_failure)
            report["invalid_invoices"].append(fk_failure)
            report["skipped_invoices"].append({
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "reason": fk_failure["reason"],
            })
            log(f"Invoice {vch_no} ({inv_id}) quarantined: {fk_failure['reason']}")
            continue

        report["exceptions"].extend(warnings)

        # Mathematical reconciliation check vs parent invoice
        expected_grand_total = quantize_2(inv.grand_total or 0.0)
        variance = abs(lines_total_sum - quantize_2(inv.subtotal or inv.taxable_amount or expected_grand_total))
        if variance > Decimal("0.05"):
            report["discrepancies"].append({
                "invoice_id": inv_id,
                "voucher_number": vch_no,
                "subtotal": float(inv.subtotal or 0.0),
                "lines_total_sum": float(lines_total_sum),
                "variance": float(variance),
            })
            log(f"Invoice {vch_no} ({inv_id}) has lines total variance: {variance}")

        if not dry_run:
            if existing_rows:
                session.execute(
                    delete(SaleInvoiceItem).where(SaleInvoiceItem.invoice_id == inv_id)
                )
            inv_lines = [
                SaleInvoiceItem(
                    id=generate_uuid(),
                    invoice_id=spec["invoice_id"],
                    item_id=spec["item_id"],
                    sn=spec["sn"],
                    item_name=spec["item_name"],
                    barcode=spec["barcode"],
                    hsn=spec["hsn"],
                    quantity=spec["quantity"],
                    unit=spec["unit"],
                    rate=spec["rate"],
                    discount_percent=spec["discount_percent"],
                    discount_amount=spec["discount_amount"],
                    taxable_amount=spec["taxable_amount"],
                    tax_rate=spec["tax_rate"],
                    cgst_amount=spec["cgst_amount"],
                    sgst_amount=spec["sgst_amount"],
                    igst_amount=spec["igst_amount"],
                    line_total=spec["line_total"],
                    batch_no=spec["batch_no"],
                    created_at=utc_now(),
                )
                for spec in specs
            ]
            if inv_lines:
                session.add_all(inv_lines)
                report["lines_inserted"] += len(inv_lines)
                report["rows_created"] += len(inv_lines)
            report["invoices_backfilled"] += 1

        report["succeeded"] += 1
        log(f"Invoice {vch_no} ({inv_id}) backfilled ({len(specs)} lines; previous={len(existing_rows)}, dry_run={dry_run}).")

    report["parity_verified"] = (
        report["quarantined"] == 0
        and len(report["failures"]) == 0
        and (not dry_run or report["invoices_requiring_backfill"] == 0)
    )
    log(
        f"Backfill summary: examined={report['invoices_examined']}, "
        f"requiring_backfill={report['invoices_requiring_backfill']}, "
        f"backfilled={report['invoices_backfilled']}, "
        f"already_complete={report['invoices_already_complete']}, "
        f"rows_created={report['rows_created']}, "
        f"quarantined={report['quarantined']}."
    )
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Backfill sales_invoice_items from items_json")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and validate without committing")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    print(f"=== Sales Invoice Items Backfill (dry_run={args.dry_run}) ===")

    with traditional_db_manager.session_scope() as sess:
        res = backfill_sales_invoice_items(sess, dry_run=args.dry_run)
        print(
            f"Total: {res['total_invoices']}, Complete: {res['invoices_already_complete']}, "
            f"Requiring: {res['invoices_requiring_backfill']}, Backfilled: {res['invoices_backfilled']}, "
            f"Quarantined: {res['quarantined']}, Lines: {res['lines_inserted']}"
        )
        if res["exceptions"]:
            print(f"Exceptions ({len(res['exceptions'])}):")
            for exc in res["exceptions"]:
                print(f"  - [{exc['reason']}] Inv {exc['voucher_number']}: {exc['details']}")
        if res["discrepancies"]:
            print(f"Discrepancies ({len(res['discrepancies'])}):")
            for d in res["discrepancies"]:
                print(f"  - Inv {d['voucher_number']}: subtotal={d['subtotal']}, lines={d['lines_total_sum']}, var={d['variance']}")
