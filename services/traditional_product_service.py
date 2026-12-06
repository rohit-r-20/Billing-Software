"""
Traditional Billing Product & Barcode Master Service.
Enforces exact Decimal pricing, nullable MRP invariants, retail barcode checksums,
and concurrency-safe barcode reservation and promotion.
"""

import uuid
import secrets
import re
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import timedelta
from typing import Optional, Dict, Any, List, Tuple
from sqlalchemy import select, and_, or_, delete, func, inspect
from sqlalchemy.orm import joinedload, Session

from db.traditional_database import traditional_db_manager, TraditionalDatabaseManager
from db.traditional_models import (
    Company,
    Branch,
    User,
    Account,
    Item,
    ItemBarcode,
    BarcodeReservation,
    AuditLog,
    VoucherSequence,
    SaleInvoice,
    SaleInvoiceItem,
    SaleReturn,
    SaleReturnItem,
    PurchaseVoucher,
    PurchaseVoucherItem,
    PurchaseReturn,
    PurchaseReturnItem,
    PurchasePriceHistory,
    PaymentAllocation,
    SupplierPayment,
    CreditNoteAllocation,
    CustomerRefund,
    CustomerReceipt,
    ReceiptAllocation,
    InventoryConfiguration,
    StockBalance,
    StockMovement,
    JournalEntry,
    utc_now,
    ensure_utc,
)
from services.voucher_numbering_service import voucher_numbering_service
from services.traditional_inventory_service import TraditionalInventoryService, InsufficientStockError
from services.traditional_accounting_service import TraditionalAccountingService, is_creditor_account_type
from core.logging_config import logger

BARCODE_CHARSET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32 unambiguous characters
COMMITTED_RETURN_STATUSES = ("POSTED",)


def validate_barcode_checksum(barcode: str) -> bool:
    """Validates standard retail barcode checksums (EAN-13, UPC-A, EAN-8)."""
    digits = [int(c) for c in barcode]
    if len(digits) == 13:
        # EAN-13: sum odd digits * 1, even digits * 3 (from right to left, excluding check digit)
        check = digits[-1]
        calc = sum(d * (3 if i % 2 == 1 else 1) for i, d in enumerate(digits[:-1]))
        mod = (10 - (calc % 10)) % 10
        return check == mod
    elif len(digits) == 12:
        # UPC-A: odd positions * 3, even positions * 1
        check = digits[-1]
        calc = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(digits[:-1]))
        mod = (10 - (calc % 10)) % 10
        return check == mod
    elif len(digits) == 8:
        # EAN-8: odd positions * 3, even positions * 1
        check = digits[-1]
        calc = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(digits[:-1]))
        mod = (10 - (calc % 10)) % 10
        return check == mod
    return True


def validate_barcode_format(barcode: str) -> str:
    """Validates supported barcode formats (EAN-13, UPC-A, EAN-8, Code 128 / SKU)."""
    clean = str(barcode or "").strip().upper()
    if not clean:
        raise ValueError("Barcode cannot be empty.")
    if " " in clean:
        raise ValueError("Barcode cannot contain spaces.")

    # Numeric barcodes
    if clean.isdigit():
        if len(clean) in (8, 12, 13):
            if not validate_barcode_checksum(clean):
                raise ValueError(f"Invalid barcode checksum for standard format: {clean}")
            return clean
        elif 3 <= len(clean) <= 50:
            return clean
        else:
            raise ValueError(f"Numeric barcode length ({len(clean)}) must be between 3 and 50 digits.")

    # Alphanumeric barcodes (Code 128 / custom SKU)
    if not re.match(r"^[A-Z0-9_\-\.]{3,50}$", clean):
        raise ValueError("Alphanumeric barcode must contain only letters, numbers, hyphens, and underscores (3-50 chars).")

    return clean


def parse_decimal(val: Any, field_name: str, required: bool = True) -> Optional[Decimal]:
    """Parse exact Decimal value with 2-digit quantization, strictly rejecting float."""
    if val is None or str(val).strip() == "":
        if required:
            raise ValueError(f"'{field_name}' is required.")
        return None

    if isinstance(val, float):
        raise TypeError(f"'{field_name}' cannot be passed as float to prevent precision drift; pass string or Decimal.")

    try:
        d = Decimal(str(val).strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError):
        raise ValueError(f"'{field_name}' must be a valid numeric amount.")

    if d < Decimal("0.00"):
        raise ValueError(f"'{field_name}' cannot be negative.")

    return d


class TraditionalProductError(Exception):
    """Base exception for Traditional Product Service."""
    pass


class RelationalSchemaMissingError(TraditionalProductError):
    """Raised when required relational child table (e.g., sales_invoice_items) is missing from the database."""
    pass


class SalesReturnError(TraditionalProductError):
    """Base exception for sales return operations."""
    pass


class SalesReturnValidationError(SalesReturnError):
    """Raised when return input data fails validation."""
    pass


class ReturnQuantityExceededError(SalesReturnError):
    """Raised when requested return quantity exceeds remaining eligible sold quantity."""
    pass


class InvoiceNotFoundError(SalesReturnError):
    """Raised when referenced invoice is not found."""
    pass


class SalesReturnNotFoundError(SalesReturnError):
    """Raised when referenced sales return document is not found."""
    pass


class SalesInvoiceCancellationError(TraditionalProductError):
    """Raised when invoice cancellation fails validation or eligibility rules."""
    pass


class SalesReturnCancellationError(SalesReturnError):
    """Raised when sales return cancellation fails validation or eligibility rules."""
    pass


class PurchaseError(TraditionalProductError):
    """Base exception for Traditional Purchase operations."""
    pass


class PurchaseValidationError(PurchaseError):
    """Raised when purchase voucher input fails validation."""
    pass


class PurchaseNotFoundError(PurchaseError):
    """Raised when a requested purchase voucher is not found."""
    pass


class DuplicatePurchaseError(PurchaseError):
    """Raised when a duplicate supplier invoice is submitted."""
    pass


