"""
DATA IMPORT & MIGRATION ENGINE (Core Orchestration, Validation, Dry-Run & Reconciliation)
========================================================================================
Implements the 12-step Data Import & Migration Centre backend for Anti-Matrix Billing V2:
1. Persistent batch & mapping template management under DATA_DIR/migration_centre
2. Strict engine isolation: Traditional Billing vs Fast Billing POS
3. Synonym-based auto-mapping + canonical AccountGroup classification (ACCOUNT_GROUP_MAPPING_RULES)
4. Exact Decimal arithmetic, date normalization (ISO + Indian + Excel serial), tax-inclusive reverse calc
5. Blocking vs warning validation, closing-vs-opening & anti-double-counting cut-off guards
6. Truly isolated Dry Run on a disposable SQLite clone (0 production writes)
7. Dependency-ordered execution using authoritative existing domain services + pre-import snapshot rollback
8. Quantitative Source-vs-Destination Reconciliation, Unsupported Archive, & CSV-safe report export
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import and_, func, select

from core.configuration import config
from db.database import DatabaseManager, db_manager as default_fast_db
from db.traditional_database import (
    TraditionalDatabaseManager,
    traditional_db_manager as default_trad_db,
)
from db.traditional_models import (
    Account,
    AccountGroup,
    Branch,
    Company,
    CustomerReceipt,
    GstTaxConfiguration,
    Item,
    JournalEntry,
    PurchaseVoucher,
    Quotation,
    SaleInvoice,
    SaleReturn,
    StockBalance,
    StockMovement,
    SupplierPayment,
    User,
)
from services.account_service import AccountService
from services.catalogue_service import CatalogueService
from services.company_service import CompanyService
from services.data_import_parsers import (
    analyze_source_file,
    sanitize_csv_export_cell,
)
from services.gst_tax_config_service import GstTaxConfigService
from services.inventory_service import InventoryService
from services.supplier_service import SupplierService
from services.traditional_accounting_service import TraditionalAccountingService
from services.traditional_company_service import TraditionalCompanyService
from services.traditional_customer_credit_service import TraditionalCustomerCreditService
from services.traditional_customer_service import TraditionalCustomerService
from services.traditional_inventory_service import TraditionalInventoryService
from services.traditional_payment_service import TraditionalPaymentService
from services.traditional_product_service import TraditionalProductService
from services.traditional_quotation_service import TraditionalQuotationService

logger = logging.getLogger(__name__)

SUPPORTED_ENGINES = ("traditional", "fast_billing")

CATEGORY_EXECUTION_ORDER: Tuple[str, ...] = (
    "company_config",
    "branches_godowns",
    "tax_config",
    "chart_of_accounts",
    "customers",
    "suppliers",
    "products",
    "opening_balances",
    "opening_stock",
    "purchase_vouchers",
    "sales_invoices",
    "returns",
    "receipts_payments",
    "journals",
    "other_historical",
)

FAST_BILLING_SUPPORTED_CATEGORIES: Set[str] = {
    "company_config",
    "branches_godowns",
    "tax_config",
    "customers",
    "suppliers",
    "products",
    "opening_stock",
}

UNSUPPORTED_FIELDS_BY_ENGINE: Dict[str, Dict[str, Set[str]]] = {
    "traditional": {
        "company_config": {"pan", "phone", "email", "address", "currency"},
        "branches_godowns": {"address", "city", "state"},
        "customers": {"pan", "source_ref"},
        "suppliers": {"pan", "credit_limit", "payment_terms", "source_ref"},
        "products": {"min_stock", "reorder_level"},
        "returns": {"rate"},
    },
    "fast_billing": {
        "branches_godowns": {"city", "state"},
        "customers": {"pan", "credit_limit", "source_ref"},
        "suppliers": {"balance_type", "source_ref"},
    },
}

VALID_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
VALID_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
VALID_HSN_RE = re.compile(r"^[0-9]{2,8}$")

# Maps canonical source parent-group labels to exact STANDARD_ACCOUNT_GROUPS codes
ACCOUNT_GROUP_MAPPING_RULES: Dict[str, Tuple[str, str, str, str]] = {
    "sundry debtors": ("GRP_SUNDRY_DEBTORS", "Debtor", "ASSET", "DR"),
    "customers": ("GRP_SUNDRY_DEBTORS", "Debtor", "ASSET", "DR"),
    "accounts receivable": ("GRP_SUNDRY_DEBTORS", "Debtor", "ASSET", "DR"),
    "debtor": ("GRP_SUNDRY_DEBTORS", "Debtor", "ASSET", "DR"),
    "sundry creditors": ("GRP_SUNDRY_CREDITORS", "Creditor", "LIABILITY", "CR"),
    "suppliers": ("GRP_SUNDRY_CREDITORS", "Creditor", "LIABILITY", "CR"),
    "accounts payable": ("GRP_SUNDRY_CREDITORS", "Creditor", "LIABILITY", "CR"),
    "creditor": ("GRP_SUNDRY_CREDITORS", "Creditor", "LIABILITY", "CR"),
    "both": ("GRP_SUNDRY_DEBTORS", "Both", "ASSET", "DR"),
    "customer & supplier": ("GRP_SUNDRY_DEBTORS", "Both", "ASSET", "DR"),
    "cash-in-hand": ("GRP_CASH", "Cash", "ASSET", "DR"),
    "cash in hand": ("GRP_CASH", "Cash", "ASSET", "DR"),
    "cash": ("GRP_CASH", "Cash", "ASSET", "DR"),
    "petty cash": ("GRP_CASH", "Cash", "ASSET", "DR"),
    "bank accounts": ("GRP_BANK", "Bank", "ASSET", "DR"),
    "bank": ("GRP_BANK", "Bank", "ASSET", "DR"),
    "bank od a/c": ("GRP_BANK_OD", "Bank", "LIABILITY", "CR"),
    "bank od": ("GRP_BANK_OD", "Bank", "LIABILITY", "CR"),
    "bank occ": ("GRP_BANK_OD", "Bank", "LIABILITY", "CR"),
    "sales accounts": ("GRP_SALES", "Sales", "INCOME", "CR"),
    "sales": ("GRP_SALES", "Sales", "INCOME", "CR"),
    "revenue": ("GRP_SALES", "Sales", "INCOME", "CR"),
    "purchase accounts": ("GRP_PURCHASE", "Purchase", "EXPENSE", "DR"),
    "purchases": ("GRP_PURCHASE", "Purchase", "EXPENSE", "DR"),
    "purchase": ("GRP_PURCHASE", "Purchase", "EXPENSE", "DR"),
    "direct expenses": ("GRP_DIRECT_EXPENSES", "Expense", "EXPENSE", "DR"),
    "indirect expenses": ("GRP_INDIRECT_EXPENSES", "Expense", "EXPENSE", "DR"),
    "expenses": ("GRP_INDIRECT_EXPENSES", "Expense", "EXPENSE", "DR"),
    "direct incomes": ("GRP_DIRECT_INCOME", "Income", "INCOME", "CR"),
    "indirect incomes": ("GRP_INDIRECT_INCOME", "Income", "INCOME", "CR"),
    "other income": ("GRP_INDIRECT_INCOME", "Income", "INCOME", "CR"),
    "duties & taxes": ("GRP_DUTIES_TAXES", "Tax", "LIABILITY", "CR"),
    "output gst": ("GRP_OUTPUT_GST", "Tax", "LIABILITY", "CR"),
    "input gst": ("GRP_INPUT_GST", "Tax", "ASSET", "DR"),
    "fixed assets": ("GRP_FIXED_ASSETS", "Asset", "ASSET", "DR"),
    "current assets": ("GRP_CURR_ASSETS", "Asset", "ASSET", "DR"),
    "loans & advances (asset)": ("GRP_LOANS_ADV", "Asset", "ASSET", "DR"),
    "current liabilities": ("GRP_CURR_LIAB", "Liability", "LIABILITY", "CR"),
    "loans (liability)": ("GRP_LOANS_LIAB", "Liability", "LIABILITY", "CR"),
    "provisions": ("GRP_PROVISIONS", "Liability", "LIABILITY", "CR"),
    "capital account": ("GRP_CAPITAL", "Capital", "EQUITY", "CR"),
    "reserves & surplus": ("GRP_RESERVES", "Equity", "EQUITY", "CR"),
    "retained earnings": ("GRP_RETAINED_EARNINGS", "Equity", "EQUITY", "CR"),
    "stock-in-hand": ("GRP_STOCK", "Asset", "ASSET", "DR"),
}

TARGET_FIELDS_BY_CATEGORY: Dict[str, List[str]] = {
    "company_config": [
        "name", "gstin", "pan", "state", "address", "phone", "email", "fin_year", "currency",
    ],
    "branches_godowns": [
        "code", "name", "address", "city", "state", "is_active",
    ],
    "tax_config": [
        "default_gst_rate", "tax_regime", "gstin", "state", "reverse_charge",
    ],
    "chart_of_accounts": [
        "code", "name", "parent_group", "opening_balance", "balance_type",
        "gstin", "pan", "phone", "email", "address", "state",
    ],
    "customers": [
        "code", "name", "phone", "email", "address", "state", "gstin", "pan",
        "credit_limit", "credit_days", "opening_balance", "balance_type", "source_ref", "is_active",
    ],
    "suppliers": [
        "code", "name", "contact_person", "phone", "email", "address", "state", "gstin", "pan",
        "credit_limit", "payment_terms", "opening_balance", "balance_type", "source_ref", "is_active",
    ],
    "products": [
        "sku", "name", "barcode", "category", "unit", "hsn", "gst_rate",
        "purchase_price", "selling_price", "mrp", "min_sales_price", "min_stock", "reorder_level", "is_active",
    ],
    "opening_balances": [
        "account_code", "account_name", "parent_group", "amount", "balance_type",
        "closing_balance", "voucher_date",
    ],
    "opening_stock": [
        "sku", "item_name", "branch_code", "qty", "unit_cost", "opening_value", "notes",
    ],
    "purchase_vouchers": [
        "voucher_number", "vch_date", "supplier_name", "supplier_code", "supplier_invoice_no",
        "supplier_invoice_date", "payment_mode", "sku", "item_name", "qty", "purchase_rate",
        "discount_percent", "tax_rate", "line_total", "freight_charges", "narration",
    ],
    "sales_invoices": [
        "voucher_number", "vch_date", "customer_name", "customer_code", "payment_mode",
        "sale_type", "sku", "item_name", "qty", "selling_price", "discount_percent",
        "tax_rate", "line_total", "narration",
    ],
    "returns": [
        "return_type", "voucher_number", "return_date", "original_invoice_no", "party_name",
        "sku", "item_name", "qty", "rate", "reason", "branch_code",
    ],
    "receipts_payments": [
        "voucher_type", "voucher_number", "voucher_date", "party_name", "party_code",
        "cash_bank_account", "payment_method", "amount", "allocated_invoice_no", "allocated_amount", "notes",
    ],
    "journals": [
        "voucher_number", "voucher_date", "voucher_type", "account_name", "account_code",
        "debit", "credit", "narration",
    ],
    "other_historical": [
        "record_type", "voucher_number", "quotation_date", "valid_until", "customer_name",
        "sku", "item_name", "qty", "rate", "tax_rate", "notes",
    ],
}

REQUIRED_TARGET_FIELDS: Dict[str, List[str]] = {
    "company_config": ["name"],
    "branches_godowns": ["code", "name"],
    "tax_config": ["default_gst_rate"],
    "chart_of_accounts": ["name", "parent_group"],
    "customers": ["name"],
    "suppliers": ["name"],
    "products": ["name", "selling_price"],
    "opening_balances": ["account_name", "amount"],
    "opening_stock": ["qty"],
    "purchase_vouchers": ["supplier_invoice_no", "qty"],
    "sales_invoices": ["qty"],
    "returns": ["return_type", "qty"],
    "receipts_payments": ["voucher_type", "party_name", "amount"],
    "journals": ["voucher_number", "account_name"],
    "other_historical": ["record_type"],
}

FIELD_SYNONYMS: Dict[str, List[str]] = {
    "name": ["name", "party_name", "customer_name", "supplier_name", "ledger_name", "account_name", "item_name", "product_name", "stock_item", "company_name"],
    "code": ["code", "customer_code", "supplier_code", "party_code", "account_code", "branch_code", "godown_code"],
    "sku": ["sku", "item_code", "product_code", "part_no", "part_number"],
    "item_name": ["item_name", "product_name", "stock_item", "description", "particulars"],
    "barcode": ["barcode", "bar_code", "ean", "upc", "alias"],
    "category": ["category", "group", "item_group", "stock_group"],
    "unit": ["unit", "uom", "base_unit"],
    "hsn": ["hsn", "hsn_sac", "hsn_code", "sac"],
    "gst_rate": ["gst_rate", "tax_rate", "gst_percent", "gst", "tax"],
    "tax_rate": ["tax_rate", "gst_rate", "gst_percent", "gst"],
    "purchase_price": ["purchase_price", "cost_price", "purc_price", "buying_price", "cost"],
    "purchase_rate": ["purchase_rate", "cost_rate", "rate", "price", "purc_price"],
    "selling_price": ["selling_price", "sales_price", "sale_price", "rate", "price"],
    "mrp": ["mrp", "max_retail_price"],
    "min_sales_price": ["min_sales_price", "min_price"],
    "min_stock": ["min_stock", "min_stock_level", "minimum_stock"],
    "reorder_level": ["reorder_level", "reorder_qty"],
    "gstin": ["gstin", "gstin_uin", "gst_no", "tax_no", "gst_number"],
    "pan": ["pan", "pan_no", "it_pan"],
    "phone": ["phone", "mobile", "contact_no", "telephone", "phone_no"],
    "email": ["email", "e_mail", "email_id"],
    "address": ["address", "mailing_address", "addr"],
    "state": ["state", "state_name", "place_of_supply"],
    "parent_group": ["parent_group", "account_group", "under_group", "group", "under"],
    "opening_balance": ["opening_balance", "op_bal", "opening_bal", "op_balance"],
    "closing_balance": ["closing_balance", "closing_bal", "cl_bal"],
    "balance_type": ["balance_type", "op_type", "dr_cr", "drcr"],
    "amount": ["amount", "total_amount", "opening_amount", "value", "op_bal"],
    "account_name": ["account_name", "ledger_name", "ledger", "account", "party_name"],
    "account_code": ["account_code", "ledger_code", "code"],
    "qty": ["qty", "quantity", "opening_qty", "op_stock_qty", "stock_qty"],
    "unit_cost": ["unit_cost", "valuation_rate", "cost_rate", "rate"],
    "opening_value": ["opening_value", "op_stock_val", "stock_value"],
    "branch_code": ["branch_code", "godown", "warehouse", "branch_id", "branch"],
    "voucher_number": ["voucher_number", "vch_no", "invoice_no", "bill_no", "voucher_no"],
    "vch_date": ["vch_date", "voucher_date", "invoice_date", "date", "bill_date"],
    "voucher_date": ["voucher_date", "vch_date", "date", "receipt_date", "payment_date"],
    "supplier_name": ["supplier_name", "vendor_name", "party_name", "ledger_name"],
    "supplier_code": ["supplier_code", "vendor_code", "party_code"],
    "supplier_invoice_no": ["supplier_invoice_no", "supp_bill_no", "bill_no", "invoice_no", "ref_no"],
    "supplier_invoice_date": ["supplier_invoice_date", "bill_date", "ref_date", "vch_date"],
    "customer_name": ["customer_name", "buyer_name", "party_name", "ledger_name"],
    "customer_code": ["customer_code", "party_code"],
    "payment_mode": ["payment_mode", "payment_method", "mode", "terms"],
    "payment_method": ["payment_method", "payment_mode", "mode"],
    "sale_type": ["sale_type", "tax_type", "voucher_class"],
    "discount_percent": ["discount_percent", "discount_pct", "disc_pct", "discount"],
    "line_total": ["line_total", "total", "gross_total", "net_amount"],
    "freight_charges": ["freight_charges", "freight", "shipping"],
    "narration": ["narration", "notes", "remarks", "memo"],
    "return_type": ["return_type", "note_type", "type"],
    "return_date": ["return_date", "vch_date", "date"],
    "original_invoice_no": ["original_invoice_no", "original_voucher_no", "ref_invoice_no", "against_bill"],
    "party_name": ["party_name", "customer_name", "supplier_name", "ledger_name", "account_name"],
    "party_code": ["party_code", "account_code", "code"],
    "rate": ["rate", "price", "selling_price", "purchase_rate"],
    "reason": ["reason", "narration", "remarks"],
    "voucher_type": ["voucher_type", "vch_type", "type"],
    "cash_bank_account": ["cash_bank_account", "deposit_account", "source_account", "bank_cash"],
    "allocated_invoice_no": ["allocated_invoice_no", "against_ref", "bill_no", "invoice_no"],
    "allocated_amount": ["allocated_amount", "alloc_amt", "adjusted_amount"],
    "debit": ["debit", "dr", "debit_amount"],
    "credit": ["credit", "cr", "credit_amount"],
    "record_type": ["record_type", "doc_type", "voucher_type", "type"],
    "quotation_date": ["quotation_date", "vch_date", "date"],
    "valid_until": ["valid_until", "expiry_date"],
    "default_gst_rate": ["default_gst_rate", "gst_rate", "tax_rate"],
    "tax_regime": ["tax_regime", "gst_regime", "scheme"],
    "credit_limit": ["credit_limit", "max_credit"],
    "credit_days": ["credit_days", "payment_terms"],
    "payment_terms": ["payment_terms", "credit_days", "terms"],
    "is_active": ["is_active", "active", "status"],
    "fin_year": ["fin_year", "financial_year", "fy"],
    "currency": ["currency", "currency_code"],
}


def _clean_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").strip().lower()).strip("_")


def to_dec(val: Any, default: Optional[Decimal] = None, scale: str = "0.01") -> Optional[Decimal]:
    """Converts numbers, strings (including currency formatting) strictly to Decimal."""
    if val is None:
        return default
    raw = str(val).strip()
    if not raw or raw.lower() in ("none", "null", "na", "n/a", "-"):
        return default
    cleaned = raw.replace(",", "")
    for sym in ("₹", "$", "€", "£", "INR", "Rs.", "Rs"):
        cleaned = cleaned.replace(sym, "")
    cleaned = cleaned.strip()
    try:
        d = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return default
    return d.quantize(Decimal(scale), rounding=ROUND_HALF_UP) if scale else d


def normalize_date_str(val: Any) -> Optional[str]:
    """Normalizes YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, DD-MMM-YYYY, and Excel 1900 serial dates."""
    if val is None:
        return None
    raw = str(val).strip()
    if not raw:
        return None
    # Excel numeric serial date check (1900 epoch)
    if re.fullmatch(r"\d{5}(\.\d+)?", raw):
        serial = int(float(raw))
        if 20000 <= serial <= 80000:
            base = dt.date(1899, 12, 30)
            return (base + dt.timedelta(days=serial)).strftime("%Y-%m-%d")
    for fmt in (
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
        "%d-%b-%Y",
        "%d %b %Y",
        "%d-%B-%Y",
        "%Y%m%d",
    ):
        try:
            return dt.datetime.strptime(raw[:20], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def extract_tax_inclusive(gross_rate: Decimal, gst_pct: Decimal) -> Tuple[Decimal, Decimal]:
    """Back-computes taxable base rate and tax amount cleanly from a tax-inclusive rate."""
    if gst_pct <= Decimal("0"):
        q = gross_rate.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return q, Decimal("0.00")
    divisor = Decimal("1") + (gst_pct / Decimal("100"))
    taxable = (gross_rate / divisor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    tax = (gross_rate - taxable).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return taxable, tax


def suggest_field_mapping(category: str, headers: List[str]) -> Dict[str, str]:
    """Generates automatic source-header -> target-field suggestions via normalized synonyms."""
    allowed = set(TARGET_FIELDS_BY_CATEGORY.get(category, []))
    mapping: Dict[str, str] = {}
    used_targets: Set[str] = set()
    for hdr in headers:
        ck = _clean_key(hdr)
        matched = "__IGNORE__"
        if ck in allowed and ck not in used_targets:
            matched = ck
        else:
            for target_field in TARGET_FIELDS_BY_CATEGORY.get(category, []):
                if target_field in used_targets:
                    continue
                syns = FIELD_SYNONYMS.get(target_field, [target_field])
                if ck in syns:
                    matched = target_field
                    break
        if matched != "__IGNORE__":
            used_targets.add(matched)
        mapping[hdr] = matched
    return mapping


def resolve_account_group_rule(group_name: str) -> Optional[Tuple[str, str, str, str]]:
    """Resolves a source parent group string through ACCOUNT_GROUP_MAPPING_RULES."""
    key = str(group_name or "").strip().lower()
    key_norm = re.sub(r"\s+", " ", key)
    return ACCOUNT_GROUP_MAPPING_RULES.get(key_norm)


def _sqlite_path_from_db_manager(db_mgr: Any) -> Optional[Path]:
    url = str(getattr(db_mgr, "database_url", "") or getattr(db_mgr, "db_path", "") or "")
    if url.startswith("sqlite:///"):
        return Path(url.replace("sqlite:///", "", 1))
    if url and not url.startswith("sqlite:"):
        return Path(url)
    return None


def _backup_sqlite_file(src_path: Path, dst_path: Path) -> None:
    """WAL-aware online SQLite backup using sqlite3.Connection.backup()."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    for sidecar in ("", "-wal", "-shm"):
        p = Path(str(dst_path) + sidecar)
        if p.exists():
            p.unlink()
    src_conn = sqlite3.connect(str(src_path), timeout=30.0)
    dst_conn = sqlite3.connect(str(dst_path), timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


class _IsolatedSupplierService(SupplierService):
    """SupplierService subclass strictly bound to its injected Fast Billing DatabaseManager."""

    def _get_db_and_company_id(self, company_id: Optional[str]) -> Tuple[DatabaseManager, str]:
        cid = str(company_id or "").strip()
        if not cid:
            raise ValueError("Company context is required.")
        target_db = self.db
        if target_db is None:
            raise ValueError("Fast Billing DatabaseManager is required.")
        with target_db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id FROM companies WHERE id = ? OR UPPER(code) = ? LIMIT 1;",
                (cid, cid.upper()),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Company '{cid}' not found in Fast Billing database.")
            actual_id = row["id"] if hasattr(row, "keys") or isinstance(row, dict) else row[0]
            self._ensure_suppliers_table(target_db)
            return target_db, str(actual_id)


class DataImportMigrationEngine:
    """Orchestrates end-to-end controlled business data migrations."""

    def __init__(
        self,
        staging_root: Optional[Path] = None,
        trad_db: Optional[TraditionalDatabaseManager] = None,
        fast_db: Optional[DatabaseManager] = None,
    ) -> None:
        self.staging_root = Path(staging_root) if staging_root else (config.DATA_DIR / "migration_centre")
        self.batches_dir = self.staging_root / "batches"
        self.ledger_dir = self.staging_root / "identity_ledger"
        self.templates_path = self.staging_root / "mapping_templates.json"
        self.fast_gst_config_path = self.staging_root / "fast_gst_tax_configurations.json"
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.batches_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)

        self.trad_db = trad_db or default_trad_db
        self.fast_db = fast_db or default_fast_db

    # ------------------------------------------------------------------
    # Persistent Cross-Batch Identity Ledger (MIG-F03)
    # ------------------------------------------------------------------

    def _identity_ledger_path(self, engine: str, company_id: str) -> Path:
        safe_cid = re.sub(r"[^A-Za-z0-9_-]", "", str(company_id or ""))
        return self.ledger_dir / f"{engine}_{safe_cid}.json"

    def _load_identity_ledger(self, engine: str, company_id: str) -> Dict[str, Any]:
        p = self._identity_ledger_path(engine, company_id)
        if not p.exists():
            return {"file_hashes": {}, "records": {}, "voucher_map": {}}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data.setdefault("file_hashes", {})
            data.setdefault("records", {})
            data.setdefault("voucher_map", {})
            return data
        except Exception:
            return {"file_hashes": {}, "records": {}, "voucher_map": {}}

    def _save_identity_ledger(self, engine: str, company_id: str, ledger: Dict[str, Any]) -> None:
        p = self._identity_ledger_path(engine, company_id)
        p.write_text(json.dumps(ledger, indent=2, default=str), encoding="utf-8")

    @staticmethod
    def _record_source_identity(batch: Dict[str, Any], cat: str, tr: Dict[str, Any], row_num: int) -> Tuple[str, str]:
        """Builds deterministic (identity_key, canonical_source_id) preserving source_system & source_company."""
        src_sys = str(batch.get("source_software") or "CSV").upper()
        src_co = str(batch.get("source_company") or batch.get("destination_company_id") or "")
        if cat == "products":
            rec_id = str(tr.get("sku") or tr.get("barcode") or tr.get("name") or f"ROW-{row_num}").strip().upper()
        elif cat in ("customers", "suppliers", "chart_of_accounts"):
            rec_id = str(tr.get("code") or tr.get("name") or f"ROW-{row_num}").strip().upper()
        elif cat == "opening_balances":
            rec_id = f"{batch.get('financial_year')}::{str(tr.get('account_code') or tr.get('account_name') or row_num).strip().upper()}"
        elif cat == "opening_stock":
            rec_id = f"{str(tr.get('branch_code') or batch.get('destination_branch_id') or 'BR01').upper()}::{str(tr.get('sku') or tr.get('item_name') or row_num).strip().upper()}"
        elif cat == "purchase_vouchers":
            rec_id = f"{str(tr.get('supplier_code') or tr.get('supplier_name') or '').strip().upper()}::{str(tr.get('supplier_invoice_no') or row_num).strip().upper()}"
        elif cat == "sales_invoices":
            rec_id = str(tr.get("voucher_number") or f"ROW-{row_num}").strip().upper()
        elif cat == "returns":
            rec_id = f"{str(tr.get('return_type') or '').upper()}::{str(tr.get('voucher_number') or tr.get('original_invoice_no') or '')}::{str(tr.get('sku') or tr.get('item_name') or row_num).upper()}"
        elif cat == "receipts_payments":
            rec_id = f"{str(tr.get('voucher_type') or '').upper()}::{str(tr.get('voucher_number') or '')}::{str(tr.get('party_name') or '').upper()}::{str(tr.get('voucher_date') or '')}::{str(tr.get('amount') or '')}"
        elif cat == "journals":
            rec_id = str(tr.get("voucher_number") or f"ROW-{row_num}").strip().upper()
        elif cat == "other_historical":
            rec_id = str(tr.get("voucher_number") or f"QTN-{row_num}").strip().upper()
        else:
            rec_id = str(tr.get("code") or tr.get("name") or f"ROW-{row_num}").strip().upper()
        raw_sig = f"{src_sys}|{src_co}|{cat}|{rec_id}"
        return hashlib.sha1(raw_sig.encode("utf-8")).hexdigest()[:20], rec_id

    # ------------------------------------------------------------------
    # Persistence Helpers
    # ------------------------------------------------------------------

    def _batch_dir(self, batch_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_-]", "", str(batch_id or ""))
        if not safe:
            raise ValueError("Invalid batch_id.")
        return self.batches_dir / safe

    def _batch_json_path(self, batch_id: str) -> Path:
        return self._batch_dir(batch_id) / "batch.json"

    def _load_batch(self, batch_id: str) -> Dict[str, Any]:
        p = self._batch_json_path(batch_id)
        if not p.exists():
            raise ValueError(f"Migration batch '{batch_id}' does not exist.")
        return json.loads(p.read_text(encoding="utf-8"))

    def _save_batch(self, batch: Dict[str, Any]) -> Dict[str, Any]:
        bdir = self._batch_dir(batch["batch_id"])
        bdir.mkdir(parents=True, exist_ok=True)
        batch["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        self._batch_json_path(batch["batch_id"]).write_text(
            json.dumps(batch, indent=2, default=str), encoding="utf-8"
        )
        return batch

    @staticmethod
    def _batch_public_view(batch: Dict[str, Any]) -> Dict[str, Any]:
        """Returns batch payload suitable for IPC/UI without huge raw row blobs on every step."""
        out = dict(batch)
        clean_files = []
        for f in batch.get("files", []):
            cf = dict(f)
            cf.pop("rows", None)
            clean_files.append(cf)
        out["files"] = clean_files
        return out

    # ------------------------------------------------------------------
    # Step 1: Overview & Batch Creation
    # ------------------------------------------------------------------

    def get_overview(self) -> Dict[str, Any]:
        batches: List[Dict[str, Any]] = []
        for p in sorted(self.batches_dir.glob("*/batch.json"), reverse=True):
            try:
                b = json.loads(p.read_text(encoding="utf-8"))
                batches.append({
                    "batch_id": b.get("batch_id"),
                    "source_software": b.get("source_software"),
                    "destination_engine": b.get("destination_engine"),
                    "destination_company_id": b.get("destination_company_id"),
                    "destination_branch_id": b.get("destination_branch_id"),
                    "financial_year": b.get("financial_year"),
                    "status": b.get("status"),
                    "created_at": b.get("created_at"),
                    "updated_at": b.get("updated_at"),
                    "reconciliation_status": b.get("reconciliation_status", "PENDING"),
                    "summary": b.get("summary", {}),
                })
            except Exception:
                continue
        active = batches[0] if batches else None
        return {"active_batch": active, "previous_migrations": batches}

    def get_batch_state(self, batch_id: str) -> Dict[str, Any]:
        return self._batch_public_view(self._load_batch(batch_id))

    def create_session(self, config: Dict[str, Any]) -> Dict[str, Any]:
        engine = str(config.get("destination_engine") or "traditional").strip().lower()
        if engine not in SUPPORTED_ENGINES:
            raise ValueError(f"Unsupported destination_engine '{engine}'. Must be 'traditional' or 'fast_billing'.")
        company_id = str(config.get("destination_company_id") or "").strip()
        if not company_id:
            raise ValueError("destination_company_id is required.")
        source_sw = str(config.get("source_software") or "CSV").strip().upper()
        fin_year = str(config.get("financial_year") or "2026-2027").strip()
        cutoff_raw = str(config.get("cutoff_date") or "").strip()
        cutoff_date = normalize_date_str(cutoff_raw) if cutoff_raw else None
        if cutoff_raw and not cutoff_date:
            raise ValueError(f"Invalid cutoff_date format '{cutoff_raw}'. Use YYYY-MM-DD.")
        conflict_policy = str(config.get("config_conflict_policy") or "SKIP").strip().upper()
        if conflict_policy not in ("SKIP", "MERGE_EMPTY", "OVERWRITE"):
            raise ValueError(f"Unsupported config_conflict_policy '{conflict_policy}'.")

        comp_id_canonical, comp_name = self._verify_company_exists(engine, company_id)

        batch_id = f"MIG-{dt.datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        batch = {
            "batch_id": batch_id,
            "source_software": source_sw,
            "source_company": str(config.get("source_company") or comp_name or company_id),
            "destination_engine": engine,
            "destination_company_id": comp_id_canonical,
            "destination_company_name": comp_name,
            "destination_branch_id": str(config.get("destination_branch_id") or "BR01").strip() or "BR01",
            "financial_year": fin_year,
            "cutoff_date": cutoff_date,
            "closing_as_opening_confirmed": bool(config.get("closing_as_opening_confirmed", False)),
            "config_conflict_policy": conflict_policy,
            "status": "DRAFT",
            "reconciliation_status": "PENDING",
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "files": [],
            "validation_report": None,
            "dry_run_report": None,
            "reconciliation_report": None,
            "unsupported_records": [],
            "execution_log": [],
            "summary": {
                "imported_records": 0,
                "rejected_records": 0,
                "duplicate_records": 0,
                "validation_errors": 0,
            },
        }
        self._save_batch(batch)
        return self._batch_public_view(batch)

    def _verify_company_exists(self, engine: str, company_id: str) -> Tuple[str, str]:
        if engine == "traditional":
            svc = TraditionalCompanyService(self.trad_db)
            comp = svc.get_company(company_id)
            if not comp:
                for c in svc.list_active_companies():
                    if str(c.get("code") or "").strip().lower() == company_id.strip().lower():
                        comp = c
                        break
            if not comp:
                raise ValueError(f"Traditional company '{company_id}' does not exist.")
            return str(comp.get("id") or company_id), str(comp.get("name") or company_id)
        svc = CompanyService(self.fast_db)
        for c in svc.list_companies():
            if c.get("id") == company_id or str(c.get("code") or "").lower() == company_id.lower():
                return str(c.get("id") or company_id), str(c.get("name") or company_id)
        raise ValueError(f"Fast Billing company '{company_id}' does not exist.")

    # ------------------------------------------------------------------
    # Step 2-4: File Upload, Analysis, Field Mapping & Reusable Templates
    # ------------------------------------------------------------------

    def upload_and_analyze_file(
        self,
        batch_id: str,
        filename: str,
        file_bytes: bytes,
        category: str,
        sheet_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        batch = self._load_batch(batch_id)
        if batch.get("status") in ("COMPLETED", "COMPLETED_WITH_ARCHIVES"):
            raise ValueError("Cannot attach files to an already completed batch.")
        cat = str(category or "").strip()
        if cat not in CATEGORY_EXECUTION_ORDER:
            raise ValueError(f"Unsupported business category '{cat}'.")

        analysis = analyze_source_file(
            filename=filename,
            raw_bytes=file_bytes,
            source_software=batch["source_software"],
            sheet_name=sheet_name,
        )
        normalized_rows = [
            {
                "row_num": int(r.get("__row_num__", idx)),
                "data": {k: v for k, v in r.items() if k != "__row_num__"},
            }
            for idx, r in enumerate(analysis["rows"], start=1)
        ]
        file_id = f"F-{uuid.uuid4().hex[:8].upper()}"
        staged_dir = self._batch_dir(batch_id) / "uploads"
        staged_dir.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)
        (staged_dir / f"{file_id}_{safe_name}").write_bytes(file_bytes)

        auto_map = suggest_field_mapping(cat, analysis["headers"])
        file_entry = {
            "file_id": file_id,
            "filename": analysis["filename"],
            "format": analysis["format"],
            "category": cat,
            "selected_sheet": analysis.get("selected_sheet"),
            "sheets": analysis.get("sheets", []),
            "headers": analysis["headers"],
            "row_count": analysis["row_count"],
            "duplicate_row_count": analysis["duplicate_row_count"],
            "duplicate_row_numbers": analysis["duplicate_row_numbers"],
            "column_stats": analysis["column_stats"],
            "adapter_warnings": analysis["adapter_warnings"],
            "field_mapping": auto_map,
            "available_target_fields": list(TARGET_FIELDS_BY_CATEGORY.get(cat, [])),
            "required_target_fields": list(REQUIRED_TARGET_FIELDS.get(cat, [])),
            "tax_inclusive": False,
            "sha256": hashlib.sha256(file_bytes).hexdigest(),
            "rows": normalized_rows,
        }
        batch["files"].append(file_entry)
        batch["status"] = "STAGED"
        batch["validation_report"] = None
        batch["dry_run_report"] = None
        self._save_batch(batch)
        return self._batch_public_view(batch)

    def update_field_mapping(self, batch_id: str, file_id: str, mapping_config: Dict[str, Any]) -> Dict[str, Any]:
        batch = self._load_batch(batch_id)
        target_file = next((f for f in batch["files"] if f["file_id"] == file_id), None)
        if not target_file:
            raise ValueError(f"File '{file_id}' not found in batch '{batch_id}'.")
        raw_map = mapping_config.get("field_mapping")
        if isinstance(raw_map, dict):
            cleaned: Dict[str, str] = {}
            allowed = set(target_file.get("available_target_fields", [])) | {"__IGNORE__"}
            for src_col, dst_col in raw_map.items():
                dst = str(dst_col or "__IGNORE__").strip()
                if dst not in allowed:
                    raise ValueError(f"Invalid target field '{dst}' for category '{target_file['category']}'.")
                cleaned[str(src_col)] = dst
            target_file["field_mapping"] = cleaned
        if "tax_inclusive" in mapping_config:
            target_file["tax_inclusive"] = bool(mapping_config["tax_inclusive"])
        batch["validation_report"] = None
        batch["dry_run_report"] = None
        self._save_batch(batch)
        return self._batch_public_view(batch)

    def save_mapping_template(self, name: str, source_software: str, category: str, mapping: Dict[str, str]) -> Dict[str, Any]:
        tpl_name = str(name or "").strip()
        if not tpl_name:
            raise ValueError("Template name is required.")
        templates = self.list_mapping_templates()
        templates = [t for t in templates if not (t["name"] == tpl_name and t["category"] == category)]
        entry = {
            "name": tpl_name,
            "source_software": str(source_software or "CSV").upper(),
            "category": category,
            "field_mapping": mapping,
            "saved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        templates.append(entry)
        self.templates_path.write_text(json.dumps(templates, indent=2), encoding="utf-8")
        return entry

    def list_mapping_templates(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        if not self.templates_path.exists():
            return []
        try:
            all_t = json.loads(self.templates_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if category:
            return [t for t in all_t if t.get("category") == category]
        return all_t

    # ------------------------------------------------------------------
    # Transformation & Validation Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _transform_row(file_entry: Dict[str, Any], raw_row: Dict[str, str]) -> Dict[str, Any]:
        fmap = file_entry.get("field_mapping", {})
        transformed: Dict[str, Any] = {}
        for src_col, tgt in fmap.items():
            if not tgt or tgt == "__IGNORE__":
                continue
            val = raw_row.get(src_col, "")
            transformed[tgt] = str(val).strip() if val is not None else ""

        # Apply canonical typed conversions
        for dfld in ("vch_date", "voucher_date", "supplier_invoice_date", "return_date", "quotation_date", "valid_until"):
            if dfld in transformed and transformed[dfld]:
                transformed[f"{dfld}_raw"] = transformed[dfld]
                transformed[dfld] = normalize_date_str(transformed[dfld])

        for mfld in (
            "selling_price", "purchase_price", "purchase_rate", "mrp", "min_sales_price",
            "opening_balance", "closing_balance", "amount", "unit_cost", "opening_value",
            "line_total", "freight_charges", "rate", "allocated_amount", "debit", "credit",
            "credit_limit", "gst_rate", "tax_rate", "default_gst_rate", "discount_percent",
        ):
            if mfld in transformed and str(transformed[mfld]).strip() != "":
                dec = to_dec(transformed[mfld], None, "0.01")
                transformed[mfld] = str(dec) if dec is not None else "INVALID_DECIMAL"

        if "qty" in transformed and str(transformed["qty"]).strip() != "":
            qdec = to_dec(transformed["qty"], None, "0.001")
            transformed["qty"] = str(qdec) if qdec is not None else "INVALID_DECIMAL"

        # Tax-inclusive reverse extraction for products or invoice lines
        if file_entry.get("tax_inclusive"):
            rate_key = "selling_price" if "selling_price" in transformed else ("purchase_rate" if "purchase_rate" in transformed else None)
            gst_key = "gst_rate" if "gst_rate" in transformed else ("tax_rate" if "tax_rate" in transformed else None)
            if rate_key and transformed.get(rate_key) not in (None, "", "INVALID_DECIMAL"):
                gst_dec = to_dec(transformed.get(gst_key) if gst_key else "0", Decimal("0.00"), "0.01") or Decimal("0.00")
                base_p, _ = extract_tax_inclusive(Decimal(transformed[rate_key]), gst_dec)
                transformed[f"{rate_key}_tax_inclusive_source"] = transformed[rate_key]
                transformed[rate_key] = str(base_p)

        return transformed

    def _collect_existing_lookups(self, engine: str, company_id: str) -> Dict[str, Set[str]]:
        """Collects existing SKUs, item names, party names/codes from target DB for reference validation."""
        skus: Set[str] = set()
        item_names: Set[str] = set()
        account_names: Set[str] = set()
        account_codes: Set[str] = set()
        invoice_nos: Set[str] = set()

        if engine == "traditional":
            with self.trad_db.read_session_scope() as session:
                for sku, name in session.execute(select(Item.sku, Item.name).where(Item.company_id == company_id)):
                    if sku:
                        skus.add(sku.upper())
                    if name:
                        item_names.add(name.upper())
                for code, name in session.execute(select(Account.code, Account.name).where(Account.company_id == company_id)):
                    if code:
                        account_codes.add(code.upper())
                    if name:
                        account_names.add(name.upper())
                for vno in session.scalars(select(SaleInvoice.voucher_number).where(SaleInvoice.company_id == company_id)):
                    if vno:
                        invoice_nos.add(vno.upper())
        else:
            with self.fast_db.get_connection() as conn:
                cur = conn.cursor()
                cur.execute("SELECT alias, name FROM items WHERE company_id = ?;", (company_id,))
                for r in cur.fetchall():
                    if r[0]:
                        skus.add(str(r[0]).upper())
                    if r[1]:
                        item_names.add(str(r[1]).upper())
                cur.execute("SELECT name FROM accounts WHERE company_id = ?;", (company_id,))
                for r in cur.fetchall():
                    if r[0]:
                        account_names.add(str(r[0]).upper())
                cur.execute("SELECT code, name FROM suppliers WHERE company_id = ?;", (company_id,))
                for r in cur.fetchall():
                    if r[0]:
                        account_codes.add(str(r[0]).upper())
                    if r[1]:
                        account_names.add(str(r[1]).upper())
        return {
            "skus": skus,
            "item_names": item_names,
            "account_names": account_names,
            "account_codes": account_codes,
            "invoice_nos": invoice_nos,
        }

    # ------------------------------------------------------------------
    # Step 5: Validation & Preview
    # ------------------------------------------------------------------

    def validate_and_preview(self, batch_id: str) -> Dict[str, Any]:
        batch = self._load_batch(batch_id)
        engine = batch["destination_engine"]
        company_id = batch["destination_company_id"]
        cutoff_date = batch.get("cutoff_date")
        closing_confirmed = bool(batch.get("closing_as_opening_confirmed"))

        existing = self._collect_existing_lookups(engine, company_id)
        ledger = self._load_identity_ledger(engine, company_id)
        committed_keys: Set[str] = set(ledger.get("records", {}).keys())
        known_voucher_map: Dict[str, Any] = ledger.get("voucher_map", {})

        # Build batch-wide known masters (from files ordered earlier) so transactions can reference staged items/parties
        staged_skus: Set[str] = set(existing["skus"])
        staged_item_names: Set[str] = set(existing["item_names"])
        staged_parties: Set[str] = set(existing["account_names"]) | set(existing["account_codes"])
        staged_sales_vouchers: Set[str] = set(existing["invoice_nos"]) | set(known_voucher_map.keys())

        # Pre-pass collects staged masters & flags whether opening snapshots exist in same batch
        has_opening_balances = any(f["category"] == "opening_balances" and f["row_count"] > 0 for f in batch["files"])
        has_opening_stock = any(f["category"] == "opening_stock" and f["row_count"] > 0 for f in batch["files"])
        has_opening_snapshot = has_opening_balances or has_opening_stock

        for f in batch["files"]:
            cat = f["category"]
            for r in f.get("rows", []):
                tr = self._transform_row(f, r["data"])
                if cat == "products":
                    if tr.get("sku"):
                        staged_skus.add(str(tr["sku"]).upper())
                    if tr.get("name"):
                        staged_item_names.add(str(tr["name"]).upper())
                elif cat in ("customers", "suppliers", "chart_of_accounts"):
                    if tr.get("name"):
                        staged_parties.add(str(tr["name"]).upper())
                    if tr.get("code"):
                        staged_parties.add(str(tr["code"]).upper())
                elif cat == "sales_invoices":
                    # Only non-cut-off-archived invoices will exist in destination DB (MIG-F03)
                    vdate = tr.get("vch_date")
                    if has_opening_snapshot and cutoff_date and vdate and vdate <= cutoff_date:
                        continue
                    if tr.get("voucher_number"):
                        staged_sales_vouchers.add(str(tr["voucher_number"]).upper())

        preview_records: List[Dict[str, Any]] = []
        unsupported_records: List[Dict[str, Any]] = []
        total_records = 0
        valid_records = 0
        warning_records = 0
        rejected_records = 0
        duplicate_records = 0
        has_blocking_errors = False

        seen_skus: Set[str] = set()
        seen_party_names: Set[str] = set()
        journal_groups: Dict[str, List[Tuple[int, Decimal, Decimal]]] = {}
        unsupported_field_counts: Dict[Tuple[str, str], int] = {}

        # Process files ordered by dependency order
        ordered_files = sorted(
            batch["files"],
            key=lambda x: CATEGORY_EXECUTION_ORDER.index(x["category"])
            if x["category"] in CATEGORY_EXECUTION_ORDER
            else 99,
        )

        for f in ordered_files:
            cat = f["category"]
            mapped_targets = {v for v in f.get("field_mapping", {}).values() if v and v != "__IGNORE__"}
            req_fields = set(REQUIRED_TARGET_FIELDS.get(cat, []))
            missing_req_map = req_fields - mapped_targets

            # Engine isolation: Fast Billing does not support GL / Voucher categories
            if engine == "fast_billing" and cat not in FAST_BILLING_SUPPORTED_CATEGORIES:
                for r in f.get("rows", []):
                    total_records += 1
                    unsupported_records.append({
                        "file_id": f["file_id"],
                        "category": cat,
                        "row_num": r["row_num"],
                        "reason": f"UNSUPPORTED_IN_FAST_BILLING: Category '{cat}' requires Traditional Billing.",
                        "raw": r["data"],
                    })
                continue

            dup_nums = set(f.get("duplicate_row_numbers", []))

            for r in f.get("rows", []):
                total_records += 1
                row_num = r["row_num"]
                tr = self._transform_row(f, r["data"])
                errors: List[str] = []
                warnings: List[str] = []

                if missing_req_map:
                    errors.append(f"MISSING_REQUIRED_MAPPING: {', '.join(sorted(missing_req_map))}")

                if row_num in dup_nums:
                    duplicate_records += 1
                    preview_records.append({
                        "file_id": f["file_id"],
                        "category": cat,
                        "row_num": row_num,
                        "status": "DUPLICATE",
                        "transformed": tr,
                        "errors": [],
                        "warnings": ["Exact duplicate row in file; skipped."],
                    })
                    continue

                # Cross-batch persistent identity deduplication (MIG-F03)
                id_key, src_rec_id = self._record_source_identity(batch, cat, tr, row_num)
                if id_key in committed_keys:
                    duplicate_records += 1
                    preview_records.append({
                        "file_id": f["file_id"],
                        "category": cat,
                        "row_num": row_num,
                        "status": "DUPLICATE",
                        "identity_key": id_key,
                        "source_record_id": src_rec_id,
                        "transformed": tr,
                        "errors": [],
                        "warnings": [f"Already imported in a prior batch ({cat}:{src_rec_id}); skipped idempotently."],
                    })
                    continue

                # Check invalid numeric/date markers
                for k, v in tr.items():
                    if v == "INVALID_DECIMAL":
                        errors.append(f"INVALID_NUMERIC:{k}")
                for dfld in ("vch_date", "voucher_date", "supplier_invoice_date", "return_date", "quotation_date"):
                    if f"{dfld}_raw" in tr and tr.get(dfld) is None:
                        errors.append(f"INVALID_DATE:{dfld}")

                # Required field presence
                for rf in req_fields:
                    val = tr.get(rf)
                    if val is None or str(val).strip() == "":
                        errors.append(f"MISSING_FIELD:{rf}")

                # Common GSTIN / PAN / HSN validation
                gstin = str(tr.get("gstin") or "").strip().upper()
                if gstin:
                    tr["gstin"] = gstin
                    if not VALID_GSTIN_RE.match(gstin):
                        errors.append(f"INVALID_GSTIN:{gstin}")
                pan = str(tr.get("pan") or "").strip().upper()
                if pan:
                    tr["pan"] = pan
                    if not VALID_PAN_RE.match(pan):
                        errors.append(f"INVALID_PAN:{pan}")
                hsn = str(tr.get("hsn") or "").strip()
                if hsn and not VALID_HSN_RE.match(hsn):
                    errors.append(f"INVALID_HSN:{hsn}")

                # Explicit reporting for mapped fields without destination column/service support (MIG-F05)
                unsup_for_cat = UNSUPPORTED_FIELDS_BY_ENGINE.get(engine, {}).get(cat, set())
                for ufld in sorted(unsup_for_cat & mapped_targets):
                    if str(tr.get(ufld) or "").strip() != "":
                        warnings.append(f"UNSUPPORTED_FIELD_FOR_ENGINE:{ufld}")
                        unsupported_field_counts[(cat, ufld)] = unsupported_field_counts.get((cat, ufld), 0) + 1

                # Category-specific rules
                if cat == "chart_of_accounts":
                    aname_up = str(tr.get("name") or "").strip().upper()
                    acode_up = str(tr.get("code") or "").strip().upper()
                    if (aname_up and aname_up in existing["account_names"]) or (acode_up and acode_up in existing["account_codes"]):
                        duplicate_records += 1
                        preview_records.append({
                            "file_id": f["file_id"],
                            "category": cat,
                            "row_num": row_num,
                            "status": "DUPLICATE",
                            "transformed": tr,
                            "errors": [],
                            "warnings": [f"Account '{aname_up or acode_up}' already exists in destination DB; skipped."],
                        })
                        continue
                    pg = str(tr.get("parent_group") or "").strip()
                    if pg and not resolve_account_group_rule(pg):
                        errors.append(f"UNMAPPED_ACCOUNT_GROUP:{pg}")

                elif cat in ("customers", "suppliers"):
                    nm = str(tr.get("name") or "").strip().upper()
                    cd = str(tr.get("code") or "").strip().upper()
                    if nm in seen_party_names or (nm and nm in existing["account_names"]) or (cd and cd in existing["account_codes"]):
                        duplicate_records += 1
                        preview_records.append({
                            "file_id": f["file_id"],
                            "category": cat,
                            "row_num": row_num,
                            "status": "DUPLICATE",
                            "transformed": tr,
                            "errors": [],
                            "warnings": [f"Duplicate/existing party '{nm or cd}'; skipped."],
                        })
                        continue
                    if nm:
                        seen_party_names.add(nm)
                    cl = to_dec(tr.get("credit_limit"), Decimal("0.00"))
                    if cl is not None and cl < Decimal("0.00"):
                        errors.append("NEGATIVE_NUMERIC_VALUE:credit_limit")

                elif cat == "products":
                    sku = str(tr.get("sku") or tr.get("barcode") or "").strip().upper()
                    if sku and (sku in seen_skus or sku in existing["skus"]):
                        duplicate_records += 1
                        preview_records.append({
                            "file_id": f["file_id"],
                            "category": cat,
                            "row_num": row_num,
                            "status": "DUPLICATE",
                            "transformed": tr,
                            "errors": [],
                            "warnings": [f"Duplicate/existing SKU '{sku}'; skipped."],
                        })
                        continue
                    if sku:
                        seen_skus.add(sku)
                    sp = to_dec(tr.get("selling_price"), Decimal("0.00"))
                    mrp = to_dec(tr.get("mrp"), None)
                    cp = to_dec(tr.get("purchase_price"), Decimal("0.00"))
                    if sp is not None and sp < Decimal("0.00"):
                        errors.append("NEGATIVE_NUMERIC_VALUE:selling_price")
                    if cp is not None and cp < Decimal("0.00"):
                        errors.append("NEGATIVE_NUMERIC_VALUE:purchase_price")
                    if mrp is not None and sp is not None and mrp < sp:
                        errors.append(f"MRP_BELOW_SELLING_PRICE:{mrp}<{sp}")

                elif cat == "opening_balances":
                    if "closing_balance" in mapped_targets and not closing_confirmed:
                        errors.append("CLOSING_BALANCE_UNCONFIRMED: Confirm Closing=Opening equivalence before importing.")
                    amt = to_dec(tr.get("amount"), Decimal("0.00"))
                    if amt is not None and amt < Decimal("0.00"):
                        errors.append("NEGATIVE_NUMERIC_VALUE:amount")
                    pg = str(tr.get("parent_group") or "").strip()
                    if pg:
                        rule = resolve_account_group_rule(pg)
                        if not rule:
                            errors.append(f"UNMAPPED_ACCOUNT_GROUP:{pg}")
                        elif rule[2] in ("INCOME", "EXPENSE"):
                            errors.append(f"NOMINAL_OPENING_BALANCE_PROHIBITED:{pg}")

                elif cat == "opening_stock":
                    sku = str(tr.get("sku") or "").strip().upper()
                    iname = str(tr.get("item_name") or "").strip().upper()
                    if (sku not in staged_skus) and (iname not in staged_item_names):
                        errors.append(f"MISSING_ITEM_REFERENCE:{sku or iname or '?'}")
                    qty = to_dec(tr.get("qty"), Decimal("0.000"), "0.001")
                    if qty is not None and qty < Decimal("0.000"):
                        errors.append("NEGATIVE_NUMERIC_VALUE:qty")

                elif cat in ("purchase_vouchers", "sales_invoices"):
                    vdate = tr.get("vch_date")
                    if (has_opening_balances or has_opening_stock) and cutoff_date and vdate and vdate <= cutoff_date:
                        if closing_confirmed:
                            unsupported_records.append({
                                "file_id": f["file_id"],
                                "category": cat,
                                "row_num": row_num,
                                "reason": f"CUT_OFF_ANTI_DOUBLE_COUNTING_SKIPPED: vch_date {vdate} <= cutoff_date {cutoff_date} archived cleanly.",
                                "raw": r["data"],
                            })
                            continue
                        errors.append(f"DOUBLE_COUNTING_RISK:{vdate}<={cutoff_date} without closing_as_opening_confirmed")
                    sku = str(tr.get("sku") or "").strip().upper()
                    iname = str(tr.get("item_name") or "").strip().upper()
                    if (sku not in staged_skus) and (iname not in staged_item_names):
                        errors.append(f"MISSING_ITEM_REFERENCE:{sku or iname or '?'}")
                    qty = to_dec(tr.get("qty"), Decimal("0.000"), "0.001")
                    if qty is not None and qty <= Decimal("0.000"):
                        errors.append("NON_POSITIVE_QTY")
                    if cat == "purchase_vouchers":
                        supp = str(tr.get("supplier_name") or tr.get("supplier_code") or "").strip().upper()
                        if not supp or supp not in staged_parties:
                            errors.append(f"MISSING_SUPPLIER_REFERENCE:{supp or '?'}")

                elif cat == "returns":
                    rtype = str(tr.get("return_type") or "").strip().upper()
                    if rtype not in ("SALES_RETURN", "PURCHASE_RETURN", "CR_NOTE", "DR_NOTE"):
                        errors.append(f"INVALID_RETURN_TYPE:{rtype}")
                    sku = str(tr.get("sku") or "").strip().upper()
                    iname = str(tr.get("item_name") or "").strip().upper()
                    if (sku not in staged_skus) and (iname not in staged_item_names):
                        errors.append(f"MISSING_ITEM_REFERENCE:{sku or iname or '?'}")
                    if rtype in ("SALES_RETURN", "CR_NOTE"):
                        orig_no = str(tr.get("original_invoice_no") or "").strip().upper()
                        if not orig_no or orig_no not in staged_sales_vouchers:
                            errors.append(f"MISSING_ORIGINAL_INVOICE:{orig_no or '?'}")

                elif cat == "receipts_payments":
                    vtype = str(tr.get("voucher_type") or "").strip().upper()
                    if vtype not in ("RECEIPT", "PAYMENT"):
                        errors.append(f"INVALID_VOUCHER_TYPE:{vtype}")
                    party = str(tr.get("party_name") or tr.get("party_code") or "").strip().upper()
                    if not party or party not in staged_parties:
                        errors.append(f"MISSING_PARTY_REFERENCE:{party or '?'}")
                    amt = to_dec(tr.get("amount"), Decimal("0.00"))
                    if amt is not None and amt <= Decimal("0.00"):
                        errors.append("NON_POSITIVE_AMOUNT")
                    alloc = to_dec(tr.get("allocated_amount"), Decimal("0.00"))
                    if alloc is not None and amt is not None and alloc > amt:
                        errors.append(f"ALLOCATION_EXCEEDS_PAYMENT:{alloc}>{amt}")

                elif cat == "journals":
                    vno = str(tr.get("voucher_number") or "").strip()
                    aname = str(tr.get("account_name") or tr.get("account_code") or "").strip().upper()
                    if aname and aname not in staged_parties:
                        warnings.append(f"Account '{aname}' not seen in batch masters; will check destination DB.")
                    dr = to_dec(tr.get("debit"), Decimal("0.00")) or Decimal("0.00")
                    cr = to_dec(tr.get("credit"), Decimal("0.00")) or Decimal("0.00")
                    if dr < Decimal("0.00") or cr < Decimal("0.00"):
                        errors.append("NEGATIVE_JOURNAL_AMOUNT")
                    if dr == Decimal("0.00") and cr == Decimal("0.00"):
                        errors.append("ZERO_JOURNAL_LINE")
                    if vno:
                        journal_groups.setdefault(vno, []).append((row_num, dr, cr))

                elif cat == "other_historical":
                    rtype = str(tr.get("record_type") or "").strip().upper()
                    if rtype != "QUOTATION":
                        unsupported_records.append({
                            "file_id": f["file_id"],
                            "category": cat,
                            "row_num": row_num,
                            "reason": f"UNSUPPORTED_HISTORICAL_DOCUMENT_TYPE: '{rtype}' preserved in archive.",
                            "raw": r["data"],
                        })
                        continue

                if errors:
                    rejected_records += 1
                    has_blocking_errors = True
                    status = "REJECTED"
                elif warnings:
                    valid_records += 1
                    warning_records += 1
                    status = "WARNING"
                else:
                    valid_records += 1
                    status = "VALID"

                preview_records.append({
                    "file_id": f["file_id"],
                    "category": cat,
                    "row_num": row_num,
                    "status": status,
                    "identity_key": id_key,
                    "source_record_id": src_rec_id,
                    "transformed": tr,
                    "errors": errors,
                    "warnings": warnings,
                })

        # Multi-line Journal balance verification
        unbalanced_vouchers: Set[str] = set()
        for vno, entries in journal_groups.items():
            sum_dr = sum((x[1] for x in entries), Decimal("0.00"))
            sum_cr = sum((x[2] for x in entries), Decimal("0.00"))
            if sum_dr != sum_cr or len(entries) < 2:
                unbalanced_vouchers.add(vno)
                has_blocking_errors = True
                for pr in preview_records:
                    if pr["category"] == "journals" and pr["transformed"].get("voucher_number") == vno:
                        if pr["status"] != "REJECTED":
                            valid_records = max(0, valid_records - 1)
                            rejected_records += 1
                        pr["status"] = "REJECTED"
                        pr["errors"].append(f"UNBALANCED_JOURNAL:{vno}(DR={sum_dr},CR={sum_cr})")

        unsupported_fields_list = [
            {"category": c, "field": fld, "engine": engine, "non_empty_rows": cnt}
            for (c, fld), cnt in sorted(unsupported_field_counts.items())
        ]
        report = {
            "total_records": total_records,
            "valid_records": valid_records,
            "warning_records": warning_records,
            "rejected_records": rejected_records,
            "duplicate_records": duplicate_records,
            "unsupported_records": len(unsupported_records),
            "unsupported_fields": unsupported_fields_list,
            "has_blocking_errors": has_blocking_errors,
            "preview_records": preview_records,
        }
        batch["validation_report"] = report
        batch["unsupported_records"] = unsupported_records
        batch["status"] = "VALIDATED_WITH_ERRORS" if has_blocking_errors else "VALIDATED"
        batch["summary"]["rejected_records"] = rejected_records
        batch["summary"]["duplicate_records"] = duplicate_records
        batch["summary"]["validation_errors"] = rejected_records
        self._save_batch(batch)
        return self._batch_public_view(batch)

    # ------------------------------------------------------------------
    # Step 6: Isolated Dry Run (Disposable SQLite Clone)
    # ------------------------------------------------------------------

    def run_dry_run(self, batch_id: str) -> Dict[str, Any]:
        batch = self._load_batch(batch_id)
        if not batch.get("validation_report"):
            self.validate_and_preview(batch_id)
            batch = self._load_batch(batch_id)

        val = batch["validation_report"]
        if val.get("has_blocking_errors"):
            dry_res = {
                "success": False,
                "reason": "Blocking validation errors present; fix source mappings or data before Dry Run.",
                "imported_records": 0,
                "rejected_records": val["rejected_records"],
                "duplicate_records": val["duplicate_records"],
                "unsupported_records": val["unsupported_records"],
                "reconciliation": {"status": "BLOCKED"},
            }
            batch["dry_run_report"] = dry_res
            self._save_batch(batch)
            return self._batch_public_view(batch)

        engine = batch["destination_engine"]
        src_db = self.trad_db if engine == "traditional" else self.fast_db
        src_path = _sqlite_path_from_db_manager(src_db)
        if not src_path or not src_path.exists():
            raise ValueError(f"Cannot resolve source SQLite path for engine '{engine}'.")

        clone_path = self._batch_dir(batch_id) / f"dry_run_{uuid.uuid4().hex[:8]}.db"
        _backup_sqlite_file(src_path, clone_path)

        clone_trad: Optional[TraditionalDatabaseManager] = None
        clone_fast: Optional[DatabaseManager] = None
        try:
            if engine == "traditional":
                clone_trad = TraditionalDatabaseManager(database_url=f"sqlite:///{clone_path}")
                exec_res = self._execute_against_db(batch, clone_trad, None, is_dry_run=True, user_id="DRY_RUN")
            else:
                clone_fast = DatabaseManager(database_url=f"sqlite:///{clone_path}")
                exec_res = self._execute_against_db(batch, None, clone_fast, is_dry_run=True, user_id="DRY_RUN")

            recon_rep = exec_res["reconciliation_report"]
            is_mismatch = recon_rep.get("overall_status") == "MISMATCH"
            dry_res = {
                "success": not is_mismatch,
                "blocking": is_mismatch,
                "imported_records": exec_res["imported_records"],
                "rejected_records": val["rejected_records"],
                "duplicate_records": val["duplicate_records"],
                "unsupported_records": len(exec_res["unsupported_records"]),
                "reconciliation": recon_rep,
            }
            batch["dry_run_report"] = dry_res
            batch["status"] = "DRY_RUN_BLOCKED_MISMATCH" if is_mismatch else "DRY_RUN_PASSED"
            self._save_batch(batch)
            return self._batch_public_view(batch)
        finally:
            if clone_trad is not None:
                try:
                    clone_trad.close()
                except Exception:
                    pass
            if clone_fast is not None:
                try:
                    clone_fast.engine.dispose()
                except Exception:
                    pass
            for sidecar in ("", "-wal", "-shm"):
                p = Path(str(clone_path) + sidecar)
                if p.exists():
                    try:
                        p.unlink()
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # Step 7: Atomic Live Execution & Rollback Protection
    # ------------------------------------------------------------------

    def execute_import(
        self,
        batch_id: str,
        owner_confirmed: bool = False,
        atomic_rollback_on_error: bool = True,
        user_id: str = "MIGRATION_ADMIN",
        inject_failure_after_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not owner_confirmed:
            raise PermissionError("Owner confirmation is mandatory before live production import.")

        batch = self._load_batch(batch_id)
        if batch.get("status") in ("COMPLETED", "COMPLETED_WITH_ARCHIVES"):
            res = self._batch_public_view(batch)
            res["is_idempotent_replay"] = True
            return res

        # Re-validate against latest destination & ledger state (MIG-F03)
        self.validate_and_preview(batch_id)
        batch = self._load_batch(batch_id)

        val = batch["validation_report"]
        if val.get("has_blocking_errors"):
            raise ValueError("Cannot execute live import while blocking validation errors exist.")

        engine = batch["destination_engine"]
        target_db = self.trad_db if engine == "traditional" else self.fast_db
        target_path = _sqlite_path_from_db_manager(target_db)
        if not target_path or not target_path.exists():
            raise ValueError(f"Cannot resolve live SQLite path for engine '{engine}'.")

        snapshot_path = self._batch_dir(batch_id) / "pre_import_snapshot.db"
        _backup_sqlite_file(target_path, snapshot_path)

        try:
            exec_res = self._execute_against_db(
                batch,
                self.trad_db if engine == "traditional" else None,
                self.fast_db if engine == "fast_billing" else None,
                is_dry_run=False,
                user_id=user_id,
                inject_failure_after_category=inject_failure_after_category,
            )
            batch["unsupported_records"] = exec_res["unsupported_records"]
            batch["reconciliation_report"] = exec_res["reconciliation_report"]
            batch["reconciliation_status"] = exec_res["reconciliation_report"].get("overall_status", "MATCHED")
            batch["voucher_map"] = exec_res.get("voucher_map", {})
            batch["execution_log"] = exec_res["execution_log"]
            if batch["reconciliation_status"] == "MISMATCH":
                batch["status"] = "BLOCKED_RECONCILIATION_MISMATCH"
            else:
                batch["status"] = "COMPLETED_WITH_ARCHIVES" if exec_res["unsupported_records"] else "COMPLETED"
            batch["summary"]["imported_records"] = exec_res["imported_records"]

            # Persist identity ledger only after live execution completes without exception (MIG-F02 / MIG-F03)
            ledger = self._load_identity_ledger(engine, batch["destination_company_id"])
            for f in batch.get("files", []):
                if f.get("sha256"):
                    ledger["file_hashes"][f["sha256"]] = batch_id
            for pr in (batch.get("validation_report") or {}).get("preview_records", []):
                if pr.get("status") in ("VALID", "WARNING") and pr.get("identity_key"):
                    ledger["records"][pr["identity_key"]] = {
                        "source_system": batch.get("source_software"),
                        "source_company": batch.get("source_company"),
                        "category": pr.get("category"),
                        "source_record_id": pr.get("source_record_id"),
                        "batch_id": batch_id,
                    }
            ledger["voucher_map"].update(exec_res.get("voucher_map", {}))
            self._save_identity_ledger(engine, batch["destination_company_id"], ledger)

            self._save_batch(batch)
            return self._batch_public_view(batch)
        except Exception as exc:
            logger.error(f"Migration batch '{batch_id}' failed mid-execution: {exc}")
            rolled_back = False
            if atomic_rollback_on_error:
                try:
                    if hasattr(target_db, "close"):
                        target_db.close()
                    else:
                        engine_obj = getattr(target_db, "engine", None)
                        if engine_obj is not None:
                            engine_obj.dispose()
                    _backup_sqlite_file(snapshot_path, target_path)
                    rolled_back = True
                except Exception as rb_err:
                    logger.critical(f"CRITICAL: Rollback restore failed for batch '{batch_id}': {rb_err}")
            batch["status"] = "FAILED_ROLLED_BACK" if rolled_back else "FAILED"
            batch["execution_log"].append({
                "level": "ERROR",
                "message": str(exc),
                "rolled_back": rolled_back,
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            })
            self._save_batch(batch)
            raise

    # ------------------------------------------------------------------
    # Dependency-Ordered Execution Core
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_sale_type_rate(sale_type: str) -> Decimal:
        s = str(sale_type or "").lower()
        if any(k in s for k in ("exempt", "0%", "non-gst", "unregistered")):
            return Decimal("0.00")
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", s)
        return Decimal(m.group(1)) if m else Decimal("18.00")

    def _compute_independent_source_metrics(
        self,
        by_cat: Dict[str, List[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        """Calculates expected source totals purely from parsed source records (never destination service outputs)."""
        src: Dict[str, Any] = {
            "masters_valid": sum(len(by_cat.get(c, [])) for c in ("chart_of_accounts", "customers", "suppliers", "products")),
            "opening_dr": Decimal("0.00"),
            "opening_cr": Decimal("0.00"),
            "opening_stock_qty": Decimal("0.000"),
            "purchase_count": 0,
            "purchase_total": Decimal("0.00"),
            "sales_count": 0,
            "sales_total": Decimal("0.00"),
            "returns_qty": Decimal("0.000"),
            "receipts_payments_total": Decimal("0.00"),
            "journals_dr": Decimal("0.00"),
            "journals_cr": Decimal("0.00"),
            "quotations_count": 0,
        }

        for item in by_cat.get("opening_balances", []):
            tr = item["transformed"]
            amt = Decimal(str(tr["amount"]))
            btype = str(tr.get("balance_type") or "").strip().upper()
            if not btype:
                rule = resolve_account_group_rule(tr.get("parent_group", ""))
                btype = rule[3] if rule else "DR"
            if btype == "DR":
                src["opening_dr"] += amt
            else:
                src["opening_cr"] += amt

        for item in by_cat.get("opening_stock", []):
            src["opening_stock_qty"] += Decimal(str(item["transformed"]["qty"]))

        # Grouped Purchase Vouchers expected source totals
        pur_groups: Dict[str, List[Dict[str, Any]]] = {}
        for it in by_cat.get("purchase_vouchers", []):
            tr = it["transformed"]
            key = f"{tr.get('supplier_invoice_no')}||{tr.get('supplier_code') or tr.get('supplier_name')}"
            pur_groups.setdefault(key, []).append(tr)
        src["purchase_count"] = len(pur_groups)
        for lines in pur_groups.values():
            freight = Decimal(str(lines[0].get("freight_charges") or "0.00"))
            has_explicit_total = any(str(ln.get("line_total") or "").strip() not in ("", "INVALID_DECIMAL") for ln in lines)
            if has_explicit_total:
                pur_sum = sum((Decimal(str(ln.get("line_total") or "0.00")) for ln in lines), Decimal("0.00")) + freight
            else:
                pur_sum = Decimal("0.00")
                for ln in lines:
                    qty = Decimal(str(ln["qty"]))
                    rate = Decimal(str(ln.get("purchase_rate") or "0.00"))
                    disc = Decimal(str(ln.get("discount_percent") or "0.00"))
                    tax_r = Decimal(str(ln.get("tax_rate") or "0.00"))
                    gross = (qty * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    disc_a = (gross * (disc / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    taxable = (gross - disc_a).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    tax = (taxable * (tax_r / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    pur_sum += taxable + tax
                pur_sum += freight
            src["purchase_total"] += pur_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        # Grouped Sales Invoices expected source totals
        sal_groups: Dict[str, List[Dict[str, Any]]] = {}
        for it in by_cat.get("sales_invoices", []):
            tr = it["transformed"]
            key = str(tr.get("voucher_number") or f"ROW-{it['row_num']}")
            sal_groups.setdefault(key, []).append(tr)
        src["sales_count"] = len(sal_groups)
        for lines in sal_groups.values():
            has_explicit_total = any(str(ln.get("line_total") or "").strip() not in ("", "INVALID_DECIMAL") for ln in lines)
            if has_explicit_total:
                inv_tot = sum((Decimal(str(ln.get("line_total") or "0.00")) for ln in lines), Decimal("0.00"))
            else:
                subtotal = Decimal("0.00")
                for ln in lines:
                    qty = Decimal(str(ln["qty"]))
                    price = Decimal(str(ln.get("selling_price") or "0.00"))
                    disc = Decimal(str(ln.get("discount_percent") or "0.00"))
                    gross = (qty * price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    disc_a = (gross * (disc / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    subtotal += (gross - disc_a).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                rate = self._extract_sale_type_rate(lines[0].get("sale_type") or "L/GST-18%")
                half_r = rate / Decimal("2")
                if "i/gst" in str(lines[0].get("sale_type") or "").lower():
                    tax_amt = (subtotal * (rate / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                else:
                    cgst = (subtotal * (half_r / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    sgst = (subtotal * (half_r / Decimal("100"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    tax_amt = cgst + sgst
                inv_tot = (subtotal + tax_amt).quantize(Decimal("1"), rounding=ROUND_HALF_UP).quantize(Decimal("0.01"))
            src["sales_total"] += inv_tot

        for item in by_cat.get("returns", []):
            src["returns_qty"] += Decimal(str(item["transformed"]["qty"]))

        for item in by_cat.get("receipts_payments", []):
            src["receipts_payments_total"] += Decimal(str(item["transformed"]["amount"]))

        for item in by_cat.get("journals", []):
            tr = item["transformed"]
            src["journals_dr"] += Decimal(str(tr.get("debit") or "0.00"))
            src["journals_cr"] += Decimal(str(tr.get("credit") or "0.00"))

        q_keys = {str(it["transformed"].get("voucher_number") or f"QTN-{it['row_num']}") for it in by_cat.get("other_historical", [])}
        src["quotations_count"] = len(q_keys)
        return src

    def _execute_against_db(
        self,
        batch: Dict[str, Any],
        trad_db: Optional[TraditionalDatabaseManager],
        fast_db: Optional[DatabaseManager],
        is_dry_run: bool,
        user_id: str,
        inject_failure_after_category: Optional[str] = None,
    ) -> Dict[str, Any]:
        engine = batch["destination_engine"]
        cid = batch["destination_company_id"]
        bid = batch.get("destination_branch_id") or "BR01"
        fy = batch["financial_year"]
        batch_id = batch["batch_id"]
        cutoff_date = batch.get("cutoff_date")
        closing_confirmed = bool(batch.get("closing_as_opening_confirmed"))
        conflict_policy = batch.get("config_conflict_policy") or "SKIP"

        unsupported: List[Dict[str, Any]] = list(batch.get("unsupported_records") or [])
        exec_log: List[Dict[str, Any]] = []
        imported_count = 0

        val_rep = batch.get("validation_report") or {}
        preview_rows = [
            p for p in val_rep.get("preview_records", [])
            if p.get("status") in ("VALID", "WARNING")
        ]
        by_cat: Dict[str, List[Dict[str, Any]]] = {c: [] for c in CATEGORY_EXECUTION_ORDER}
        for pr in preview_rows:
            by_cat.setdefault(pr["category"], []).append(pr)

        # Independent expected source totals computed directly from parsed source rows (MIG-F01)
        src_metrics = self._compute_independent_source_metrics(by_cat)
        excluded_summary = {
            "rejected_records": int(val_rep.get("rejected_records") or 0),
            "duplicate_records": int(val_rep.get("duplicate_records") or 0),
            "unsupported_archived": len(unsupported),
            "cutoff_skipped": sum(1 for u in unsupported if "CUT_OFF_ANTI_DOUBLE_COUNTING_SKIPPED" in str(u.get("reason") or "")),
        }

        ledger = self._load_identity_ledger(engine, cid)
        voucher_map: Dict[str, Any] = dict(ledger.get("voucher_map", {}))

        if engine == "fast_billing":
            assert fast_db is not None
            with fast_db.get_connection() as conn:
                pre_fb_stk = Decimal(str(conn.execute(
                    "SELECT COALESCE(SUM(qty), 0) FROM stock_movements WHERE company_id = ? AND movement_type = 'OPENING';",
                    (cid,),
                ).fetchone()[0] or 0)).quantize(Decimal("0.001"))
            imported_count, src_metrics = self._execute_fast_billing(
                batch_id, cid, bid, conflict_policy, by_cat, fast_db, src_metrics, exec_log, inject_failure_after_category
            )
            recon = self._build_reconciliation_report(
                engine, cid, fast_db=fast_db, trad_db=None, src_metrics=src_metrics,
                pre_totals={"opening_stock_qty": pre_fb_stk}, excluded_summary=excluded_summary,
            )
            return {
                "imported_records": imported_count,
                "unsupported_records": unsupported,
                "execution_log": exec_log,
                "voucher_map": voucher_map,
                "reconciliation_report": recon,
            }

        # --- TRADITIONAL BILLING EXECUTION ---
        assert trad_db is not None
        comp_svc = TraditionalCompanyService(trad_db)
        acc_svc = TraditionalAccountingService(trad_db)
        cust_svc = TraditionalCustomerService(trad_db)
        credit_svc = TraditionalCustomerCreditService(trad_db)
        inv_svc = TraditionalInventoryService(trad_db)
        prod_svc = TraditionalProductService(trad_db, inventory_service=inv_svc, accounting_service=acc_svc)
        pay_svc = TraditionalPaymentService(trad_db, accounting_service=acc_svc)
        qtn_svc = TraditionalQuotationService(trad_db, product_service=prod_svc)
        gst_svc = GstTaxConfigService(fast_storage_path=self.fast_gst_config_path)
        party_opening_balances: List[Dict[str, Any]] = []

        # Baseline DB snapshot metrics BEFORE import (for differential reconciliation)
        pre_totals = self._capture_trad_totals(trad_db, cid)

        # Ensure standard groups & cash/bank accounts exist first, and resolve FK-valid user & branch IDs
        acc_svc.ensure_standard_account_groups(cid)
        acc_svc.ensure_standard_accounts(cid)
        resolved_branch_id = self._resolve_trad_branch_id(trad_db, cid, bid)
        user_id = self._resolve_trad_user_id(trad_db, cid, user_id)

        for cat in CATEGORY_EXECUTION_ORDER:
            rows = by_cat.get(cat, [])
            if not rows and inject_failure_after_category == cat:
                raise RuntimeError(f"Injected failure after category '{cat}'")

            if cat == "company_config" and rows:
                r0 = rows[0]["transformed"]
                existing_comp = comp_svc.get_company(cid) or {}
                update_payload: Dict[str, Any] = {}
                field_map = {"name": "name", "gstin": "taxNo", "state": "state", "fin_year": "finYear"}
                for src_k, dst_k in field_map.items():
                    val = r0.get(src_k)
                    if not val:
                        continue
                    curr = existing_comp.get(dst_k)
                    if conflict_policy == "OVERWRITE" or (conflict_policy == "MERGE_EMPTY" and not curr):
                        update_payload[dst_k] = val
                if update_payload:
                    comp_svc.update_company(cid, update_payload)
                imported_count += 1

            elif cat == "branches_godowns" and rows:
                with trad_db.session_scope() as sess:
                    for item in rows:
                        tr = item["transformed"]
                        code = str(tr.get("code") or "").strip().upper()
                        if code != "BR01":
                            unsupported.append({
                                "file_id": item.get("file_id"),
                                "category": cat,
                                "row_num": item.get("row_num"),
                                "reason": f"SINGLE_BRANCH_BR01_CONSTRAINT: Branch '{code}' consolidated under single-branch BR01.",
                                "raw": tr,
                            })
                            continue
                        existing_br = sess.scalar(
                            select(Branch).where(and_(Branch.company_id == cid, Branch.code == "BR01"))
                        )
                        if existing_br:
                            if tr.get("name"):
                                existing_br.name = str(tr["name"])
                        else:
                            sess.add(Branch(
                                id=str(uuid.uuid4()),
                                company_id=cid,
                                code="BR01",
                                name=str(tr.get("name") or "Main Branch"),
                                is_active=True,
                            ))
                        imported_count += 1

            elif cat == "tax_config" and rows:
                r0 = rows[0]["transformed"]
                tax_payload = {
                    "is_gst_enabled": True,
                    "default_tax_rate": float(r0.get("default_gst_rate") or "18.00"),
                    "gstin": r0.get("gstin") or "",
                    "state": r0.get("state") or "Tamilnadu",
                    "enable_rcm": str(r0.get("reverse_charge") or "").strip().lower() in ("1", "true", "yes"),
                }
                is_valid, errs, cleaned = gst_svc.validate_config(tax_payload)
                if not is_valid:
                    raise ValueError(f"GST tax validation failed: {'; '.join(errs)}")
                with trad_db.session_scope() as sess:
                    cfg_row = sess.scalar(
                        select(GstTaxConfiguration).where(
                            and_(
                                GstTaxConfiguration.company_id == cid,
                                GstTaxConfiguration.branch_id == resolved_branch_id,
                            )
                        )
                    )
                    if not cfg_row:
                        cfg_row = GstTaxConfiguration(
                            id=str(uuid.uuid4()),
                            company_id=cid,
                            branch_id=resolved_branch_id,
                        )
                        sess.add(cfg_row)
                    cfg_row.is_gst_enabled = cleaned["is_gst_enabled"]
                    cfg_row.gstin = cleaned["gstin"]
                    cfg_row.state = cleaned["state"]
                    cfg_row.state_code = cleaned["state_code"]
                    cfg_row.default_tax_rate = Decimal(str(cleaned["default_tax_rate"]))
                    cfg_row.enable_rcm = bool(cleaned.get("enable_rcm", False))
                imported_count += len(rows)

            elif cat == "chart_of_accounts" and rows:
                for item in rows:
                    tr = item["transformed"]
                    rule = resolve_account_group_rule(tr.get("parent_group", ""))
                    if not rule:
                        raise ValueError(f"UNMAPPED_ACCOUNT_GROUP: {tr.get('parent_group')}")
                    grp_code, acc_type, _, _ = rule
                    code = str(tr.get("code") or f"MIG-{uuid.uuid4().hex[:6].upper()}").strip().upper()
                    acc_svc.create_account(
                        company_id=cid,
                        code=code,
                        name=str(tr["name"]),
                        group_code=grp_code,
                        account_type=acc_type,
                        opening_balance=Decimal("0.00"),
                        phone=tr.get("phone"),
                        email=tr.get("email"),
                        address=tr.get("address"),
                        gstin=tr.get("gstin"),
                        state=tr.get("state"),
                    )
                    imported_count += 1
                    src_metrics["masters_valid"] += 1

            elif cat in ("customers", "suppliers") and rows:
                atype = "Debtor" if cat == "customers" else "Creditor"
                default_ob_type = "DR" if cat == "customers" else "CR"
                for item in rows:
                    tr = item["transformed"]
                    payload = {
                        "name": tr["name"],
                        "code": tr.get("code") or "",
                        "account_type": atype,
                        "phone": tr.get("phone"),
                        "email": tr.get("email"),
                        "address": tr.get("address"),
                        "gstin": tr.get("gstin"),
                        "state": tr.get("state") or "Tamilnadu",
                    }
                    saved_acc = cust_svc.save_customer(cid, payload)
                    if cat == "customers" and (tr.get("credit_limit") not in (None, "") or tr.get("credit_days") not in (None, "")):
                        credit_svc.set_customer_credit_profile(
                            company_id=cid,
                            customer_account_id=saved_acc["id"],
                            profile_data={
                                "is_credit_eligible": True,
                                "credit_limit": str(tr.get("credit_limit") or "0.00"),
                                "is_unlimited": False,
                                "credit_days": int(float(tr.get("credit_days") or 0)),
                                "enforcement_mode": "WARNING",
                            },
                            user_id=user_id,
                        )
                    if tr.get("opening_balance") not in (None, "", "INVALID_DECIMAL"):
                        ob_amt = Decimal(str(tr["opening_balance"]))
                        if ob_amt > Decimal("0.00"):
                            btype = str(tr.get("balance_type") or default_ob_type).strip().upper()
                            btype = "CR" if btype in ("CR", "CREDIT") else "DR"
                            party_opening_balances.append({
                                "account_id": saved_acc["id"],
                                "amount": ob_amt,
                                "balance_type": btype,
                            })
                    imported_count += 1
                    src_metrics["masters_valid"] += 1

            elif cat == "products" and rows:
                for item in rows:
                    tr = item["transformed"]
                    sku = str(tr.get("sku") or tr.get("barcode") or f"SKU-{uuid.uuid4().hex[:6].upper()}").strip().upper()
                    gst_pct = str(tr.get("gst_rate") or "18.00")
                    prod_svc.save_product(
                        cid,
                        user_id,
                        {
                            "sku": sku,
                            "name": tr["name"],
                            "barcode": tr.get("barcode") or None,
                            "category": tr.get("category") or "General",
                            "unit": tr.get("unit") or "Pcs.",
                            "hsn": tr.get("hsn") or None,
                            "taxCategory": f"GST {Decimal(gst_pct).normalize():g}%",
                            "taxRatePercent": gst_pct,
                            "sellingPrice": tr["selling_price"],
                            "cogsAmount": tr.get("purchase_price") or "0.00",
                            "mrp": tr.get("mrp") or None,
                            "minSalesPrice": tr.get("min_sales_price") or None,
                        },
                    )
                    imported_count += 1
                    src_metrics["masters_valid"] += 1

            elif cat == "opening_balances" and (rows or party_opening_balances):
                op_items: List[Dict[str, Any]] = list(party_opening_balances)
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                for item in rows:
                    tr = item["transformed"]
                    aname = str(tr["account_name"]).strip().upper()
                    acode = str(tr.get("account_code") or "").strip().upper()
                    acc_id = acc_lookup.get(acode) or acc_lookup.get(aname)
                    if not acc_id:
                        # Create account automatically if parent_group mapped
                        rule = resolve_account_group_rule(tr.get("parent_group", ""))
                        if not rule:
                            raise ValueError(f"Opening balance account '{tr['account_name']}' not found and parent_group unmapped.")
                        created = acc_svc.create_account(
                            cid,
                            code=acode or f"OB-{uuid.uuid4().hex[:6].upper()}",
                            name=str(tr["account_name"]),
                            group_code=rule[0],
                            account_type=rule[1],
                        )
                        acc_id = created["id"]
                        acc_lookup[aname] = acc_id
                    amt = Decimal(str(tr["amount"]))
                    btype = str(tr.get("balance_type") or "").strip().upper() or None
                    if not btype:
                        rule = resolve_account_group_rule(tr.get("parent_group", ""))
                        btype = rule[3] if rule else "DR"
                    op_items.append({"account_id": acc_id, "amount": amt, "balance_type": btype})
                    imported_count += 1
                if op_items:
                    vdate = (rows[0]["transformed"].get("voucher_date") if rows else None) or cutoff_date
                    acc_svc.post_opening_balances(
                        company_id=cid,
                        financial_year=fy,
                        opening_balances=op_items,
                        voucher_date=vdate,
                        branch_id=resolved_branch_id,
                        authorization_confirmed=True,
                        posted_by=user_id,
                    )

            elif cat == "opening_stock" and rows:
                item_lookup = self._build_trad_item_lookup(trad_db, cid)
                for idx, item in enumerate(rows, start=1):
                    tr = item["transformed"]
                    iid = item_lookup.get(str(tr.get("sku") or "").strip().upper()) or item_lookup.get(str(tr.get("item_name") or "").strip().upper())
                    if not iid:
                        raise ValueError(f"Opening stock item not found: {tr.get('sku') or tr.get('item_name')}")
                    qty_dec = Decimal(str(tr["qty"]))
                    ucost = Decimal(str(tr.get("unit_cost") or "0.00"))
                    if ucost == Decimal("0.00") and tr.get("opening_value") and qty_dec > Decimal("0.000"):
                        ucost = (Decimal(str(tr["opening_value"])) / qty_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    b_target = self._resolve_trad_branch_id(trad_db, cid, tr.get("branch_code") or bid)
                    stk_idemp = f"MIG2:{cid[:8]}:opening_stock:{item.get('identity_key') or item['row_num']}"
                    inv_svc.record_opening_stock(
                        company_id=cid,
                        branch_id=b_target,
                        item_id=iid,
                        qty=qty_dec,
                        unit_cost=ucost,
                        idempotency_key=stk_idemp,
                        notes=tr.get("notes") or f"Migration opening stock ({batch_id})",
                        user_id=user_id,
                    )
                    imported_count += 1

            elif cat == "purchase_vouchers" and rows:
                item_lookup = self._build_trad_item_lookup(trad_db, cid)
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                grouped: Dict[str, List[Dict[str, Any]]] = {}
                for it in rows:
                    tr = it["transformed"]
                    key = f"{tr.get('supplier_invoice_no')}||{tr.get('supplier_code') or tr.get('supplier_name')}"
                    grouped.setdefault(key, []).append(it)
                for key, lines in grouped.items():
                    h = lines[0]["transformed"]
                    supp_id = acc_lookup.get(str(h.get("supplier_code") or "").strip().upper()) or acc_lookup.get(str(h.get("supplier_name") or "").strip().upper())
                    if not supp_id:
                        raise ValueError(f"Supplier '{h.get('supplier_name')}' not resolved.")
                    line_payloads = []
                    for ln in lines:
                        ltr = ln["transformed"]
                        iid = item_lookup.get(str(ltr.get("sku") or "").strip().upper()) or item_lookup.get(str(ltr.get("item_name") or "").strip().upper())
                        if not iid:
                            raise ValueError(f"Purchase item not found: {ltr.get('sku') or ltr.get('item_name')}")
                        line_payloads.append({
                            "item_id": iid,
                            "qty": ltr["qty"],
                            "purchase_rate": ltr.get("purchase_rate") or "0.00",
                            "discount_percent": ltr.get("discount_percent") or "0.00",
                            "tax_rate": ltr.get("tax_rate") or "0.00",
                        })
                    pur_idemp = f"MIG2:{cid[:8]}:purchase:{lines[0].get('identity_key') or hashlib.md5(key.encode()).hexdigest()[:12]}"
                    res_p = prod_svc.save_purchase_voucher(
                        cid,
                        user_id,
                        {
                            "supplier_id": supp_id,
                            "supplier_invoice_no": h["supplier_invoice_no"],
                            "supplier_invoice_date": h.get("supplier_invoice_date") or h.get("vch_date"),
                            "vch_date": h.get("vch_date"),
                            "financial_year": fy,
                            "payment_mode": h.get("payment_mode") or "CREDIT",
                            "freight_charges": h.get("freight_charges") or "0.00",
                            "narration": h.get("narration") or f"Imported purchase ({batch_id})",
                            "idempotency_key": pur_idemp,
                            "items": line_payloads,
                        },
                        branch_id=resolved_branch_id,
                    )
                    src_p_no = str(h.get("supplier_invoice_no") or key).strip().upper()
                    voucher_map[f"PUR::{src_p_no}"] = {
                        "dest_id": res_p.get("id"),
                        "dest_voucher_number": res_p.get("vch_no") or src_p_no,
                        "source_voucher_number": src_p_no,
                    }
                    imported_count += len(lines)

            elif cat == "sales_invoices" and rows:
                item_lookup = self._build_trad_item_lookup(trad_db, cid)
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                grouped_s: Dict[str, List[Dict[str, Any]]] = {}
                for it in rows:
                    tr = it["transformed"]
                    key = str(tr.get("voucher_number") or f"ROW-{it['row_num']}")
                    grouped_s.setdefault(key, []).append(it)
                for key, lines in grouped_s.items():
                    h = lines[0]["transformed"]
                    cust_id = acc_lookup.get(str(h.get("customer_code") or "").strip().upper()) or acc_lookup.get(str(h.get("customer_name") or "").strip().upper())
                    line_payloads = []
                    for ln in lines:
                        ltr = ln["transformed"]
                        iid = item_lookup.get(str(ltr.get("sku") or "").strip().upper()) or item_lookup.get(str(ltr.get("item_name") or "").strip().upper())
                        if not iid:
                            raise ValueError(f"Sales invoice item not found: {ltr.get('sku') or ltr.get('item_name')}")
                        line_payloads.append({
                            "item_id": iid,
                            "qty": ltr["qty"],
                            "price": ltr.get("selling_price"),
                            "discount_percent": ltr.get("discount_percent") or "0.00",
                        })
                    sal_idemp = f"MIG2:{cid[:8]}:sales:{lines[0].get('identity_key') or hashlib.md5(key.encode()).hexdigest()[:12]}"
                    res_s = prod_svc.save_sale_invoice(
                        cid,
                        user_id,
                        {
                            "vch_date": h.get("vch_date"),
                            "financial_year": fy,
                            "account_id": cust_id,
                            "party_name": h.get("customer_name") or "Cash Customer",
                            "payment_method": h.get("payment_mode") or ("CREDIT" if cust_id else "CASH"),
                            "sale_type": h.get("sale_type") or "L/GST-18%",
                            "narration": h.get("narration") or f"Imported sales invoice {key}",
                            "idempotency_key": sal_idemp,
                            "items": line_payloads,
                        },
                        branch_id=resolved_branch_id,
                        deduct_stock=True,
                        post_gl=True,
                        strict_price=False,
                    )
                    src_v_key = str(h.get("voucher_number") or key).strip().upper()
                    voucher_map[src_v_key] = {
                        "dest_id": res_s.get("id"),
                        "dest_voucher_number": res_s.get("vch_no") or res_s.get("voucher_number"),
                        "source_voucher_number": src_v_key,
                    }
                    imported_count += len(lines)

            elif cat == "returns" and rows:
                item_lookup = self._build_trad_item_lookup(trad_db, cid)
                inv_lookup = self._build_trad_invoice_lookup(trad_db, cid)
                for item in rows:
                    tr = item["transformed"]
                    rtype = str(tr["return_type"]).upper()
                    iid = item_lookup.get(str(tr.get("sku") or "").strip().upper()) or item_lookup.get(str(tr.get("item_name") or "").strip().upper())
                    if rtype in ("SALES_RETURN", "CR_NOTE"):
                        orig_ref = str(tr["original_invoice_no"]).strip().upper()
                        orig_id = (voucher_map.get(orig_ref) or {}).get("dest_id") or inv_lookup.get(orig_ref)
                        if not orig_id:
                            raise ValueError(f"Original invoice '{tr['original_invoice_no']}' not found for return.")
                        prod_svc.create_sales_return(
                            cid,
                            user_id,
                            {
                                "original_invoice_id": orig_id,
                                "return_date": tr.get("return_date"),
                                "reason": tr.get("reason") or "Migrated sales return",
                                "items": [{"item_id": iid, "qty": tr["qty"]}],
                            },
                            branch_id=resolved_branch_id,
                        )
                    else:
                        pret_idemp = f"MIG2:{cid[:8]}:purchase_return:{item.get('identity_key') or item['row_num']}"
                        inv_svc.record_purchase_return(
                            company_id=cid,
                            branch_id=resolved_branch_id,
                            item_id=iid,
                            qty=Decimal(str(tr["qty"])),
                            allow_negative_stock=True,
                            unit_cost=Decimal(str(tr.get("rate") or "0.00")),
                            reference_id=tr.get("voucher_number") or f"PR-MIG-{item['row_num']}",
                            idempotency_key=pret_idemp,
                            notes=tr.get("reason") or "Migrated purchase return",
                            user_id=user_id,
                        )
                    imported_count += 1

            elif cat == "receipts_payments" and rows:
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                inv_lookup = self._build_trad_invoice_lookup(trad_db, cid)
                cash_acc_id = acc_lookup.get("CASH") or acc_lookup.get("CASH IN HAND") or acc_lookup.get("CASH-IN-HAND")
                for item in rows:
                    tr = item["transformed"]
                    vtype = str(tr["voucher_type"]).upper()
                    party_id = acc_lookup.get(str(tr.get("party_code") or "").strip().upper()) or acc_lookup.get(str(tr["party_name"]).strip().upper())
                    cb_name = str(tr.get("cash_bank_account") or "").strip().upper()
                    cb_id = acc_lookup.get(cb_name) or cash_acc_id
                    allocs = None
                    if tr.get("allocated_invoice_no") and tr.get("allocated_amount"):
                        alloc_ref = str(tr["allocated_invoice_no"]).strip().upper()
                        if vtype == "RECEIPT":
                            inv_id = (voucher_map.get(alloc_ref) or {}).get("dest_id") or inv_lookup.get(alloc_ref)
                            if not inv_id:
                                raise ValueError(f"Allocated invoice '{tr['allocated_invoice_no']}' not found for receipt allocation.")
                            allocs = [{"invoice_id": inv_id, "allocated_amount": tr["allocated_amount"]}]
                        else:
                            pv_id = (voucher_map.get(f"PUR::{alloc_ref}") or {}).get("dest_id") or self._lookup_trad_purchase_id(trad_db, cid, alloc_ref)
                            if not pv_id:
                                raise ValueError(f"Allocated purchase bill '{tr['allocated_invoice_no']}' not found for supplier payment.")
                            allocs = [{"purchase_voucher_id": pv_id, "bill_number": tr["allocated_invoice_no"], "allocated_amount": tr["allocated_amount"]}]
                    amt = Decimal(str(tr["amount"]))
                    rp_idemp = f"MIG2:{cid[:8]}:{vtype.lower()}:{item.get('identity_key') or item['row_num']}"
                    if vtype == "RECEIPT":
                        pay_svc.create_customer_receipt(
                            company_id=cid,
                            customer_account_id=party_id,
                            deposit_account_id=cb_id,
                            total_amount=amt,
                            payment_method=tr.get("payment_method") or "CASH",
                            branch_id=resolved_branch_id,
                            receipt_date=tr.get("voucher_date"),
                            voucher_number=tr.get("voucher_number") or None,
                            financial_year=fy,
                            notes=tr.get("notes") or f"Migrated receipt ({batch_id})",
                            idempotency_key=rp_idemp,
                            allocations=allocs,
                            user_id=user_id,
                        )
                    else:
                        pay_svc.create_supplier_payment(
                            company_id=cid,
                            supplier_account_id=party_id,
                            source_account_id=cb_id,
                            total_amount=amt,
                            payment_method=tr.get("payment_method") or "CASH",
                            branch_id=resolved_branch_id,
                            payment_date=tr.get("voucher_date"),
                            voucher_number=tr.get("voucher_number") or None,
                            financial_year=fy,
                            notes=tr.get("notes") or f"Migrated payment ({batch_id})",
                            idempotency_key=rp_idemp,
                            allocations=allocs,
                            user_id=user_id,
                        )
                    imported_count += 1

            elif cat == "journals" and rows:
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                grouped_j: Dict[str, List[Dict[str, Any]]] = {}
                for it in rows:
                    vno = str(it["transformed"]["voucher_number"])
                    grouped_j.setdefault(vno, []).append(it)
                for vno, jlines in grouped_j.items():
                    h = jlines[0]["transformed"]
                    j_payload = []
                    for jl in jlines:
                        jtr = jl["transformed"]
                        aid = acc_lookup.get(str(jtr.get("account_code") or "").strip().upper()) or acc_lookup.get(str(jtr["account_name"]).strip().upper())
                        if not aid:
                            raise ValueError(f"Journal voucher '{vno}': account '{jtr['account_name']}' not found.")
                        dr = Decimal(str(jtr.get("debit") or "0.00"))
                        cr = Decimal(str(jtr.get("credit") or "0.00"))
                        j_payload.append({"account_id": aid, "debit": dr, "credit": cr, "narration": jtr.get("narration")})
                    jrn_idemp = f"MIG2:{cid[:8]}:journal:{jlines[0].get('identity_key') or vno}"
                    acc_svc.post_journal_entry(
                        company_id=cid,
                        branch_id=resolved_branch_id,
                        voucher_type=str(h.get("voucher_type") or "JOURNAL").upper(),
                        voucher_date=h.get("voucher_date") or dt.date.today().strftime("%Y-%m-%d"),
                        lines=j_payload,
                        voucher_number=vno,
                        narration=h.get("narration") or f"Migrated journal ({batch_id})",
                        idempotency_key=jrn_idemp,
                        financial_year=fy,
                        posted_by=user_id,
                    )
                    imported_count += len(jlines)

            elif cat == "other_historical" and rows:
                item_lookup = self._build_trad_item_lookup(trad_db, cid)
                acc_lookup = self._build_trad_account_lookup(trad_db, cid)
                grouped_q: Dict[str, List[Dict[str, Any]]] = {}
                for it in rows:
                    qno = str(it["transformed"].get("voucher_number") or f"QTN-{it['row_num']}")
                    grouped_q.setdefault(qno, []).append(it)
                for qno, qlines in grouped_q.items():
                    h = qlines[0]["transformed"]
                    cust_id = acc_lookup.get(str(h.get("customer_name") or "").strip().upper())
                    q_items = []
                    for ql in qlines:
                        qtr = ql["transformed"]
                        iid = item_lookup.get(str(qtr.get("sku") or "").strip().upper()) or item_lookup.get(str(qtr.get("item_name") or "").strip().upper())
                        if not iid:
                            raise ValueError(f"Quotation '{qno}': item '{qtr.get('sku') or qtr.get('item_name')}' not found.")
                        q_items.append({
                            "item_id": iid,
                            "qty": qtr.get("qty") or "1",
                            "price": qtr.get("rate"),
                        })
                    qtn_idemp = f"MIG2:{cid[:8]}:quotation:{qlines[0].get('identity_key') or qno}"
                    qtn_svc.save_quotation(
                        cid,
                        user_id,
                        {
                            "account_id": cust_id,
                            "customer_name": h.get("customer_name") or "Walk-in",
                            "quotation_date": h.get("quotation_date"),
                            "valid_until": h.get("valid_until"),
                            "notes": h.get("notes") or f"Migrated quotation {qno}",
                            "idempotency_key": qtn_idemp,
                            "items": q_items,
                        },
                        branch_id=resolved_branch_id,
                    )
                    imported_count += len(qlines)

            exec_log.append({"category": cat, "rows_processed": len(rows), "status": "OK"})
            if inject_failure_after_category and cat == inject_failure_after_category:
                raise RuntimeError(f"Injected failure after category '{cat}' for rollback verification")

        post_totals = self._capture_trad_totals(trad_db, cid)
        recon = self._build_reconciliation_report(
            engine, cid, fast_db=None, trad_db=trad_db, src_metrics=src_metrics,
            pre_totals=pre_totals, post_totals=post_totals, excluded_summary=excluded_summary,
        )
        return {
            "imported_records": imported_count,
            "unsupported_records": unsupported,
            "execution_log": exec_log,
            "voucher_map": voucher_map,
            "reconciliation_report": recon,
        }

    # ------------------------------------------------------------------
    # Fast Billing POS Execution (Strictly Isolated Subset)
    # ------------------------------------------------------------------

    def _execute_fast_billing(
        self,
        batch_id: str,
        cid: str,
        bid: str,
        conflict_policy: str,
        by_cat: Dict[str, List[Dict[str, Any]]],
        fast_db: DatabaseManager,
        src_metrics: Dict[str, Any],
        exec_log: List[Dict[str, Any]],
        inject_failure_after_category: Optional[str] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        comp_svc = CompanyService(db=fast_db)
        acc_svc = AccountService(db=fast_db)
        cat_svc = CatalogueService(db=fast_db)
        inv_svc = InventoryService(db=fast_db)
        supp_svc = _IsolatedSupplierService(db=fast_db)
        gst_svc = GstTaxConfigService(fast_storage_path=self.fast_gst_config_path)
        imported_count = 0

        for cat in ("company_config", "branches_godowns", "tax_config", "customers", "suppliers", "products", "opening_stock"):
            rows = by_cat.get(cat, [])
            if cat == "company_config" and rows:
                r0 = rows[0]["transformed"]
                curr = comp_svc.get_config(cid) or {}
                merged = dict(curr)
                for k in ("name", "gstin", "state", "address", "phone", "email", "fin_year"):
                    if r0.get(k) and (conflict_policy == "OVERWRITE" or (conflict_policy == "MERGE_EMPTY" and not curr.get(k))):
                        merged[k] = r0[k]
                if conflict_policy != "SKIP":
                    comp_svc.save_config(cid, merged)
                imported_count += 1
            elif cat == "branches_godowns" and rows:
                with fast_db.get_connection() as conn:
                    cur = conn.cursor()
                    for item in rows:
                        tr = item["transformed"]
                        bcode = str(tr.get("code") or "").strip().upper()
                        bname = str(tr.get("name") or bcode).strip()
                        baddr = str(tr.get("address") or "").strip()
                        cur.execute("SELECT id FROM branches WHERE company_id = ? AND UPPER(code) = ?;", (cid, bcode))
                        existing_b = cur.fetchone()
                        if existing_b:
                            cur.execute(
                                "UPDATE branches SET name = ?, address = ? WHERE id = ?;",
                                (bname, baddr, existing_b[0]),
                            )
                        else:
                            cur.execute(
                                "INSERT INTO branches (id, company_id, code, name, address, phone, is_default) VALUES (?, ?, ?, ?, ?, '', 0);",
                                (str(uuid.uuid4()), cid, bcode, bname, baddr),
                            )
                        imported_count += 1
            elif cat == "tax_config" and rows:
                r0 = rows[0]["transformed"]
                def_rate = float(r0.get("default_gst_rate") or "18.00")
                tax_payload = {
                    "is_gst_enabled": True,
                    "default_tax_rate": def_rate,
                    "gstin": r0.get("gstin") or "",
                    "state": r0.get("state") or "Tamilnadu",
                    "enable_rcm": str(r0.get("reverse_charge") or "").strip().lower() in ("1", "true", "yes"),
                }
                gst_svc.save_fast_config(cid, config_data=tax_payload)
                with fast_db.get_connection() as conn:
                    conn.execute(
                        "UPDATE company_configs SET default_tax = ?, updated_at = CURRENT_TIMESTAMP WHERE company_id = ?;",
                        (def_rate, cid),
                    )
                imported_count += len(rows)
            elif cat == "customers" and rows:
                for item in rows:
                    tr = item["transformed"]
                    acc_payload: Dict[str, Any] = {
                        "name": tr["name"],
                        "group": "Sundry Debtors",
                        "gstin": tr.get("gstin") or "",
                        "mobile": tr.get("phone") or "",
                        "address": tr.get("address") or "",
                        "state": tr.get("state") or "Tamilnadu",
                    }
                    if tr.get("credit_days") not in (None, ""):
                        acc_payload["payment_terms"] = int(float(tr["credit_days"]))
                    if tr.get("opening_balance") not in (None, "", "INVALID_DECIMAL"):
                        acc_payload["op_bal"] = str(tr["opening_balance"])
                        btype = str(tr.get("balance_type") or "Dr").strip().upper()
                        acc_payload["op_type"] = "Cr" if btype in ("CR", "CREDIT") else "Dr"
                    acc_svc.save_account(cid, acc_payload)
                    imported_count += 1
                    src_metrics["masters_valid"] += 1
            elif cat == "suppliers" and rows:
                for item in rows:
                    tr = item["transformed"]
                    supp_payload: Dict[str, Any] = {
                        "name": tr["name"],
                        "code": tr.get("code") or "",
                        "contact_person": tr.get("contact_person") or "",
                        "gstin": tr.get("gstin") or "",
                        "pan": tr.get("pan") or "",
                        "phone": tr.get("phone") or "",
                        "email": tr.get("email") or "",
                        "address": tr.get("address") or "",
                        "state": tr.get("state") or "Tamilnadu",
                    }
                    if tr.get("opening_balance") not in (None, "", "INVALID_DECIMAL"):
                        supp_payload["opening_balance"] = str(tr["opening_balance"])
                    if tr.get("credit_limit") not in (None, "", "INVALID_DECIMAL"):
                        supp_payload["credit_limit"] = str(tr["credit_limit"])
                    if tr.get("payment_terms") not in (None, ""):
                        supp_payload["payment_terms"] = int(float(tr["payment_terms"]))
                    supp_svc.save_supplier(cid, supp_payload)
                    imported_count += 1
                    src_metrics["masters_valid"] += 1
            elif cat == "products" and rows:
                for item in rows:
                    tr = item["transformed"]
                    gst_pct = str(tr.get("gst_rate") or "18.00")
                    item_payload: Dict[str, Any] = {
                        "name": tr["name"],
                        "alias": tr.get("sku") or tr.get("barcode") or "",
                        "group": tr.get("category") or "General",
                        "unit": tr.get("unit") or "Pcs.",
                        "hsn": tr.get("hsn") or "",
                        "tax_category": f"GST {Decimal(gst_pct).normalize():g}%",
                        "sales_price": tr["selling_price"],
                        "purc_price": tr.get("purchase_price") or "0.00",
                        "mrp": tr.get("mrp") or "0.00",
                        "min_sales_price": tr.get("min_sales_price") or "0.00",
                    }
                    if tr.get("min_stock") not in (None, "", "INVALID_DECIMAL"):
                        item_payload["min_stock_alert_level"] = str(tr["min_stock"])
                    if tr.get("reorder_level") not in (None, "", "INVALID_DECIMAL"):
                        item_payload["reorder_level"] = str(tr["reorder_level"])
                    cat_svc.save_item(cid, item_payload)
                    imported_count += 1
                    src_metrics["masters_valid"] += 1
            elif cat == "opening_stock" and rows:
                with fast_db.get_connection() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT id, alias, name FROM items WHERE company_id = ?;", (cid,))
                    ilookup: Dict[str, str] = {}
                    for r in cur.fetchall():
                        if r[1]:
                            ilookup[str(r[1]).upper()] = str(r[0])
                        if r[2]:
                            ilookup[str(r[2]).upper()] = str(r[0])
                for item in rows:
                    tr = item["transformed"]
                    iid = ilookup.get(str(tr.get("sku") or "").upper()) or ilookup.get(str(tr.get("item_name") or "").upper())
                    if not iid:
                        raise ValueError(f"Fast Billing item not found: {tr.get('sku') or tr.get('item_name')}")
                    qty_dec = Decimal(str(tr["qty"]))
                    resolved_fb_bid = self._resolve_fast_branch_id(fast_db, cid, tr.get("branch_code") or bid)
                    inv_svc.adjust_stock(
                        company_id=cid,
                        branch_id=resolved_fb_bid,
                        item_id=iid,
                        qty_delta=float(qty_dec),
                        movement_type="OPENING",
                        unit_cost=float(tr.get("unit_cost") or 0.0),
                        reference_type="MIGRATION",
                        reference_id=batch_id,
                        notes=tr.get("notes") or f"Migration opening stock ({batch_id})",
                    )
                    imported_count += 1
            exec_log.append({"category": cat, "rows_processed": len(rows), "status": "OK"})
            if inject_failure_after_category and cat == inject_failure_after_category:
                raise RuntimeError(f"Injected failure after category '{cat}' for rollback verification")

        return imported_count, src_metrics

    # ------------------------------------------------------------------
    # DB Lookups & Quantitative Reconciliation
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_fast_branch_id(fast_db: DatabaseManager, cid: str, hint: str) -> str:
        clean = str(hint or "").strip()
        with fast_db.get_connection() as conn:
            cur = conn.cursor()
            if clean:
                cur.execute(
                    "SELECT id FROM branches WHERE company_id = ? AND (id = ? OR UPPER(code) = ?) LIMIT 1;",
                    (cid, clean, clean.upper()),
                )
                row = cur.fetchone()
                if row:
                    return str(row[0])
            cur.execute("SELECT id FROM branches WHERE company_id = ? LIMIT 1;", (cid,))
            first = cur.fetchone()
            if first:
                return str(first[0])
        return clean

    @staticmethod
    def _resolve_trad_user_id(trad_db: TraditionalDatabaseManager, cid: str, user_hint: Optional[str]) -> Optional[str]:
        with trad_db.read_session_scope() as sess:
            if user_hint:
                u = sess.scalar(select(User).where(User.id == str(user_hint)))
                if u:
                    return u.id
            first = sess.scalar(select(User).where(User.company_id == cid))
            if first:
                return first.id
            any_u = sess.scalar(select(User))
            if any_u:
                return any_u.id
        return None

    @staticmethod
    def _resolve_trad_branch_id(trad_db: TraditionalDatabaseManager, cid: str, hint: str) -> str:
        with trad_db.read_session_scope() as sess:
            br = sess.scalar(
                select(Branch).where(
                    and_(Branch.company_id == cid, (Branch.id == hint) | (Branch.code == hint.upper()))
                )
            )
            if br:
                return br.id
            first = sess.scalar(select(Branch).where(Branch.company_id == cid))
            if first:
                return first.id
        return hint

    @staticmethod
    def _build_trad_account_lookup(trad_db: TraditionalDatabaseManager, cid: str) -> Dict[str, str]:
        lookup: Dict[str, str] = {}
        with trad_db.read_session_scope() as sess:
            for aid, code, name in sess.execute(
                select(Account.id, Account.code, Account.name).where(Account.company_id == cid)
            ):
                if code:
                    lookup[code.upper()] = aid
                if name:
                    lookup[name.upper()] = aid
        return lookup

    @staticmethod
    def _build_trad_item_lookup(trad_db: TraditionalDatabaseManager, cid: str) -> Dict[str, str]:
        lookup: Dict[str, str] = {}
        with trad_db.read_session_scope() as sess:
            for iid, sku, name in sess.execute(
                select(Item.id, Item.sku, Item.name).where(Item.company_id == cid)
            ):
                if sku:
                    lookup[sku.upper()] = iid
                if name:
                    lookup[name.upper()] = iid
        return lookup

    @staticmethod
    def _lookup_trad_purchase_id(trad_db: TraditionalDatabaseManager, cid: str, bill_ref: str) -> Optional[str]:
        up = bill_ref.strip().upper()
        with trad_db.read_session_scope() as sess:
            pv = sess.scalar(
                select(PurchaseVoucher).where(
                    and_(
                        PurchaseVoucher.company_id == cid,
                        (func.upper(PurchaseVoucher.supplier_invoice_no) == up) | (func.upper(PurchaseVoucher.vch_no) == up),
                    )
                )
            )
            return pv.id if pv else None

    @staticmethod
    def _build_trad_invoice_lookup(trad_db: TraditionalDatabaseManager, cid: str) -> Dict[str, str]:
        lookup: Dict[str, str] = {}
        with trad_db.read_session_scope() as sess:
            for sid, vno in sess.execute(
                select(SaleInvoice.id, SaleInvoice.voucher_number).where(SaleInvoice.company_id == cid)
            ):
                if vno:
                    lookup[vno.upper()] = sid
        return lookup

    @staticmethod
    def _capture_trad_totals(trad_db: TraditionalDatabaseManager, cid: str) -> Dict[str, Any]:
        with trad_db.read_session_scope() as sess:
            op_stock_scaled = sess.scalar(
                select(func.coalesce(func.sum(StockMovement.qty_scaled), 0)).where(
                    and_(StockMovement.company_id == cid, StockMovement.movement_type == "OPENING")
                )
            ) or 0
            pur_cnt = sess.scalar(
                select(func.count(PurchaseVoucher.id)).where(
                    and_(PurchaseVoucher.company_id == cid, PurchaseVoucher.is_cancelled == 0)
                )
            ) or 0
            pur_sum = sess.scalar(
                select(func.coalesce(func.sum(PurchaseVoucher.grand_total), 0)).where(
                    and_(PurchaseVoucher.company_id == cid, PurchaseVoucher.is_cancelled == 0)
                )
            ) or 0
            sal_cnt = sess.scalar(
                select(func.count(SaleInvoice.id)).where(SaleInvoice.company_id == cid)
            ) or 0
            sal_sum = sess.scalar(
                select(func.coalesce(func.sum(SaleInvoice.grand_total), 0)).where(
                    SaleInvoice.company_id == cid
                )
            ) or 0
            rcp_sum = sess.scalar(
                select(func.coalesce(func.sum(CustomerReceipt.total_amount), 0)).where(
                    CustomerReceipt.company_id == cid
                )
            ) or 0
            pay_sum = sess.scalar(
                select(func.coalesce(func.sum(SupplierPayment.total_amount), 0)).where(
                    SupplierPayment.company_id == cid
                )
            ) or 0
            qtn_cnt = sess.scalar(
                select(func.count(Quotation.id)).where(Quotation.company_id == cid)
            ) or 0
        return {
            "opening_stock_qty": (Decimal(str(op_stock_scaled)) / Decimal("1000")).quantize(Decimal("0.001")),
            "purchase_count": int(pur_cnt),
            "purchase_total": Decimal(str(pur_sum)).quantize(Decimal("0.01")),
            "sales_count": int(sal_cnt),
            "sales_total": Decimal(str(sal_sum)).quantize(Decimal("0.01")),
            "receipts_payments_total": (Decimal(str(rcp_sum)) + Decimal(str(pay_sum))).quantize(Decimal("0.01")),
            "quotations_count": int(qtn_cnt),
        }

    def _build_reconciliation_report(
        self,
        engine: str,
        cid: str,
        fast_db: Optional[DatabaseManager],
        trad_db: Optional[TraditionalDatabaseManager],
        src_metrics: Dict[str, Any],
        pre_totals: Optional[Dict[str, Any]] = None,
        post_totals: Optional[Dict[str, Any]] = None,
        excluded_summary: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        metrics: List[Dict[str, Any]] = []
        if engine == "traditional" and trad_db is not None and pre_totals and post_totals:
            tb = TraditionalAccountingService(trad_db).get_trial_balance(cid)
            tb_dr = Decimal(str(tb.get("total_debit") or "0.00"))
            tb_cr = Decimal(str(tb.get("total_credit") or "0.00"))
            checks = [
                ("Opening Stock Quantity", src_metrics["opening_stock_qty"], post_totals["opening_stock_qty"] - pre_totals["opening_stock_qty"]),
                ("Purchase Vouchers Count", Decimal(src_metrics["purchase_count"]), Decimal(post_totals["purchase_count"] - pre_totals["purchase_count"])),
                ("Purchase Vouchers Grand Total", src_metrics["purchase_total"], post_totals["purchase_total"] - pre_totals["purchase_total"]),
                ("Sales Invoices Count", Decimal(src_metrics["sales_count"]), Decimal(post_totals["sales_count"] - pre_totals["sales_count"])),
                ("Sales Invoices Grand Total", src_metrics["sales_total"], post_totals["sales_total"] - pre_totals["sales_total"]),
                ("Receipts & Payments Total", src_metrics["receipts_payments_total"], post_totals["receipts_payments_total"] - pre_totals["receipts_payments_total"]),
                ("Quotations Imported Count", Decimal(src_metrics["quotations_count"]), Decimal(post_totals["quotations_count"] - pre_totals["quotations_count"])),
                ("Trial Balance Parity (DR vs CR)", tb_dr, tb_cr),
            ]
        else:
            assert fast_db is not None
            with fast_db.get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT COALESCE(SUM(qty), 0) FROM stock_movements WHERE company_id = ? AND movement_type = 'OPENING';",
                    (cid,),
                )
                stk_val = Decimal(str(cur.fetchone()[0] or 0)).quantize(Decimal("0.001"))
            pre_fb = (pre_totals or {}).get("opening_stock_qty", Decimal("0.000"))
            checks = [
                ("Opening Stock Quantity (POS)", src_metrics["opening_stock_qty"], stk_val - pre_fb),
            ]

        all_matched = True
        for name, s_val, d_val in checks:
            diff = s_val - d_val
            ok = diff == Decimal("0")
            if not ok:
                all_matched = False
            metrics.append({
                "metric": name,
                "source_value": str(s_val),
                "destination_value": str(d_val),
                "difference": str(diff),
                "status": "MATCHED" if ok else "MISMATCH",
            })

        return {
            "engine": engine,
            "overall_status": "MATCHED" if all_matched else "MISMATCH",
            "blocking": not all_matched,
            "excluded_summary": excluded_summary or {},
            "metrics": metrics,
        }

    # ------------------------------------------------------------------
    # Error / Reconciliation Export & Retention Cleanup
    # ------------------------------------------------------------------

    def export_error_report(self, batch_id: str) -> Dict[str, Any]:
        batch = self._load_batch(batch_id)
        reports_dir = self._batch_dir(batch_id) / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        csv_path = reports_dir / f"{batch_id}_audit_report.csv"
        json_path = reports_dir / f"{batch_id}_reconciliation.json"

        val = batch.get("validation_report") or {}
        rows = val.get("preview_records") or []
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["category", "row_num", "status", "primary_identifier", "errors", "warnings", "transformed_summary"])
            for r in rows:
                tr_d = r.get("transformed") or {}
                ident = tr_d.get("name") or tr_d.get("sku") or tr_d.get("voucher_number") or tr_d.get("account_name") or ""
                w.writerow([
                    sanitize_csv_export_cell(r.get("category")),
                    sanitize_csv_export_cell(r.get("row_num")),
                    sanitize_csv_export_cell(r.get("status")),
                    sanitize_csv_export_cell(ident),
                    sanitize_csv_export_cell("; ".join(r.get("errors") or [])),
                    sanitize_csv_export_cell("; ".join(r.get("warnings") or [])),
                    sanitize_csv_export_cell(json.dumps(tr_d, default=str)),
                ])
            for u in batch.get("unsupported_records") or []:
                raw_d = u.get("raw") or {}
                u_ident = raw_d.get("name") or raw_d.get("code") or raw_d.get("voucher_number") or ""
                w.writerow([
                    sanitize_csv_export_cell(u.get("category")),
                    sanitize_csv_export_cell(u.get("row_num")),
                    "UNSUPPORTED_ARCHIVED",
                    sanitize_csv_export_cell(u_ident),
                    sanitize_csv_export_cell(u.get("reason")),
                    "",
                    sanitize_csv_export_cell(json.dumps(raw_d, default=str)),
                ])

        json_path.write_text(
            json.dumps({
                "batch_id": batch_id,
                "status": batch.get("status"),
                "summary": batch.get("summary"),
                "reconciliation_report": batch.get("reconciliation_report"),
                "unsupported_records": batch.get("unsupported_records"),
            }, indent=2, default=str),
            encoding="utf-8",
        )
        return {"export_path": str(csv_path), "json_report_path": str(json_path)}

    def cleanup_expired_staging(self, max_age_days: int = 30) -> Dict[str, Any]:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max(1, int(max_age_days)))
        removed = 0
        for p in self.batches_dir.glob("*/batch.json"):
            try:
                b = json.loads(p.read_text(encoding="utf-8"))
                ts_raw = b.get("updated_at") or b.get("created_at")
                if not ts_raw:
                    continue
                ts = dt.datetime.fromisoformat(str(ts_raw))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=dt.timezone.utc)
                if ts < cutoff:
                    shutil.rmtree(p.parent, ignore_errors=True)
                    removed += 1
            except Exception:
                continue
        return {"removed_count": removed, "max_age_days": int(max_age_days)}
