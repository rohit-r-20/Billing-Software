"""
Indian GST Tax Calculation Engine for Anti Matrix Billing.
Handles Intra-state (CGST + SGST), Inter-state (IGST), Tax-inclusive, Tax-exclusive,
and round-off calculations with decimal safety.
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from typing import Dict, Any, List, Optional, Union

MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")
RUPEE_QUANT = Decimal("1")


def to_decimal(val: Union[Decimal, float, int, str, None], default: str = "0") -> Decimal:
    """Safely coerces a numeric/string value into a Decimal without intermediate float precision loss."""
    if val is None:
        return Decimal(default)
    if isinstance(val, Decimal):
        return val
    try:
        cleaned = str(val).strip()
        if cleaned == "":
            return Decimal(default)
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return Decimal(default)


def round_money(val: Union[Decimal, float, int, str, None]) -> Decimal:
    """Rounds a monetary value to 2 decimal places using Indian GST commercial ROUND_HALF_UP."""
    return to_decimal(val).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def round_qty(val: Union[Decimal, float, int, str, None]) -> Decimal:
    """Rounds a quantity to 3 decimal places using ROUND_HALF_UP (e.g. 0.250 kg)."""
    return to_decimal(val).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def round_rupee(val: Union[Decimal, float, int, str, None]) -> Decimal:
    """Rounds a monetary amount to nearest whole rupee using ROUND_HALF_UP."""
    return to_decimal(val).quantize(RUPEE_QUANT, rounding=ROUND_HALF_UP)


class TaxService:
    @staticmethod
    def is_interstate(company_state: str, customer_state: Optional[str] = None, sale_type: Optional[str] = None) -> bool:
        """Determine if transaction is inter-state (IGST) or intra-state (CGST+SGST)."""
        if sale_type and sale_type.startswith("I/"):
            return True
        if not customer_state:
            return False
        c_state = (company_state or "Tamilnadu").strip().lower()
        cust_state = customer_state.strip().lower()
        if cust_state in ("", "cash", "local"):
            return False
        return c_state != cust_state

    @classmethod
    def calculate_line_item(
        cls,
        price: Union[Decimal, float, int, str],
        qty: Union[Decimal, float, int, str],
        tax_rate: Union[Decimal, float, int, str],
        discount_percent: Union[Decimal, float, int, str] = 0.0,
        is_tax_inclusive: bool = False,
        is_interstate: bool = False
    ) -> Dict[str, Any]:
        """
        Calculates line item taxable value, tax split, and final line total.
        All intermediate monetary amounts are quantized to 0.01 using ROUND_HALF_UP.
        """
        d_price = to_decimal(price)
        d_qty = to_decimal(qty)
        d_tax_rate = to_decimal(tax_rate)
        d_disc_pct = to_decimal(discount_percent)

        gross_price = d_price * d_qty
        discount_amount = round_money(gross_price * (d_disc_pct / Decimal("100")))
        net_after_discount = gross_price - discount_amount

        if is_tax_inclusive and d_tax_rate > 0:
            # Net amount already includes tax
            # Taxable = Net / (1 + Rate / 100)
            taxable_amount = round_money(net_after_discount / (Decimal("1") + (d_tax_rate / Decimal("100"))))
            tax_amount = round_money(net_after_discount - taxable_amount)
            line_total = round_money(net_after_discount)
        else:
            taxable_amount = round_money(net_after_discount)
            tax_amount = round_money(taxable_amount * (d_tax_rate / Decimal("100")))
            line_total = round_money(taxable_amount + tax_amount)

        if is_interstate:
            cgst_rate = Decimal("0.00")
            cgst_amount = Decimal("0.00")
            sgst_rate = Decimal("0.00")
            sgst_amount = Decimal("0.00")
            igst_rate = d_tax_rate
            igst_amount = tax_amount
        else:
            half_rate = d_tax_rate / Decimal("2")
            cgst_rate = half_rate
            cgst_amount = round_money(tax_amount / Decimal("2"))
            sgst_rate = half_rate
            sgst_amount = round_money(tax_amount - cgst_amount)  # Avoid penny discrepancy
            igst_rate = Decimal("0.00")
            igst_amount = Decimal("0.00")

        return {
            "price": float(d_price),
            "qty": float(d_qty),
            "tax_rate": float(d_tax_rate),
            "discount_amount": float(discount_amount),
            "taxable_amount": float(taxable_amount),
            "tax_amount": float(tax_amount),
            "cgst_rate": float(cgst_rate),
            "cgst_amount": float(cgst_amount),
            "sgst_rate": float(sgst_rate),
            "sgst_amount": float(sgst_amount),
            "igst_rate": float(igst_rate),
            "igst_amount": float(igst_amount),
            "line_total": float(line_total)
        }

    @classmethod
    def calculate_voucher_totals(
        cls,
        items: List[Dict[str, Any]],
        company_state: str = "Tamilnadu",
        customer_state: Optional[str] = None,
        sale_type: Optional[str] = None,
        auto_round: bool = True
    ) -> Dict[str, Any]:
        """
        Calculates voucher subtotal, aggregate taxes, round-off, and grand total.
        """
        is_inter = cls.is_interstate(company_state, customer_state, sale_type)

        subtotal = Decimal("0.00")
        taxable_total = Decimal("0.00")
        cgst_total = Decimal("0.00")
        sgst_total = Decimal("0.00")
        igst_total = Decimal("0.00")
        discount_total = Decimal("0.00")

        calculated_items = []
        for it in items:
            p = to_decimal(it.get("price"), "0")
            q = to_decimal(it.get("qty"), "0")
            rate = to_decimal(it.get("tax_rate") if it.get("tax_rate") is not None else "18.0")
            disc = to_decimal(it.get("discount_percent") if it.get("discount_percent") is not None else it.get("discount_pct"), "0")
            inc = bool(it.get("is_tax_inclusive", False))

            calc = cls.calculate_line_item(
                price=p,
                qty=q,
                tax_rate=rate,
                discount_percent=disc,
                is_tax_inclusive=inc,
                is_interstate=is_inter
            )
            # Copy original item metadata and attach calculated numbers
            item_record = {**it, **calc}
            calculated_items.append(item_record)

            subtotal += p * q
            taxable_total += to_decimal(calc["taxable_amount"])
            cgst_total += to_decimal(calc["cgst_amount"])
            sgst_total += to_decimal(calc["sgst_amount"])
            igst_total += to_decimal(calc["igst_amount"])
            discount_total += to_decimal(calc["discount_amount"])

        total_tax = round_money(cgst_total + sgst_total + igst_total)
        raw_grand_total = round_money(taxable_total + total_tax)

        if auto_round:
            rounded_total = round_rupee(raw_grand_total)
            round_off = round_money(rounded_total - raw_grand_total)
        else:
            rounded_total = raw_grand_total
            round_off = Decimal("0.00")

        return {
            "items": calculated_items,
            "subtotal": float(round_money(subtotal)),
            "discount_total": float(round_money(discount_total)),
            "taxable_amount": float(round_money(taxable_total)),
            "cgst_amount": float(round_money(cgst_total)),
            "sgst_amount": float(round_money(sgst_total)),
            "igst_amount": float(round_money(igst_total)),
            "total_tax": float(total_tax),
            "round_off": float(round_off),
            "grand_total": float(round_money(rounded_total)),
            "is_interstate": is_inter
        }


tax_service = TaxService()