class TraditionalProductService:
    COMMITTED_RETURN_STATUSES = COMMITTED_RETURN_STATUSES

    def __init__(
        self,
        db_manager: Optional[TraditionalDatabaseManager] = None,
        inventory_service: Optional[TraditionalInventoryService] = None,
        accounting_service: Optional[TraditionalAccountingService] = None,
        customer_credit_service: Optional[Any] = None,
        payment_service: Optional[Any] = None,
    ):
        self.db = db_manager or traditional_db_manager
        self._inventory_service = inventory_service
        self._accounting_service = accounting_service
        self._customer_credit_service = customer_credit_service
        self._payment_service = payment_service

    @property
    def payment_service(self):
        if self._payment_service is not None:
            return self._payment_service
        from services.traditional_payment_service import TraditionalPaymentService
        self._payment_service = TraditionalPaymentService(
            self.db,
            accounting_service=self.accounting_service,
        )
        return self._payment_service

    @property
    def customer_credit_service(self):
        if self._customer_credit_service is not None:
            return self._customer_credit_service
        from services.traditional_customer_credit_service import TraditionalCustomerCreditService
        self._customer_credit_service = TraditionalCustomerCreditService(
            db_manager=self.db,
            accounting_service=self.accounting_service,
        )
        return self._customer_credit_service

    @property
    def inventory_service(self) -> TraditionalInventoryService:
        if self._inventory_service is not None:
            return self._inventory_service
        if self.db is traditional_db_manager:
            return traditional_inventory_service
        return TraditionalInventoryService(self.db)

    @property
    def accounting_service(self) -> TraditionalAccountingService:
        if self._accounting_service is not None:
            return self._accounting_service
        if self.db is traditional_db_manager:
            return traditional_accounting_service
        return TraditionalAccountingService(self.db)

    def generate_barcode(self, company_id: str, user_id: str) -> str:
        """
        Generates 10 independent random characters prefixed with AM and reserves it
        for 15 minutes in barcode_reservations.
        """
        with self.db.session_scope() as session:
            # 1. Purge expired reservations
            session.execute(
                delete(BarcodeReservation).where(
                    and_(
                        BarcodeReservation.company_id == company_id,
                        BarcodeReservation.expires_at < utc_now(),
                    )
                )
            )

            # 2. Allocation loop with up to 5 attempts
            for _ in range(5):
                random_part = "".join(secrets.choice(BARCODE_CHARSET) for _ in range(10))
                candidate = f"AM{random_part}"

                # Check permanent barcodes
                perm_exists = session.scalar(
                    select(ItemBarcode.id).where(
                        and_(ItemBarcode.company_id == company_id, ItemBarcode.barcode == candidate)
                    )
                )
                if perm_exists:
                    continue

                # Check active reservations
                res_exists = session.scalar(
                    select(BarcodeReservation.id).where(
                        and_(BarcodeReservation.company_id == company_id, BarcodeReservation.barcode == candidate)
                    )
                )
                if res_exists:
                    continue

                # Create reservation
                reservation = BarcodeReservation(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    barcode=candidate,
                    reserved_by=user_id,
                    expires_at=utc_now() + timedelta(minutes=15),
                    created_at=utc_now(),
                )
                session.add(reservation)
                session.flush()
                return candidate

            raise RuntimeError("Unable to allocate unique barcode after 5 attempts. Please retry.")

    @staticmethod
    def _format_product_dict(item: Item, barcodes: List[str]) -> Dict[str, Any]:
        """Canonical dictionary representation for a Traditional product."""
        selling_price_str = str(item.selling_price)
        cogs_str = str(item.cogs_amount) if item.cogs_amount is not None else "0.00"
        mrp_str = str(item.mrp) if item.mrp is not None else None
        min_sales_price_str = str(item.min_sales_price) if item.min_sales_price is not None else None
        tax_rate_str = str(item.tax_rate_percent) if item.tax_rate_percent is not None else "0.00"

        return {
            "id": item.id,
            "sku": item.sku,
            "alias": item.sku,
            "name": item.name,
            "printName": item.print_name or item.name,
            "print_name": item.print_name or item.name,
            "unit": item.unit,
            "category": item.category,
            "item_group": item.category,
            "group": item.category,
            "hsn": item.hsn,
            "taxCategory": item.tax_category,
            "tax_category": item.tax_category,
            "taxRatePercent": tax_rate_str,
            "tax_rate_percent": tax_rate_str,
            "tax_rate": tax_rate_str,
            # Database selling price (exact Decimal representation)
            "sellingPrice": selling_price_str,
            "selling_price": selling_price_str,
            "salesPrice": selling_price_str,
            "sales_price": selling_price_str,
            # COGS / Purchase Cost (strictly separated from selling price)
            "cogsAmount": cogs_str,
            "cogs_amount": cogs_str,
            "purc_price": cogs_str,
            "mrp": mrp_str,
            "minSalesPrice": min_sales_price_str,
            "min_sales_price": min_sales_price_str,
            "barcodes": list(barcodes),
            "primary_barcode": barcodes[0] if barcodes else item.sku,
            "barcode": barcodes[0] if barcodes else item.sku,
            "isActive": item.is_active,
            "is_active": item.is_active,
        }

    def list_products(
        self,
        company_id: str,
        search_term: Optional[str] = None,
        category: Optional[str] = None,
        active_only: bool = True,
    ) -> List[Dict[str, Any]]:
        """List products with barcodes and exact pricing."""
        with self.db.read_session_scope() as session:
            query = select(Item).where(Item.company_id == company_id)

            if active_only:
                query = query.where(Item.is_active == True)

            if category and category.strip():
                query = query.where(Item.category == category.strip())

            if search_term and search_term.strip():
                st = f"%{search_term.strip()}%"
                barcode_item_ids = select(ItemBarcode.item_id).where(
                    and_(
                        ItemBarcode.company_id == company_id,
                        ItemBarcode.barcode.ilike(st),
                    )
                )
                query = query.where(
                    or_(
                        Item.sku.ilike(st),
                        Item.name.ilike(st),
                        Item.print_name.ilike(st),
                        Item.id.in_(barcode_item_ids),
                    )
                )

            query = query.order_by(Item.name.asc())
            items = session.scalars(query).all()

            # Batch load barcodes
            item_ids = [i.id for i in items]
            barcodes_map: Dict[str, List[str]] = {i_id: [] for i_id in item_ids}
            if item_ids:
                bc_rows = session.scalars(
                    select(ItemBarcode).where(
                        and_(
                            ItemBarcode.company_id == company_id,
                            ItemBarcode.item_id.in_(item_ids),
                        )
                    )
                ).all()
                for b in bc_rows:
                    barcodes_map[b.item_id].append(b.barcode)

            return [self._format_product_dict(item, barcodes_map.get(item.id, [])) for item in items]

    def get_product(self, company_id: str, product_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve single product with all barcodes."""
        with self.db.read_session_scope() as session:
            item = session.scalar(
                select(Item).where(and_(Item.company_id == company_id, Item.id == product_id))
            )
            if not item:
                return None

            barcodes = session.scalars(
                select(ItemBarcode.barcode).where(
                    and_(ItemBarcode.company_id == company_id, ItemBarcode.item_id == product_id)
                )
            ).all()

            return self._format_product_dict(item, list(barcodes))

    def save_product(
        self,
        company_id: str,
        user_id: str,
        data: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Create or update a product with exact Decimal pricing, nullable MRP invariants,
        and atomic barcode promotion with strict ownership enforcement.
        """
        # Resolve SKU: accept explicit sku, or fall back to alias/barcode if using unified field
        raw_sku = data.get("sku")
        if raw_sku is None or str(raw_sku).strip() == "":
            raw_sku = data.get("alias") or data.get("barcode")
        sku = str(raw_sku or "").strip().upper()
        name = str(data.get("name") or "").strip()
        if not sku:
            raise ValueError("Product SKU is required.")
        if not name:
            raise ValueError("Product Name is required.")

        print_name = str(data.get("printName") or data.get("print_name") or name).strip()
        unit = str(data.get("unit") or "Pcs.").strip()
        category = str(data.get("category") or data.get("group") or data.get("item_group") or "").strip() or None
        hsn = str(data.get("hsn") or "").strip().upper() or None
        tax_category = str(data.get("taxCategory") or data.get("tax_category") or "GST 18%").strip()

        # Parse monetary values
        selling_price = parse_decimal(data.get("sellingPrice") or data.get("sales_price") or data.get("selling_price"), "Selling Price", required=True)
        cogs_amount = parse_decimal(data.get("cogsAmount") or data.get("cogs_amount") or data.get("purc_price") or "0.00", "COGS Amount", required=False) or Decimal("0.00")
        mrp = parse_decimal(data.get("mrp"), "MRP", required=False)
        min_sales_price = parse_decimal(data.get("minSalesPrice") or data.get("min_sales_price"), "Minimum Sales Price", required=False)

        # Enforce Pricing Invariants
        if mrp is not None and mrp < selling_price:
            raise ValueError(f"Selling price ({selling_price}) cannot exceed MRP ({mrp}).")

        if min_sales_price is not None and min_sales_price > selling_price:
            raise ValueError(f"Minimum sales price ({min_sales_price}) cannot exceed selling price ({selling_price}).")

        tax_rate = parse_decimal(data.get("taxRatePercent") or data.get("tax_rate_percent") or "0.00", "Tax Rate Percent", required=False) or Decimal("0.00")

        product_id = data.get("id")
        barcode_raw = data.get("barcode")
        if barcode_raw is None or str(barcode_raw).strip() == "":
            if data.get("alias"):
                barcode_raw = data.get("alias")
            elif isinstance(data.get("barcodes"), list) and data.get("barcodes"):
                barcode_raw = data.get("barcodes")[0]
        barcode = validate_barcode_format(barcode_raw) if barcode_raw else None

        with self.db.session_scope() as session:
            # 1. Fetch or create Item
            if product_id:
                item = session.scalar(
                    select(Item).where(and_(Item.company_id == company_id, Item.id == product_id))
                )
                if not item:
                    raise ValueError(f"Product '{product_id}' not found.")

                # Check SKU duplicate on other items
                sku_conflict = session.scalar(
                    select(Item.id).where(
                        and_(Item.company_id == company_id, Item.sku == sku, Item.id != product_id)
                    )
                )
                if sku_conflict:
                    raise ValueError(f"Product SKU '{sku}' is already assigned to another item.")
            else:
                sku_conflict = session.scalar(
                    select(Item.id).where(and_(Item.company_id == company_id, Item.sku == sku))
                )
                if sku_conflict:
                    raise ValueError(f"Product SKU '{sku}' already exists.")

                item = Item(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    sku=sku,
                    is_active=True,
                    created_at=utc_now(),
                )
                session.add(item)

            # Update item attributes
            item.sku = sku
            item.name = name
            item.print_name = print_name
            item.unit = unit
            item.category = category
            item.hsn = hsn
            item.tax_category = tax_category
            item.tax_rate_percent = tax_rate
            item.selling_price = selling_price
            item.cogs_amount = cogs_amount
            item.mrp = mrp
            item.min_sales_price = min_sales_price
            item.updated_at = utc_now()
            session.flush()

            # 2. Handle Barcode Registration & Reservation Promotion
            if barcode:
                # Check if already permanently assigned to another item
                existing_bc = session.scalar(
                    select(ItemBarcode).where(
                        and_(
                            ItemBarcode.company_id == company_id,
                            ItemBarcode.barcode == barcode,
                            ItemBarcode.item_id != item.id,
                        )
                    )
                )
                if existing_bc:
                    raise ValueError(f"Barcode '{barcode}' is already assigned to another item in this company.")

                # Check reservation status
                reservation = session.scalar(
                    select(BarcodeReservation).where(
                        and_(
                            BarcodeReservation.company_id == company_id,
                            BarcodeReservation.barcode == barcode,
                        )
                    )
                )

                if reservation:
                    # Barcode was reserved: verify ownership and freshness
                    if reservation.reserved_by != user_id:
                        raise PermissionError(
                            f"Access Denied: Barcode '{barcode}' is actively reserved by another user."
                        )
                    if ensure_utc(reservation.expires_at) < utc_now():
                        raise ValueError(f"Barcode reservation '{barcode}' has expired. Please allocate a new barcode.")

                    # Delete reservation with all 3 conditions: company_id, barcode, reserved_by
                    del_stmt = delete(BarcodeReservation).where(
                        and_(
                            BarcodeReservation.company_id == company_id,
                            BarcodeReservation.barcode == barcode,
                            BarcodeReservation.reserved_by == user_id,
                        )
                    )
                    res_del = session.execute(del_stmt)
                    if res_del.rowcount != 1:
                        session.rollback()
                        raise PermissionError("Barcode promotion failed: Reservation ownership could not be verified.")

                # Check if this item already has this barcode
                has_this_bc = session.scalar(
                    select(ItemBarcode.id).where(
                        and_(
                            ItemBarcode.company_id == company_id,
                            ItemBarcode.item_id == item.id,
                            ItemBarcode.barcode == barcode,
                        )
                    )
                )
                if not has_this_bc:
                    new_item_bc = ItemBarcode(
                        id=str(uuid.uuid4()),
                        company_id=company_id,
                        item_id=item.id,
                        barcode=barcode,
                    )
                    session.add(new_item_bc)
                    session.flush()

            # Handle extra alternate barcodes if passed
            extra_barcodes = []
            if isinstance(data.get("alternate_barcodes"), list):
                extra_barcodes.extend(data.get("alternate_barcodes"))
            elif isinstance(data.get("barcodes"), list):
                extra_barcodes.extend(data.get("barcodes"))

            for alt_raw in set(extra_barcodes):
                alt_clean = validate_barcode_format(alt_raw) if alt_raw else None
                if alt_clean and alt_clean != barcode:
                    alt_conflict = session.scalar(
                        select(ItemBarcode.id).where(
                            and_(
                                ItemBarcode.company_id == company_id,
                                ItemBarcode.barcode == alt_clean,
                                ItemBarcode.item_id != item.id,
                            )
                        )
                    )
                    if alt_conflict:
                        raise ValueError(f"Barcode '{alt_clean}' is already assigned to another item in this company.")

                    has_alt = session.scalar(
                        select(ItemBarcode.id).where(
                            and_(
                                ItemBarcode.company_id == company_id,
                                ItemBarcode.item_id == item.id,
                                ItemBarcode.barcode == alt_clean,
                            )
                        )
                    )
                    if not has_alt:
                        session.add(
                            ItemBarcode(
                                id=str(uuid.uuid4()),
                                company_id=company_id,
                                item_id=item.id,
                                barcode=alt_clean,
                            )
                        )
                        session.flush()

            all_barcodes = session.scalars(
                select(ItemBarcode.barcode).where(
                    and_(ItemBarcode.company_id == company_id, ItemBarcode.item_id == item.id)
                )
            ).all()

            return {
                "id": item.id,
                "sku": item.sku,
                "name": item.name,
                "printName": item.print_name,
                "unit": item.unit,
                "category": item.category,
                "hsn": item.hsn,
                "taxCategory": item.tax_category,
                "taxRatePercent": str(item.tax_rate_percent),
                "sellingPrice": str(item.selling_price),
                "cogsAmount": str(item.cogs_amount),
                "mrp": str(item.mrp) if item.mrp is not None else None,
                "minSalesPrice": str(item.min_sales_price) if item.min_sales_price is not None else None,
                "barcode": barcode or (all_barcodes[0] if all_barcodes else None),
                "barcodes": list(all_barcodes),
                "isActive": item.is_active,
            }

    def set_product_active(self, company_id: str, product_id: str, is_active: bool) -> bool:
        """Toggle product active status."""
        with self.db.session_scope() as session:
            item = session.scalar(
                select(Item).where(and_(Item.company_id == company_id, Item.id == product_id))
            )
            if not item:
                raise ValueError(f"Product '{product_id}' not found.")
            item.is_active = bool(is_active)
            item.updated_at = utc_now()
        return True

    def add_barcode(self, company_id: str, product_id: str, barcode: str) -> Dict[str, Any]:
        """Attach an additional / alternate barcode to an existing product."""
        clean_bc = validate_barcode_format(barcode)
        with self.db.session_scope() as session:
            item = session.scalar(
                select(Item).where(and_(Item.company_id == company_id, Item.id == product_id))
            )
            if not item:
                raise ValueError(f"Product '{product_id}' not found.")

            conflict = session.scalar(
                select(ItemBarcode.id).where(
                    and_(
                        ItemBarcode.company_id == company_id,
                        ItemBarcode.barcode == clean_bc,
                        ItemBarcode.item_id != product_id,
                    )
                )
            )
            if conflict:
                raise ValueError(f"Barcode '{clean_bc}' is already assigned to another item in this company.")

            existing = session.scalar(
                select(ItemBarcode).where(
                    and_(
                        ItemBarcode.company_id == company_id,
                        ItemBarcode.item_id == product_id,
                        ItemBarcode.barcode == clean_bc,
                    )
                )
            )
            if not existing:
                session.add(
                    ItemBarcode(
                        id=str(uuid.uuid4()),
                        company_id=company_id,
                        item_id=product_id,
                        barcode=clean_bc,
                    )
                )
        return self.get_product(company_id, product_id)

    def lookup_product(self, company_id: str, query: str) -> Optional[Dict[str, Any]]:
        """
        Unified product lookup for Traditional Billing.
        Searches in strict precedence:
        1. Exact Barcode match in item_barcodes (primary or alternate barcode)
        2. Exact SKU match in items
        3. Exact Name match in items (case-insensitive)
        4. Name prefix match in items (case-insensitive)
        """
        clean_q = str(query or "").strip().upper()
        if not clean_q:
            return None

        with self.db.read_session_scope() as session:
            # 1. Barcode match in item_barcodes
            bc_row = session.scalar(
                select(ItemBarcode).where(
                    and_(ItemBarcode.company_id == company_id, ItemBarcode.barcode == clean_q)
                )
            )
            item = None
            if bc_row:
                item = session.scalar(
                    select(Item).where(and_(Item.company_id == company_id, Item.id == bc_row.item_id))
                )

            # 2. Exact SKU match
            if not item:
                item = session.scalar(
                    select(Item).where(
                        and_(Item.company_id == company_id, Item.sku == clean_q)
                    )
                )

            # 3. Exact Name match (case-insensitive)
            if not item:
                item = session.scalar(
                    select(Item).where(
                        and_(Item.company_id == company_id, Item.name.ilike(clean_q))
                    )
                )

            # 4. Name prefix match
            if not item:
                item = session.scalar(
                    select(Item).where(
                        and_(Item.company_id == company_id, Item.name.ilike(f"{clean_q}%"))
                    ).order_by(Item.name.asc())
                )

            if not item:
                return None

            if not item.is_active:
                raise ValueError(f"Product '{item.name}' is inactive and cannot be billed.")

            barcodes = session.scalars(
                select(ItemBarcode.barcode).where(
                    and_(ItemBarcode.company_id == company_id, ItemBarcode.item_id == item.id)
                )
            ).all()

            return self._format_product_dict(item, list(barcodes))

    def find_product_by_barcode(self, company_id: str, barcode: str) -> Optional[Dict[str, Any]]:
        """Unified barcode / SKU / name lookup for Traditional Billing."""
        return self.lookup_product(company_id, barcode)

    def validate_invoice_items(
        self,
        company_id: str,
        items: List[Dict[str, Any]],
        strict_price: bool = True,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """
        Validates invoice items against the Traditional database:
        - Confirms product exists and belongs to the authenticated company.
        - Rejects inactive products.
        - Enforces that supplied price matches database selling_price (unless explicitly overridden).
        - Computes line amounts using exact Decimal arithmetic.
        """
        if not items:
            raise ValueError("Invoice must contain at least one line item.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            validated_items = []
            for idx, raw_it in enumerate(items, start=1):
                item_id = raw_it.get("item_id") or raw_it.get("id")
                name = str(raw_it.get("name") or raw_it.get("item_name") or "").strip()
                sku = str(raw_it.get("sku") or "").strip()

                item_record = None
                if item_id:
                    item_record = sess.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.id == item_id))
                    )
                if not item_record and sku:
                    item_record = sess.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.sku == sku.upper()))
                    )
                if not item_record and name:
                    item_record = sess.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.name.ilike(name)))
                    )

                if not item_record:
                    raise ValueError(f"Line {idx}: Product '{name or sku or item_id}' does not exist or not found in company catalogue.")

                if not item_record.is_active:
                    raise ValueError(f"Line {idx}: Product '{item_record.name}' is inactive and cannot be billed.")

                # Determine and validate unit selling price
                db_price = item_record.selling_price
                supplied_price_raw = (
                    raw_it.get("price")
                    if raw_it.get("price") is not None
                    else raw_it.get("sellingPrice")
                    if raw_it.get("sellingPrice") is not None
                    else raw_it.get("rate")
                )
                if supplied_price_raw is not None:
                    supplied_dec = parse_decimal(supplied_price_raw, f"Line {idx} Price", required=True)
                    if strict_price and supplied_dec != db_price:
                        raise ValueError(
                            f"Manipulated price detected for product '{item_record.name}': backend price is ₹{db_price}, received ₹{supplied_dec}."
                        )
                    unit_price = supplied_dec
                else:
                    unit_price = db_price

                # Quantity calculation
                qty_raw = raw_it.get("qty") if raw_it.get("qty") is not None else raw_it.get("quantity", 1)
                try:
                    qty = Decimal(str(qty_raw))
                    if qty <= 0:
                        raise ValueError()
                except Exception:
                    raise ValueError(f"Line {idx}: Invalid quantity '{qty_raw}'. Must be greater than 0.")

                # Discount calculation
                disc_pct_raw = raw_it.get("discount_percent") or raw_it.get("discountPercent") or 0
                try:
                    disc_pct = Decimal(str(disc_pct_raw))
                except Exception:
                    disc_pct = Decimal("0.00")

                gross_amount = (qty * unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                raw_disc_amt = raw_it.get("discount_amount") or raw_it.get("discountAmount")
                if raw_disc_amt is not None and str(raw_disc_amt).strip() != "":
                    try:
                        disc_amount = Decimal(str(raw_disc_amt)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        if gross_amount > Decimal("0.00") and disc_pct == Decimal("0.00"):
                            disc_pct = ((disc_amount / gross_amount) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    except Exception:
                        disc_amount = Decimal("0.00")
                else:
                    disc_amount = (gross_amount * (disc_pct / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                line_amount = (gross_amount - disc_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                primary_barcode = None
                if getattr(item_record, "barcodes", None) and len(item_record.barcodes) > 0:
                    primary_barcode = item_record.barcodes[0].barcode
                barcode_val = str(raw_it.get("barcode") or primary_barcode or "").strip() or None
                batch_val = str(raw_it.get("batch_no") or "").strip() or None

                is_service = bool(
                    raw_it.get("is_service")
                    or raw_it.get("is_non_stock")
                    or (item_record.category and str(item_record.category).lower() in ("service", "services", "non-stock", "non_stock"))
                    or (item_record.tax_category and str(item_record.tax_category).lower() in ("service", "services"))
                    or (item_record.unit and str(item_record.unit).lower() in ("hours", "hr", "service", "services", "n/a", "na"))
                )

                validated_items.append({
                    "sn": idx,
                    "item_id": item_record.id,
                    "sku": item_record.sku,
                    "name": item_record.name,
                    "unit": item_record.unit,
                    "tax_category": item_record.tax_category or "GST 18%",
                    "tax_rate_percent": str(item_record.tax_rate_percent or Decimal("18.00")),
                    "hsn": str(raw_it.get("hsn") or item_record.hsn or "").strip(),
                    "barcode": barcode_val,
                    "batch_no": batch_val,
                    "is_service": is_service,
                    "is_non_stock": is_service,
                    "selling_price": str(unit_price),
                    "price": str(unit_price),
                    "qty": str(qty),
                    "gross_amount": str(gross_amount),
                    "discount_percent": str(disc_pct),
                    "discount_amount": str(disc_amount),
                    "amount": str(line_amount),
                    "line_total": str(line_amount),
                })

            return validated_items

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def calculate_invoice_totals(
        self,
        items: List[Dict[str, Any]],
        sale_type: str = "L/GST-18%",
    ) -> Dict[str, Any]:
        """
        Calculates subtotal, CGST/SGST/IGST, round-off and grand total
        using exact Decimal arithmetic and approved monetary precision.
        """
        subtotal = sum(Decimal(it["amount"]) for it in items).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        clean_st = str(sale_type or "L/GST-18%").strip()
        clean_st_low = clean_st.lower()
        is_interstate = clean_st.startswith("I/GST")
        tax_rate = Decimal("0.00")
        if any(k in clean_st_low for k in ("exempt", "0%", "non-gst", "non_gst", "nongst", "unregistered")):
            tax_rate = Decimal("0.00")
        elif "28%" in clean_st:
            tax_rate = Decimal("28.00")
        elif "18%" in clean_st:
            tax_rate = Decimal("18.00")
        elif "12%" in clean_st:
            tax_rate = Decimal("12.00")
        elif "5%" in clean_st:
            tax_rate = Decimal("5.00")
        else:
            tax_rate = Decimal("18.00")

        cgst = Decimal("0.00")
        sgst = Decimal("0.00")
        igst = Decimal("0.00")

        if tax_rate > 0:
            total_tax = (subtotal * (tax_rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if is_interstate:
                igst = total_tax
            else:
                cgst = (total_tax / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                sgst = (total_tax - cgst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        raw_total = subtotal + cgst + sgst + igst
        # Integer rounding to nearest rupee as in retail standard
        grand_total = raw_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        round_off = (grand_total - raw_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        return {
            "subtotal": str(subtotal),
            "taxable_amount": str(subtotal),
            "sale_type": clean_st,
            "tax_rate_percent": str(tax_rate),
            "is_interstate": is_interstate,
            "cgst_amount": str(cgst),
            "sgst_amount": str(sgst),
            "igst_amount": str(igst),
            "total_tax_amount": str(cgst + sgst + igst),
            "round_off_amount": str(round_off),
            "grand_total": str(grand_total),
        }

    @staticmethod
    def derive_financial_year(vch_date_str: Optional[str] = None, fallback_fy: Optional[str] = None) -> str:
        """
        Derives Indian Financial Year (Apr 1 - Mar 31) string: e.g. '2026-2027'.
        Parses DD-MM-YYYY or YYYY-MM-DD. If unavailable, falls back to fallback_fy or current UTC date.
        """
        if vch_date_str:
            try:
                parts = str(vch_date_str).strip().split("-")
                if len(parts) == 3:
                    if len(parts[0]) == 4:  # YYYY-MM-DD
                        yr, mo = int(parts[0]), int(parts[1])
                    else:  # DD-MM-YYYY
                        yr, mo = int(parts[2]), int(parts[1])
                    if 1 <= mo <= 12 and 1900 <= yr <= 2100:
                        if mo >= 4:
                            return f"{yr}-{yr+1}"
                        else:
                            return f"{yr-1}-{yr}"
            except Exception:
                pass

        if fallback_fy and len(str(fallback_fy).strip()) >= 4:
            return str(fallback_fy).strip()

        now = utc_now()
        if now.month >= 4:
            return f"{now.year}-{now.year+1}"
        return f"{now.year-1}-{now.year}"

    def _resolve_branch_id(self, session, company_id: str, branch_id: Optional[str] = None) -> str:
        """Resolves active branch ID for tenant or creates default BR01 branch."""
        if branch_id:
            branch = session.scalar(
                select(Branch).where(and_(Branch.company_id == company_id, Branch.id == branch_id))
            )
            if branch:
                return branch.id

        # Query first branch for company
        branch = session.scalar(
            select(Branch).where(Branch.company_id == company_id).order_by(Branch.created_at.asc())
        )
        if branch:
            return branch.id

        # Fallback create default BR01
        new_branch = Branch(
            id=str(uuid.uuid4()),
            company_id=company_id,
            code="BR01",
            name="Main Branch",
            is_active=True,
            created_at=utc_now(),
        )
        session.add(new_branch)
        session.flush()
        return new_branch.id

    @staticmethod
    def _extract_trailing_int(text: Any) -> Optional[int]:
        """Extracts trailing integer from a voucher number string (e.g. '007' -> 7, 'VCH-042' -> 42)."""
        if text is None:
            return None
        s = str(text).strip()
        if not s:
            return None
        if s.isdigit():
            return int(s)
        m = re.search(r"(\d+)$", s)
        if m:
            return int(m.group(1))
        return None

    def _scan_audit_log_max_vch_no(self, session, company_id: str, series: str, financial_year: Optional[str] = None) -> int:
        """Historical reconciliation: scans AuditLog for previously saved sales invoices in company."""
        audit_logs = session.scalars(
            select(AuditLog.payload_json).where(
                and_(
                    AuditLog.company_id == company_id,
                    AuditLog.event_type == "SALES_INVOICE_CREATED",
                )
            )
        ).all()
        max_num = 0
        clean_series = (series or "Main").strip().lower()
        clean_fy = str(financial_year).strip() if financial_year else None
        for p_json in audit_logs:
            if not p_json:
                continue
            try:
                p = json.loads(p_json)
                p_series = str(p.get("series") or "Main").strip().lower()
                if p_series != clean_series:
                    continue
                p_fy = p.get("financial_year")
                if clean_fy and p_fy and str(p_fy).strip() != clean_fy:
                    continue
                v_no = p.get("vch_no") or p.get("voucher_number")
                num = self._extract_trailing_int(v_no)
                if num is not None and num > max_num:
                    max_num = num
            except Exception:
                continue
        return max_num

    def get_next_voucher_number(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        financial_year: Optional[str] = None,
        series: str = "Main",
        vch_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Computes the next available sequential voucher number for the given scope
        without mutating or reserving sequence state (read-only preview).
        Scope: (company_id, branch_id, financial_year, series).
        """
        clean_series = str(series or "Main").strip() or "Main"

        with self.db.read_session_scope() as session:
            # 1. Resolve branch
            resolved_branch_id = self._resolve_branch_id(session, company_id, branch_id)

            # 2. Resolve financial year
            company = session.scalar(select(Company).where(Company.id == company_id))
            company_fy = company.fin_year if company else None
            fy = financial_year or self.derive_financial_year(vch_date, fallback_fy=company_fy)

            # 3. Read sequence record
            seq_row = session.scalar(
                select(VoucherSequence).where(
                    and_(
                        VoucherSequence.company_id == company_id,
                        VoucherSequence.branch_id == resolved_branch_id,
                        VoucherSequence.financial_year == fy,
                        VoucherSequence.series == clean_series,
                    )
                )
            )
            seq_current = seq_row.current_number if seq_row else 0
            prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else ""
            padding = seq_row.padding if seq_row and seq_row.padding else 3

            # 4. Check highest committed invoice in sales_invoices
            max_inv_seq = session.scalar(
                select(func.max(SaleInvoice.sequence_number)).where(
                    and_(
                        SaleInvoice.company_id == company_id,
                        SaleInvoice.branch_id == resolved_branch_id,
                        SaleInvoice.financial_year == fy,
                        SaleInvoice.series == clean_series,
                    )
                )
            ) or 0

            # 5. Check historical audit logs
            max_audit_seq = self._scan_audit_log_max_vch_no(session, company_id, clean_series, financial_year=fy)

            max_committed = max(seq_current, max_inv_seq, max_audit_seq, 0)
            next_num = max_committed + 1

            formatted_no = f"{prefix}{next_num:0{padding}d}"

            return {
                "voucher_number": formatted_no,
                "sequence_number": next_num,
                "series": clean_series,
                "financial_year": fy,
                "branch_id": resolved_branch_id,
                "company_id": company_id,
            }

    def save_sale_invoice(
        self,
        company_id: str,
        user_id: str,
        invoice_data: Dict[str, Any],
        branch_id: Optional[str] = None,
        deduct_stock: Optional[bool] = None,
        post_gl: Optional[bool] = None,
        strict_price: bool = True,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Validates invoice items and prices against Traditional database,
        computes financial totals, atomically allocates the scoped voucher sequence number,
        inserts SaleInvoice and AuditLog records inside a single transaction.
        """
        items_raw = invoice_data.get("items", [])
        validated_items = self.validate_invoice_items(
            company_id, items_raw, strict_price=strict_price, session=session
        )
        sale_type = invoice_data.get("sale_type") or "L/GST-18%"
        totals = self.calculate_invoice_totals(validated_items, sale_type=sale_type)

        vch_date = str(invoice_data.get("vch_date") or utc_now().strftime("%d-%m-%Y")).strip()
        series = str(invoice_data.get("series") or "Main").strip() or "Main"
        raw_idemp = invoice_data.get("idempotency_key")
        clean_idemp = str(raw_idemp).strip() if raw_idemp and str(raw_idemp).strip() else None

        def _execute(session: Session) -> Dict[str, Any]:
            # 0. Check schema prerequisite: sales_invoice_items must exist in target database
            inspector = inspect(session.connection())
            if not inspector.has_table("sales_invoice_items"):
                raise RelationalSchemaMissingError(
                    "Database schema prerequisite missing: Table 'sales_invoice_items' does not exist. "
                    "Please apply migration 011 before saving Traditional Sales invoices."
                )

            # 0b. Idempotency replay protection (company-scoped)
            if clean_idemp:
                cand_logs = session.scalars(
                    select(AuditLog).where(
                        and_(
                            AuditLog.company_id == company_id,
                            AuditLog.event_type == "SALES_INVOICE_CREATED",
                            AuditLog.payload_json.like(f'%"{clean_idemp}"%'),
                        )
                    )
                ).all()
                for clog in cand_logs:
                    try:
                        cpayload = json.loads(clog.payload_json or "{}")
                    except Exception:
                        continue
                    if cpayload.get("idempotency_key") == clean_idemp and clog.entity_id:
                        existing_inv = session.scalar(
                            select(SaleInvoice).where(
                                and_(
                                    SaleInvoice.company_id == company_id,
                                    SaleInvoice.id == clog.entity_id,
                                )
                            )
                        )
                        if existing_inv:
                            replay_payload = dict(cpayload)
                            replay_payload["is_idempotent_replay"] = True
                            return replay_payload

            # 1. Resolve and strictly validate explicit branch belongs to tenant
            explicit_bid = str(branch_id or invoice_data.get("branch_id") or "").strip()
            if explicit_bid:
                explicit_branch = session.scalar(
                    select(Branch).where(
                        and_(Branch.company_id == company_id, Branch.id == explicit_bid)
                    )
                )
                if not explicit_branch:
                    raise ValueError(
                        f"Branch '{explicit_bid}' does not belong to company '{company_id}'."
                    )
                resolved_branch_id = explicit_branch.id
            else:
                resolved_branch_id = self._resolve_branch_id(session, company_id, None)

            # 2. Resolve financial year
            company = session.scalar(select(Company).where(Company.id == company_id))
            if not company:
                raise ValueError(f"Company '{company_id}' not found.")
            company_fy = company.fin_year if company else None
            fy = invoice_data.get("financial_year") or self.derive_financial_year(vch_date, fallback_fy=company_fy)

            # 2b. Validate payment mode, customer/bank accounts, and credit policy prior to sequence allocation
            raw_pm = str(invoice_data.get("payment_method") or invoice_data.get("payment_mode") or "CASH").strip()
            pm_upper = raw_pm.upper() or "CASH"
            if pm_upper not in ("CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE", "CREDIT"):
                raise ValueError(f"Unsupported payment method '{raw_pm}'.")
            is_credit_sale = (pm_upper == "CREDIT") or bool(invoice_data.get("is_credit"))
            is_bank_sale = (not is_credit_sale) and (pm_upper in ("BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"))

            customer_account_id = str(invoice_data.get("account_id") or "").strip() or None
            cust_acc = None
            bank_account_id = None
            override_info = invoice_data.get("credit_override") or {}
            override_audit_needed = False

            if customer_account_id:
                cust_acc = session.scalar(
                    select(Account).where(and_(Account.company_id == company_id, Account.id == customer_account_id))
                )
                if not cust_acc:
                    raise ValueError(f"Customer debtor account '{customer_account_id}' not found in company '{company_id}'.")
                if not cust_acc.is_active:
                    raise ValueError(f"Customer account '{cust_acc.name}' is inactive and cannot be billed.")
                acc_type_up = str(cust_acc.account_type or "").strip().upper()
                if is_credit_sale:
                    if acc_type_up not in ("DEBTOR", "BOTH", "SUNDRY DEBTORS", "CUSTOMER"):
                        raise ValueError(f"Account '{cust_acc.name}' ({cust_acc.account_type}) is not a valid customer (Debtor/Both) account.")
                else:
                    if acc_type_up == "CREDITOR":
                        raise ValueError(f"Supplier account '{cust_acc.name}' cannot be billed on a sales invoice.")
                    if is_bank_sale and acc_type_up == "BANK" and not invoice_data.get("bank_account_id"):
                        bank_account_id = cust_acc.id
                        customer_account_id = None
                        cust_acc = None

            if is_credit_sale:
                if not customer_account_id:
                    raise ValueError("Credit sale requires a customer debtor account_id.")

                # Authoritative credit policy check at transaction boundary
                policy_eval = self.customer_credit_service.evaluate_sale_credit_policy(
                    company_id=company_id,
                    customer_account_id=customer_account_id,
                    proposed_amount=Decimal(totals["grand_total"]),
                    is_credit_sale=True,
                    override_user_id=override_info.get("override_user_id") or user_id,
                    override_reason=override_info.get("override_reason"),
                    session=session,
                )
                if not policy_eval["is_allowed"]:
                    from services.traditional_customer_credit_service import CreditPolicyBreachError
                    raise CreditPolicyBreachError(
                        f"Credit policy violation: {policy_eval['reason']}",
                        policy_result=policy_eval,
                    )
                if policy_eval.get("decision") == "OVERRIDE_APPROVED":
                    override_audit_needed = True

            # Pre-determine GL posting and validate accounting period BEFORE mutating sequences/stock
            explicit_post_gl = invoice_data.get("post_gl")
            if explicit_post_gl is None:
                explicit_post_gl = post_gl
            if explicit_post_gl is False:
                should_post_gl = False
            elif explicit_post_gl is True:
                should_post_gl = True
            else:
                should_post_gl = Decimal(str(totals["grand_total"])) > Decimal("0.00")

            if should_post_gl:
                self.accounting_service.validate_period_is_open(company_id, vch_date, session=session)

            # 3. Concurrency-safe atomic sequence allocation
            seq_query = select(VoucherSequence).where(
                and_(
                    VoucherSequence.company_id == company_id,
                    VoucherSequence.branch_id == resolved_branch_id,
                    VoucherSequence.financial_year == fy,
                    VoucherSequence.series == series,
                )
            )
            if not self.db.is_sqlite:
                seq_query = seq_query.with_for_update()

            seq_row = session.scalar(seq_query)

            max_inv_seq = session.scalar(
                select(func.max(SaleInvoice.sequence_number)).where(
                    and_(
                        SaleInvoice.company_id == company_id,
                        SaleInvoice.branch_id == resolved_branch_id,
                        SaleInvoice.financial_year == fy,
                        SaleInvoice.series == series,
                    )
                )
            ) or 0

            max_audit_seq = self._scan_audit_log_max_vch_no(session, company_id, series, financial_year=fy)
            current_seq = seq_row.current_number if seq_row else 0
            allocated_seq = max(current_seq, max_inv_seq, max_audit_seq, 0) + 1
            padding = seq_row.padding if seq_row and seq_row.padding else 3
            prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else ""
            vch_no = f"{prefix}{allocated_seq:0{padding}d}"

            if not seq_row:
                seq_row = VoucherSequence(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    branch_id=resolved_branch_id,
                    financial_year=fy,
                    series=series,
                    current_number=allocated_seq,
                    prefix=prefix,
                    padding=padding,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                session.add(seq_row)
            else:
                seq_row.current_number = allocated_seq
                seq_row.updated_at = utc_now()

            session.flush()

            # 4. Insert SaleInvoice
            invoice_id = str(uuid.uuid4())
            voucher_id = str(uuid.uuid4())
            party_name = str(invoice_data.get("party_name") or "").strip() or (cust_acc.name if cust_acc else "CASH")

            explicit_status = invoice_data.get("status")
            if explicit_status:
                inv_status = str(explicit_status).strip().upper()
            elif is_credit_sale:
                inv_status = "UNPAID"
            else:
                inv_status = "PAID"

            # Record credit override audit event if supervisor override was approved
            if override_audit_needed:
                self.customer_credit_service.record_credit_override(
                    company_id=company_id,
                    user_id=override_info.get("override_user_id") or user_id,
                    customer_account_id=customer_account_id,
                    voucher_number=vch_no,
                    proposed_amount=Decimal(totals["grand_total"]),
                    reason=override_info.get("override_reason") or "Authorized supervisor override",
                    session=session,
                )

            # Resolve Cash or Bank GL debit account cleanly without overwriting customer account_id
            settlement_gl_account_id = None
            if not is_credit_sale:
                explicit_pay_acc = invoice_data.get("bank_account_id") or invoice_data.get("payment_account_id")
                if explicit_pay_acc:
                    p_acc = session.scalar(
                        select(Account).where(and_(Account.company_id == company_id, Account.id == str(explicit_pay_acc).strip()))
                    )
                    if not p_acc:
                        raise ValueError(f"Payment/Bank account '{explicit_pay_acc}' not found in company '{company_id}'.")
                    settlement_gl_account_id = p_acc.id
                elif bank_account_id:
                    settlement_gl_account_id = bank_account_id
                else:
                    self.accounting_service.ensure_standard_accounts(company_id, session=session)
                    if is_bank_sale:
                        settlement_gl_account_id = self.accounting_service.ensure_default_bank_account(
                            company_id, session=session
                        )
                    else:
                        std_acc = session.scalar(
                            select(Account).where(and_(Account.company_id == company_id, Account.code == "CASH"))
                        )
                        settlement_gl_account_id = std_acc.id if std_acc else None

            resolved_account_id = customer_account_id or settlement_gl_account_id

            valid_user_id = None
            if user_id:
                user_exists = session.scalar(
                    select(User.id).where(and_(User.company_id == company_id, User.id == user_id))
                )
                if user_exists:
                    valid_user_id = user_id

            sale_inv = SaleInvoice(
                id=invoice_id,
                voucher_id=voucher_id,
                company_id=company_id,
                branch_id=resolved_branch_id,
                user_id=valid_user_id,
                financial_year=fy,
                series=series,
                sequence_number=allocated_seq,
                voucher_number=vch_no,
                vch_date=vch_date,
                party_name=party_name,
                account_id=resolved_account_id,
                customer_category=invoice_data.get("customer_category") or "Direct Customer",
                sale_type=totals["sale_type"],
                payment_method=raw_pm,
                payment_mode=raw_pm,
                status=inv_status,
                narration=invoice_data.get("narration") or "",
                subtotal=Decimal(totals["subtotal"]),
                taxable_amount=Decimal(totals["taxable_amount"]),
                cgst_amount=Decimal(totals["cgst_amount"]),
                sgst_amount=Decimal(totals["sgst_amount"]),
                igst_amount=Decimal(totals["igst_amount"]),
                round_off_amount=Decimal(totals["round_off_amount"]),
                grand_total=Decimal(totals["grand_total"]),
                total_amount=Decimal(totals["grand_total"]),
                items_json=json.dumps(validated_items),
                created_at=utc_now(),
            )
            session.add(sale_inv)
            session.flush()

            # 4b. Insert normalized relational line items (SaleInvoiceItem)
            is_interstate = bool(totals.get("is_interstate", False))
            sale_tax_rate = Decimal(str(totals.get("tax_rate_percent") or "18.00"))
            persisted_relational_items = []

            for idx, it in enumerate(validated_items, start=1):
                raw_qty = Decimal(str(it.get("qty", 1))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                if raw_qty <= Decimal("0.000"):
                    raise ValueError(f"Line {idx}: Quantity must be positive. Received: {raw_qty}")

                raw_rate = Decimal(str(it.get("price") or it.get("selling_price") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                disc_pct = Decimal(str(it.get("discount_percent") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                disc_amt = Decimal(str(it.get("discount_amount") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                taxable = Decimal(str(it.get("amount") or it.get("taxable_amount") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                # Determine line tax rate and split (aligned with voucher totals)
                line_tax_rate = sale_tax_rate
                if sale_tax_rate == Decimal("0.00"):
                    line_tax_rate = Decimal("0.00")

                if line_tax_rate > Decimal("0.00"):
                    line_tax = (taxable * (line_tax_rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if is_interstate:
                        line_igst = line_tax
                        line_cgst = Decimal("0.00")
                        line_sgst = Decimal("0.00")
                    else:
                        line_cgst = (line_tax / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        line_sgst = (line_tax - line_cgst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        line_igst = Decimal("0.00")
                else:
                    line_cgst = Decimal("0.00")
                    line_sgst = Decimal("0.00")
                    line_igst = Decimal("0.00")

                line_total = taxable + line_cgst + line_sgst + line_igst

                line_id = str(uuid.uuid4())
                rel_line = SaleInvoiceItem(
                    id=line_id,
                    invoice_id=invoice_id,
                    item_id=it.get("item_id"),
                    sn=int(it.get("sn") or idx),
                    item_name=str(it.get("name") or "Unknown Item"),
                    barcode=str(it.get("barcode")) if it.get("barcode") else None,
                    hsn=str(it.get("hsn")) if it.get("hsn") else None,
                    quantity=raw_qty,
                    unit=str(it.get("unit") or "Pcs."),
                    rate=raw_rate,
                    discount_percent=disc_pct,
                    discount_amount=disc_amt,
                    taxable_amount=taxable,
                    tax_rate=line_tax_rate,
                    cgst_amount=line_cgst,
                    sgst_amount=line_sgst,
                    igst_amount=line_igst,
                    line_total=line_total,
                    batch_no=str(it.get("batch_no")) if it.get("batch_no") else None,
                    created_at=sale_inv.created_at,
                )
                session.add(rel_line)
                persisted_relational_items.append(rel_line)

            # Reconcile multi-line rounding delta onto final line so SUM(lines) == Header tax totals
            if persisted_relational_items:
                last_ln = persisted_relational_items[-1]
                cgst_diff = Decimal(str(totals["cgst_amount"])) - sum((Decimal(str(x.cgst_amount)) for x in persisted_relational_items), Decimal("0.00"))
                sgst_diff = Decimal(str(totals["sgst_amount"])) - sum((Decimal(str(x.sgst_amount)) for x in persisted_relational_items), Decimal("0.00"))
                igst_diff = Decimal(str(totals["igst_amount"])) - sum((Decimal(str(x.igst_amount)) for x in persisted_relational_items), Decimal("0.00"))
                if cgst_diff != Decimal("0.00") or sgst_diff != Decimal("0.00") or igst_diff != Decimal("0.00"):
                    last_ln.cgst_amount = (Decimal(str(last_ln.cgst_amount)) + cgst_diff).quantize(Decimal("0.01"))
                    last_ln.sgst_amount = (Decimal(str(last_ln.sgst_amount)) + sgst_diff).quantize(Decimal("0.01"))
                    last_ln.igst_amount = (Decimal(str(last_ln.igst_amount)) + igst_diff).quantize(Decimal("0.01"))
                    last_ln.line_total = (
                        Decimal(str(last_ln.taxable_amount))
                        + Decimal(str(last_ln.cgst_amount))
                        + Decimal(str(last_ln.sgst_amount))
                        + Decimal(str(last_ln.igst_amount))
                    ).quantize(Decimal("0.01"))

            session.flush()

            # 4c. Traditional Sales Inventory Integration (Stock Deduction & Stock Ledger Recording)
            explicit_deduct = invoice_data.get("deduct_stock")
            if explicit_deduct is None:
                explicit_deduct = deduct_stock

            # Query inventory configuration from active session
            cfg_row = session.scalar(
                select(InventoryConfiguration).where(
                    and_(
                        InventoryConfiguration.company_id == company_id,
                        or_(
                            InventoryConfiguration.branch_id == resolved_branch_id,
                            InventoryConfiguration.branch_id.is_(None),
                        ),
                    )
                ).order_by(InventoryConfiguration.branch_id.desc())
            )

            stock_tracked_lines = [
                (rel, val) for rel, val in zip(persisted_relational_items, validated_items)
                if rel.item_id and not val.get("is_service") and not val.get("is_non_stock")
            ]

            should_deduct = False
            if explicit_deduct is not None:
                should_deduct = bool(explicit_deduct)
            elif cfg_row is not None:
                should_deduct = bool(cfg_row.enable_inventory_tracking)
            elif stock_tracked_lines:
                # Auto-detect if stock balance or movement exists for any item in this branch
                tracked_item_ids = [rel.item_id for rel, _ in stock_tracked_lines]
                existing_stock_record = session.scalar(
                    select(StockBalance.id).where(
                        and_(
                            StockBalance.company_id == company_id,
                            StockBalance.branch_id == resolved_branch_id,
                            StockBalance.item_id.in_(tracked_item_ids),
                        )
                    ).limit(1)
                )
                if existing_stock_record:
                    should_deduct = True

            stock_movements_count = 0
            if should_deduct and stock_tracked_lines:
                if invoice_data.get("allow_negative_stock") is not None:
                    allow_negative_stock = bool(invoice_data.get("allow_negative_stock"))
                elif cfg_row is not None:
                    allow_negative_stock = bool(cfg_row.allow_negative_stock)
                else:
                    allow_negative_stock = False

                # Pre-validate stock availability for all lines atomically
                if not allow_negative_stock:
                    val_items = [
                        {"item_id": rel.item_id, "name": rel.item_name, "qty": rel.quantity}
                        for rel, _ in stock_tracked_lines
                    ]
                    is_valid, errors = self.inventory_service.validate_stock_availability(
                        company_id=company_id,
                        branch_id=resolved_branch_id,
                        items=val_items,
                        allow_negative_stock=allow_negative_stock,
                        session=session,
                    )
                    if not is_valid:
                        raise InsufficientStockError(
                            f"Cannot complete sales invoice {vch_no}: " + "; ".join(errors)
                        )

                # Execute outward stock deduction per line
                for rel_line, val_item in stock_tracked_lines:
                    item_rec = session.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.id == rel_line.item_id))
                    )
                    unit_cogs = item_rec.cogs_amount if item_rec and item_rec.cogs_amount else Decimal("0.00")
                    idempotency_key = f"STOCK_OUT:{invoice_id}:{rel_line.item_id}:{rel_line.sn}"

                    self.inventory_service.record_stock_outward(
                        company_id=company_id,
                        branch_id=resolved_branch_id,
                        item_id=rel_line.item_id,
                        qty=rel_line.quantity,
                        allow_negative_stock=allow_negative_stock,
                        unit_cost=unit_cogs,
                        reference_type="SALES_INVOICE",
                        reference_id=invoice_id,
                        idempotency_key=idempotency_key,
                        notes=f"Sales invoice {vch_no} line {rel_line.sn}",
                        user_id=valid_user_id,
                        session=session,
                    )
                    stock_movements_count += 1

            # 4d. Traditional Sales General Ledger & Journal Integration
            journal_res = None
            if should_post_gl:
                inv_num_journal = f"{series}-{vch_no}" if (series and series != "Main" and series not in vch_no) else vch_no
                journal_res = self.accounting_service.record_sales_journal(
                    company_id=company_id,
                    branch_id=resolved_branch_id,
                    invoice_id=invoice_id,
                    invoice_number=inv_num_journal,
                    invoice_date=vch_date,
                    customer_account_id=customer_account_id or "",
                    sales_amount=totals["taxable_amount"],
                    output_cgst=totals["cgst_amount"],
                    output_sgst=totals["sgst_amount"],
                    output_igst=totals["igst_amount"],
                    round_off=totals["round_off_amount"],
                    is_cash_sale=(not is_credit_sale),
                    cash_or_bank_account_id=settlement_gl_account_id,
                    narration=invoice_data.get("narration") or f"Sales Invoice #{vch_no}",
                    user_id=valid_user_id,
                    session=session,
                )

            # 5. Commit AuditLog entry
            result_payload = {
                "id": invoice_id,
                "voucher_id": voucher_id,
                "vch_no": vch_no,
                "voucher_number": vch_no,
                "sequence_number": allocated_seq,
                "company_id": company_id,
                "branch_id": resolved_branch_id,
                "financial_year": fy,
                "series": series,
                "party_name": party_name,
                "account_id": resolved_account_id,
                "customer_category": invoice_data.get("customer_category") or "Direct Customer",
                "sale_type": totals["sale_type"],
                "payment_method": pm_upper,
                "payment_mode": pm_upper,
                "status": inv_status,
                "vch_date": vch_date,
                "narration": invoice_data.get("narration") or "",
                "items": validated_items,
                "subtotal": totals["subtotal"],
                "taxable_amount": totals["taxable_amount"],
                "cgst_amount": totals["cgst_amount"],
                "sgst_amount": totals["sgst_amount"],
                "igst_amount": totals["igst_amount"],
                "tax_amount": totals["total_tax_amount"],
                "round_off": totals["round_off_amount"],
                "round_off_amount": totals["round_off_amount"],
                "grand_total": totals["grand_total"],
                "total_amount": totals["grand_total"],
                "line_items_count": len(persisted_relational_items),
                "stock_deducted": should_deduct,
                "stock_movements_count": stock_movements_count,
                "journal_posted": should_post_gl,
                "journal_id": journal_res.get("id") if journal_res else None,
                "journal_voucher_number": journal_res.get("voucher_number") if journal_res else None,
                "journal_number": journal_res.get("voucher_number") if journal_res else None,
                "idempotency_key": clean_idemp,
                "is_idempotent_replay": False,
                "created_at": sale_inv.created_at.isoformat(),
            }

            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="SALES_INVOICE_CREATED",
                entity_type="SALE_INVOICE",
                entity_id=invoice_id,
                payload_json=json.dumps(result_payload),
                created_at=utc_now(),
            )
            session.add(audit)
            session.flush()
            return result_payload

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def get_sale_invoice(
        self,
        company_id: str,
        invoice_id_or_number: str,
        branch_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieves a Traditional Sale Invoice by ID or voucher number with normalized relational line items.
        Enforces tenant isolation by company_id and optional branch_id.
        """
        clean_cid = str(company_id or "").strip()
        clean_target = str(invoice_id_or_number or "").strip()
        if not clean_cid or not clean_target:
            return None

        with self.db.read_session_scope() as session:
            stmt = select(SaleInvoice).options(joinedload(SaleInvoice.items)).where(
                and_(
                    SaleInvoice.company_id == clean_cid,
                    or_(
                        SaleInvoice.id == clean_target,
                        SaleInvoice.voucher_number == clean_target,
                        SaleInvoice.voucher_id == clean_target,
                    )
                )
            )
            if branch_id:
                clean_bid = str(branch_id).strip()
                stmt = stmt.where(SaleInvoice.branch_id == clean_bid)

            inv = session.scalar(stmt)
            if not inv:
                return None

            items_list = []
            sorted_lines = sorted(inv.items, key=lambda x: (x.sn if x.sn is not None else 1, x.id))
            for line in sorted_lines:
                items_list.append({
                    "id": line.id,
                    "invoice_id": line.invoice_id,
                    "item_id": line.item_id,
                    "sn": line.sn,
                    "name": line.item_name,
                    "item_name": line.item_name,
                    "barcode": line.barcode,
                    "hsn": line.hsn,
                    "qty": str(line.quantity),
                    "quantity": str(line.quantity),
                    "unit": line.unit,
                    "price": str(line.rate),
                    "rate": str(line.rate),
                    "selling_price": str(line.rate),
                    "discount_percent": str(line.discount_percent),
                    "discount_amount": str(line.discount_amount),
                    "taxable_amount": str(line.taxable_amount),
                    "amount": str(line.taxable_amount),
                    "tax_rate": str(line.tax_rate),
                    "tax_rate_percent": str(line.tax_rate),
                    "cgst_amount": str(line.cgst_amount),
                    "sgst_amount": str(line.sgst_amount),
                    "igst_amount": str(line.igst_amount),
                    "line_total": str(line.line_total),
                    "batch_no": line.batch_no,
                    "created_at": line.created_at.isoformat() if line.created_at else None,
                })

            journal = session.scalar(
                select(JournalEntry).where(
                    and_(
                        JournalEntry.company_id == clean_cid,
                        JournalEntry.reference_type == "SALES_INVOICE",
                        JournalEntry.reference_id == inv.id,
                    )
                )
            )

            out_info = self.payment_service.get_customer_invoice_outstanding(
                company_id=clean_cid,
                invoice_id=inv.id,
                session=session,
            )
            grand_total = Decimal(str(inv.grand_total))
            total_allocated = Decimal(str(out_info["total_allocated"]))
            total_discount = Decimal(str(out_info.get("total_discount", "0.00")))
            outstanding = Decimal(str(out_info["outstanding_amount"]))
            payment_status = str(out_info["payment_status"])

            tax_amt = (
                Decimal(str(inv.cgst_amount or "0.00"))
                + Decimal(str(inv.sgst_amount or "0.00"))
                + Decimal(str(inv.igst_amount or "0.00"))
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            return {
                "id": inv.id,
                "voucher_id": inv.voucher_id,
                "voucher_number": inv.voucher_number,
                "vch_no": inv.voucher_number,
                "sequence_number": inv.sequence_number,
                "company_id": inv.company_id,
                "branch_id": inv.branch_id,
                "financial_year": inv.financial_year,
                "series": inv.series,
                "vch_date": inv.vch_date,
                "party_name": inv.party_name,
                "account_id": inv.account_id,
                "customer_category": inv.customer_category,
                "sale_type": inv.sale_type,
                "payment_method": inv.payment_method,
                "payment_mode": inv.payment_mode,
                "status": inv.status,
                "payment_status": payment_status,
                "total_allocated": str(total_allocated),
                "total_discount": str(total_discount),
                "outstanding_amount": str(outstanding),
                "is_settled": outstanding == Decimal("0.00"),
                "narration": inv.narration or "",
                "subtotal": str(inv.subtotal),
                "taxable_amount": str(inv.taxable_amount),
                "cgst_amount": str(inv.cgst_amount),
                "sgst_amount": str(inv.sgst_amount),
                "igst_amount": str(inv.igst_amount),
                "tax_amount": str(tax_amt),
                "round_off": str(inv.round_off_amount),
                "round_off_amount": str(inv.round_off_amount),
                "grand_total": str(inv.grand_total),
                "total_amount": str(inv.total_amount),
                "items": items_list,
                "items_json": inv.items_json,
                "line_items_count": len(items_list),
                "journal_id": journal.id if journal else None,
                "journal_voucher_number": journal.voucher_number if journal else None,
                "journal_status": journal.status if journal else None,
                "created_at": inv.created_at.isoformat() if inv.created_at else None,
            }

    def list_sale_invoices(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        search: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        customer_id: Optional[str] = None,
        status: Optional[str] = None,
        payment_method: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Lists Traditional Sales Invoices with branch/company isolation and pagination."""
        clean_cid = str(company_id or "").strip()
        if not clean_cid:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            stmt = select(SaleInvoice).where(SaleInvoice.company_id == clean_cid)
            if branch_id and str(branch_id).strip():
                stmt = stmt.where(SaleInvoice.branch_id == str(branch_id).strip())
            if customer_id and str(customer_id).strip():
                stmt = stmt.where(SaleInvoice.account_id == str(customer_id).strip())
            if status and str(status).strip():
                stmt = stmt.where(func.upper(SaleInvoice.status) == str(status).strip().upper())
            if payment_method and str(payment_method).strip():
                stmt = stmt.where(func.upper(SaleInvoice.payment_method) == str(payment_method).strip().upper())
            if from_date and str(from_date).strip():
                stmt = stmt.where(SaleInvoice.vch_date >= str(from_date).strip())
            if to_date and str(to_date).strip():
                stmt = stmt.where(SaleInvoice.vch_date <= str(to_date).strip())
            if search and str(search).strip():
                st = f"%{str(search).strip()}%"
                stmt = stmt.where(
                    or_(
                        SaleInvoice.voucher_number.ilike(st),
                        SaleInvoice.party_name.ilike(st),
                    )
                )

            stmt = stmt.order_by(SaleInvoice.created_at.desc(), SaleInvoice.sequence_number.desc()).limit(limit).offset(offset)
            rows = sess.scalars(stmt).all()

            results: List[Dict[str, Any]] = []
            for inv in rows:
                tax_amt = (
                    self._dec2(inv.cgst_amount)
                    + self._dec2(inv.sgst_amount)
                    + self._dec2(inv.igst_amount)
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                results.append({
                    "id": inv.id,
                    "voucher_id": inv.voucher_id,
                    "vch_no": inv.voucher_number,
                    "voucher_number": inv.voucher_number,
                    "sequence_number": inv.sequence_number,
                    "company_id": inv.company_id,
                    "branch_id": inv.branch_id,
                    "financial_year": inv.financial_year,
                    "series": inv.series,
                    "vch_date": inv.vch_date,
                    "party_name": inv.party_name or "CASH",
                    "account_id": inv.account_id,
                    "sale_type": inv.sale_type or "L/GST-18%",
                    "payment_method": inv.payment_method or "CASH",
                    "payment_mode": inv.payment_mode or inv.payment_method or "CASH",
                    "status": inv.status or "PAID",
                    "subtotal": str(self._dec2(inv.subtotal)),
                    "taxable_amount": str(self._dec2(inv.taxable_amount)),
                    "cgst_amount": str(self._dec2(inv.cgst_amount)),
                    "sgst_amount": str(self._dec2(inv.sgst_amount)),
                    "igst_amount": str(self._dec2(inv.igst_amount)),
                    "tax_amount": str(tax_amt),
                    "round_off_amount": str(self._dec2(inv.round_off_amount)),
                    "grand_total": str(self._dec2(inv.grand_total)),
                    "total_amount": str(self._dec2(inv.total_amount)),
                    "created_at": inv.created_at.isoformat() if inv.created_at else None,
                })
            return results

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    # =========================================================================
    # Phase 2F.2C-5: Traditional Sales Returns, Credit Notes & Cancellations
    # =========================================================================

    def _sales_return_to_dict(self, sr: SaleReturn, session: Optional[Session] = None) -> Dict[str, Any]:
        """Formats a SaleReturn entity into a complete API dictionary."""
        items_list = []
        for it in (sr.items or []):
            items_list.append({
                "id": it.id,
                "return_id": it.return_id,
                "item_id": it.item_id,
                "invoice_line_id": getattr(it, "invoice_line_id", None),
                "item_name": it.item_name,
                "quantity": str(it.quantity),
                "rate": str(it.rate),
                "taxable_amount": str(it.taxable_amount),
                "tax_rate": str(it.tax_rate) if it.tax_rate is not None else "0.00",
                "cgst_amount": str(it.cgst_amount) if it.cgst_amount is not None else "0.00",
                "sgst_amount": str(it.sgst_amount) if it.sgst_amount is not None else "0.00",
                "igst_amount": str(it.igst_amount) if it.igst_amount is not None else "0.00",
                "line_total": str(it.line_total),
            })

        stock_mvt_count = 0
        if session is not None:
            stock_mvt_count = session.scalar(
                select(func.count(StockMovement.id)).where(
                    and_(
                        StockMovement.company_id == sr.company_id,
                        StockMovement.reference_type == "SALES_RETURN",
                        StockMovement.reference_id == sr.id,
                    )
                )
            ) or 0
        else:
            with self.db.read_session_scope() as sess:
                stock_mvt_count = sess.scalar(
                    select(func.count(StockMovement.id)).where(
                        and_(
                            StockMovement.company_id == sr.company_id,
                            StockMovement.reference_type == "SALES_RETURN",
                            StockMovement.reference_id == sr.id,
                        )
                    )
                ) or 0

        return {
            "id": sr.id,
            "company_id": sr.company_id,
            "branch_id": sr.branch_id,
            "financial_year": sr.financial_year,
            "voucher_number": sr.voucher_number,
            "vch_no": sr.voucher_number,
            "return_date": sr.return_date,
            "original_invoice_id": sr.original_invoice_id,
            "original_invoice_number": sr.original_invoice.voucher_number if sr.original_invoice else None,
            "account_id": sr.account_id,
            "party_name": sr.party_name,
            "narration": sr.narration or "",
            "taxable_amount": str(sr.taxable_amount),
            "cgst_amount": str(sr.cgst_amount),
            "sgst_amount": str(sr.sgst_amount),
            "igst_amount": str(sr.igst_amount),
            "round_off": str(sr.round_off),
            "grand_total": str(sr.grand_total),
            "journal_id": sr.journal_id,
            "journal_posted": bool(sr.journal_id),
            "stock_restored": stock_mvt_count > 0,
            "stock_movements_count": stock_mvt_count,
            "status": sr.status,
            "created_by": sr.created_by,
            "created_at": sr.created_at.isoformat() if sr.created_at else None,
            "items": items_list,
            "items_count": len(items_list),
        }

    def get_sale_invoice_for_return(
        self,
        company_id: str,
        invoice_id: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Retrieves a committed sales invoice and calculates cumulative return balances
        for each line item (sold_qty, prior_returned_qty, available_return_qty).
        Rejects cancelled or non-existent invoices.
        """
        if not company_id or not invoice_id:
            raise SalesReturnValidationError("company_id and invoice_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            inv = sess.scalar(
                select(SaleInvoice)
                .options(joinedload(SaleInvoice.items))
                .where(
                    and_(
                        SaleInvoice.company_id == company_id,
                        SaleInvoice.id == invoice_id,
                    )
                )
            )
            if not inv:
                raise InvoiceNotFoundError(f"Sales invoice '{invoice_id}' not found in company '{company_id}'.")

            if branch_id and inv.branch_id and inv.branch_id != branch_id:
                raise SalesReturnValidationError(f"Invoice belongs to branch '{inv.branch_id}', not '{branch_id}'.")

            if str(inv.status or "").upper() == "CANCELLED":
                raise SalesReturnValidationError(
                    f"Invoice '{inv.voucher_number}' has been CANCELLED and is not eligible for returns."
                )

            # Query all prior active returns on this invoice
            prior_returns = sess.scalars(
                select(SaleReturn)
                .options(joinedload(SaleReturn.items))
                .where(
                    and_(
                        SaleReturn.company_id == company_id,
                        SaleReturn.original_invoice_id == inv.id,
                        SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
                    )
                )
            ).unique().all()

            # Map line item counts on original invoice
            item_line_counts: Dict[str, int] = {}
            for line in (inv.items or []):
                item_line_counts[line.item_id] = item_line_counts.get(line.item_id, 0) + 1

            returned_by_line: Dict[str, Decimal] = {}
            legacy_returned_by_item: Dict[str, Decimal] = {}

            for ret in prior_returns:
                for r_item in (ret.items or []):
                    qty = Decimal(str(r_item.quantity or "0.000"))
                    inv_line_id = getattr(r_item, "invoice_line_id", None)
                    if inv_line_id:
                        returned_by_line[inv_line_id] = (
                            returned_by_line.get(inv_line_id, Decimal("0.000")) + qty
                        )
                    elif r_item.item_id:
                        legacy_returned_by_item[r_item.item_id] = (
                            legacy_returned_by_item.get(r_item.item_id, Decimal("0.000")) + qty
                        )

            returnable_items = []
            for line in (inv.items or []):
                sold_qty = Decimal(str(line.quantity or "0.000")).quantize(Decimal("0.001"))
                line_ret = returned_by_line.get(line.id, Decimal("0.000"))
                leg_ret = legacy_returned_by_item.get(line.item_id, Decimal("0.000"))

                is_duplicate_sku = item_line_counts.get(line.item_id, 0) > 1
                has_legacy_ambiguity = False

                if is_duplicate_sku and leg_ret > Decimal("0.000"):
                    has_legacy_ambiguity = True
                    ret_qty = line_ret.quantize(Decimal("0.001"))
                    avail_qty = Decimal("0.000")
                else:
                    if not is_duplicate_sku and leg_ret > Decimal("0.000"):
                        line_ret += leg_ret
                    ret_qty = line_ret.quantize(Decimal("0.001"))
                    avail_qty = max(Decimal("0.000"), sold_qty - ret_qty)

                returnable_items.append({
                    "line_id": line.id,
                    "invoice_line_id": line.id,
                    "sn": line.sn,
                    "item_id": line.item_id,
                    "item_name": line.item_name,
                    "barcode": line.barcode,
                    "unit": line.unit or "Pcs.",
                    "sold_quantity": str(sold_qty),
                    "prior_returned_quantity": str(ret_qty),
                    "available_return_quantity": str(avail_qty),
                    "rate": str(line.rate),
                    "discount_percent": str(line.discount_percent or "0.00"),
                    "tax_rate": str(line.tax_rate or "0.00"),
                    "cgst_amount": str(line.cgst_amount or "0.00"),
                    "sgst_amount": str(line.sgst_amount or "0.00"),
                    "igst_amount": str(line.igst_amount or "0.00"),
                    "line_total": str(line.line_total),
                    "is_returnable": avail_qty > Decimal("0.000") and not has_legacy_ambiguity,
                    "has_legacy_return_ambiguity": has_legacy_ambiguity,
                })

            total_prior_returned_amount = sum(Decimal(str(r.grand_total)) for r in prior_returns)

            return {
                "invoice_id": inv.id,
                "voucher_number": inv.voucher_number,
                "vch_date": inv.vch_date,
                "customer_id": inv.account_id,
                "party_name": inv.party_name,
                "branch_id": inv.branch_id,
                "grand_total": str(inv.grand_total),
                "payment_status": inv.status,
                "prior_returns_count": len(prior_returns),
                "prior_returned_total_amount": str(total_prior_returned_amount),
                "items": returnable_items,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def create_sales_return(
        self,
        company_id: str,
        user_id: str,
        return_data: Dict[str, Any],
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
        restock_inventory: Optional[bool] = None,
        post_gl: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Creates and validates a Traditional Sales Return (Credit Note).
        Enforces cumulative return quantity limits, rate & tax preservation,
        accounting period open checks, and atomic multi-line persistence.
        """
        if not company_id:
            raise SalesReturnValidationError("company_id is required.")
        if not user_id:
            raise SalesReturnValidationError("user_id is required.")
        if not return_data:
            raise SalesReturnValidationError("return_data is required.")

        orig_inv_id = return_data.get("original_invoice_id") or return_data.get("original_voucher_id")
        if not orig_inv_id or not str(orig_inv_id).strip():
            raise SalesReturnValidationError("original_invoice_id is required for sales return.")

        reason = str(return_data.get("reason") or return_data.get("narration") or "").strip()
        if not reason:
            raise SalesReturnValidationError("Return reason is required.")

        raw_items = return_data.get("items") or []
        if not raw_items:
            raise SalesReturnValidationError("At least one return item is required.")

        raw_date = return_data.get("return_date") or return_data.get("vch_date") or utc_now().strftime("%Y-%m-%d")
        return_date = str(raw_date).strip()

        def _execute(sess: Session) -> Dict[str, Any]:
            # 1. Lock and load original invoice
            inv_query = (
                select(SaleInvoice)
                .options(joinedload(SaleInvoice.items))
                .where(
                    and_(
                        SaleInvoice.company_id == company_id,
                        SaleInvoice.id == orig_inv_id,
                    )
                )
            )
            if not self.db.is_sqlite:
                inv_query = inv_query.with_for_update()
            inv = sess.scalar(inv_query)
            if not inv:
                raise InvoiceNotFoundError(f"Original sales invoice '{orig_inv_id}' not found in company '{company_id}'.")

            effective_branch = branch_id or inv.branch_id
            if branch_id and inv.branch_id and inv.branch_id != branch_id:
                raise SalesReturnValidationError(f"Invoice belongs to branch '{inv.branch_id}', not '{branch_id}'.")

            if str(inv.status or "").upper() == "CANCELLED":
                raise SalesReturnValidationError(
                    f"Cannot process return against CANCELLED invoice '{inv.voucher_number}'."
                )

            # Chronological check: return_date >= invoice.vch_date
            if return_date < inv.vch_date:
                raise SalesReturnValidationError(
                    f"Return date '{return_date}' cannot be earlier than invoice date '{inv.vch_date}'."
                )

            # Period check
            self.accounting_service.validate_period_is_open(company_id, return_date, session=sess)

            # 2. Map original invoice lines
            inv_lines_by_id: Dict[str, SaleInvoiceItem] = {line.id: line for line in (inv.items or [])}
            inv_lines_by_item: Dict[str, List[SaleInvoiceItem]] = {}
            for line in (inv.items or []):
                inv_lines_by_item.setdefault(line.item_id, []).append(line)

            # 3. Query prior committed returns on this invoice
            prior_returns_q = (
                select(SaleReturn)
                .options(joinedload(SaleReturn.items))
                .where(
                    and_(
                        SaleReturn.company_id == company_id,
                        SaleReturn.original_invoice_id == inv.id,
                        SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
                    )
                )
            )
            if not self.db.is_sqlite:
                prior_returns_q = prior_returns_q.with_for_update()
            prior_returns = sess.scalars(prior_returns_q).unique().all()

            prior_returned_by_line: Dict[str, Decimal] = {}
            prior_legacy_returned_by_item: Dict[str, Decimal] = {}
            prior_total_returned_by_item: Dict[str, Decimal] = {}

            for pr in prior_returns:
                for pri in (pr.items or []):
                    qty = Decimal(str(pri.quantity or "0.000"))
                    inv_line_id = getattr(pri, "invoice_line_id", None)
                    if inv_line_id:
                        prior_returned_by_line[inv_line_id] = (
                            prior_returned_by_line.get(inv_line_id, Decimal("0.000")) + qty
                        )
                    elif pri.item_id:
                        prior_legacy_returned_by_item[pri.item_id] = (
                            prior_legacy_returned_by_item.get(pri.item_id, Decimal("0.000")) + qty
                        )
                    if pri.item_id:
                        prior_total_returned_by_item[pri.item_id] = (
                            prior_total_returned_by_item.get(pri.item_id, Decimal("0.000")) + qty
                        )

            # 4. Validate lines, enforce cumulative limit, and preserve tax context
            validated_lines = []
            total_taxable = Decimal("0.00")
            total_cgst = Decimal("0.00")
            total_sgst = Decimal("0.00")
            total_igst = Decimal("0.00")

            is_interstate = bool(inv.sale_type and "I/GST" in str(inv.sale_type)) or (
                Decimal(str(inv.igst_amount or "0.00")) > Decimal("0.00")
            )

            # Track cumulative returns in current batch as well
            batch_returned_by_line: Dict[str, Decimal] = {}
            batch_returned_by_item: Dict[str, Decimal] = {}

            for it in raw_items:
                raw_line_id = it.get("invoice_line_id") or it.get("line_id")
                raw_item_id = it.get("item_id")

                target_line: Optional[SaleInvoiceItem] = None

                if raw_line_id:
                    clean_line_id = str(raw_line_id).strip()
                    if clean_line_id not in inv_lines_by_id:
                        raise SalesReturnValidationError(
                            f"Invoice line '{clean_line_id}' does not belong to invoice '{inv.voucher_number}'."
                        )
                    target_line = inv_lines_by_id[clean_line_id]
                    if raw_item_id and str(raw_item_id).strip() != target_line.item_id:
                        raise SalesReturnValidationError(
                            f"Item ID '{raw_item_id}' does not match invoice line item '{target_line.item_name}' ({target_line.item_id})."
                        )
                else:
                    if not raw_item_id:
                        raise SalesReturnValidationError(
                            "Each return line item must specify either 'invoice_line_id' or 'item_id'."
                        )
                    clean_item_id = str(raw_item_id).strip()
                    matching_lines = inv_lines_by_item.get(clean_item_id, [])
                    if not matching_lines:
                        it_name = it.get("name") or it.get("item_name") or clean_item_id
                        raise SalesReturnValidationError(
                            f"Item '{it_name}' ({clean_item_id}) was not found on original invoice '{inv.voucher_number}'."
                        )
                    if len(matching_lines) > 1:
                        raise AmbiguousReturnLineError(
                            f"Item '{matching_lines[0].item_name}' appears on multiple lines ({len(matching_lines)} lines) in invoice '{inv.voucher_number}'. "
                            f"Explicit 'invoice_line_id' is required to determine price, discount, and tax attribution."
                        )
                    target_line = matching_lines[0]

                # Check legacy ambiguity
                is_duplicate_sku = len(inv_lines_by_item.get(target_line.item_id, [])) > 1
                leg_ret = prior_legacy_returned_by_item.get(target_line.item_id, Decimal("0.000"))
                if is_duplicate_sku and leg_ret > Decimal("0.000"):
                    raise LegacyReturnAmbiguityError(
                        f"Invoice '{inv.voucher_number}' has legacy returns with unassigned line attribution for item '{target_line.item_name}'. "
                        f"Further line-specific returns cannot be processed unambiguously."
                    )

                try:
                    raw_q = it.get("quantity") if it.get("quantity") is not None else it.get("qty")
                    req_qty = Decimal(str(raw_q or "0")).quantize(Decimal("0.001"))
                except Exception:
                    raise SalesReturnValidationError(f"Invalid quantity '{it.get('quantity')}' for item '{target_line.item_name}'.")

                if req_qty <= Decimal("0.000"):
                    raise SalesReturnValidationError(
                        f"Return quantity for item '{target_line.item_name}' must be greater than zero."
                    )

                # Line-level return quantity enforcement
                line_sold_qty = Decimal(str(target_line.quantity or "0.000")).quantize(Decimal("0.001"))
                prior_line_ret = prior_returned_by_line.get(target_line.id, Decimal("0.000"))
                if not is_duplicate_sku:
                    prior_line_ret += leg_ret
                current_batch_line_ret = batch_returned_by_line.get(target_line.id, Decimal("0.000"))
                avail_line_qty = max(Decimal("0.000"), line_sold_qty - prior_line_ret - current_batch_line_ret)

                if req_qty > avail_line_qty:
                    raise ReturnQuantityExceededError(
                        f"Requested return quantity {req_qty} for '{target_line.item_name}' (line #{target_line.sn}) exceeds available returnable quantity {avail_line_qty} "
                        f"(line quantity: {line_sold_qty}, prior returned: {prior_line_ret + current_batch_line_ret})."
                    )

                # Total item-level check across entire invoice (safeguard)
                total_item_sold = sum(Decimal(str(l.quantity or "0.000")) for l in inv_lines_by_item.get(target_line.item_id, []))
                prior_total_ret = prior_total_returned_by_item.get(target_line.item_id, Decimal("0.000"))
                current_batch_item_ret = batch_returned_by_item.get(target_line.item_id, Decimal("0.000"))
                avail_item_qty = max(Decimal("0.000"), total_item_sold - prior_total_ret - current_batch_item_ret)

                if req_qty > avail_item_qty:
                    raise ReturnQuantityExceededError(
                        f"Requested return quantity {req_qty} for item '{target_line.item_name}' exceeds total available returnable quantity {avail_item_qty} "
                        f"(total sold: {total_item_sold}, total prior returned: {prior_total_ret + current_batch_item_ret})."
                    )

                batch_returned_by_line[target_line.id] = current_batch_line_ret + req_qty
                batch_returned_by_item[target_line.item_id] = current_batch_item_ret + req_qty

                # Rate and tax preservation from target_line
                rate = Decimal(str(target_line.rate))
                disc_pct = Decimal(str(target_line.discount_percent or "0.00"))
                tax_rate = Decimal(str(target_line.tax_rate or "0.00"))

                net_rate = rate * (Decimal("1.00") - (disc_pct / Decimal("100.00")))
                line_taxable = (req_qty * net_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                line_cgst = Decimal("0.00")
                line_sgst = Decimal("0.00")
                line_igst = Decimal("0.00")

                if tax_rate > Decimal("0.00"):
                    line_tax = (line_taxable * (tax_rate / Decimal("100.00"))).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    if is_interstate:
                        line_igst = line_tax
                    else:
                        line_cgst = (line_tax / Decimal("2")).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        line_sgst = (line_tax - line_cgst).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )

                line_total = line_taxable + line_cgst + line_sgst + line_igst

                total_taxable += line_taxable
                total_cgst += line_cgst
                total_sgst += line_sgst
                total_igst += line_igst

                cond = str(it.get("stock_condition") or it.get("restock_condition") or "SALEABLE").strip().upper()

                validated_lines.append({
                    "item_id": target_line.item_id,
                    "invoice_line_id": target_line.id,
                    "invoice_line_sn": target_line.sn,
                    "item_name": target_line.item_name,
                    "quantity": req_qty,
                    "rate": rate,
                    "taxable_amount": line_taxable,
                    "tax_rate": tax_rate,
                    "cgst_amount": line_cgst,
                    "sgst_amount": line_sgst,
                    "igst_amount": line_igst,
                    "line_total": line_total,
                    "stock_condition": cond,
                })

            raw_total = total_taxable + total_cgst + total_sgst + total_igst
            grand_total = raw_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            round_off = (grand_total - raw_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            # 5. Financial year and voucher numbering
            clean_fy = self.derive_financial_year(return_date)
            clean_series = str(return_data.get("series") or "Main").strip() or "Main"
            vch_number = return_data.get("voucher_number")

            if not vch_number:
                max_ret_seq = sess.scalar(
                    select(func.count(SaleReturn.id)).where(
                        and_(
                            SaleReturn.company_id == company_id,
                            SaleReturn.financial_year == clean_fy,
                        )
                    )
                ) or 0
                next_num = max_ret_seq + 1
                try:
                    vch_cfg = voucher_numbering_service.get_traditional_config(
                        company_id, "sales_return", branch_id=effective_branch, series=clean_series
                    )
                    if vch_cfg.get("is_custom_enabled"):
                        start_num = int(vch_cfg.get("start_number") or 1)
                        next_num = max(next_num, start_num)
                        br_obj = sess.scalar(select(Branch).where(Branch.id == effective_branch))
                        br_code = br_obj.code if br_obj and br_obj.code else "BR01"
                        vch_number = voucher_numbering_service.format_voucher_number(
                            vch_cfg, next_num, clean_fy, br_code
                        )
                    else:
                        prefix = vch_cfg.get("prefix") or "CRN-"
                        padding = int(vch_cfg.get("padding") or 4)
                        vch_number = f"{prefix}{clean_fy}-{next_num:0{padding}d}"
                except Exception:
                    vch_number = f"CRN-{clean_fy}-{next_num:04d}"

            # 6. Instantiate and persist SaleReturn
            sr = SaleReturn(
                id=str(uuid.uuid4()),
                company_id=company_id,
                branch_id=effective_branch,
                financial_year=clean_fy,
                voucher_number=vch_number,
                return_date=return_date,
                original_invoice_id=inv.id,
                account_id=inv.account_id,
                party_name=inv.party_name,
                narration=reason,
                taxable_amount=total_taxable,
                cgst_amount=total_cgst,
                sgst_amount=total_sgst,
                igst_amount=total_igst,
                round_off=round_off,
                grand_total=grand_total,
                status="POSTED",
                created_by=user_id,
                created_at=utc_now(),
            )
            sess.add(sr)
            sess.flush()

            for vl in validated_lines:
                sri = SaleReturnItem(
                    id=str(uuid.uuid4()),
                    return_id=sr.id,
                    item_id=vl["item_id"],
                    invoice_line_id=vl.get("invoice_line_id"),
                    item_name=vl["item_name"],
                    quantity=vl["quantity"],
                    rate=vl["rate"],
                    taxable_amount=vl["taxable_amount"],
                    tax_rate=vl["tax_rate"],
                    cgst_amount=vl["cgst_amount"],
                    sgst_amount=vl["sgst_amount"],
                    igst_amount=vl["igst_amount"],
                    line_total=vl["line_total"],
                )
                sess.add(sri)

            # Audit record
            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="SALES_RETURN_CREATED",
                entity_type="SALE_RETURN",
                entity_id=sr.id,
                payload_json=json.dumps({
                    "voucher_number": sr.voucher_number,
                    "original_invoice_id": inv.id,
                    "original_invoice_number": inv.voucher_number,
                    "grand_total": str(grand_total),
                    "lines_count": len(validated_lines),
                    "reason": reason,
                }),
                created_at=utc_now(),
            )
            sess.add(audit)
            sess.flush()

            # B2 Hook: GL double-entry journal integration
            should_post_gl = (post_gl is not False) and (grand_total > Decimal("0.00"))
            if should_post_gl:
                journal_res = self.accounting_service.record_sales_return_journal(
                    company_id=company_id,
                    branch_id=effective_branch,
                    return_id=sr.id,
                    return_number=sr.voucher_number,
                    return_date=return_date,
                    customer_account_id=sr.account_id,
                    taxable_amount=total_taxable,
                    output_cgst=total_cgst,
                    output_sgst=total_sgst,
                    output_igst=total_igst,
                    round_off=round_off,
                    narration=reason,
                    user_id=user_id,
                    session=sess,
                )
                sr.journal_id = journal_res["id"]
                sess.flush()

            # B2 Hook: AR & Payment Status synchronization
            self.payment_service.synchronize_invoice_payment_status(
                company_id=company_id,
                invoice_id=inv.id,
                session=sess,
            )

            # B2.3 Hook: Inventory restoration & valuation integration
            explicit_restock = return_data.get("restock_inventory") if return_data.get("restock_inventory") is not None else restock_inventory
            should_restock = False
            if explicit_restock is not None:
                should_restock = bool(explicit_restock)
            else:
                # 1. Branch-level InventoryConfiguration
                cfg_row = sess.scalar(
                    select(InventoryConfiguration).where(
                        and_(
                            InventoryConfiguration.company_id == company_id,
                            InventoryConfiguration.branch_id == effective_branch,
                        )
                    )
                )
                if cfg_row is not None:
                    should_restock = bool(cfg_row.enable_inventory_tracking)
                else:
                    # 2. Company-level InventoryConfiguration (branch_id is None)
                    cfg_comp = sess.scalar(
                        select(InventoryConfiguration).where(
                            and_(
                                InventoryConfiguration.company_id == company_id,
                                InventoryConfiguration.branch_id.is_(None),
                            )
                        )
                    )
                    if cfg_comp is not None:
                        should_restock = bool(cfg_comp.enable_inventory_tracking)
                    else:
                        # 3. Auto-detect if original invoice has outward stock movements
                        orig_outward_mvt = sess.scalar(
                            select(StockMovement.id).where(
                                and_(
                                    StockMovement.company_id == company_id,
                                    StockMovement.reference_type == "SALES_INVOICE",
                                    StockMovement.reference_id == inv.id,
                                )
                            ).limit(1)
                        )
                        if orig_outward_mvt:
                            should_restock = True
                        else:
                            # 4. Auto-detect if StockBalance exists for any returned item in effective branch
                            ret_item_ids = [vl["item_id"] for vl in validated_lines if vl.get("item_id")]
                            if ret_item_ids:
                                stock_bal_exists = sess.scalar(
                                    select(StockBalance.id).where(
                                        and_(
                                            StockBalance.company_id == company_id,
                                            StockBalance.branch_id == effective_branch,
                                            StockBalance.item_id.in_(ret_item_ids),
                                        )
                                    ).limit(1)
                                )
                                if stock_bal_exists:
                                    should_restock = True

            if should_restock:
                for idx, vl in enumerate(validated_lines, start=1):
                    item_id = vl.get("item_id")
                    if not item_id:
                        continue

                    stock_cond = str(vl.get("stock_condition") or "SALEABLE").strip().upper()
                    if stock_cond in ("DAMAGED", "DEFECTIVE", "SCRAP", "NON_RESTOCKABLE"):
                        # Non-sellable returned goods: do not increment sellable stock
                        damaged_audit = AuditLog(
                            id=str(uuid.uuid4()),
                            company_id=company_id,
                            user_id=user_id,
                            event_type="SALES_RETURN_DAMAGED_GOODS",
                            entity_type="SALE_RETURN_ITEM",
                            entity_id=vl.get("invoice_line_id"),
                            payload_json=json.dumps({
                                "return_id": sr.id,
                                "voucher_number": sr.voucher_number,
                                "item_id": item_id,
                                "item_name": vl.get("item_name"),
                                "quantity": str(vl["quantity"]),
                                "condition": stock_cond,
                                "action": "bypassed_stock_balance_increment",
                            }),
                            created_at=utc_now(),
                        )
                        sess.add(damaged_audit)
                        continue

                    # Saleable goods: resolve historical cost from original outward stock movement
                    inv_sn = vl.get("invoice_line_sn")
                    orig_mvt = None
                    if inv_sn:
                        expected_key = f"STOCK_OUT:{inv.id}:{item_id}:{inv_sn}"
                        orig_mvt = sess.scalar(
                            select(StockMovement).where(
                                and_(
                                    StockMovement.company_id == company_id,
                                    StockMovement.idempotency_key == expected_key,
                                )
                            )
                        )
                    if not orig_mvt:
                        orig_mvt = sess.scalar(
                            select(StockMovement).where(
                                and_(
                                    StockMovement.company_id == company_id,
                                    StockMovement.reference_type == "SALES_INVOICE",
                                    StockMovement.reference_id == inv.id,
                                    StockMovement.item_id == item_id,
                                )
                            ).order_by(StockMovement.created_at.desc())
                        )

                    if orig_mvt and orig_mvt.unit_cost is not None:
                        resolved_cost = Decimal(str(orig_mvt.unit_cost))
                    else:
                        item_rec = sess.scalar(
                            select(Item).where(
                                and_(
                                    Item.company_id == company_id,
                                    Item.id == item_id,
                                )
                            )
                        )
                        resolved_cost = Decimal(str(item_rec.cogs_amount)) if item_rec and item_rec.cogs_amount else Decimal("0.00")

                    line_key_id = vl.get("invoice_line_id") or inv_sn or idx
                    ret_idempotency_key = f"STOCK_RET:{sr.id}:{item_id}:{line_key_id}"
                    self.inventory_service.record_sales_return(
                        company_id=company_id,
                        branch_id=effective_branch,
                        item_id=item_id,
                        qty=vl["quantity"],
                        unit_cost=resolved_cost,
                        reference_type="SALES_RETURN",
                        reference_id=sr.id,
                        idempotency_key=ret_idempotency_key,
                        notes=f"Sales return {sr.voucher_number} for {vl['item_name']}",
                        user_id=user_id,
                        session=sess,
                    )

            sess.refresh(sr)
            return self._sales_return_to_dict(sr, session=sess)

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def get_sales_return(
        self,
        company_id: str,
        return_id: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Fetches a single sales return with line items."""
        if not company_id or not return_id:
            raise SalesReturnValidationError("company_id and return_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            sr = sess.scalar(
                select(SaleReturn)
                .options(joinedload(SaleReturn.items))
                .where(
                    and_(
                        SaleReturn.company_id == company_id,
                        SaleReturn.id == return_id,
                    )
                )
            )
            if not sr:
                raise SalesReturnNotFoundError(f"Sales return '{return_id}' not found in company '{company_id}'.")
            if branch_id and sr.branch_id and sr.branch_id != branch_id:
                raise SalesReturnValidationError(f"Return belongs to branch '{sr.branch_id}', not '{branch_id}'.")
            return self._sales_return_to_dict(sr, session=sess)

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def list_sales_returns(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        original_invoice_id: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Lists sales returns matching filter parameters."""
        if not company_id:
            raise SalesReturnValidationError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = (
                select(SaleReturn)
                .options(joinedload(SaleReturn.items))
                .where(SaleReturn.company_id == company_id)
            )
            if branch_id:
                query = query.where(SaleReturn.branch_id == branch_id)
            if customer_id:
                query = query.where(SaleReturn.account_id == customer_id)
            if original_invoice_id:
                query = query.where(SaleReturn.original_invoice_id == original_invoice_id)
            if start_date:
                query = query.where(SaleReturn.return_date >= start_date)
            if end_date:
                query = query.where(SaleReturn.return_date <= end_date)

            query = query.order_by(SaleReturn.return_date.desc(), SaleReturn.created_at.desc())
            query = query.limit(max(1, min(limit, 200))).offset(max(0, offset))

            returns = sess.scalars(query).unique().all()
            return [self._sales_return_to_dict(r, session=sess) for r in returns]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def cancel_sale_invoice(
        self,
        company_id: str,
        user_id: str,
        invoice_id: str,
        reason: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Cancels an eligible sales invoice according to Stage A approved rules:
        - Must be strictly unpaid.
        - Must have zero active receipt allocations.
        - Must have zero active sales returns.
        - Accounting period must be open.
        - Must not be already CANCELLED.
        Atomically transitions status to 'CANCELLED' with audit log.
        """
        if not company_id or not invoice_id:
            raise SalesInvoiceCancellationError("company_id and invoice_id are required.")
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise SalesInvoiceCancellationError("Cancellation reason is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            q = select(SaleInvoice).where(
                and_(
                    SaleInvoice.company_id == company_id,
                    SaleInvoice.id == invoice_id,
                )
            )
            if not self.db.is_sqlite:
                q = q.with_for_update()
            inv = sess.scalar(q)
            if not inv:
                raise InvoiceNotFoundError(f"Sales invoice '{invoice_id}' not found in company '{company_id}'.")

            if branch_id and inv.branch_id and inv.branch_id != branch_id:
                raise SalesInvoiceCancellationError(f"Invoice belongs to branch '{inv.branch_id}', not '{branch_id}'.")

            inv_status = str(inv.status or "").strip().upper()
            if inv_status == "CANCELLED":
                raise SalesInvoiceCancellationError(f"Invoice '{inv.voucher_number}' is already CANCELLED.")

            # Check existing sales returns (must be strictly 0)
            return_count = sess.scalar(
                select(func.count(SaleReturn.id)).where(
                    and_(
                        SaleReturn.company_id == company_id,
                        SaleReturn.original_invoice_id == inv.id,
                        SaleReturn.status.in_(COMMITTED_RETURN_STATUSES),
                    )
                )
            ) or 0
            if return_count > 0:
                raise SalesInvoiceCancellationError(
                    f"Cannot cancel invoice '{inv.voucher_number}' because it has active sales returns ({return_count})."
                )

            # Check receipt allocations (must be strictly 0)
            alloc_count = sess.scalar(
                select(func.count(ReceiptAllocation.id)).where(ReceiptAllocation.invoice_id == inv.id)
            ) or 0
            if alloc_count > 0:
                raise SalesInvoiceCancellationError(
                    f"Cannot cancel invoice '{inv.voucher_number}' because it has active receipt allocations ({alloc_count}). Use Sales Return instead."
                )

            # Check credit note allocations (must be strictly 0)
            credit_alloc_count = sess.scalar(
                select(func.count(CreditNoteAllocation.id)).where(
                    and_(
                        CreditNoteAllocation.invoice_id == inv.id,
                        CreditNoteAllocation.status == "POSTED",
                    )
                )
            ) or 0
            if credit_alloc_count > 0:
                raise SalesInvoiceCancellationError(
                    f"Cannot cancel invoice '{inv.voucher_number}' because it has active credit allocations ({credit_alloc_count}). Revert credit allocations first."
                )

            if inv_status not in ("UNPAID", "PENDING"):
                raise SalesInvoiceCancellationError(
                    f"Cannot cancel invoice '{inv.voucher_number}' because its status is '{inv.status}'. "
                    f"Only UNPAID or PENDING invoices may be cancelled. Paid invoices must use Sales Return instead."
                )

            # Validate accounting period is open
            self.accounting_service.validate_period_is_open(company_id, inv.vch_date, session=sess)

            # Atomic transition
            inv.status = "CANCELLED"

            # Record audit log
            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="SALES_INVOICE_CANCELLED",
                entity_type="SALE_INVOICE",
                entity_id=inv.id,
                payload_json=json.dumps({
                    "voucher_number": inv.voucher_number,
                    "reason": clean_reason,
                    "cancelled_by": user_id,
                    "grand_total": str(inv.grand_total),
                }),
                created_at=utc_now(),
            )
            sess.add(audit)
            sess.flush()

            return {
                "id": inv.id,
                "voucher_number": inv.voucher_number,
                "status": "CANCELLED",
                "cancellation_reason": clean_reason,
                "cancelled_at": utc_now().isoformat(),
                "cancelled_by": user_id,
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def cancel_sales_return(
        self,
        company_id: str,
        user_id: str,
        return_id: str,
        reason: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Cancels an eligible sales return (credit note):
        - Must have zero active credit note allocations (applied to other invoices).
        - Must have zero active customer refunds.
        - Accounting period must be open.
        - Must not be already CANCELLED.
        Atomically reverses accounting journal, synchronizes original invoice payment status,
        and transitions status to 'CANCELLED'.
        """
        if not company_id or not return_id:
            raise SalesReturnCancellationError("company_id and return_id are required.")
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise SalesReturnCancellationError("Cancellation reason is required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            q = select(SaleReturn).where(
                and_(
                    SaleReturn.company_id == company_id,
                    SaleReturn.id == return_id,
                )
            )
            if not self.db.is_sqlite:
                q = q.with_for_update()
            sr = sess.scalar(q)
            if not sr:
                raise ValueError(f"Sales return '{return_id}' not found in company '{company_id}'.")

            if branch_id and sr.branch_id and sr.branch_id != branch_id:
                raise SalesReturnCancellationError(f"Sales return belongs to branch '{sr.branch_id}', not '{branch_id}'.")

            sr_status = str(sr.status or "").strip().upper()
            if sr_status == "CANCELLED":
                raise SalesReturnCancellationError(f"Sales return '{sr.voucher_number}' is already CANCELLED.")

            # Check downstream credit note allocations (must be strictly 0)
            credit_alloc_count = sess.scalar(
                select(func.count(CreditNoteAllocation.id)).where(
                    and_(
                        CreditNoteAllocation.return_id == sr.id,
                        CreditNoteAllocation.status == "POSTED",
                    )
                )
            ) or 0
            if credit_alloc_count > 0:
                raise SalesReturnCancellationError(
                    f"Cannot cancel sales return '{sr.voucher_number}' because it has active credit note allocations ({credit_alloc_count}). Revert credit allocations first."
                )

            # Check customer refunds (must be strictly 0)
            refund_count = sess.scalar(
                select(func.count(CustomerRefund.id)).where(
                    and_(
                        CustomerRefund.source_return_id == sr.id,
                        CustomerRefund.status == "POSTED",
                    )
                )
            ) or 0
            if refund_count > 0:
                raise SalesReturnCancellationError(
                    f"Cannot cancel sales return '{sr.voucher_number}' because it has active customer refunds ({refund_count}). Reverse customer refunds first."
                )

            # Validate accounting period is open
            self.accounting_service.validate_period_is_open(company_id, sr.return_date, session=sess)

            # Reverse accounting journal if present
            if sr.journal_id:
                self.accounting_service.reverse_journal_entry(
                    company_id=company_id,
                    journal_id=sr.journal_id,
                    reversal_reason=f"Cancellation of Sales Return #{sr.voucher_number}: {clean_reason}",
                    reversal_date=utc_now().strftime("%Y-%m-%d"),
                    user_id=user_id,
                    session=sess,
                )

            # Atomic transition
            sr.status = "CANCELLED"
            sr.narration = f"{sr.narration or ''} [CANCELLED: {clean_reason}]".strip()

            # If linked to original invoice, resynchronize invoice payment status
            if sr.original_invoice_id:
                self.payment_service.synchronize_invoice_payment_status(
                    company_id=company_id,
                    invoice_id=sr.original_invoice_id,
                    session=sess,
                )

            # Record audit log
            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=user_id,
                event_type="SALES_RETURN_CANCELLED",
                entity_type="SALE_RETURN",
                entity_id=sr.id,
                payload_json=json.dumps({
                    "voucher_number": sr.voucher_number,
                    "reason": clean_reason,
                    "original_invoice_id": sr.original_invoice_id,
                }),
                created_at=utc_now(),
            )
            sess.add(audit)
            sess.flush()

            return {
                "id": sr.id,
                "voucher_number": sr.voucher_number,
                "status": "CANCELLED",
                "cancellation_reason": clean_reason,
                "cancelled_at": utc_now().isoformat(),
                "cancelled_by": user_id,
            }

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    # ==========================================================================
    # Traditional Billing Purchase Management (Phase 2F.2D / MVP)
    # ==========================================================================

    @staticmethod
    def _dec2(val: Any, default: str = "0.00", field_name: str = "Amount") -> Decimal:
        """Parses numeric value into exact 2-decimal Decimal without float arithmetic."""
        if val is None or str(val).strip() == "":
            return Decimal(default)
        try:
            return Decimal(str(val).strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError, TypeError) as e:
            raise PurchaseValidationError(f"Invalid numeric value for '{field_name}': {val}") from e

    @staticmethod
    def _dec3(val: Any, default: str = "0.000", field_name: str = "Quantity") -> Decimal:
        """Parses numeric quantity into exact 3-decimal Decimal."""
        if val is None or str(val).strip() == "":
            return Decimal(default)
        try:
            return Decimal(str(val).strip()).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        except (InvalidOperation, ValueError, TypeError) as e:
            raise PurchaseValidationError(f"Invalid quantity for '{field_name}': {val}") from e

    @staticmethod
    def _is_service_item(item_record: Item, raw_it: Optional[Dict[str, Any]] = None) -> bool:
        raw_it = raw_it or {}
        return bool(
            raw_it.get("is_service")
            or raw_it.get("is_non_stock")
            or (item_record.category and str(item_record.category).lower() in ("service", "services", "non-stock", "non_stock"))
            or (item_record.tax_category and str(item_record.tax_category).lower() in ("service", "services"))
            or (item_record.unit and str(item_record.unit).lower() in ("hours", "hr", "service", "services", "n/a", "na"))
        )

    def _scan_audit_log_max_purchase_seq(
        self,
        session: Session,
        company_id: str,
        series: str,
        financial_year: Optional[str] = None,
    ) -> int:
        """Scans AuditLog PURCHASE_VOUCHER_CREATED events to prevent number reuse."""
        logs = session.scalars(
            select(AuditLog.payload_json).where(
                and_(
                    AuditLog.company_id == company_id,
                    AuditLog.event_type == "PURCHASE_VOUCHER_CREATED",
                )
            )
        ).all()
        max_seq = 0
        clean_series = str(series or "Main").strip() or "Main"
        for p_json in logs:
            if not p_json:
                continue
            try:
                data = json.loads(p_json)
            except Exception:
                continue
            if str(data.get("series") or "Main").strip() != clean_series:
                continue
            if financial_year and data.get("financial_year") and data.get("financial_year") != financial_year:
                continue
            seq_val = data.get("sequence_number")
            if isinstance(seq_val, int):
                max_seq = max(max_seq, seq_val)
            else:
                parsed = self._extract_trailing_int(data.get("vch_no"))
                if parsed:
                    max_seq = max(max_seq, parsed)
        return max_seq

    def _max_purchase_voucher_seq(self, session: Session, company_id: str) -> int:
        """Returns max trailing integer across existing PurchaseVoucher.vch_no rows."""
        vch_nos = session.scalars(
            select(PurchaseVoucher.vch_no).where(PurchaseVoucher.company_id == company_id)
        ).all()
        max_seq = 0
        for v in vch_nos:
            parsed = self._extract_trailing_int(v)
            if parsed and parsed > max_seq:
                max_seq = parsed
        return max_seq

    def get_next_purchase_voucher_number(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        series: str = "Main",
        financial_year: Optional[str] = None,
        vch_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read-only preview of the next sequential Traditional Purchase Voucher number."""
        if not company_id:
            raise ValueError("company_id is required.")

        clean_series = str(series or "Main").strip() or "Main"
        seq_series = f"PUR_{clean_series}"

        with self.db.read_session_scope() as session:
            inspector = inspect(session.get_bind())
            if not inspector.has_table("purchase_vouchers"):
                raise RelationalSchemaMissingError(
                    "Database schema prerequisite missing: Table 'purchase_vouchers' does not exist. "
                    "Please apply migration 010 before accessing Traditional Purchases."
                )

            resolved_branch_id = self._resolve_branch_id(session, company_id, branch_id)
            company = session.scalar(select(Company).where(Company.id == company_id))
            company_fy = company.fin_year if company else None
            fy = financial_year or self.derive_financial_year(vch_date, fallback_fy=company_fy)

            seq_row = session.scalar(
                select(VoucherSequence).where(
                    and_(
                        VoucherSequence.company_id == company_id,
                        VoucherSequence.branch_id == resolved_branch_id,
                        VoucherSequence.financial_year == fy,
                        VoucherSequence.series == seq_series,
                    )
                )
            )
            current_seq = seq_row.current_number if seq_row else 0
            max_pv_seq = self._max_purchase_voucher_seq(session, company_id)
            max_audit_seq = self._scan_audit_log_max_purchase_seq(
                session, company_id, clean_series, financial_year=fy
            )

            vch_cfg = voucher_numbering_service.get_traditional_config(
                company_id, "purchase_invoice", branch_id=resolved_branch_id, series=clean_series
            )
            if vch_cfg.get("is_custom_enabled"):
                start_num = int(vch_cfg.get("start_number") or 1)
                next_seq = max(current_seq, max_pv_seq, max_audit_seq, start_num - 1) + 1
                br_obj = session.scalar(select(Branch).where(Branch.id == resolved_branch_id))
                br_code = br_obj.code if br_obj and br_obj.code else "BR01"
                next_vch_no = voucher_numbering_service.format_voucher_number(vch_cfg, next_seq, fy, br_code)
                while session.scalar(
                    select(PurchaseVoucher.id).where(
                        and_(PurchaseVoucher.company_id == company_id, PurchaseVoucher.vch_no == next_vch_no)
                    )
                ):
                    next_seq += 1
                    next_vch_no = voucher_numbering_service.format_voucher_number(vch_cfg, next_seq, fy, br_code)
                padding = int(vch_cfg.get("padding") or 6)
                prefix = vch_cfg.get("prefix") or "PUR-"
            else:
                next_seq = max(current_seq, max_pv_seq, max_audit_seq, 0) + 1
                padding = seq_row.padding if seq_row and seq_row.padding else 6
                prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else "PUR-"
                next_vch_no = f"{prefix}{next_seq:0{padding}d}"
                while session.scalar(
                    select(PurchaseVoucher.id).where(
                        and_(PurchaseVoucher.company_id == company_id, PurchaseVoucher.vch_no == next_vch_no)
                    )
                ):
                    next_seq += 1
                    next_vch_no = f"{prefix}{next_seq:0{padding}d}"

            return {
                "voucher_number": next_vch_no,
                "vch_no": next_vch_no,
                "sequence_number": next_seq,
                "series": clean_series,
                "financial_year": fy,
                "branch_id": resolved_branch_id,
                "prefix": prefix,
                "padding": padding,
            }

    def _compute_purchase_bill_payments(
        self, session: Session, company_id: str, voucher: PurchaseVoucher
    ) -> Dict[str, Any]:
        """Dynamically derives paid and outstanding amounts for a PurchaseVoucher from posted allocations."""
        grand_total = self._dec2(voucher.grand_total, "0.00", "grand_total")
        pm_upper = str(voucher.payment_type or "CREDIT").strip().upper()
        is_immediate_paid = pm_upper in ("CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE")

        if is_immediate_paid:
            return {
                "amount_paid": grand_total,
                "discount_received": Decimal("0.00"),
                "outstanding_balance": Decimal("0.00"),
                "payment_status": "PAID",
            }

        alloc_res = session.execute(
            select(
                func.coalesce(func.sum(PaymentAllocation.allocated_amount), Decimal("0.00")),
                func.coalesce(func.sum(PaymentAllocation.discount_amount), Decimal("0.00")),
            )
            .join(SupplierPayment, SupplierPayment.id == PaymentAllocation.payment_id)
            .where(
                and_(
                    SupplierPayment.company_id == company_id,
                    SupplierPayment.status == "POSTED",
                    or_(
                        PaymentAllocation.purchase_voucher_id == voucher.id,
                        and_(
                            PaymentAllocation.purchase_voucher_id.is_(None),
                            PaymentAllocation.bill_number == voucher.vch_no,
                        ),
                    ),
                )
            )
        ).first()
        allocated = self._dec2(alloc_res[0] if alloc_res else "0.00")
        discount = self._dec2(alloc_res[1] if alloc_res else "0.00")
        total_settled = allocated + discount
        outstanding = max(Decimal("0.00"), grand_total - total_settled)

        if outstanding <= Decimal("0.00"):
            p_status = "PAID"
        elif total_settled > Decimal("0.00"):
            p_status = "PARTIALLY PAID"
        else:
            p_status = "UNPAID"

        return {
            "amount_paid": allocated,
            "discount_received": discount,
            "outstanding_balance": outstanding,
            "payment_status": p_status,
        }

    def _purchase_voucher_to_dict(
        self,
        pv: PurchaseVoucher,
        session: Session,
        include_items: bool = True,
        journal_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Serializes a Traditional PurchaseVoucher with exact Decimal strings."""
        pay_info = self._compute_purchase_bill_payments(session, pv.company_id, pv)
        cgst = self._dec2(pv.cgst_amount)
        sgst = self._dec2(pv.sgst_amount)
        igst = self._dec2(pv.igst_amount)
        cess = self._dec2(pv.cess_amount)
        tax_total = (cgst + sgst + igst + cess).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        items_list: List[Dict[str, Any]] = []
        if include_items:
            sorted_items = sorted(pv.items or [], key=lambda x: (x.sn or 0, x.id))
            for idx, it in enumerate(sorted_items, start=1):
                items_list.append({
                    "id": it.id,
                    "voucher_id": it.voucher_id,
                    "item_id": it.item_id,
                    "sn": it.sn or idx,
                    "name": it.name or it.item_name or "",
                    "item_name": it.item_name or it.name or "",
                    "barcode": it.barcode or "",
                    "hsn": it.hsn or "",
                    "qty": str(self._dec3(it.qty)),
                    "free_qty": str(self._dec3(it.free_qty)),
                    "unit": it.unit or "Pcs.",
                    "purchase_rate": str(self._dec2(it.purchase_rate)),
                    "rate": str(self._dec2(it.purchase_rate)),
                    "cost_rate": str(self._dec2(it.purchase_rate)),
                    "discount_percent": str(self._dec2(it.discount_percent)),
                    "discount_pct": str(self._dec2(it.discount_percent)),
                    "discount_amount": str(self._dec2(it.discount_amount)),
                    "taxable_amount": str(self._dec2(it.taxable_amount)),
                    "tax_rate": str(self._dec2(it.tax_rate)),
                    "cgst_amount": str(self._dec2(it.cgst_amount)),
                    "sgst_amount": str(self._dec2(it.sgst_amount)),
                    "igst_amount": str(self._dec2(it.igst_amount)),
                    "cess_amount": str(self._dec2(it.cess_amount)),
                    "landed_cost": str(self._dec2(it.landed_cost)),
                    "line_total": str(self._dec2(it.line_total)),
                    "batch_no": it.batch_no or "",
                    "expiry_date": it.expiry_date or "",
                })
            item_count = len(items_list)
        else:
            item_count = session.scalar(
                select(func.count(PurchaseVoucherItem.id)).where(PurchaseVoucherItem.voucher_id == pv.id)
            ) or 0

        if journal_id is None:
            j_row = session.scalar(
                select(JournalEntry.id).where(
                    and_(
                        JournalEntry.company_id == pv.company_id,
                        JournalEntry.reference_type == "PURCHASE_BILL",
                        JournalEntry.reference_id == pv.id,
                    )
                )
            )
            journal_id = j_row

        return {
            "id": pv.id,
            "company_id": pv.company_id,
            "branch_id": pv.branch_id,
            "godown_id": pv.godown_id,
            "vch_no": pv.vch_no,
            "voucher_number": pv.vch_no,
            "supplier_invoice_no": pv.supplier_invoice_no,
            "supplier_invoice_date": pv.supplier_invoice_date,
            "vch_date": pv.vch_date,
            "voucher_date": pv.vch_date,
            "supplier_id": pv.supplier_id,
            "supplier_name": pv.supplier_name,
            "supplier_gstin": pv.supplier_gstin or "",
            "supplier_address": pv.supplier_address or "",
            "supplier_state": pv.supplier_state or "",
            "place_of_supply": pv.place_of_supply or "",
            "payment_type": pv.payment_type or "CREDIT",
            "payment_mode": pv.payment_type or "CREDIT",
            "due_date": pv.due_date,
            "purchase_type": pv.purchase_type or "GST Purchase",
            "narration": pv.narration or "",
            "gross_amount": str(self._dec2(pv.gross_amount)),
            "discount_total": str(self._dec2(pv.discount_total)),
            "additional_expenses": str(self._dec2(pv.additional_expenses)),
            "freight_charges": str(self._dec2(pv.freight_charges)),
            "handling_charges": str(self._dec2(pv.handling_charges)),
            "taxable_amount": str(self._dec2(pv.taxable_amount)),
            "cgst_amount": str(cgst),
            "sgst_amount": str(sgst),
            "igst_amount": str(igst),
            "cess_amount": str(cess),
            "tax_amount": str(tax_total),
            "round_off": str(self._dec2(pv.round_off)),
            "grand_total": str(self._dec2(pv.grand_total)),
            "amount_paid": str(pay_info["amount_paid"]),
            "discount_received": str(pay_info["discount_received"]),
            "outstanding_balance": str(pay_info["outstanding_balance"]),
            "payment_status": pay_info["payment_status"],
            "is_draft": pv.is_draft or 0,
            "is_cancelled": pv.is_cancelled or 0,
            "item_count": item_count,
            "journal_id": journal_id,
            "created_by": pv.created_by,
            "created_at": pv.created_at.isoformat() if pv.created_at else None,
            "items": items_list if include_items else [],
        }

    def save_purchase_voucher(
        self,
        company_id: str,
        user_id: Optional[str],
        purchase_data: Dict[str, Any],
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Atomically creates and posts a Traditional Billing Purchase Voucher:
        1. Validates supplier (Creditor/Both), products, quantities, rates, discounts & GST.
        2. Protects against duplicate submissions via idempotency_key & (supplier_id, supplier_invoice_no).
        3. Validates open accounting period before allocating sequence.
        4. Persists PurchaseVoucher, PurchaseVoucherItem(s), and PurchasePriceHistory using Decimal.
        5. Increases branch StockBalance exactly once & appends StockMovement (PURCHASE).
        6. Updates weighted-average Item.cogs_amount while preserving historical rates.
        7. Posts balanced double-entry GL journal via TraditionalAccountingService.record_purchase_journal.
        8. Writes AuditLog and commits atomically (or rolls back completely on any failure).
        """
        if not company_id:
            raise PurchaseValidationError("company_id is required.")
        if not isinstance(purchase_data, dict):
            raise PurchaseValidationError("purchase_data must be a dictionary.")

        supplier_id = str(
            purchase_data.get("supplier_id")
            or purchase_data.get("supplier_account_id")
            or ""
        ).strip()
        if not supplier_id:
            raise PurchaseValidationError("Supplier is required.")

        supp_inv_no = str(purchase_data.get("supplier_invoice_no") or "").strip()
        if not supp_inv_no:
            raise PurchaseValidationError("Supplier invoice / bill number is required.")

        raw_items = purchase_data.get("items") or []
        if not isinstance(raw_items, list) or len(raw_items) == 0:
            raise PurchaseValidationError("Purchase voucher must contain at least one line item.")

        vch_date = str(
            purchase_data.get("vch_date")
            or purchase_data.get("voucher_date")
            or utc_now().strftime("%Y-%m-%d")
        ).strip()
        supp_inv_date = str(purchase_data.get("supplier_invoice_date") or vch_date).strip()
        series = str(purchase_data.get("series") or "Main").strip() or "Main"
        seq_series = f"PUR_{series}"

        pm_raw = str(purchase_data.get("payment_type") or purchase_data.get("payment_mode") or "CREDIT").strip().upper()
        if pm_raw not in ("CREDIT", "CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"):
            raise PurchaseValidationError(f"Unsupported payment mode '{pm_raw}'.")
        is_immediate_paid = pm_raw != "CREDIT"

        freight_charges = self._dec2(purchase_data.get("freight_charges"), "0.00", "freight_charges")
        handling_charges = self._dec2(purchase_data.get("handling_charges"), "0.00", "handling_charges")
        if freight_charges < Decimal("0.00") or handling_charges < Decimal("0.00"):
            raise PurchaseValidationError("Freight and handling charges cannot be negative.")
        extra_input = self._dec2(purchase_data.get("additional_expenses"), "0.00", "additional_expenses")
        additional_expenses = (freight_charges + handling_charges + extra_input).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        purchase_type = str(purchase_data.get("purchase_type") or "GST Purchase").strip()
        is_non_gst = any(k in purchase_type.lower() for k in ("non-gst", "non_gst", "exempt", "unregistered"))

        raw_idemp = purchase_data.get("idempotency_key")
        clean_idemp = str(raw_idemp).strip() if raw_idemp and str(raw_idemp).strip() else None

        with self.db.session_scope() as session:
            # 0. Verify schema prerequisite
            inspector = inspect(session.connection())
            for req_tbl in ("purchase_vouchers", "purchase_voucher_items", "purchase_price_history"):
                if not inspector.has_table(req_tbl):
                    raise RelationalSchemaMissingError(
                        f"Database schema prerequisite missing: Table '{req_tbl}' does not exist. "
                        "Please apply migration 010 before saving Traditional Purchases."
                    )

            # 1. Idempotency replay protection
            if clean_idemp:
                cand_logs = session.scalars(
                    select(AuditLog).where(
                        and_(
                            AuditLog.company_id == company_id,
                            AuditLog.event_type == "PURCHASE_VOUCHER_CREATED",
                            AuditLog.payload_json.like(f'%"{clean_idemp}"%'),
                        )
                    )
                ).all()
                for clog in cand_logs:
                    try:
                        cpayload = json.loads(clog.payload_json or "{}")
                    except Exception:
                        continue
                    if cpayload.get("idempotency_key") == clean_idemp and clog.entity_id:
                        existing_pv = session.scalar(
                            select(PurchaseVoucher)
                            .options(joinedload(PurchaseVoucher.items))
                            .where(
                                and_(
                                    PurchaseVoucher.company_id == company_id,
                                    PurchaseVoucher.id == clog.entity_id,
                                )
                            )
                        )
                        if existing_pv:
                            res = self._purchase_voucher_to_dict(existing_pv, session, include_items=True)
                            res["is_idempotent_replay"] = True
                            return res

            # 2. Validate company & branch context
            company = session.scalar(select(Company).where(Company.id == company_id))
            if not company:
                raise PurchaseValidationError(f"Company '{company_id}' not found.")
            explicit_branch_id = str(branch_id or purchase_data.get("branch_id") or "").strip()
            if explicit_branch_id:
                explicit_branch = session.scalar(
                    select(Branch).where(
                        and_(Branch.company_id == company_id, Branch.id == explicit_branch_id)
                    )
                )
                if not explicit_branch:
                    raise PurchaseValidationError(
                        f"Branch '{explicit_branch_id}' does not belong to company '{company_id}'."
                    )
                resolved_branch_id = explicit_branch.id
            else:
                resolved_branch_id = self._resolve_branch_id(session, company_id, None)
            fy = str(
                purchase_data.get("financial_year")
                or self.derive_financial_year(vch_date, fallback_fy=company.fin_year)
            ).strip()

            # 3. Validate supplier account (strictly Creditor / Both in same company)
            supplier = session.scalar(
                select(Account).where(and_(Account.company_id == company_id, Account.id == supplier_id))
            )
            if not supplier:
                raise PurchaseValidationError(
                    f"Supplier account '{supplier_id}' not found for company '{company_id}'."
                )
            if not supplier.is_active:
                raise PurchaseValidationError(f"Supplier '{supplier.name}' is inactive.")
            if not is_creditor_account_type(supplier.account_type):
                raise PurchaseValidationError(
                    f"Account '{supplier.name}' ({supplier.account_type}) is not a supplier (Creditor/Both) account."
                )

            # 4. Duplicate supplier bill number check (non-cancelled)
            dup_bill = session.scalar(
                select(PurchaseVoucher.id).where(
                    and_(
                        PurchaseVoucher.company_id == company_id,
                        PurchaseVoucher.supplier_id == supplier.id,
                        func.lower(PurchaseVoucher.supplier_invoice_no) == supp_inv_no.lower(),
                        PurchaseVoucher.is_cancelled == 0,
                    )
                )
            )
            if dup_bill:
                raise DuplicatePurchaseError(
                    f"Duplicate supplier bill '{supp_inv_no}' already exists for supplier '{supplier.name}'."
                )

            # 5. Validate open accounting period BEFORE mutating sequences
            self.accounting_service.validate_period_is_open(company_id, vch_date, session=session)

            # 6. Validate and calculate line items using exact Decimal arithmetic
            comp_state = str(company.state or "Tamilnadu").strip()
            supp_state = str(purchase_data.get("supplier_state") or supplier.state or comp_state).strip()
            place_of_supply = str(purchase_data.get("place_of_supply") or supp_state or comp_state).strip()
            is_interstate = comp_state.lower() != place_of_supply.lower()

            calc_lines: List[Dict[str, Any]] = []
            gross_total = Decimal("0.00")
            discount_total = Decimal("0.00")
            taxable_total = Decimal("0.00")
            cgst_total = Decimal("0.00")
            sgst_total = Decimal("0.00")
            igst_total = Decimal("0.00")

            for idx, raw_it in enumerate(raw_items, start=1):
                if not isinstance(raw_it, dict):
                    raise PurchaseValidationError(f"Line {idx}: item entry must be an object.")
                item_id = raw_it.get("item_id") or raw_it.get("id")
                sku = str(raw_it.get("sku") or "").strip()
                name = str(raw_it.get("name") or raw_it.get("item_name") or "").strip()

                item_rec = None
                if item_id:
                    item_rec = session.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.id == str(item_id).strip()))
                    )
                if not item_rec and sku:
                    item_rec = session.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.sku == sku.upper()))
                    )
                if not item_rec and name:
                    item_rec = session.scalar(
                        select(Item).where(and_(Item.company_id == company_id, Item.name.ilike(name)))
                    )

                if not item_rec:
                    raise PurchaseValidationError(
                        f"Line {idx}: Product '{name or sku or item_id}' does not exist in company catalogue."
                    )
                if not item_rec.is_active:
                    raise PurchaseValidationError(
                        f"Line {idx}: Product '{item_rec.name}' is inactive and cannot be purchased."
                    )

                qty = self._dec3(raw_it.get("qty") if raw_it.get("qty") is not None else raw_it.get("quantity"), "0.000", f"Line {idx} qty")
                free_qty = self._dec3(raw_it.get("free_qty"), "0.000", f"Line {idx} free_qty")
                if qty < Decimal("0.000") or free_qty < Decimal("0.000") or (qty + free_qty) <= Decimal("0.000"):
                    raise PurchaseValidationError(f"Line {idx} ('{item_rec.name}'): Quantity must be greater than zero.")

                raw_rate = (
                    raw_it.get("purchase_rate")
                    if raw_it.get("purchase_rate") is not None
                    else raw_it.get("rate")
                    if raw_it.get("rate") is not None
                    else raw_it.get("cost_rate")
                    if raw_it.get("cost_rate") is not None
                    else raw_it.get("price")
                )
                rate = self._dec2(raw_rate, "0.00", f"Line {idx} purchase_rate")
                if rate < Decimal("0.00"):
                    raise PurchaseValidationError(f"Line {idx} ('{item_rec.name}'): Purchase rate cannot be negative.")

                raw_disc = (
                    raw_it.get("discount_percent")
                    if raw_it.get("discount_percent") is not None
                    else raw_it.get("discount_pct")
                )
                disc_pct = self._dec2(raw_disc, "0.00", f"Line {idx} discount_percent")
                if disc_pct < Decimal("0.00") or disc_pct > Decimal("100.00"):
                    raise PurchaseValidationError(
                        f"Line {idx} ('{item_rec.name}'): Discount percent must be between 0 and 100."
                    )

                if is_non_gst:
                    tax_rate = Decimal("0.00")
                else:
                    raw_tax = raw_it.get("tax_rate") if raw_it.get("tax_rate") is not None else item_rec.tax_rate_percent
                    tax_rate = self._dec2(raw_tax, "0.00", f"Line {idx} tax_rate")
                    if tax_rate < Decimal("0.00") or tax_rate > Decimal("100.00"):
                        raise PurchaseValidationError(
                            f"Line {idx} ('{item_rec.name}'): Tax rate must be between 0 and 100."
                        )

                line_gross = (qty * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                line_disc = (line_gross * (disc_pct / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                line_taxable = (line_gross - line_disc).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                line_tax = (line_taxable * (tax_rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                if is_interstate:
                    l_cgst = Decimal("0.00")
                    l_sgst = Decimal("0.00")
                    l_igst = line_tax
                else:
                    l_cgst = (line_tax / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    l_sgst = (line_tax - l_cgst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    l_igst = Decimal("0.00")

                line_total = (line_taxable + line_tax).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                gross_total += line_gross
                discount_total += line_disc
                taxable_total += line_taxable
                cgst_total += l_cgst
                sgst_total += l_sgst
                igst_total += l_igst

                primary_bc = None
                if getattr(item_rec, "barcodes", None):
                    primary_bc = item_rec.barcodes[0].barcode

                calc_lines.append({
                    "sn": idx,
                    "item": item_rec,
                    "item_id": item_rec.id,
                    "name": item_rec.name,
                    "barcode": str(raw_it.get("barcode") or primary_bc or item_rec.sku or "").strip() or None,
                    "hsn": str(raw_it.get("hsn") or item_rec.hsn or "").strip() or None,
                    "qty": qty,
                    "free_qty": free_qty,
                    "unit": str(raw_it.get("unit") or item_rec.unit or "Pcs.").strip(),
                    "purchase_rate": rate,
                    "discount_percent": disc_pct,
                    "discount_amount": line_disc,
                    "taxable_amount": line_taxable,
                    "tax_rate": tax_rate,
                    "cgst_amount": l_cgst,
                    "sgst_amount": l_sgst,
                    "igst_amount": l_igst,
                    "line_total": line_total,
                    "batch_no": str(raw_it.get("batch_no") or "").strip() or None,
                    "expiry_date": str(raw_it.get("expiry_date") or "").strip() or None,
                    "is_service": self._is_service_item(item_rec, raw_it),
                    "landed_cost": rate,
                })

            # Apportion additional expenses (freight + handling) into per-unit landed cost
            line_count_dec = Decimal(str(len(calc_lines)))
            for cl in calc_lines:
                eff_qty = cl["qty"] + cl["free_qty"]
                if taxable_total > Decimal("0.00") and additional_expenses > Decimal("0.00"):
                    share = additional_expenses * (cl["taxable_amount"] / taxable_total)
                elif additional_expenses > Decimal("0.00") and line_count_dec > Decimal("0.00"):
                    share = additional_expenses / line_count_dec
                else:
                    share = Decimal("0.00")
                if eff_qty > Decimal("0.000"):
                    cl["landed_cost"] = ((cl["taxable_amount"] + share) / eff_qty).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )

            total_tax = (cgst_total + sgst_total + igst_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            raw_grand = (taxable_total + total_tax + additional_expenses).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            grand_total = raw_grand.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            round_off = (grand_total - raw_grand).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

            # 7. Atomic, concurrency-safe Purchase Voucher Number allocation
            seq_query = select(VoucherSequence).where(
                and_(
                    VoucherSequence.company_id == company_id,
                    VoucherSequence.branch_id == resolved_branch_id,
                    VoucherSequence.financial_year == fy,
                    VoucherSequence.series == seq_series,
                )
            )
            if not self.db.is_sqlite:
                seq_query = seq_query.with_for_update()
            seq_row = session.scalar(seq_query)

            current_seq = seq_row.current_number if seq_row else 0
            max_pv_seq = self._max_purchase_voucher_seq(session, company_id)
            max_audit_seq = self._scan_audit_log_max_purchase_seq(session, company_id, series, financial_year=fy)

            vch_cfg = voucher_numbering_service.get_traditional_config(
                company_id, "purchase_invoice", branch_id=resolved_branch_id, series=series
            )
            if vch_cfg.get("is_custom_enabled"):
                start_num = int(vch_cfg.get("start_number") or 1)
                allocated_seq = max(current_seq, max_pv_seq, max_audit_seq, start_num - 1) + 1
                padding = int(vch_cfg.get("padding") or 6)
                prefix = vch_cfg.get("prefix") or "PUR-"
                br_obj = session.scalar(select(Branch).where(Branch.id == resolved_branch_id))
                br_code = br_obj.code if br_obj and br_obj.code else "BR01"
                vch_no = voucher_numbering_service.format_voucher_number(vch_cfg, allocated_seq, fy, br_code)
                while session.scalar(
                    select(PurchaseVoucher.id).where(
                        and_(PurchaseVoucher.company_id == company_id, PurchaseVoucher.vch_no == vch_no)
                    )
                ):
                    allocated_seq += 1
                    vch_no = voucher_numbering_service.format_voucher_number(vch_cfg, allocated_seq, fy, br_code)
            else:
                allocated_seq = max(current_seq, max_pv_seq, max_audit_seq, 0) + 1
                padding = seq_row.padding if seq_row and seq_row.padding else 6
                prefix = seq_row.prefix if seq_row and seq_row.prefix is not None else "PUR-"
                vch_no = f"{prefix}{allocated_seq:0{padding}d}"
                while session.scalar(
                    select(PurchaseVoucher.id).where(
                        and_(PurchaseVoucher.company_id == company_id, PurchaseVoucher.vch_no == vch_no)
                    )
                ):
                    allocated_seq += 1
                    vch_no = f"{prefix}{allocated_seq:0{padding}d}"

            if not seq_row:
                seq_row = VoucherSequence(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    branch_id=resolved_branch_id,
                    financial_year=fy,
                    series=seq_series,
                    current_number=allocated_seq,
                    prefix=prefix,
                    padding=padding,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                session.add(seq_row)
            else:
                seq_row.current_number = allocated_seq
                seq_row.updated_at = utc_now()
            session.flush()

            # Resolve valid User FK (if user exists in company)
            valid_user_id = None
            created_by_label = str(user_id or "Admin")
            if user_id:
                u_obj = session.scalar(
                    select(User).where(and_(User.company_id == company_id, User.id == user_id))
                )
                if u_obj:
                    valid_user_id = u_obj.id
                    created_by_label = u_obj.username or u_obj.id

            # 8. Insert PurchaseVoucher header
            voucher_id = str(uuid.uuid4())
            amt_paid = grand_total if is_immediate_paid else Decimal("0.00")
            outstanding_bal = Decimal("0.00") if is_immediate_paid else grand_total

            pv = PurchaseVoucher(
                id=voucher_id,
                company_id=company_id,
                branch_id=resolved_branch_id,
                godown_id=str(purchase_data.get("godown_id") or "").strip() or None,
                vch_no=vch_no,
                supplier_invoice_no=supp_inv_no,
                supplier_invoice_date=supp_inv_date,
                vch_date=vch_date,
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                supplier_gstin=supplier.gstin,
                supplier_address=supplier.address,
                supplier_state=supp_state,
                place_of_supply=place_of_supply,
                payment_type=pm_raw,
                due_date=str(purchase_data.get("due_date") or "").strip() or None,
                purchase_type="Non-GST Purchase" if is_non_gst else purchase_type,
                narration=str(purchase_data.get("narration") or "").strip() or None,
                gross_amount=gross_total,
                discount_total=discount_total,
                additional_expenses=additional_expenses,
                freight_charges=freight_charges,
                handling_charges=handling_charges,
                taxable_amount=taxable_total,
                cgst_amount=cgst_total,
                sgst_amount=sgst_total,
                igst_amount=igst_total,
                cess_amount=Decimal("0.00"),
                round_off=round_off,
                grand_total=grand_total,
                amount_paid=amt_paid,
                outstanding_balance=outstanding_bal,
                is_draft=0,
                is_cancelled=0,
                created_by=created_by_label,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
            session.add(pv)
            session.flush()

            # 9. Insert PurchaseVoucherItem(s), PurchasePriceHistory, Inventory Inward & WAC
            stock_movements_count = 0
            for cl in calc_lines:
                item_rec: Item = cl["item"]
                pv_item = PurchaseVoucherItem(
                    id=str(uuid.uuid4()),
                    voucher_id=voucher_id,
                    item_id=item_rec.id,
                    sn=cl["sn"],
                    name=cl["name"],
                    item_name=cl["name"],
                    barcode=cl["barcode"],
                    hsn=cl["hsn"],
                    qty=cl["qty"],
                    free_qty=cl["free_qty"],
                    unit=cl["unit"],
                    purchase_rate=cl["purchase_rate"],
                    discount_percent=cl["discount_percent"],
                    discount_amount=cl["discount_amount"],
                    taxable_amount=cl["taxable_amount"],
                    tax_rate=cl["tax_rate"],
                    cgst_amount=cl["cgst_amount"],
                    sgst_amount=cl["sgst_amount"],
                    igst_amount=cl["igst_amount"],
                    cess_amount=Decimal("0.00"),
                    landed_cost=cl["landed_cost"],
                    line_total=cl["line_total"],
                    batch_no=cl["batch_no"],
                    expiry_date=cl["expiry_date"],
                )
                session.add(pv_item)

                # Historical rate lookup BEFORE adding new history entry
                prev_hist = session.scalar(
                    select(PurchasePriceHistory)
                    .where(
                        and_(
                            PurchasePriceHistory.company_id == company_id,
                            PurchasePriceHistory.item_id == item_rec.id,
                        )
                    )
                    .order_by(PurchasePriceHistory.purchase_date.desc(), PurchasePriceHistory.created_at.desc())
                    .limit(1)
                )
                prev_rate = self._dec2(prev_hist.purchase_rate) if prev_hist else Decimal("0.00")

                pph = PurchasePriceHistory(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    branch_id=resolved_branch_id,
                    item_id=item_rec.id,
                    supplier_id=supplier.id,
                    voucher_id=voucher_id,
                    voucher_number=vch_no,
                    supplier_invoice_no=supp_inv_no,
                    purchase_date=vch_date,
                    purchase_rate=cl["purchase_rate"],
                    qty=cl["qty"],
                    discount_percent=cl["discount_percent"],
                    tax_rate=cl["tax_rate"],
                    landed_cost=cl["landed_cost"],
                    previous_rate=prev_rate,
                    is_revision=0,
                    revision_notes="",
                    created_at=utc_now(),
                )
                session.add(pph)

                if not cl["is_service"]:
                    eff_qty = (cl["qty"] + cl["free_qty"]).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

                    # Compute pre-inward branch stock for Weighted Average Cost update
                    pre_bal_row = session.scalar(
                        select(StockBalance).where(
                            and_(
                                StockBalance.company_id == company_id,
                                StockBalance.branch_id == resolved_branch_id,
                                StockBalance.item_id == item_rec.id,
                            )
                        )
                    )
                    pre_qty = (
                        Decimal(pre_bal_row.current_qty_scaled) / Decimal("1000")
                        if pre_bal_row and pre_bal_row.current_qty_scaled > 0
                        else Decimal("0.000")
                    )

                    # Record stock inward atomically inside caller's session
                    self.inventory_service.record_stock_inward(
                        company_id=company_id,
                        branch_id=resolved_branch_id,
                        item_id=item_rec.id,
                        qty=eff_qty,
                        unit_cost=cl["landed_cost"],
                        reference_type="PURCHASE_VOUCHER",
                        reference_id=voucher_id,
                        idempotency_key=f"STOCK_IN:{voucher_id}:{item_rec.id}:{cl['sn']}",
                        notes=f"Purchase {vch_no} / Bill {supp_inv_no} ({supplier.name})",
                        user_id=valid_user_id,
                        session=session,
                    )
                    stock_movements_count += 1

                    # Update item COGS/valuation via Weighted Average Cost when landed_cost > 0
                    if cl["landed_cost"] > Decimal("0.00"):
                        old_cogs = self._dec2(item_rec.cogs_amount)
                        if pre_qty > Decimal("0.000") and old_cogs > Decimal("0.00"):
                            new_wac = (
                                ((pre_qty * old_cogs) + (eff_qty * cl["landed_cost"]))
                                / (pre_qty + eff_qty)
                            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        else:
                            new_wac = cl["landed_cost"]
                        item_rec.cogs_amount = new_wac
                        item_rec.updated_at = utc_now()

            session.flush()

            # 10. Double-Entry Accounting Integration
            journal_res = None
            if grand_total > Decimal("0.00"):
                self.accounting_service.ensure_standard_accounts(company_id, session=session)
                cash_or_bank_id = None
                if is_immediate_paid:
                    explicit_pay_acc = purchase_data.get("payment_account_id")
                    if explicit_pay_acc:
                        p_acc = session.scalar(
                            select(Account).where(
                                and_(Account.company_id == company_id, Account.id == str(explicit_pay_acc).strip())
                            )
                        )
                        if not p_acc:
                            raise PurchaseValidationError(
                                f"Payment account '{explicit_pay_acc}' not found in company '{company_id}'."
                            )
                        cash_or_bank_id = p_acc.id
                    else:
                        if pm_raw != "CASH":
                            cash_or_bank_id = self.accounting_service.ensure_default_bank_account(
                                company_id, session=session
                            )
                        else:
                            std_acc = session.scalar(
                                select(Account).where(
                                    and_(Account.company_id == company_id, Account.code == "CASH")
                                )
                            )
                            cash_or_bank_id = std_acc.id if std_acc else None

                purchase_expense_amt = (taxable_total + additional_expenses).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                journal_res = self.accounting_service.record_purchase_journal(
                    company_id=company_id,
                    branch_id=resolved_branch_id,
                    bill_id=voucher_id,
                    bill_number=vch_no,
                    bill_date=vch_date,
                    supplier_account_id=supplier.id,
                    purchase_amount=purchase_expense_amt,
                    input_cgst=cgst_total,
                    input_sgst=sgst_total,
                    input_igst=igst_total,
                    round_off=round_off,
                    is_cash_purchase=is_immediate_paid,
                    cash_or_bank_account_id=cash_or_bank_id,
                    narration=purchase_data.get("narration") or f"Purchase {vch_no} / Bill {supp_inv_no} ({supplier.name})",
                    user_id=valid_user_id,
                    session=session,
                )

            # 11. AuditLog
            audit_payload = {
                "voucher_id": voucher_id,
                "vch_no": vch_no,
                "sequence_number": allocated_seq,
                "series": series,
                "financial_year": fy,
                "supplier_id": supplier.id,
                "supplier_invoice_no": supp_inv_no,
                "vch_date": vch_date,
                "payment_type": pm_raw,
                "grand_total": str(grand_total),
                "journal_id": journal_res.get("id") if journal_res else None,
                "stock_movements_count": stock_movements_count,
                "idempotency_key": clean_idemp,
            }
            audit = AuditLog(
                id=str(uuid.uuid4()),
                company_id=company_id,
                user_id=valid_user_id,
                event_type="PURCHASE_VOUCHER_CREATED",
                entity_type="PURCHASE_VOUCHER",
                entity_id=voucher_id,
                payload_json=json.dumps(audit_payload),
                created_at=utc_now(),
            )
            session.add(audit)
            session.flush()

            session.refresh(pv)
            res = self._purchase_voucher_to_dict(
                pv,
                session,
                include_items=True,
                journal_id=journal_res.get("id") if journal_res else None,
            )
            res["stock_movements_count"] = stock_movements_count
            res["is_idempotent_replay"] = False
            return res

    def list_purchase_vouchers(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        search: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        supplier_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Lists Traditional Purchase Vouchers with dynamic payment status and tenant isolation."""
        if not company_id:
            raise ValueError("company_id is required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            query = select(PurchaseVoucher).where(
                and_(
                    PurchaseVoucher.company_id == company_id,
                    PurchaseVoucher.is_cancelled == 0,
                )
            )
            if branch_id:
                query = query.where(PurchaseVoucher.branch_id == branch_id)
            if supplier_id:
                query = query.where(PurchaseVoucher.supplier_id == supplier_id.strip())
            if from_date:
                query = query.where(PurchaseVoucher.vch_date >= from_date.strip())
            if to_date:
                query = query.where(PurchaseVoucher.vch_date <= to_date.strip())
            if search and search.strip():
                st = f"%{search.strip()}%"
                query = query.where(
                    or_(
                        PurchaseVoucher.vch_no.ilike(st),
                        PurchaseVoucher.supplier_invoice_no.ilike(st),
                        PurchaseVoucher.supplier_name.ilike(st),
                    )
                )

            query = query.order_by(PurchaseVoucher.vch_date.desc(), PurchaseVoucher.created_at.desc())
            query = query.limit(limit).offset(offset)

            vouchers = sess.scalars(query).all()
            results: List[Dict[str, Any]] = []
            target_status = status.strip().upper() if status and status.strip() else None
            if not vouchers:
                return results

            v_ids = [pv.id for pv in vouchers]
            v_nos = [pv.vch_no for pv in vouchers if pv.vch_no]

            # Batch-aggregate item counts, journal IDs, and posted payment allocations to avoid 3*N N+1 queries
            item_counts_map: Dict[str, int] = dict(
                sess.execute(
                    select(PurchaseVoucherItem.voucher_id, func.count(PurchaseVoucherItem.id))
                    .where(PurchaseVoucherItem.voucher_id.in_(v_ids))
                    .group_by(PurchaseVoucherItem.voucher_id)
                ).all()
            )
            journal_map: Dict[str, str] = dict(
                sess.execute(
                    select(JournalEntry.reference_id, JournalEntry.id).where(
                        and_(
                            JournalEntry.company_id == company_id,
                            JournalEntry.reference_type == "PURCHASE_BILL",
                            JournalEntry.reference_id.in_(v_ids),
                        )
                    )
                ).all()
            )
            alloc_rows = sess.execute(
                select(
                    PaymentAllocation.purchase_voucher_id,
                    PaymentAllocation.bill_number,
                    func.coalesce(func.sum(PaymentAllocation.allocated_amount), Decimal("0.00")),
                    func.coalesce(func.sum(PaymentAllocation.discount_amount), Decimal("0.00")),
                )
                .join(SupplierPayment, SupplierPayment.id == PaymentAllocation.payment_id)
                .where(
                    and_(
                        SupplierPayment.company_id == company_id,
                        SupplierPayment.status == "POSTED",
                        or_(
                            PaymentAllocation.purchase_voucher_id.in_(v_ids),
                            and_(
                                PaymentAllocation.purchase_voucher_id.is_(None),
                                PaymentAllocation.bill_number.in_(v_nos),
                            ),
                        ),
                    )
                )
                .group_by(PaymentAllocation.purchase_voucher_id, PaymentAllocation.bill_number)
            ).all()
            alloc_by_id: Dict[str, List[Decimal]] = {}
            alloc_by_no: Dict[str, List[Decimal]] = {}
            for a_pvid, a_bno, a_amt, a_disc in alloc_rows:
                amt_d = self._dec2(a_amt)
                disc_d = self._dec2(a_disc)
                if a_pvid:
                    cur = alloc_by_id.setdefault(a_pvid, [Decimal("0.00"), Decimal("0.00")])
                    cur[0] += amt_d
                    cur[1] += disc_d
                elif a_bno:
                    cur = alloc_by_no.setdefault(a_bno, [Decimal("0.00"), Decimal("0.00")])
                    cur[0] += amt_d
                    cur[1] += disc_d

            for pv in vouchers:
                gt = self._dec2(pv.grand_total, "0.00", "grand_total")
                pm_upper = str(pv.payment_type or "CREDIT").strip().upper()
                if pm_upper in ("CASH", "BANK", "UPI", "CARD", "NEFT", "RTGS", "CHEQUE"):
                    amt_paid, disc_rec, out_bal, p_status = gt, Decimal("0.00"), Decimal("0.00"), "PAID"
                else:
                    pair_id = alloc_by_id.get(pv.id, [Decimal("0.00"), Decimal("0.00")])
                    pair_no = alloc_by_no.get(pv.vch_no, [Decimal("0.00"), Decimal("0.00")])
                    amt_paid = (pair_id[0] + pair_no[0]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    disc_rec = (pair_id[1] + pair_no[1]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    settled = amt_paid + disc_rec
                    out_bal = max(Decimal("0.00"), gt - settled)
                    p_status = "PAID" if out_bal <= Decimal("0.00") else ("PARTIALLY PAID" if settled > Decimal("0.00") else "UNPAID")

                if target_status:
                    if target_status == "PARTIAL" and p_status != "PARTIALLY PAID":
                        continue
                    elif target_status != "PARTIAL" and p_status != target_status:
                        continue

                cgst = self._dec2(pv.cgst_amount)
                sgst = self._dec2(pv.sgst_amount)
                igst = self._dec2(pv.igst_amount)
                cess = self._dec2(pv.cess_amount)
                tax_total = (cgst + sgst + igst + cess).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                results.append({
                    "id": pv.id,
                    "company_id": pv.company_id,
                    "branch_id": pv.branch_id,
                    "godown_id": pv.godown_id,
                    "vch_no": pv.vch_no,
                    "voucher_number": pv.vch_no,
                    "supplier_invoice_no": pv.supplier_invoice_no,
                    "supplier_invoice_date": pv.supplier_invoice_date,
                    "vch_date": pv.vch_date,
                    "voucher_date": pv.vch_date,
                    "supplier_id": pv.supplier_id,
                    "supplier_name": pv.supplier_name,
                    "supplier_gstin": pv.supplier_gstin or "",
                    "supplier_address": pv.supplier_address or "",
                    "supplier_state": pv.supplier_state or "",
                    "place_of_supply": pv.place_of_supply or "",
                    "payment_type": pv.payment_type or "CREDIT",
                    "payment_mode": pv.payment_type or "CREDIT",
                    "due_date": pv.due_date,
                    "purchase_type": pv.purchase_type or "GST Purchase",
                    "narration": pv.narration or "",
                    "gross_amount": str(self._dec2(pv.gross_amount)),
                    "discount_total": str(self._dec2(pv.discount_total)),
                    "additional_expenses": str(self._dec2(pv.additional_expenses)),
                    "freight_charges": str(self._dec2(pv.freight_charges)),
                    "handling_charges": str(self._dec2(pv.handling_charges)),
                    "taxable_amount": str(self._dec2(pv.taxable_amount)),
                    "cgst_amount": str(cgst),
                    "sgst_amount": str(sgst),
                    "igst_amount": str(igst),
                    "cess_amount": str(cess),
                    "tax_amount": str(tax_total),
                    "round_off": str(self._dec2(pv.round_off)),
                    "grand_total": str(gt),
                    "amount_paid": str(amt_paid),
                    "discount_received": str(disc_rec),
                    "outstanding_balance": str(out_bal),
                    "payment_status": p_status,
                    "is_draft": pv.is_draft or 0,
                    "is_cancelled": pv.is_cancelled or 0,
                    "item_count": int(item_counts_map.get(pv.id, 0)),
                    "journal_id": journal_map.get(pv.id),
                    "created_by": pv.created_by,
                    "created_at": pv.created_at.isoformat() if pv.created_at else None,
                    "items": [],
                })

            if target_status:
                results = results[offset : offset + limit]
            return results

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_purchase_voucher_details(
        self,
        company_id: str,
        voucher_id: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Optional[Dict[str, Any]]:
        """Retrieves full Traditional Purchase Voucher header, line items, and dynamic payment status."""
        if not company_id or not voucher_id:
            raise ValueError("company_id and voucher_id are required.")

        def _execute(sess: Session) -> Optional[Dict[str, Any]]:
            query = (
                select(PurchaseVoucher)
                .options(joinedload(PurchaseVoucher.items))
                .where(
                    and_(
                        PurchaseVoucher.company_id == company_id,
                        PurchaseVoucher.id == voucher_id.strip(),
                    )
                )
            )
            if branch_id:
                query = query.where(PurchaseVoucher.branch_id == branch_id)
            pv = sess.scalar(query)
            if not pv:
                return None
            return self._purchase_voucher_to_dict(pv, sess, include_items=True)

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_latest_purchase_rate(
        self,
        company_id: str,
        item_id: str,
        supplier_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Resolves latest purchase rate precedence for a Traditional item:
        1. Same-supplier historical rate
        2. Cross-supplier historical rate
        3. Item master cogs_amount default
        """
        if not company_id or not item_id:
            raise ValueError("company_id and item_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            item = sess.scalar(
                select(Item).where(and_(Item.company_id == company_id, Item.id == item_id.strip()))
            )
            if not item:
                raise PurchaseValidationError(f"Item '{item_id}' not found for company '{company_id}'.")

            if supplier_id and supplier_id.strip():
                same_supp = sess.scalar(
                    select(PurchasePriceHistory)
                    .where(
                        and_(
                            PurchasePriceHistory.company_id == company_id,
                            PurchasePriceHistory.item_id == item.id,
                            PurchasePriceHistory.supplier_id == supplier_id.strip(),
                        )
                    )
                    .order_by(PurchasePriceHistory.purchase_date.desc(), PurchasePriceHistory.created_at.desc())
                    .limit(1)
                )
                if same_supp:
                    supp = sess.scalar(select(Account).where(Account.id == same_supp.supplier_id))
                    return {
                        "source": "same_supplier_history",
                        "precedence": "same_supplier_history",
                        "rate": str(self._dec2(same_supp.purchase_rate)),
                        "discount_pct": str(self._dec2(same_supp.discount_percent)),
                        "tax_rate": str(self._dec2(same_supp.tax_rate)),
                        "landed_cost": str(self._dec2(same_supp.landed_cost)),
                        "voucher_no": same_supp.voucher_number,
                        "last_vch_no": same_supp.voucher_number,
                        "last_purchase_date": same_supp.purchase_date,
                        "last_date": same_supp.purchase_date,
                        "supplier_name": supp.name if supp else "Current Supplier",
                    }

            cross_supp = sess.scalar(
                select(PurchasePriceHistory)
                .where(
                    and_(
                        PurchasePriceHistory.company_id == company_id,
                        PurchasePriceHistory.item_id == item.id,
                    )
                )
                .order_by(PurchasePriceHistory.purchase_date.desc(), PurchasePriceHistory.created_at.desc())
                .limit(1)
            )
            if cross_supp:
                supp = (
                    sess.scalar(select(Account).where(Account.id == cross_supp.supplier_id))
                    if cross_supp.supplier_id
                    else None
                )
                return {
                    "source": "cross_supplier_history",
                    "precedence": "cross_supplier_history",
                    "rate": str(self._dec2(cross_supp.purchase_rate)),
                    "discount_pct": str(self._dec2(cross_supp.discount_percent)),
                    "tax_rate": str(self._dec2(cross_supp.tax_rate)),
                    "landed_cost": str(self._dec2(cross_supp.landed_cost)),
                    "voucher_no": cross_supp.voucher_number,
                    "last_vch_no": cross_supp.voucher_number,
                    "last_purchase_date": cross_supp.purchase_date,
                    "last_date": cross_supp.purchase_date,
                    "supplier_name": supp.name if supp else "Previous Supplier",
                }

            return {
                "source": "item_master_default",
                "precedence": "item_master_default",
                "rate": str(self._dec2(item.cogs_amount)),
                "discount_pct": "0.00",
                "tax_rate": str(self._dec2(item.tax_rate_percent)),
                "landed_cost": str(self._dec2(item.cogs_amount)),
                "voucher_no": "",
                "last_vch_no": "",
                "last_purchase_date": "",
                "last_date": "",
                "supplier_name": "Item Master Default",
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def get_item_purchase_history(
        self,
        company_id: str,
        item_id: str,
        limit: int = 50,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Returns chronological historical purchase rates for an item in Traditional Billing."""
        if not company_id or not item_id:
            raise ValueError("company_id and item_id are required.")

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            rows = sess.scalars(
                select(PurchasePriceHistory)
                .where(
                    and_(
                        PurchasePriceHistory.company_id == company_id,
                        PurchasePriceHistory.item_id == item_id.strip(),
                    )
                )
                .order_by(PurchasePriceHistory.purchase_date.desc(), PurchasePriceHistory.created_at.desc())
                .limit(limit)
            ).all()

            supp_ids = {r.supplier_id for r in rows if r.supplier_id}
            supp_map: Dict[str, str] = {}
            if supp_ids:
                for acc in sess.scalars(
                    select(Account).where(and_(Account.company_id == company_id, Account.id.in_(supp_ids)))
                ).all():
                    supp_map[acc.id] = acc.name

            return [
                {
                    "id": r.id,
                    "voucher_id": r.voucher_id,
                    "voucher_no": r.voucher_number,
                    "voucher_number": r.voucher_number,
                    "supplier_invoice_no": r.supplier_invoice_no or "",
                    "supplier_id": r.supplier_id,
                    "supplier_name": supp_map.get(r.supplier_id, "Supplier"),
                    "purchase_date": r.purchase_date,
                    "purchase_rate": str(self._dec2(r.purchase_rate)),
                    "qty": str(self._dec3(r.qty)),
                    "discount_pct": str(self._dec2(r.discount_percent)),
                    "discount_percent": str(self._dec2(r.discount_percent)),
                    "tax_rate": str(self._dec2(r.tax_rate)),
                    "landed_cost": str(self._dec2(r.landed_cost)),
                    "previous_rate": str(self._dec2(r.previous_rate)),
                    "is_revision": r.is_revision or 0,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)


    # ==========================================================================
    # Traditional Billing Purchase Return (Debit Note) Lifecycle
    # ==========================================================================

    def get_purchase_voucher_for_return(
        self,
        company_id: str,
        voucher_id: str,
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Retrieves a posted Purchase Voucher with prior returned and available return quantities."""
        if not company_id or not voucher_id:
            raise PurchaseValidationError("company_id and voucher_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            pv = sess.scalar(
                select(PurchaseVoucher)
                .options(joinedload(PurchaseVoucher.items))
                .where(
                    and_(
                        PurchaseVoucher.company_id == company_id,
                        or_(PurchaseVoucher.id == voucher_id, PurchaseVoucher.vch_no == voucher_id),
                        PurchaseVoucher.is_cancelled == 0,
                        PurchaseVoucher.is_draft == 0,
                    )
                )
            )
            if not pv:
                raise PurchaseValidationError(
                    f"Purchase voucher '{voucher_id}' not found or is cancelled/draft in company '{company_id}'."
                )
            if branch_id and pv.branch_id and pv.branch_id != branch_id:
                raise PurchaseValidationError(f"Purchase voucher belongs to branch '{pv.branch_id}', not '{branch_id}'.")

            prior_rows = sess.execute(
                select(
                    PurchaseReturnItem.item_id,
                    func.coalesce(func.sum(PurchaseReturnItem.quantity), Decimal("0.000")),
                )
                .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnItem.return_id)
                .where(
                    and_(
                        PurchaseReturn.company_id == company_id,
                        PurchaseReturn.original_voucher_id == pv.id,
                        PurchaseReturn.status == "POSTED",
                    )
                )
                .group_by(PurchaseReturnItem.item_id)
            ).all()
            prior_map = {r[0]: Decimal(str(r[1])) for r in prior_rows if r[0]}

            items_out = []
            for it in sorted(pv.items or [], key=lambda x: x.sn or 0):
                purchased_qty = self._dec3(it.qty)
                prior_ret = prior_map.get(it.item_id, Decimal("0.000"))
                avail = max(Decimal("0.000"), purchased_qty - prior_ret)
                items_out.append({
                    "id": it.id,
                    "item_id": it.item_id,
                    "item_name": it.item_name,
                    "sku": getattr(it, "sku", "") or "",
                    "unit": getattr(it, "unit", "Pcs") or "Pcs",
                    "purchased_qty": str(purchased_qty),
                    "prior_returned_qty": str(prior_ret),
                    "available_return_qty": str(avail),
                    "purchase_rate": str(self._dec2(it.purchase_rate)),
                    "discount_percent": str(self._dec2(it.discount_percent)),
                    "tax_rate": str(self._dec2(it.tax_rate)),
                })

            return {
                "voucher_id": pv.id,
                "vch_no": pv.vch_no,
                "vch_date": pv.vch_date,
                "supplier_id": pv.supplier_id,
                "supplier_name": pv.supplier_name,
                "supplier_invoice_no": pv.supplier_invoice_no or "",
                "branch_id": pv.branch_id,
                "financial_year": getattr(pv, "financial_year", None) or self.derive_financial_year(pv.vch_date),
                "grand_total": str(self._dec2(pv.grand_total)),
                "items": items_out,
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def create_purchase_return(
        self,
        company_id: str,
        user_id: str,
        return_data: Dict[str, Any],
        branch_id: Optional[str] = None,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        Atomically creates a Traditional Purchase Return (Debit Note):
        - Validates supplier (canonical creditor), open period, and original voucher limits if linked.
        - Enforces total-tax-first CGST/SGST arithmetic (sgst = total_tax - cgst) and line-sum parity.
        - Deducts stock via TraditionalInventoryService.record_purchase_return(..., session=sess).
        - Posts balanced GL Debit Note journal via TraditionalAccountingService.record_purchase_return_journal().
        - Supports idempotency_key replay without duplicate stock/GL effects.
        """
        if not company_id or not user_id:
            raise PurchaseValidationError("company_id and user_id are required.")
        if not return_data or not isinstance(return_data, dict):
            raise PurchaseValidationError("return_data is required.")

        raw_items = return_data.get("items") or []
        if not raw_items:
            raise PurchaseValidationError("At least one return item is required.")

        clean_cid = str(company_id).strip()
        clean_uid = str(user_id).strip()
        orig_voucher_id = str(return_data.get("original_voucher_id") or "").strip() or None
        raw_idemp = str(return_data.get("idempotency_key") or "").strip() or None
        return_date = str(return_data.get("return_date") or return_data.get("vch_date") or utc_now().strftime("%Y-%m-%d")).strip()
        reason = str(return_data.get("reason") or return_data.get("narration") or "Goods returned to supplier").strip()
        allow_negative = bool(return_data.get("allow_negative_stock", False))

        def _execute(sess: Session) -> Dict[str, Any]:
            # Idempotency replay via StockMovement idempotency_key prefix
            if raw_idemp:
                idem_key_0 = f"PR:{clean_cid}:{raw_idemp}:0"
                existing_mv = sess.scalar(
                    select(StockMovement).where(
                        and_(
                            StockMovement.company_id == clean_cid,
                            StockMovement.idempotency_key == idem_key_0,
                        )
                    )
                )
                if existing_mv and existing_mv.reference_id:
                    replayed = self.get_purchase_return(clean_cid, existing_mv.reference_id, session=sess)
                    replayed["is_idempotent_replay"] = True
                    return replayed

            company = sess.get(Company, clean_cid)
            if not company:
                raise PurchaseValidationError(f"Company '{clean_cid}' not found.")

            # Period check
            self.accounting_service.validate_period_is_open(clean_cid, return_date, session=sess)

            # Resolve original voucher if linked
            orig_pv: Optional[PurchaseVoucher] = None
            prior_map: Dict[str, Decimal] = {}
            orig_rate_map: Dict[str, Tuple[Decimal, Decimal]] = {}
            if orig_voucher_id:
                orig_pv = sess.scalar(
                    select(PurchaseVoucher)
                    .options(joinedload(PurchaseVoucher.items))
                    .where(
                        and_(
                            PurchaseVoucher.company_id == clean_cid,
                            PurchaseVoucher.id == orig_voucher_id,
                            PurchaseVoucher.is_cancelled == 0,
                        )
                    )
                )
                if not orig_pv:
                    raise PurchaseValidationError(f"Original purchase voucher '{orig_voucher_id}' not found.")
                for pv_it in orig_pv.items or []:
                    if pv_it.item_id:
                        orig_rate_map[pv_it.item_id] = (
                            self._dec3(pv_it.qty),
                            self._dec2(pv_it.tax_rate),
                        )
                prior_rows = sess.execute(
                    select(
                        PurchaseReturnItem.item_id,
                        func.coalesce(func.sum(PurchaseReturnItem.quantity), Decimal("0.000")),
                    )
                    .join(PurchaseReturn, PurchaseReturn.id == PurchaseReturnItem.return_id)
                    .where(
                        and_(
                            PurchaseReturn.company_id == clean_cid,
                            PurchaseReturn.original_voucher_id == orig_pv.id,
                            PurchaseReturn.status == "POSTED",
                        )
                    )
                    .group_by(PurchaseReturnItem.item_id)
                ).all()
                prior_map = {r[0]: Decimal(str(r[1])) for r in prior_rows if r[0]}

            supplier_id = str(return_data.get("supplier_id") or (orig_pv.supplier_id if orig_pv else "") or "").strip()
            if not supplier_id:
                raise PurchaseValidationError("supplier_id is required.")

            supplier = sess.scalar(
                select(Account).where(and_(Account.company_id == clean_cid, Account.id == supplier_id))
            )
            if not supplier or not is_creditor_account_type(supplier.account_type):
                raise PurchaseValidationError("Valid creditor supplier account is required for purchase return.")

            resolved_branch_id = str(
                branch_id or return_data.get("branch_id") or (orig_pv.branch_id if orig_pv else "") or ""
            ).strip()
            if not resolved_branch_id:
                br = sess.scalar(select(Branch).where(Branch.company_id == clean_cid).limit(1))
                if not br:
                    raise PurchaseValidationError("No branch found for company.")
                resolved_branch_id = br.id

            fy = str(return_data.get("financial_year") or (getattr(orig_pv, "financial_year", None) if orig_pv else None) or getattr(company, "financial_year", None) or self.derive_financial_year(return_date))
            is_interstate = False
            if supplier.state and company.state:
                is_interstate = supplier.state.strip().lower() != company.state.strip().lower()
            elif return_data.get("is_interstate") is not None:
                is_interstate = bool(return_data.get("is_interstate"))

            calc_lines = []
            total_taxable = Decimal("0.00")
            total_cgst = Decimal("0.00")
            total_sgst = Decimal("0.00")
            total_igst = Decimal("0.00")

            for idx, line in enumerate(raw_items):
                iid = str(line.get("item_id") or "").strip()
                if not iid:
                    raise PurchaseValidationError(f"Row {idx + 1}: item_id is required.")
                item_rec = sess.scalar(select(Item).where(and_(Item.company_id == clean_cid, Item.id == iid)))
                if not item_rec:
                    raise PurchaseValidationError(f"Row {idx + 1}: item '{iid}' not found.")

                qty = self._dec3(line.get("quantity") if line.get("quantity") is not None else line.get("qty"), field_name="Quantity")
                if qty <= Decimal("0.000"):
                    raise PurchaseValidationError(f"Row {idx + 1}: return quantity must be positive.")

                if orig_pv:
                    if iid not in orig_rate_map:
                        raise PurchaseValidationError(f"Item '{item_rec.name}' was not on original purchase voucher.")
                    purchased_qty, orig_tax = orig_rate_map[iid]
                    already_ret = prior_map.get(iid, Decimal("0.000"))
                    if qty > (purchased_qty - already_ret):
                        raise PurchaseValidationError(
                            f"Return qty {qty} exceeds available {purchased_qty - already_ret} for '{item_rec.name}'."
                        )
                    prior_map[iid] = already_ret + qty

                rate = self._dec2(
                    line.get("rate") if line.get("rate") is not None else (
                        line.get("purchase_rate") if line.get("purchase_rate") is not None else item_rec.purchase_price
                    ),
                    field_name="Purchase Rate",
                )
                tax_rate = self._dec2(
                    line.get("gst_rate") if line.get("gst_rate") is not None else (
                        line.get("tax_rate") if line.get("tax_rate") is not None else item_rec.tax_rate_percent
                    ),
                    default="0.00",
                    field_name="Tax Rate",
                )

                taxable = (qty * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                line_tax = (taxable * (tax_rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if is_interstate:
                    l_cgst = Decimal("0.00")
                    l_sgst = Decimal("0.00")
                    l_igst = line_tax
                else:
                    l_cgst = (line_tax / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    l_sgst = line_tax - l_cgst
                    l_igst = Decimal("0.00")

                line_tot = taxable + l_cgst + l_sgst + l_igst
                total_taxable += taxable
                total_cgst += l_cgst
                total_sgst += l_sgst
                total_igst += l_igst

                calc_lines.append({
                    "idx": idx,
                    "item": item_rec,
                    "qty": qty,
                    "rate": rate,
                    "taxable": taxable,
                    "tax_rate": tax_rate,
                    "cgst": l_cgst,
                    "sgst": l_sgst,
                    "igst": l_igst,
                    "line_total": line_tot,
                })

            grand_total = (total_taxable + total_cgst + total_sgst + total_igst).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            round_off = Decimal("0.00")

            # Sequential voucher number via VoucherSequence (series="PURCHASE_RETURN")
            seq_row = sess.scalar(
                select(VoucherSequence).where(
                    and_(
                        VoucherSequence.company_id == clean_cid,
                        VoucherSequence.branch_id == resolved_branch_id,
                        VoucherSequence.financial_year == fy,
                        VoucherSequence.series == "PURCHASE_RETURN",
                    )
                )
            )
            if not seq_row:
                seq_row = VoucherSequence(
                    id=str(uuid.uuid4()),
                    company_id=clean_cid,
                    branch_id=resolved_branch_id,
                    financial_year=fy,
                    series="PURCHASE_RETURN",
                    prefix="PR-",
                    current_number=0,
                    padding=6,
                )
                sess.add(seq_row)
                sess.flush()
            seq_row.current_number += 1
            vch_no = f"{seq_row.prefix}{str(seq_row.current_number).zfill(seq_row.padding or 6)}"

            return_id = str(uuid.uuid4())
            pr = PurchaseReturn(
                id=return_id,
                company_id=clean_cid,
                branch_id=resolved_branch_id,
                financial_year=fy,
                voucher_number=vch_no,
                return_date=return_date,
                original_voucher_id=orig_voucher_id,
                supplier_id=supplier.id,
                supplier_name=supplier.name,
                narration=reason,
                taxable_amount=total_taxable,
                cgst_amount=total_cgst,
                sgst_amount=total_sgst,
                igst_amount=total_igst,
                round_off=round_off,
                grand_total=grand_total,
                status="POSTED",
                created_by=clean_uid,
                created_at=utc_now(),
            )
            sess.add(pr)
            sess.flush()

            stock_movements_count = 0
            for cl in calc_lines:
                item_rec: Item = cl["item"]
                pri = PurchaseReturnItem(
                    id=str(uuid.uuid4()),
                    return_id=return_id,
                    item_id=item_rec.id,
                    item_name=item_rec.name,
                    quantity=cl["qty"],
                    purchase_rate=cl["rate"],
                    taxable_amount=cl["taxable"],
                    tax_rate=cl["tax_rate"],
                    cgst_amount=cl["cgst"],
                    sgst_amount=cl["sgst"],
                    igst_amount=cl["igst"],
                    line_total=cl["line_total"],
                )
                sess.add(pri)

                is_service = bool(item_rec.tax_category and str(item_rec.tax_category).lower() in ("service", "services"))
                if not is_service:
                    mv_idem = f"PR:{clean_cid}:{raw_idemp}:{cl['idx']}" if raw_idemp else f"PR:{return_id}:{cl['idx']}"
                    self.inventory_service.record_purchase_return(
                        company_id=clean_cid,
                        branch_id=resolved_branch_id,
                        item_id=item_rec.id,
                        qty=cl["qty"],
                        allow_negative_stock=allow_negative,
                        unit_cost=cl["rate"],
                        reference_type="PURCHASE_RETURN",
                        reference_id=return_id,
                        idempotency_key=mv_idem,
                        notes=f"Purchase Return {vch_no} ({supplier.name})",
                        user_id=clean_uid,
                        session=sess,
                    )
                    stock_movements_count += 1

            journal_res = self.accounting_service.record_purchase_return_journal(
                company_id=clean_cid,
                branch_id=resolved_branch_id,
                return_id=return_id,
                return_number=vch_no,
                return_date=return_date,
                supplier_account_id=supplier.id,
                taxable_amount=total_taxable,
                input_cgst=total_cgst,
                input_sgst=total_sgst,
                input_igst=total_igst,
                round_off=round_off,
                narration=f"Purchase Return {vch_no}: {reason}",
                user_id=clean_uid,
                session=sess,
            )
            pr.journal_id = journal_res.get("id")

            sess.add(
                AuditLog(
                    id=str(uuid.uuid4()),
                    company_id=clean_cid,
                    user_id=clean_uid,
                    event_type="PURCHASE_RETURN_CREATED",
                    entity_type="PURCHASE_RETURN",
                    entity_id=return_id,
                    payload_json=json.dumps({
                        "voucher_number": vch_no,
                        "supplier_id": supplier.id,
                        "original_voucher_id": orig_voucher_id,
                        "grand_total": str(grand_total),
                        "stock_movements_count": stock_movements_count,
                    }),
                    created_at=utc_now(),
                )
            )
            sess.flush()

            res = self.get_purchase_return(clean_cid, return_id, session=sess)
            res["stock_movements_count"] = stock_movements_count
            res["journal_posted"] = bool(pr.journal_id)
            res["is_idempotent_replay"] = False
            return res

        if session is not None:
            return _execute(session)
        with self.db.session_scope() as sess:
            return _execute(sess)

    def get_purchase_return(
        self,
        company_id: str,
        return_id: str,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """Retrieves a committed Traditional Purchase Return (Debit Note) by ID or voucher_number."""
        if not company_id or not return_id:
            raise PurchaseValidationError("company_id and return_id are required.")

        def _execute(sess: Session) -> Dict[str, Any]:
            pr = sess.scalar(
                select(PurchaseReturn)
                .options(joinedload(PurchaseReturn.items))
                .where(
                    and_(
                        PurchaseReturn.company_id == company_id,
                        or_(PurchaseReturn.id == return_id, PurchaseReturn.voucher_number == return_id),
                    )
                )
            )
            if not pr:
                raise PurchaseValidationError(f"Purchase return '{return_id}' not found for company '{company_id}'.")

            return {
                "id": pr.id,
                "voucher_number": pr.voucher_number,
                "vch_no": pr.voucher_number,
                "return_date": pr.return_date,
                "vch_date": pr.return_date,
                "company_id": pr.company_id,
                "branch_id": pr.branch_id,
                "financial_year": pr.financial_year,
                "original_voucher_id": pr.original_voucher_id,
                "supplier_id": pr.supplier_id,
                "supplier_name": pr.supplier_name,
                "narration": pr.narration or "",
                "reason": pr.narration or "",
                "taxable_amount": str(self._dec2(pr.taxable_amount)),
                "cgst_amount": str(self._dec2(pr.cgst_amount)),
                "sgst_amount": str(self._dec2(pr.sgst_amount)),
                "igst_amount": str(self._dec2(pr.igst_amount)),
                "round_off": str(self._dec2(pr.round_off)),
                "grand_total": str(self._dec2(pr.grand_total)),
                "journal_id": pr.journal_id,
                "status": pr.status,
                "items": [
                    {
                        "id": it.id,
                        "item_id": it.item_id,
                        "item_name": it.item_name,
                        "quantity": str(self._dec3(it.quantity)),
                        "purchase_rate": str(self._dec2(it.purchase_rate)),
                        "taxable_amount": str(self._dec2(it.taxable_amount)),
                        "tax_rate": str(self._dec2(it.tax_rate)),
                        "cgst_amount": str(self._dec2(it.cgst_amount)),
                        "sgst_amount": str(self._dec2(it.sgst_amount)),
                        "igst_amount": str(self._dec2(it.igst_amount)),
                        "line_total": str(self._dec2(it.line_total)),
                    }
                    for it in (pr.items or [])
                ],
            }

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

    def list_purchase_returns(
        self,
        company_id: str,
        branch_id: Optional[str] = None,
        supplier_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        session: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Lists Traditional Purchase Returns for a company."""
        if not company_id:
            return []

        def _execute(sess: Session) -> List[Dict[str, Any]]:
            q = select(PurchaseReturn).where(PurchaseReturn.company_id == company_id)
            if branch_id:
                q = q.where(PurchaseReturn.branch_id == branch_id)
            if supplier_id:
                q = q.where(PurchaseReturn.supplier_id == supplier_id)
            q = q.order_by(PurchaseReturn.return_date.desc(), PurchaseReturn.created_at.desc()).limit(limit).offset(offset)
            rows = sess.scalars(q).all()
            return [
                {
                    "id": r.id,
                    "voucher_number": r.voucher_number,
                    "vch_no": r.voucher_number,
                    "return_date": r.return_date,
                    "supplier_id": r.supplier_id,
                    "supplier_name": r.supplier_name,
                    "original_voucher_id": r.original_voucher_id,
                    "grand_total": str(self._dec2(r.grand_total)),
                    "status": r.status,
                }
                for r in rows
            ]

        if session is not None:
            return _execute(session)
        with self.db.read_session_scope() as sess:
            return _execute(sess)

