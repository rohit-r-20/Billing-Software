"""
Reporting and Analytics Service for Anti Matrix Billing ERP.
Produces Daily Sales, Payment Method breakdowns, GST GSTR-1 summaries,
Stock Movement registers, and Gross Profit estimates based on cost prices.
"""
from datetime import datetime
from typing import Dict, Any, List, Optional
from decimal import Decimal
from db.database import db_manager, DatabaseManager
from services.tax_service import to_decimal, round_money
from core.logging_config import logger


def normalize_to_iso_date(date_val: Any) -> Optional[str]:
    """
    Canonicalize mixed date strings (YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, ISO timestamps)
    to ISO YYYY-MM-DD for reliable filtering and sorting.
    """
    if not date_val:
        return None
    raw = str(date_val).strip()
    if not raw:
        return None
    candidate = raw.split("T")[0].split(" ")[0].strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(candidate, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


class ReportingService:
    def __init__(self, db: Optional[DatabaseManager] = None):
        self.db = db or db_manager

    def get_daily_sales_report(
        self,
        company_id: str,
        limit: int = 30,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Aggregates sales by canonical date (YYYY-MM-DD): total bills, taxable, tax, and revenue."""
        iso_from = normalize_to_iso_date(from_date) if from_date else None
        iso_to = normalize_to_iso_date(to_date) if to_date else None

        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT vch_date,
                       subtotal,
                       (COALESCE(cgst_amount, 0) + COALESCE(sgst_amount, 0) + COALESCE(igst_amount, 0)) as tax_val,
                       grand_total
                FROM sales_vouchers
                WHERE company_id = ? AND is_cancelled = 0;
            """, (company_id,))
            rows = cursor.fetchall()

        buckets: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            canon = normalize_to_iso_date(r["vch_date"]) or str(r["vch_date"] or "").strip()
            if not canon:
                continue
            if iso_from and canon < iso_from:
                continue
            if iso_to and canon > iso_to:
                continue

            entry = buckets.get(canon)
            if not entry:
                entry = {
                    "date": canon,
                    "total_bills": 0,
                    "total_taxable": Decimal("0.00"),
                    "total_tax": Decimal("0.00"),
                    "total_revenue": Decimal("0.00"),
                }
                buckets[canon] = entry
            entry["total_bills"] += 1
            entry["total_taxable"] += to_decimal(r["subtotal"], "0")
            entry["total_tax"] += to_decimal(r["tax_val"], "0")
            entry["total_revenue"] += to_decimal(r["grand_total"], "0")

        sorted_dates = sorted(buckets.keys(), reverse=True)[:limit]
        results = []
        for d in sorted_dates:
            b = buckets[d]
            results.append({
                "date": b["date"],
                "total_bills": b["total_bills"],
                "total_taxable": float(round_money(b["total_taxable"])),
                "total_tax": float(round_money(b["total_tax"])),
                "total_revenue": float(round_money(b["total_revenue"])),
            })
        return results

    def get_payment_summary(self, company_id: str) -> List[Dict[str, Any]]:
        """Payment collection breakdown across CASH, UPI, CARD, CREDIT."""
        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT p.method, COUNT(p.id) as count, SUM(p.amount) as total_collected
                FROM payments p
                WHERE p.company_id = ?
                GROUP BY p.method
                ORDER BY total_collected DESC;
            """, (company_id,))
            return [dict(r) for r in cursor.fetchall()]

    def get_gst_summary(self, company_id: str) -> Dict[str, Any]:
        """Aggregate GST totals: Intra-state (CGST+SGST) vs Inter-state (IGST)."""
        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT 
                    SUM(taxable_amount) as total_taxable,
                    SUM(cgst_amount) as total_cgst,
                    SUM(sgst_amount) as total_sgst,
                    SUM(igst_amount) as total_igst,
                    SUM(grand_total) as total_invoiced
                FROM sales_vouchers
                WHERE company_id = ? AND is_cancelled = 0;
            """, (company_id,))
            row = cursor.fetchone()
            if row:
                tot_taxable = round_money(to_decimal(row["total_taxable"], "0"))
                tot_cgst = round_money(to_decimal(row["total_cgst"], "0"))
                tot_sgst = round_money(to_decimal(row["total_sgst"], "0"))
                tot_igst = round_money(to_decimal(row["total_igst"], "0"))
                tot_gst = round_money(tot_cgst + tot_sgst + tot_igst)
                tot_invoiced = round_money(to_decimal(row["total_invoiced"], "0"))
                return {
                    "total_taxable": float(tot_taxable),
                    "total_cgst": float(tot_cgst),
                    "total_sgst": float(tot_sgst),
                    "total_igst": float(tot_igst),
                    "total_gst": float(tot_gst),
                    "total_invoiced": float(tot_invoiced)
                }
            return {"total_taxable": 0.0, "total_cgst": 0.0, "total_sgst": 0.0, "total_igst": 0.0, "total_gst": 0.0, "total_invoiced": 0.0}

    def get_gross_profit_report(self, company_id: str) -> Dict[str, Any]:
        """
        Estimates gross profit by comparing selling price to recorded purchase/cost price.
        Explicitly distinguishes revenue from profit.
        """
        with self.db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT 
                    SUM(vi.amount) as total_sales_val,
                    SUM(vi.qty * COALESCE(i.purc_price, 0.0)) as total_cost_val
                FROM sales_voucher_items vi
                JOIN sales_vouchers v ON v.id = vi.voucher_id
                LEFT JOIN items i ON i.id = vi.item_id
                WHERE v.company_id = ? AND v.is_cancelled = 0;
            """, (company_id,))
            row = cursor.fetchone()
            sales_val = round_money(to_decimal(row["total_sales_val"], "0")) if row else Decimal("0.00")
            cost_val = round_money(to_decimal(row["total_cost_val"], "0")) if row else Decimal("0.00")
            gross_profit = round_money(sales_val - cost_val)
            margin_pct = round_money((gross_profit / sales_val) * Decimal("100")) if sales_val > 0 else Decimal("0.00")

            return {
                "total_sales_revenue": float(sales_val),
                "total_estimated_cost": float(cost_val),
                "estimated_gross_profit": float(gross_profit),
                "margin_percentage": float(margin_pct)
            }


reporting_service = ReportingService()

