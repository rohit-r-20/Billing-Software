"""
Bill Layout Configuration Service for Anti-Matrix Billing V2.
Manages invoice design, company header, product table columns,
totals & tax breakdown, and footer options for 4 voucher types:
1. sales_invoice
2. sales_return
3. purchase_invoice
4. purchase_return

Maintains strict company/branch isolation in Traditional Billing (data/traditional_billing.db)
and independent isolated storage for Fast Billing (data/fast_bill_layout_configurations.json).
Integrates directly with Phase 1 Paper Configuration.
"""
import base64
import copy
import io
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from sqlalchemy import select

from core.configuration import config
from core.logging_config import logger
from db.traditional_database import traditional_db_manager
from db.traditional_models import Company, Branch, BillLayoutConfiguration, utc_now
from services.paper_config_service import paper_config_service


VOUCHER_TYPES = ("sales_invoice", "sales_return", "purchase_invoice", "purchase_return")

COPY_DESIGNATIONS: Dict[int, str] = {
    1: "ORIGINAL COPY",
    2: "DUPLICATE COPY",
    3: "TRIPLICATE COPY",
}

ALLOWED_IMAGE_FORMATS = ("PNG", "JPEG", "JPG")


def resolve_copy_designation(copy_index: int = 1, explicit_label: Optional[str] = None) -> str:
    """
    Resolves the exact copy designation label for a given 1-based copy index.
    - Copy 1 -> ORIGINAL COPY
    - Copy 2 -> DUPLICATE COPY
    - Copy 3 -> TRIPLICATE COPY
    - Copies > 3 -> Requires explicit_label (never silently invents a 4th label).
    """
    if explicit_label and str(explicit_label).strip():
        return str(explicit_label).strip().upper()
    idx = int(copy_index or 1)
    if idx in COPY_DESIGNATIONS:
        return COPY_DESIGNATIONS[idx]
    raise ValueError(
        f"Explicit copy designation is required for copy #{idx} (beyond 3 copies). "
        f"Standard designations are only defined for copies 1-3: "
        f"ORIGINAL COPY, DUPLICATE COPY, TRIPLICATE COPY."
    )


def resolve_copy_designations(
    copies: int = 1,
    copy_designation: Optional[str] = None,
    copy_designations: Optional[List[str]] = None,
    extra_copy_designation: Optional[str] = None,
) -> List[str]:
    """
    Resolves the exact list of copy designation labels for a single print operation.
    - copies=1: [copy_designation or 'ORIGINAL COPY']
    - copies=2: ['ORIGINAL COPY', 'DUPLICATE COPY'] (unless copy_designations overrides)
    - copies=3: ['ORIGINAL COPY', 'DUPLICATE COPY', 'TRIPLICATE COPY'] (unless copy_designations overrides)
    - copies>3: requires explicit designation in copy_designations[i] or extra_copy_designation
      for every copy beyond 3; otherwise raises ValueError.
    """
    n = int(copies or 1)
    if n < 1 or n > 10:
        raise ValueError("Number of copies must be between 1 and 10.")

    explicit_list: List[str] = []
    if isinstance(copy_designations, list):
        explicit_list = [str(x).strip().upper() if x and str(x).strip() else "" for x in copy_designations]

    if n == 1:
        single_label = (
            (explicit_list[0] if explicit_list and explicit_list[0] else None)
            or (str(copy_designation).strip().upper() if copy_designation and str(copy_designation).strip() else None)
            or COPY_DESIGNATIONS[1]
        )
        return [single_label]

    labels: List[str] = []
    for i in range(1, n + 1):
        override = explicit_list[i - 1] if i - 1 < len(explicit_list) and explicit_list[i - 1] else None
        if override:
            labels.append(override)
        elif i in COPY_DESIGNATIONS:
            labels.append(COPY_DESIGNATIONS[i])
        elif extra_copy_designation and str(extra_copy_designation).strip():
            labels.append(str(extra_copy_designation).strip().upper())
        else:
            raise ValueError(
                f"Explicit copy designation is required when requesting {n} copies (copy #{i} has no standard label). "
                f"Please specify a designation for copies beyond 3."
            )
    return labels


def validate_and_decode_image(
    image_data: str,
    max_width_mm: float = 30.0,
    max_height_mm: float = 20.0,
) -> Dict[str, Any]:
    """
    Validates an uploaded logo or signature image (PNG, JPG, JPEG only) using Pillow,
    and calculates aspect-ratio-preserving bounding dimensions in mm and points (no stretching/distortion).
    """
    from PIL import Image as PILImage

    if not image_data or not isinstance(image_data, str):
        raise ValueError("Image data is empty.")

    raw_str = image_data.strip()
    raw_bytes: Optional[bytes] = None

    if raw_str.startswith("data:"):
        match = re.match(r"^data:image/([a-zA-Z0-9.+-]+);base64,(.+)$", raw_str, re.DOTALL)
        if not match:
            raise ValueError("Invalid image data URL format. Only PNG, JPG, and JPEG images are supported.")
        mime_subtype = match.group(1).lower()
        if mime_subtype not in ("png", "jpeg", "jpg"):
            raise ValueError(f"Unsupported image format 'image/{mime_subtype}'. Only PNG, JPG, and JPEG are allowed.")
        try:
            raw_bytes = base64.b64decode(match.group(2))
        except Exception as e:
            raise ValueError(f"Invalid base64 image payload: {e}")
    else:
        p = Path(raw_str)
        if p.exists() and p.is_file():
            raw_bytes = p.read_bytes()
        else:
            raise ValueError("Unsupported image reference. Provide a valid PNG/JPG/JPEG data URL or existing file path.")

    if not raw_bytes:
        raise ValueError("Image payload is empty.")

    try:
        with PILImage.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ALLOWED_IMAGE_FORMATS:
                raise ValueError(f"Unsupported image format '{fmt}'. Only PNG, JPG, and JPEG are supported.")
            natural_w, natural_h = img.size
            if natural_w <= 0 or natural_h <= 0:
                raise ValueError("Image has invalid dimensions.")
            img.verify()
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"Corrupted or unreadable image file: {e}")

    # Preserve exact original aspect ratio within (max_width_mm, max_height_mm)
    max_w = max(5.0, float(max_width_mm or 30.0))
    max_h = max(5.0, float(max_height_mm or 20.0))
    natural_aspect = natural_w / float(natural_h)
    box_aspect = max_w / float(max_h)

    if natural_aspect >= box_aspect:
        draw_w_mm = max_w
        draw_h_mm = max_w / natural_aspect
    else:
        draw_h_mm = max_h
        draw_w_mm = max_h * natural_aspect

    mm_to_pt = 72.0 / 25.4
    return {
        "bytes": raw_bytes,
        "format": fmt,
        "natural_width_px": natural_w,
        "natural_height_px": natural_h,
        "aspect_ratio": round(natural_aspect, 6),
        "draw_width_mm": round(draw_w_mm, 3),
        "draw_height_mm": round(draw_h_mm, 3),
        "draw_width_pt": draw_w_mm * mm_to_pt,
        "draw_height_pt": draw_h_mm * mm_to_pt,
    }


DEFAULT_COLUMNS: List[Dict[str, Any]] = [
    {"key": "sl_no", "label": "S.No.", "visible": True, "order": 1, "width": "5%", "align": "center"},
    {"key": "name", "label": "Description of Goods", "visible": True, "order": 2, "width": "24%", "align": "left"},
    {"key": "sku", "label": "SKU", "visible": False, "order": 3, "width": "7%", "align": "left"},
    {"key": "hsn", "label": "HSN/SAC Code", "visible": True, "order": 4, "width": "9%", "align": "center"},
    {"key": "barcode", "label": "Barcode", "visible": False, "order": 5, "width": "9%", "align": "left"},
    {"key": "description", "label": "Details", "visible": False, "order": 6, "width": "10%", "align": "left"},
    {"key": "qty", "label": "Quantity", "visible": True, "order": 7, "width": "7%", "align": "right"},
    {"key": "unit", "label": "Unit", "visible": True, "order": 8, "width": "6%", "align": "center"},
    {"key": "list_price", "label": "List Price", "visible": False, "order": 9, "width": "8%", "align": "right"},
    {"key": "discount", "label": "Discount", "visible": True, "order": 10, "width": "7%", "align": "right"},
    {"key": "rate", "label": "Price", "visible": True, "order": 11, "width": "9%", "align": "right"},
    {"key": "taxable_amount", "label": "Taxable Amt", "visible": False, "order": 12, "width": "9%", "align": "right"},
    {"key": "cgst", "label": "CGST", "visible": False, "order": 13, "width": "6%", "align": "right"},
    {"key": "sgst", "label": "SGST", "visible": False, "order": 14, "width": "6%", "align": "right"},
    {"key": "igst", "label": "IGST", "visible": False, "order": 15, "width": "6%", "align": "right"},
    {"key": "gst_rate", "label": "GST %", "visible": True, "order": 16, "width": "6%", "align": "right"},
    {"key": "total", "label": "Amount", "visible": True, "order": 17, "width": "11%", "align": "right"},
]


def amount_to_words_inr(amount: float) -> str:
    """
    Converts a currency amount to Indian English words.
    Example: 1250.50 -> 'One Thousand Two Hundred Fifty Rupees and Fifty Paise Only'
    """
    ones = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
            "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
            "Seventeen", "Eighteen", "Nineteen"]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]

    def convert_below_thousand(n: int) -> str:
        res = []
        if n >= 100:
            res.append(ones[n // 100] + " Hundred")
            n %= 100
        if n >= 20:
            t = tens[n // 10]
            if n % 10:
                t += "-" + ones[n % 10]
            res.append(t)
        elif n > 0:
            res.append(ones[n])
        return " ".join(res)

    try:
        amt = round(float(amount or 0.0), 2)
    except Exception:
        return ""

    if amt == 0:
        return "Zero Rupees Only"

    rupees = int(amt)
    paise = int(round((amt - rupees) * 100))

    crores = rupees // 10000000
    rupees %= 10000000
    lakhs = rupees // 100000
    rupees %= 100000
    thousands = rupees // 1000
    rupees %= 1000
    hundreds = rupees

    parts = []
    if crores > 0:
        parts.append(convert_below_thousand(crores) + " Crore")
    if lakhs > 0:
        parts.append(convert_below_thousand(lakhs) + " Lakh")
    if thousands > 0:
        parts.append(convert_below_thousand(thousands) + " Thousand")
    if hundreds > 0:
        parts.append(convert_below_thousand(hundreds))

    rupees_str = " ".join(parts).strip() + " Rupees" if parts else ""
    paise_str = (convert_below_thousand(paise) + " Paise") if paise > 0 else ""

    if rupees_str and paise_str:
        return f"{rupees_str} and {paise_str} Only"
    elif rupees_str:
        return f"{rupees_str} Only"
    elif paise_str:
        return f"{paise_str} Only"
    return "Zero Rupees Only"


VOUCHER_TITLES: Dict[str, str] = {
    "sales_invoice": "TAX INVOICE",
    "sales_return": "CREDIT NOTE / SALES RETURN",
    "purchase_invoice": "PURCHASE INVOICE",
    "purchase_return": "DEBIT NOTE / PURCHASE RETURN",
}

VOUCHER_PARTY_LABELS: Dict[str, str] = {
    "sales_invoice": "Customer (Billed To)",
    "sales_return": "Customer (Credit To)",
    "purchase_invoice": "Supplier (Vendor)",
    "purchase_return": "Supplier (Debit To)",
}

VOUCHER_BILLED_TO_LABELS: Dict[str, str] = {
    "sales_invoice": "BILLED TO",
    "sales_return": "BILLED TO / CREDIT TO",
    "purchase_invoice": "SUPPLIER / BILLED FROM",
    "purchase_return": "SUPPLIER / DEBIT TO",
}

VOUCHER_SHIPPED_TO_LABELS: Dict[str, str] = {
    "sales_invoice": "SHIPPED TO",
    "sales_return": "RETURNED FROM",
    "purchase_invoice": "DELIVERED TO",
    "purchase_return": "SHIPPED BACK TO",
}

DEFAULT_TERMS_LIST: List[str] = [
    "E. & O.E.",
    "Goods once sold will not be taken back or exchanged unless specified.",
    "Payment due within agreed credit period.",
    "Interest may be charged on overdue payments as applicable.",
    "Subject to local jurisdiction.",
]


def _sync_terms_fields(raw_footer: Dict[str, Any], default_terms_list: List[str]) -> Tuple[List[str], str]:
    """
    Synchronizes structured editable terms_list and newline-delimited terms_and_conditions
    while maintaining full backwards compatibility with callers that pass either field.
    """
    has_list = "terms_list" in raw_footer and isinstance(raw_footer.get("terms_list"), list)
    has_str = "terms_and_conditions" in raw_footer and raw_footer.get("terms_and_conditions") is not None

    if has_list:
        cleaned_list = [str(item).strip() for item in raw_footer["terms_list"] if str(item).strip()]
        if has_str and not cleaned_list and str(raw_footer["terms_and_conditions"]).strip():
            raw_text = str(raw_footer["terms_and_conditions"])
            lines = [re.sub(r"^\d+[\.\)]\s*", "", ln.strip()) for ln in raw_text.splitlines() if ln.strip()]
            return lines, raw_text
        if has_str:
            str_val = str(raw_footer["terms_and_conditions"])
            parsed = [re.sub(r"^\d+[\.\)]\s*", "", ln.strip()) for ln in str_val.splitlines() if ln.strip()]
            joined_from_list = "\n".join(f"{i}. {t}" for i, t in enumerate(cleaned_list, start=1))
            default_joined = "\n".join(f"{i}. {t}" for i, t in enumerate(default_terms_list, start=1))
            if parsed == cleaned_list and str_val.strip():
                return cleaned_list, str_val
            if str_val.strip() and str_val != default_joined and cleaned_list == default_terms_list:
                return parsed, str_val
            return cleaned_list, joined_from_list
        joined = "\n".join(f"{i}. {t}" for i, t in enumerate(cleaned_list, start=1))
        return cleaned_list, joined

    if has_str:
        str_val = str(raw_footer["terms_and_conditions"])
        parsed = [re.sub(r"^\d+[\.\)]\s*", "", ln.strip()) for ln in str_val.splitlines() if ln.strip()]
        return parsed, str_val

    joined_def = "\n".join(f"{i}. {t}" for i, t in enumerate(default_terms_list, start=1))
    return list(default_terms_list), joined_def


class BillLayoutConfigService:
    """Service handling bill layout configuration, database persistence, and printing layout compilation."""

    def __init__(self, db_manager=None):
        self._db_manager = db_manager or traditional_db_manager
        self._fast_config_file = config.DATA_DIR / "fast_bill_layout_configurations.json"

    # =========================================================================
    # Factory Defaults & Normalization
    # =========================================================================

    def get_default_config(self, voucher_type: str) -> Dict[str, Any]:
        """Returns standard factory default dictionary for the requested voucher type."""
        vt = (voucher_type or "sales_invoice").strip().lower()
        if vt not in VOUCHER_TYPES:
            raise ValueError(f"Invalid voucher type '{voucher_type}'. Supported: {', '.join(VOUCHER_TYPES)}")

        title = VOUCHER_TITLES.get(vt, "TAX INVOICE")
        party_label = VOUCHER_PARTY_LABELS.get(vt, "Customer")
        billed_label = VOUCHER_BILLED_TO_LABELS.get(vt, "BILLED TO")
        shipped_label = VOUCHER_SHIPPED_TO_LABELS.get(vt, "SHIPPED TO")
        default_terms_text = "\n".join(f"{i}. {t}" for i, t in enumerate(DEFAULT_TERMS_LIST, start=1))

        return {
            "voucher_type": vt,
            "layout_name": f"Default {title} Layout",
            "header_config": {
                "show_company_name": True,
                "header_alignment": "center",  # left, center, right
                "company_name_font_size": 15,
                "show_logo": False,
                "logo_data": "",
                "logo_position": "left",  # left, center, right
                "logo_width_mm": 30.0,
                "logo_height_mm": 20.0,
                "show_address": True,
                "show_city_state_pin": True,
                "show_phone": True,
                "show_email": True,
                "show_website": True,
                "show_gstin": True,
                "gstin_position": "below_logo",  # below_logo, adjacent_logo, header_center
                "show_state": True,
                "show_reg_details": True,
                "show_copy_designation": True,
                "custom_header_text": "",
            },
            "invoice_info_config": {
                "title": title,
                "show_title": True,
                "show_voucher_no": True,
                "voucher_no_label": "Invoice No" if "sales" in vt else "Voucher No",
                "show_date": True,
                "date_label": "Date",
                "show_due_date": True,
                "due_date_label": "Due Date",
                "show_party_name": True,
                "party_name_label": party_label,
                "show_party_address": True,
                "show_party_gstin": True,
                "show_party_state": True,
                "show_party_contact": True,
                "show_place_of_supply": True,
                "show_reverse_charge": True,
                "show_gr_rr_no": True,
                "show_transport_name": True,
                "show_vehicle_no": True,
                "show_station": True,
                "hide_empty_optional_fields": True,
                "show_billed_to": True,
                "show_shipped_to": True,
                "billed_to_label": billed_label,
                "shipped_to_label": shipped_label,
                "show_reference_no": True,
                "reference_no_label": "Ref. / Order No",
            },
            "columns_config": copy.deepcopy(DEFAULT_COLUMNS),
            "totals_config": {
                "show_subtotal": True,
                "show_discount_total": True,
                "show_taxable_amount": True,
                "show_cgst_total": True,
                "show_sgst_total": True,
                "show_igst_total": True,
                "show_cess_total": True,
                "show_total_tax": True,
                "show_tax_summary_table": True,
                "show_round_off": True,
                "show_grand_total": True,
                "show_amount_in_words": True,
                "show_payment_method": True,
                "show_amount_paid": True,
                "show_balance_due": True,
            },
            "footer_config": {
                "show_terms": True,
                "terms_list": list(DEFAULT_TERMS_LIST),
                "terms_and_conditions": default_terms_text,
                "show_bank_details": True,
                "bank_name": "",
                "account_holder_name": "",
                "account_number": "",
                "ifsc_code": "",
                "bank_branch": "",
                "upi_id": "",
                "show_customer_notes": True,
                "customer_notes": "Thank you for your business!",
                "show_receiver_signature": True,
                "show_authorized_signatory": True,
                "signatory_title": "Authorized Signatory",
                "signature_image_data": "",
                "signature_space_mm": 16.0,
                "footer_spacing_mm": 4.0,
                "show_signature_box": True,
                "show_company_seal": False,
            },
            "style_config": {
                "font_family": "Helvetica",
                "base_font_size": 9,
                "color_mode": "monochrome",
                "primary_color": "#000000",
                "header_bg_color": "#ffffff",
                "header_text_color": "#000000",
                "border_color": "#000000",
                "compact_mode": False,
            },
            "is_default": True,
        }

    def validate_layout_config(self, config_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validates and sanitizes all sections of a bill layout configuration.
        Ensures columns list contains all required keys and valid ordering.
        Validates uploaded logo and signature images (PNG, JPG, JPEG only).
        """
        vt = str(config_data.get("voucher_type") or "sales_invoice").strip().lower()
        if vt not in VOUCHER_TYPES:
            raise ValueError(f"Invalid voucher_type '{vt}'. Supported: {', '.join(VOUCHER_TYPES)}")

        defaults = self.get_default_config(vt)
        validated: Dict[str, Any] = {
            "voucher_type": vt,
            "layout_name": str(config_data.get("layout_name") or defaults["layout_name"]).strip()[:100],
        }

        # 1. Header Config
        raw_header = config_data.get("header_config") or {}
        if isinstance(raw_header, str):
            try:
                raw_header = json.loads(raw_header)
            except Exception:
                raw_header = {}
        h_cfg = dict(defaults["header_config"])
        for k in h_cfg:
            if k in raw_header:
                if isinstance(h_cfg[k], bool):
                    h_cfg[k] = bool(raw_header[k])
                elif k == "company_name_font_size":
                    try:
                        h_cfg[k] = max(10, min(24, int(float(raw_header[k]))))
                    except (TypeError, ValueError):
                        pass
                elif isinstance(h_cfg[k], (int, float)):
                    try:
                        h_cfg[k] = max(5.0, min(150.0, float(raw_header[k])))
                    except (TypeError, ValueError):
                        pass
                else:
                    h_cfg[k] = str(raw_header[k])
        if h_cfg["logo_position"] not in ("left", "center", "right"):
            h_cfg["logo_position"] = "left"
        if h_cfg["header_alignment"] not in ("left", "center", "right"):
            h_cfg["header_alignment"] = "center"
        if h_cfg["gstin_position"] not in ("below_logo", "adjacent_logo", "header_center"):
            h_cfg["gstin_position"] = "below_logo"
        if h_cfg["logo_data"] and h_cfg["logo_data"].strip():
            # Validate PNG/JPG/JPEG image integrity without distorting
            validate_and_decode_image(
                h_cfg["logo_data"],
                max_width_mm=h_cfg["logo_width_mm"],
                max_height_mm=h_cfg["logo_height_mm"],
            )
        validated["header_config"] = h_cfg

        # 2. Invoice Info Config
        raw_info = config_data.get("invoice_info_config") or {}
        if isinstance(raw_info, str):
            try:
                raw_info = json.loads(raw_info)
            except Exception:
                raw_info = {}
        i_cfg = dict(defaults["invoice_info_config"])
        for k in i_cfg:
            if k in raw_info:
                if isinstance(i_cfg[k], bool):
                    i_cfg[k] = bool(raw_info[k])
                else:
                    i_cfg[k] = str(raw_info[k]).strip()
        validated["invoice_info_config"] = i_cfg

        # 3. Columns Config
        raw_cols = config_data.get("columns_config") or defaults["columns_config"]
        if isinstance(raw_cols, str):
            try:
                raw_cols = json.loads(raw_cols)
            except Exception:
                raw_cols = defaults["columns_config"]
        if not isinstance(raw_cols, list):
            raw_cols = defaults["columns_config"]

        col_map = {c["key"]: c for c in raw_cols if isinstance(c, dict) and "key" in c}
        sanitized_cols = []
        for def_col in DEFAULT_COLUMNS:
            ckey = def_col["key"]
            user_col = col_map.get(ckey, {})
            merged = {
                "key": ckey,
                "label": str(user_col.get("label") or def_col["label"]).strip()[:50],
                "visible": bool(user_col.get("visible", def_col["visible"])),
                "order": int(user_col.get("order", def_col["order"])),
                "width": str(user_col.get("width") or def_col["width"]).strip(),
                "align": str(user_col.get("align") or def_col["align"]).strip().lower(),
            }
            if merged["align"] not in ("left", "center", "right"):
                merged["align"] = def_col["align"]
            sanitized_cols.append(merged)

        # Sort columns by order
        sanitized_cols.sort(key=lambda x: x["order"])
        validated["columns_config"] = sanitized_cols

        # 4. Totals Config
        raw_totals = config_data.get("totals_config") or {}
        if isinstance(raw_totals, str):
            try:
                raw_totals = json.loads(raw_totals)
            except Exception:
                raw_totals = {}
        t_cfg = dict(defaults["totals_config"])
        for k in t_cfg:
            if k in raw_totals:
                t_cfg[k] = bool(raw_totals[k])
        validated["totals_config"] = t_cfg

        # 5. Footer Config
        raw_footer = config_data.get("footer_config") or {}
        if isinstance(raw_footer, str):
            try:
                raw_footer = json.loads(raw_footer)
            except Exception:
                raw_footer = {}
        f_cfg = dict(defaults["footer_config"])
        for k in f_cfg:
            if k in ("terms_list", "terms_and_conditions"):
                continue
            if k in raw_footer:
                if isinstance(f_cfg[k], bool):
                    f_cfg[k] = bool(raw_footer[k])
                elif k == "signature_space_mm":
                    try:
                        f_cfg[k] = max(6.0, min(40.0, float(raw_footer[k])))
                    except (TypeError, ValueError):
                        pass
                elif k == "footer_spacing_mm":
                    try:
                        f_cfg[k] = max(0.0, min(25.0, float(raw_footer[k])))
                    except (TypeError, ValueError):
                        pass
                else:
                    f_cfg[k] = str(raw_footer[k])

        terms_list, terms_str = _sync_terms_fields(raw_footer, defaults["footer_config"]["terms_list"])
        f_cfg["terms_list"] = terms_list
        f_cfg["terms_and_conditions"] = terms_str

        if f_cfg.get("signature_image_data") and f_cfg["signature_image_data"].strip():
            validate_and_decode_image(
                f_cfg["signature_image_data"],
                max_width_mm=40.0,
                max_height_mm=max(10.0, f_cfg["signature_space_mm"]),
            )
        validated["footer_config"] = f_cfg

        # 6. Style Config
        raw_style = config_data.get("style_config") or {}
        if isinstance(raw_style, str):
            try:
                raw_style = json.loads(raw_style)
            except Exception:
                raw_style = {}
        s_cfg = dict(defaults["style_config"])
        for k in s_cfg:
            if k in raw_style:
                if isinstance(s_cfg[k], bool):
                    s_cfg[k] = bool(raw_style[k])
                elif isinstance(s_cfg[k], int):
                    try:
                        s_cfg[k] = max(7, min(16, int(raw_style[k])))
                    except (TypeError, ValueError):
                        pass
                else:
                    s_cfg[k] = str(raw_style[k])
        custom_bg = str(raw_style.get("header_bg_color") or "").strip().lower()
        raw_mode = str(raw_style.get("color_mode") or "").strip().lower()
        if custom_bg and custom_bg not in ("#ffffff", "white", "#000000", "black") and (custom_bg != "#1e40af" or raw_mode == "color"):
            mode = "color"
        elif raw_mode in ("monochrome", "color"):
            mode = raw_mode
        else:
            mode = "monochrome"

        s_cfg["color_mode"] = mode
        if mode == "monochrome":
            s_cfg["header_bg_color"] = "#ffffff"
            s_cfg["header_text_color"] = "#000000"
            s_cfg["primary_color"] = "#000000"
            s_cfg["border_color"] = "#000000"
        validated["style_config"] = s_cfg

        return validated

    # =========================================================================
    # Traditional Billing Persistence (data/traditional_billing.db)
    # =========================================================================

    def get_layout_config(
        self,
        company_id: str,
        voucher_type: str,
        branch_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Retrieves layout configuration for company and voucher_type from Traditional Billing database.
        Returns saved configuration or standard defaults if not yet customized.
        """
        if not company_id:
            raise ValueError("company_id is required.")
        vt = (voucher_type or "sales_invoice").strip().lower()
        if vt not in VOUCHER_TYPES:
            raise ValueError(f"Invalid voucher type '{voucher_type}'. Supported: {', '.join(VOUCHER_TYPES)}")

        self._db_manager.ensure_initialized()

        with self._db_manager.read_session_scope() as session:
            stmt = select(BillLayoutConfiguration).where(
                BillLayoutConfiguration.company_id == company_id,
                BillLayoutConfiguration.voucher_type == vt
            )
            row = session.scalars(stmt).first()
            if row:
                return self._row_to_dict(row)

        defaults = self.get_default_config(vt)
        defaults["company_id"] = company_id
        defaults["branch_id"] = branch_id
        defaults["is_default"] = True
        return defaults

    def save_layout_config(
        self,
        company_id: str,
        voucher_type: str,
        config_data: Dict[str, Any],
        branch_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Saves or updates bill layout configuration in Traditional Billing database.
        Idempotent: updates existing without duplicates.
        """
        if not company_id:
            raise ValueError("company_id is required.")

        config_data["voucher_type"] = voucher_type
        validated = self.validate_layout_config(config_data)
        vt = validated["voucher_type"]

        self._db_manager.ensure_initialized()

        with self._db_manager.session_scope() as session:
            comp = session.get(Company, company_id)
            if not comp:
                raise ValueError(f"Company '{company_id}' not found in Traditional Billing.")

            target_branch_id = branch_id
            if not target_branch_id:
                branch_stmt = select(Branch).where(
                    Branch.company_id == company_id,
                    Branch.code == "BR01"
                )
                br = session.scalars(branch_stmt).first()
                if br:
                    target_branch_id = br.id

            stmt = select(BillLayoutConfiguration).where(
                BillLayoutConfiguration.company_id == company_id,
                BillLayoutConfiguration.voucher_type == vt
            )
            existing = session.scalars(stmt).first()

            if existing:
                existing.layout_name = validated["layout_name"]
                existing.header_config = json.dumps(validated["header_config"])
                existing.invoice_info_config = json.dumps(validated["invoice_info_config"])
                existing.columns_config = json.dumps(validated["columns_config"])
                existing.totals_config = json.dumps(validated["totals_config"])
                existing.footer_config = json.dumps(validated["footer_config"])
                existing.style_config = json.dumps(validated["style_config"])
                existing.branch_id = target_branch_id
                existing.updated_at = utc_now()
                target_obj = existing
                logger.info(f"Updated Bill Layout [{vt}] for Company {company_id}.")
            else:
                target_obj = BillLayoutConfiguration(
                    id=str(uuid.uuid4()),
                    company_id=company_id,
                    branch_id=target_branch_id,
                    voucher_type=vt,
                    layout_name=validated["layout_name"],
                    header_config=json.dumps(validated["header_config"]),
                    invoice_info_config=json.dumps(validated["invoice_info_config"]),
                    columns_config=json.dumps(validated["columns_config"]),
                    totals_config=json.dumps(validated["totals_config"]),
                    footer_config=json.dumps(validated["footer_config"]),
                    style_config=json.dumps(validated["style_config"]),
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                session.add(target_obj)
                logger.info(f"Created Bill Layout [{vt}] for Company {company_id}.")

            session.flush()
            result = self._row_to_dict(target_obj)

        result["is_default"] = False
        return result

    def reset_layout_config(
        self,
        company_id: str,
        voucher_type: str,
        section: Optional[str] = None,
        branch_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Resets entire layout or a specific section ('header', 'columns', 'totals', 'footer', 'style')
        to factory defaults.
        """
        if not company_id:
            raise ValueError("company_id is required.")
        vt = (voucher_type or "sales_invoice").strip().lower()
        if vt not in VOUCHER_TYPES:
            raise ValueError(f"Invalid voucher type '{voucher_type}'.")

        defaults = self.get_default_config(vt)
        self._db_manager.ensure_initialized()

        with self._db_manager.session_scope() as session:
            stmt = select(BillLayoutConfiguration).where(
                BillLayoutConfiguration.company_id == company_id,
                BillLayoutConfiguration.voucher_type == vt
            )
            existing = session.scalars(stmt).first()

            if existing:
                if section and section in ("header_config", "invoice_info_config", "columns_config", "totals_config", "footer_config", "style_config"):
                    # Partial reset of single section
                    sec_key = section if section.endswith("_config") else f"{section}_config"
                    if sec_key in defaults:
                        setattr(existing, sec_key, json.dumps(defaults[sec_key]))
                        existing.updated_at = utc_now()
                        session.flush()
                        res = self._row_to_dict(existing)
                        res["is_default"] = False
                        return res
                else:
                    # Full reset: delete custom record
                    session.delete(existing)
                    logger.info(f"Reset entire Bill Layout [{vt}] for Company {company_id} to defaults.")

        defaults["company_id"] = company_id
        defaults["branch_id"] = branch_id
        defaults["is_default"] = True
        return defaults

    def duplicate_layout_config(
        self,
        company_id: str,
        from_voucher_type: str,
        to_voucher_type: str,
        branch_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Duplicates settings from an existing voucher layout as a starting point for another voucher type.
        Adjusts the invoice title and party labels appropriately.
        """
        source = self.get_layout_config(company_id, from_voucher_type, branch_id=branch_id)
        duplicated = copy.deepcopy(source)

        to_vt = to_voucher_type.strip().lower()
        if to_vt not in VOUCHER_TYPES:
            raise ValueError(f"Invalid target voucher type '{to_voucher_type}'.")

        duplicated["voucher_type"] = to_vt
        duplicated["layout_name"] = f"Copy of {source.get('layout_name', from_voucher_type)} for {VOUCHER_TITLES.get(to_vt, to_vt)}"
        # Retain target-specific titles & party labels
        duplicated["invoice_info_config"]["title"] = VOUCHER_TITLES.get(to_vt, "INVOICE")
        duplicated["invoice_info_config"]["party_name_label"] = VOUCHER_PARTY_LABELS.get(to_vt, "Customer")
        duplicated["invoice_info_config"]["billed_to_label"] = VOUCHER_BILLED_TO_LABELS.get(to_vt, "BILLED TO")
        duplicated["invoice_info_config"]["shipped_to_label"] = VOUCHER_SHIPPED_TO_LABELS.get(to_vt, "SHIPPED TO")

        return self.save_layout_config(company_id, to_vt, duplicated, branch_id=branch_id)

    def get_company_details(self, company_id: str) -> Dict[str, Any]:
        """
        Loads actual company information from database records (Traditional or Fast Billing)
        and GST Tax Configuration when available.
        NEVER invents a sample GSTIN or fake contact details.
        """
        gstin_override = ""
        state_override = ""
        try:
            from services.gst_tax_config_service import gst_tax_config_service
            gst_cfg = gst_tax_config_service.get_config(company_id)
            if gst_cfg:
                gstin_override = (gst_cfg.get("gstin") or "").strip()
                state_override = (gst_cfg.get("state_name") or "").strip()
        except Exception:
            pass

        self._db_manager.ensure_initialized()
        with self._db_manager.read_session_scope() as session:
            comp = session.get(Company, company_id)
            if not comp:
                comp = session.query(Company).filter((Company.id == company_id) | (Company.code == company_id)).first()
            if comp:
                return {
                    "company_id": comp.id,
                    "company_name": comp.name or "",
                    "code": comp.code or "",
                    "gstin": (comp.gstin or "").strip() or gstin_override,
                    "state": (comp.state or "").strip() or state_override,
                    "city": (getattr(comp, "city", "") or "").strip(),
                    "pincode": (getattr(comp, "pincode", "") or "").strip(),
                    "fin_year": (comp.fin_year or "").strip(),
                    "address": (getattr(comp, "address", "") or "").strip(),
                    "phone": (getattr(comp, "phone", "") or getattr(comp, "mobile", "") or "").strip(),
                    "email": (getattr(comp, "email", "") or "").strip(),
                    "website": (getattr(comp, "website", "") or "").strip(),
                }

        # Check Fast Billing database if not found in Traditional DB
        try:
            from db.database import db_manager
            with db_manager.get_connection() as conn:
                cur = conn.cursor()
                cur.execute("SELECT * FROM companies WHERE id = ? OR code = ?;", (company_id, company_id))
                row = cur.fetchone()
                if row:
                    r = dict(row)
                    return {
                        "company_id": r.get("id", company_id),
                        "company_name": (r.get("name") or "").strip(),
                        "code": (r.get("code") or "").strip(),
                        "gstin": (r.get("gstin") or r.get("tax_no") or "").strip() or gstin_override,
                        "state": (r.get("state") or "").strip() or state_override,
                        "city": (r.get("city") or "").strip(),
                        "pincode": (r.get("pincode") or "").strip(),
                        "fin_year": (r.get("fin_year") or r.get("fin_yr") or "").strip(),
                        "address": (r.get("address") or "").strip(),
                        "phone": (r.get("phone") or r.get("mobile") or "").strip(),
                        "email": (r.get("email") or "").strip(),
                        "website": (r.get("website") or "").strip(),
                    }
        except Exception as e:
            logger.debug(f"Fast billing company detail lookup: {e}")

        # Fallback to first company in Traditional DB if company_id is generic/unauthenticated
        if company_id in ("COMP0001", "", None):
            try:
                with self._db_manager.read_session_scope() as session:
                    first_comp = session.query(Company).first()
                    if first_comp:
                        return {
                            "company_id": first_comp.id,
                            "company_name": first_comp.name or "",
                            "code": first_comp.code or "",
                            "gstin": (first_comp.gstin or "").strip() or gstin_override,
                            "state": (first_comp.state or "").strip() or state_override,
                            "city": (getattr(first_comp, "city", "") or "").strip(),
                            "pincode": (getattr(first_comp, "pincode", "") or "").strip(),
                            "fin_year": (first_comp.fin_year or "").strip(),
                            "address": (getattr(first_comp, "address", "") or "").strip(),
                            "phone": (getattr(first_comp, "phone", "") or getattr(first_comp, "mobile", "") or "").strip(),
                            "email": (getattr(first_comp, "email", "") or "").strip(),
                            "website": (getattr(first_comp, "website", "") or "").strip(),
                        }
            except Exception:
                pass

        return {
            "company_id": company_id,
            "company_name": "",
            "gstin": gstin_override,
            "state": state_override,
            "city": "",
            "pincode": "",
            "code": "",
            "fin_year": "",
            "address": "",
            "phone": "",
            "email": "",
            "website": "",
        }

    def _merge_with_defaults(self, vt: str, raw_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Merges stored config sections with current factory defaults so new fields always exist."""
        defaults = self.get_default_config(vt)
        out = dict(raw_dict)
        for sec in ("header_config", "invoice_info_config", "totals_config", "footer_config", "style_config"):
            saved_sec = raw_dict.get(sec)
            if isinstance(saved_sec, str):
                try:
                    saved_sec = json.loads(saved_sec)
                except Exception:
                    saved_sec = {}
            merged = dict(defaults[sec])
            if isinstance(saved_sec, dict):
                merged.update(saved_sec)
            if sec == "footer_config":
                tl, ts = _sync_terms_fields(merged, defaults["footer_config"]["terms_list"])
                merged["terms_list"] = tl
                merged["terms_and_conditions"] = ts
            out[sec] = merged

        saved_cols = raw_dict.get("columns_config")
        if isinstance(saved_cols, str):
            try:
                saved_cols = json.loads(saved_cols)
            except Exception:
                saved_cols = None
        if isinstance(saved_cols, list) and saved_cols:
            existing_keys = {c.get("key") for c in saved_cols if isinstance(c, dict)}
            merged_cols = list(saved_cols)
            for def_c in DEFAULT_COLUMNS:
                if def_c["key"] not in existing_keys:
                    merged_cols.append(copy.deepcopy(def_c))
            merged_cols.sort(key=lambda x: int(x.get("order", 99)))
            out["columns_config"] = merged_cols
        else:
            out["columns_config"] = copy.deepcopy(DEFAULT_COLUMNS)
        return out

    def _row_to_dict(self, row: BillLayoutConfiguration) -> Dict[str, Any]:
        """Converts ORM model instance to JSON-serializable dictionary merged with latest defaults."""
        raw = {
            "id": row.id,
            "company_id": row.company_id,
            "branch_id": row.branch_id,
            "voucher_type": row.voucher_type,
            "layout_name": row.layout_name,
            "header_config": json.loads(row.header_config) if isinstance(row.header_config, str) else row.header_config,
            "invoice_info_config": json.loads(row.invoice_info_config) if isinstance(row.invoice_info_config, str) else row.invoice_info_config,
            "columns_config": json.loads(row.columns_config) if isinstance(row.columns_config, str) else row.columns_config,
            "totals_config": json.loads(row.totals_config) if isinstance(row.totals_config, str) else row.totals_config,
            "footer_config": json.loads(row.footer_config) if isinstance(row.footer_config, str) else row.footer_config,
            "style_config": json.loads(row.style_config) if isinstance(row.style_config, str) else row.style_config,
            "is_default": False,
        }
        return self._merge_with_defaults(row.voucher_type, raw)

    # =========================================================================
    # Fast Billing Isolation (data/fast_bill_layout_configurations.json)
    # Guarantees data/anti_matrix_billing.db is untouched!
    # =========================================================================

    def _read_fast_layouts(self) -> Dict[str, Any]:
        """Reads persisted Fast Billing layout configs from isolated JSON store."""
        if self._fast_config_file.exists():
            try:
                with open(self._fast_config_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"Error reading fast bill layouts: {e}")
        return {}

    def _write_fast_layouts(self, store: Dict[str, Any]) -> None:
        """Writes Fast Billing layout configs to isolated JSON store."""
        self._fast_config_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self._fast_config_file, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=2)

    def get_fast_layout_config(self, company_id: str, voucher_type: str) -> Dict[str, Any]:
        """Loads bill layout for Fast Billing mode."""
        vt = (voucher_type or "sales_invoice").strip().lower()
        key = f"{company_id}::{vt}"
        store = self._read_fast_layouts()
        if key in store:
            cfg = self._merge_with_defaults(vt, dict(store[key]))
            cfg["is_default"] = False
            if not cfg.get("header_config", {}).get("show_logo", False):
                try:
                    trad_cfg = self.get_layout_config(company_id, vt)
                    if trad_cfg and not trad_cfg.get("is_default", False) and trad_cfg.get("header_config", {}).get("show_logo", False):
                        return trad_cfg
                except Exception:
                    pass
            return cfg

        # Fall back to Traditional Billing database if company has a saved layout
        try:
            trad_cfg = self.get_layout_config(company_id, vt)
            if trad_cfg and not trad_cfg.get("is_default", False):
                return trad_cfg
        except Exception:
            pass

        # If company_id is "COMP0001" or generic, also check first company in traditional DB
        if company_id in ("COMP0001", "", None):
            try:
                self._db_manager.ensure_initialized()
                with self._db_manager.read_session_scope() as session:
                    first_comp = session.query(Company).first()
                    if first_comp:
                        trad_cfg = self.get_layout_config(first_comp.id, vt)
                        if trad_cfg and not trad_cfg.get("is_default", False):
                            return trad_cfg
            except Exception:
                pass

        defaults = self.get_default_config(vt)
        defaults["company_id"] = company_id
        defaults["is_default"] = True
        return defaults

    def save_fast_layout_config(self, company_id: str, voucher_type: str, config_data: Dict[str, Any]) -> Dict[str, Any]:
        """Saves bill layout for Fast Billing mode without touching SQLite database."""
        config_data["voucher_type"] = voucher_type
        validated = self.validate_layout_config(config_data)
        vt = validated["voucher_type"]
        key = f"{company_id}::{vt}"
        store = self._read_fast_layouts()
        validated["company_id"] = company_id
        validated["updated_at"] = datetime.now(timezone.utc).isoformat()
        store[key] = validated
        self._write_fast_layouts(store)
        validated["is_default"] = False
        return validated

    def reset_fast_layout_config(self, company_id: str, voucher_type: str) -> Dict[str, Any]:
        """Resets Fast Billing layout to defaults."""
        vt = (voucher_type or "sales_invoice").strip().lower()
        key = f"{company_id}::{vt}"
        store = self._read_fast_layouts()
        if key in store:
            del store[key]
            self._write_fast_layouts(store)
        defaults = self.get_default_config(vt)
        defaults["company_id"] = company_id
        defaults["is_default"] = True
        return defaults

    def duplicate_fast_layout_config(self, company_id: str, from_voucher_type: str, to_voucher_type: str) -> Dict[str, Any]:
        """Duplicates Fast Billing layout."""
        source = self.get_fast_layout_config(company_id, from_voucher_type)
        duplicated = copy.deepcopy(source)
        to_vt = to_voucher_type.strip().lower()
        duplicated["voucher_type"] = to_vt
        duplicated["invoice_info_config"]["title"] = VOUCHER_TITLES.get(to_vt, "INVOICE")
        return self.save_fast_layout_config(company_id, to_vt, duplicated)

    # =========================================================================
    # Printing & Live Preview Compiler
    # Integrates Phase 1 Paper Configuration with Phase 2 Bill Layout Configuration
    # =========================================================================

    def _resolve_paper_geometry(
        self,
        company_id: str,
        paper_format: str,
        is_fast_billing: bool = False,
        orientation: Optional[str] = None,
        custom_width_mm: Optional[float] = None,
        custom_height_mm: Optional[float] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Single source of truth for physical paper geometry (mm & pt) across A4, A5,
        Thermal 80mm, Thermal 58mm, and Custom paper formats.
        Never uses viewport dimensions; strictly derives printable area from physical paper
        dimensions and configured hardware/page margins.
        """
        from reportlab.lib.units import mm

        raw_fmt = (paper_format or "a4").strip().lower()
        is_thermal = "thermal" in raw_fmt
        if is_thermal:
            query_fmt = "thermal"
        elif raw_fmt == "a5":
            query_fmt = "a5"
        elif raw_fmt == "custom":
            query_fmt = "a4"
        else:
            raw_fmt = "a4"
            query_fmt = "a4"

        if is_fast_billing:
            paper_cfg = paper_config_service.get_fast_paper_config(company_id, query_fmt)
        else:
            paper_cfg = paper_config_service.get_paper_config(company_id, query_fmt)

        if is_thermal:
            cfg_w = float(paper_cfg.get("width_mm") or 80.0)
            if "58" in raw_fmt:
                page_w_mm = 58.0
                fmt_norm = "thermal-58"
                default_printable = 48.0
                default_tb = 3.5
            elif "80" in raw_fmt:
                page_w_mm = 80.0
                fmt_norm = "thermal-80"
                default_printable = 72.0
                default_tb = 4.0
            else:
                page_w_mm = cfg_w
                fmt_norm = "thermal-58" if page_w_mm <= 65.0 else "thermal-80"
                default_printable = 48.0 if page_w_mm <= 65.0 else 72.0
                default_tb = 3.5 if page_w_mm <= 65.0 else 4.0

            cfg_ml = float(paper_cfg.get("margin_left_mm", 2.0) or 2.0)
            cfg_mr = float(paper_cfg.get("margin_right_mm", 2.0) or 2.0)
            cfg_mt = float(paper_cfg.get("margin_top_mm", default_tb) or default_tb)
            cfg_mb = float(paper_cfg.get("margin_bottom_mm", default_tb) or default_tb)

            # Account for thermal hardware non-printable margins:
            # If paper_cfg matches the selected roll width, honor its configured printable_width_mm;
            # otherwise use the standard hardware printable width (72mm for 80mm roll, 48mm for 58mm roll).
            if abs(cfg_w - page_w_mm) < 1.0 and paper_cfg.get("printable_width_mm"):
                hw_printable = min(float(paper_cfg["printable_width_mm"]), page_w_mm - cfg_ml - cfg_mr)
            else:
                hw_printable = min(default_printable, page_w_mm - cfg_ml - cfg_mr)
            hw_printable = max(36.0, hw_printable)

            # Distribute hardware + configured horizontal margins evenly around printable area
            side_margin_mm = round(max(1.5, (page_w_mm - hw_printable) / 2.0), 2)
            printable_w_mm = round(page_w_mm - 2.0 * side_margin_mm, 2)

            geom = {
                "paper_format": fmt_norm,
                "orientation": "portrait",
                "is_thermal": True,
                "is_thermal_58": fmt_norm == "thermal-58",
                "is_thermal_80": fmt_norm == "thermal-80",
                "page_width_mm": round(page_w_mm, 2),
                "page_height_mm": None,  # Continuous roll — resolved dynamically from rendered flowables
                "margin_left_mm": side_margin_mm,
                "margin_right_mm": side_margin_mm,
                "margin_top_mm": round(cfg_mt, 2),
                "margin_bottom_mm": round(cfg_mb, 2),
                "printable_width_mm": printable_w_mm,
                "printable_height_mm": None,
                "page_width_pt": page_w_mm * mm,
                "margin_left_pt": side_margin_mm * mm,
                "margin_right_pt": side_margin_mm * mm,
                "margin_top_pt": cfg_mt * mm,
                "margin_bottom_pt": cfg_mb * mm,
                "printable_width_pt": printable_w_mm * mm,
                "default_printer": paper_cfg.get("default_printer", ""),
            }
            return geom, paper_cfg

        # Sheet formats: A4, A5, Custom
        if raw_fmt == "custom":
            base_w_mm = float(custom_width_mm or paper_cfg.get("width_mm") or 100.0)
            base_h_mm = float(custom_height_mm or paper_cfg.get("height_mm") or 150.0)
            def_m = 10.0
        elif raw_fmt == "a5":
            base_w_mm = float(paper_cfg.get("width_mm", 148.0) or 148.0)
            base_h_mm = float(paper_cfg.get("height_mm", 210.0) or 210.0)
            def_m = 8.0
        else:
            base_w_mm = float(paper_cfg.get("width_mm", 210.0) or 210.0)
            base_h_mm = float(paper_cfg.get("height_mm", 297.0) or 297.0)
            def_m = 10.0

        orient = (orientation or paper_cfg.get("orientation") or "portrait").strip().lower()
        if orient not in ("portrait", "landscape"):
            orient = "portrait"

        page_w_mm = base_h_mm if orient == "landscape" else base_w_mm
        page_h_mm = base_w_mm if orient == "landscape" else base_h_mm

        ml_mm = float(paper_cfg.get("margin_left_mm", def_m) if paper_cfg.get("margin_left_mm") is not None else def_m)
        mr_mm = float(paper_cfg.get("margin_right_mm", def_m) if paper_cfg.get("margin_right_mm") is not None else def_m)
        mt_mm = float(paper_cfg.get("margin_top_mm", def_m) if paper_cfg.get("margin_top_mm") is not None else def_m)
        mb_mm = float(paper_cfg.get("margin_bottom_mm", def_m) if paper_cfg.get("margin_bottom_mm") is not None else def_m)

        printable_w_mm = max(40.0, page_w_mm - ml_mm - mr_mm)
        printable_h_mm = max(40.0, page_h_mm - mt_mm - mb_mm)

        geom = {
            "paper_format": raw_fmt,
            "orientation": orient,
            "is_thermal": False,
            "is_thermal_58": False,
            "is_thermal_80": False,
            "page_width_mm": round(page_w_mm, 2),
            "page_height_mm": round(page_h_mm, 2),
            "margin_left_mm": round(ml_mm, 2),
            "margin_right_mm": round(mr_mm, 2),
            "margin_top_mm": round(mt_mm, 2),
            "margin_bottom_mm": round(mb_mm, 2),
            "printable_width_mm": round(printable_w_mm, 2),
            "printable_height_mm": round(printable_h_mm, 2),
            "page_width_pt": page_w_mm * mm,
            "page_height_pt": page_h_mm * mm,
            "margin_left_pt": ml_mm * mm,
            "margin_right_pt": mr_mm * mm,
            "margin_top_pt": mt_mm * mm,
            "margin_bottom_pt": mb_mm * mm,
            "printable_width_pt": printable_w_mm * mm,
            "printable_height_pt": printable_h_mm * mm,
            "default_printer": paper_cfg.get("default_printer", ""),
        }
        return geom, paper_cfg

    @staticmethod
    def _select_a5_portrait_columns(active_cols: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], bool]:
        """
        Dedicated A5 Portrait half-sheet column strategy:
        Prevents squeezing 9+ A4 columns into 132mm printable width by prioritizing core columns
        (S.No, Description with generous >=36% width, HSN, Qty+Unit combined, Rate, GST%, Amount).
        Returns (columns_list, merge_unit_into_qty).
        """
        if len(active_cols) <= 7:
            return active_cols, False
        key_map = {c["key"]: c for c in active_cols}
        a5_spec = [
            ("sl_no", "S.No.", "7%", "center"),
            ("name", "Description of Goods", "36%", "left"),
            ("hsn", "HSN", "11%", "center"),
            ("qty", "Qty", "11%", "right"),
            ("rate", "Rate", "13%", "right"),
            ("gst_rate", "GST%", "8%", "center"),
            ("total", "Amount", "14%", "right"),
        ]
        chosen: List[Dict[str, Any]] = []
        for k, def_lbl, w, align in a5_spec:
            if k in key_map:
                c = dict(key_map[k])
                c["width"] = w
                c["align"] = align
                if k == "hsn":
                    c["label"] = "HSN"
                elif k == "qty":
                    c["label"] = "Qty"
                elif k == "gst_rate":
                    c["label"] = "GST%"
                chosen.append(c)
        if len(chosen) < 4:
            return active_cols[:7], False
        return chosen, ("unit" in key_map)

    def _compile_thermal_pdf(
        self,
        voucher_data: Dict[str, Any],
        company_id: str,
        voucher_type: str,
        geom: Dict[str, Any],
        paper_cfg: Dict[str, Any],
        layout_cfg: Dict[str, Any],
        resolved_copy_labels: List[str],
        output_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """
        Dedicated Thermal 80mm and Thermal 58mm PDF receipt compiler.
        - Uses actual physical roll width (80mm / 58mm) and printable width (72mm / 48mm)
          accounting for thermal printer hardware margins.
        - Separate layout architecture for 80mm (compact 4-col item table) vs 58mm
          (narrow stacked 2-line items & vertically stacked metadata).
        - Dynamically sizes PDF height to the exact rendered receipt length (no clipping, no A4 fallback).
        """
        import html as html_lib
        from reportlab.lib import colors
        from reportlab import rl_config
        rl_config.allowTableBoundsErrors = 1
        from reportlab.platypus import (
            SimpleDocTemplate,
            Paragraph,
            Spacer,
            Table,
            TableStyle,
            PageBreak,
            HRFlowable,
            Image as ReportLabImage,
        )
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm

        def esc(val: Any) -> str:
            return html_lib.escape(str(val if val is not None else ""), quote=False)

        is_58 = bool(geom["is_thermal_58"])
        fmt = geom["paper_format"]
        page_w_pt = geom["page_width_pt"]
        ml_pt = geom["margin_left_pt"]
        mr_pt = geom["margin_right_pt"]
        mt_pt = geom["margin_top_pt"]
        mb_pt = geom["margin_bottom_pt"]
        pw = geom["printable_width_pt"]

        header_cfg = layout_cfg.get("header_config", {})
        info_cfg = layout_cfg.get("invoice_info_config", {})
        totals_cfg = layout_cfg.get("totals_config", {})
        footer_cfg = layout_cfg.get("footer_config", {})

        company_details = self.get_company_details(company_id)
        comp_name = (company_details.get("company_name") or voucher_data.get("company_name") or "").strip()
        comp_gstin = (company_details.get("gstin") or voucher_data.get("company_gstin") or "").strip()
        comp_address = (company_details.get("address") or voucher_data.get("company_address") or "").strip()
        comp_city = (company_details.get("city") or "").strip()
        comp_state = (company_details.get("state") or voucher_data.get("company_state") or "").strip()
        comp_pin = (company_details.get("pincode") or "").strip()
        comp_phone = (company_details.get("phone") or voucher_data.get("company_phone") or "").strip()
        comp_email = (company_details.get("email") or voucher_data.get("company_email") or "").strip()

        # Conditional logo — ONLY displayed if uploaded and fits cleanly within narrow thermal width
        decoded_logo: Optional[Dict[str, Any]] = None
        if header_cfg.get("show_logo", False) and (header_cfg.get("logo_data") or "").strip():
            try:
                max_lw = 24.0 if is_58 else 34.0
                max_lh = 10.0 if is_58 else 14.0
                decoded_logo = validate_and_decode_image(header_cfg["logo_data"], max_lw, max_lh)
            except Exception as img_err:
                logger.warning(f"Skipping thermal logo image: {img_err}")
                decoded_logo = None

        vch_no = str(voucher_data.get("vch_no") or voucher_data.get("voucher_number") or voucher_data.get("voucher_no") or "")
        vch_date = str(voucher_data.get("vch_date") or voucher_data.get("date") or "")
        party_name = str(voucher_data.get("party_name") or voucher_data.get("customer_name") or voucher_data.get("supplier_name") or "CASH").strip()
        party_gstin = str(voucher_data.get("party_gstin") or voucher_data.get("supplier_gstin") or "").strip()
        pay_method = str(voucher_data.get("payment_method") or voucher_data.get("payment_mode") or "CASH").strip()

        raw_items = voucher_data.get("items") or [
            {"name": "Standard Sample Item 01", "qty": 2.0, "unit": "Pcs", "rate": 500.0, "total": 1000.0},
        ]

        subtotal = float(voucher_data.get("subtotal", 0.0) or 0.0)
        disc_tot = float(voucher_data.get("discount_total", 0.0) or 0.0)
        taxable = float(voucher_data.get("taxable_amount", subtotal) or 0.0)
        cgst_tot = float(voucher_data.get("cgst_amount", 0.0) or 0.0)
        sgst_tot = float(voucher_data.get("sgst_amount", 0.0) or 0.0)
        igst_tot = float(voucher_data.get("igst_amount", 0.0) or 0.0)
        cess_tot = float(voucher_data.get("cess_amount", 0.0) or 0.0)
        total_tax = round(cgst_tot + sgst_tot + igst_tot + cess_tot, 2)
        round_off = float(voucher_data.get("round_off", 0.0) or 0.0)
        grand_tot = float(voucher_data.get("grand_total", taxable + total_tax + round_off) or 0.0)
        words = voucher_data.get("amount_in_words") or amount_to_words_inr(grand_tot)
        title_text = str(info_cfg.get("title") or VOUCHER_TITLES.get(voucher_type, "TAX INVOICE")).upper()

        styles = getSampleStyleSheet()
        f_title = 9.0 if is_58 else 10.5
        f_sub = 6.5 if is_58 else 7.5
        f_body = 6.5 if is_58 else 7.5
        f_tot = 8.5 if is_58 else 9.5

        st_center_bold = ParagraphStyle("ThCB", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_title, leading=f_title + 2, alignment=1, textColor=colors.black)
        st_center = ParagraphStyle("ThC", parent=styles["Normal"], fontName="Helvetica", fontSize=f_sub, leading=f_sub + 1.8, alignment=1, textColor=colors.HexColor("#1e293b"))
        st_center_copy = ParagraphStyle("ThCC", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_sub, leading=f_sub + 2, alignment=1, textColor=colors.black)
        st_left = ParagraphStyle("ThL", parent=styles["Normal"], fontName="Helvetica", fontSize=f_body, leading=f_body + 1.8, alignment=0, textColor=colors.black)
        st_left_bold = ParagraphStyle("ThLB", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_body, leading=f_body + 1.8, alignment=0, textColor=colors.black)
        st_right = ParagraphStyle("ThR", parent=styles["Normal"], fontName="Helvetica", fontSize=f_body, leading=f_body + 1.8, alignment=2, textColor=colors.black)
        st_right_bold = ParagraphStyle("ThRB", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_body, leading=f_body + 1.8, alignment=2, textColor=colors.black)
        st_center_cell = ParagraphStyle("ThCellC", parent=styles["Normal"], fontName="Helvetica", fontSize=f_body, leading=f_body + 1.8, alignment=1, textColor=colors.black)
        st_grand_l = ParagraphStyle("ThGL", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_tot, leading=f_tot + 2, alignment=0, textColor=colors.black)
        st_grand_r = ParagraphStyle("ThGR", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=f_tot, leading=f_tot + 2, alignment=2, textColor=colors.black)
        st_small_italic = ParagraphStyle("ThSI", parent=styles["Normal"], fontName="Helvetica-Oblique", fontSize=max(5.8, f_body - 0.6), leading=f_body + 1.2, alignment=0, textColor=colors.HexColor("#334155"))

        def _hr(thickness: float = 0.5, dash: Optional[List[int]] = None) -> Any:
            return HRFlowable(width="100%", thickness=thickness, color=colors.HexColor("#334155"), dash=dash, spaceBefore=2, spaceAfter=2)

        def _build_thermal_copy(active_copy_label: str) -> List[Any]:
            story: List[Any] = []
            # 1. Centered Company Header (+ conditional logo)
            if decoded_logo:
                rl_logo = ReportLabImage(
                    io.BytesIO(decoded_logo["bytes"]),
                    width=decoded_logo["draw_width_pt"],
                    height=decoded_logo["draw_height_pt"],
                )
                rl_logo.hAlign = "CENTER"
                story.append(rl_logo)
                story.append(Spacer(1, 2))

            if header_cfg.get("show_company_name", True) and comp_name:
                story.append(Paragraph(esc(comp_name.upper()), st_center_bold))
            if header_cfg.get("show_address", True) and comp_address:
                story.append(Paragraph(esc(comp_address), st_center))
            loc_parts = [p for p in (comp_city, comp_state, f"PIN: {comp_pin}" if comp_pin else "") if p]
            if loc_parts:
                story.append(Paragraph(esc(", ".join(loc_parts)), st_center))
            contact_parts = []
            if header_cfg.get("show_phone", True) and comp_phone:
                contact_parts.append(f"Ph: {comp_phone}")
            if header_cfg.get("show_email", True) and comp_email:
                contact_parts.append(comp_email)
            if contact_parts:
                story.append(Paragraph(esc(" | ".join(contact_parts)), st_center))
            if header_cfg.get("show_gstin", True) and comp_gstin:
                story.append(Paragraph(f"<b>GSTIN:</b> {esc(comp_gstin)}", st_center))

            story.append(Spacer(1, 1.5))
            story.append(Paragraph(f"<b>{esc(title_text)}</b>", st_center_copy))
            if header_cfg.get("show_copy_designation", True) and active_copy_label:
                story.append(Paragraph(f"[ {esc(active_copy_label)} ]", st_center_copy))
            story.append(_hr(0.5, [2, 2]))

            # 2. Metadata (Stacked vertically on 58mm; compact 2-col on 80mm)
            if is_58:
                story.append(Paragraph(f"<b>Bill No:</b> {esc(vch_no or '-')}", st_left))
                story.append(Paragraph(f"<b>Date:</b> {esc(vch_date or '-')}", st_left))
                story.append(Paragraph(f"<b>Party:</b> {esc(party_name)}", st_left))
                if party_gstin:
                    story.append(Paragraph(f"<b>GSTIN:</b> {esc(party_gstin)}", st_left))
            else:
                meta_tbl = Table(
                    [
                        [Paragraph(f"<b>Bill:</b> {esc(vch_no or '-')}", st_left), Paragraph(f"<b>Date:</b> {esc(vch_date or '-')}", st_right)],
                        [Paragraph(f"<b>Party:</b> {esc(party_name)}", st_left), Paragraph(f"<b>GSTIN:</b> {esc(party_gstin)}" if party_gstin else "", st_right)],
                    ],
                    colWidths=[pw * 0.54, pw * 0.46],
                )
                meta_tbl.setStyle(TableStyle([
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0.5),
                ]))
                story.append(meta_tbl)

            story.append(_hr(0.5, [2, 2]))

            # 3. Product Table — Separate Dedicated Architecture for 58mm vs 80mm
            if is_58:
                # 58mm Narrow Receipt: 2-line stacked item layout (zero horizontal crowding!)
                rows_58: List[List[Any]] = [
                    [Paragraph("<b>Item</b>", st_left_bold), Paragraph("<b>Amount</b>", st_right_bold)]
                ]
                tbl_style_58 = [
                    ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#334155")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 1.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1.0),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
                for it in raw_items:
                    name = str(it.get("item_name") or it.get("name", "Item")).strip()
                    qty = float(it.get("qty", 0.0) or 0.0)
                    unit = str(it.get("unit", "") or "").strip()
                    price = float(it.get("rate") or it.get("price", 0.0) or 0.0)
                    total = float(it.get("line_total") or it.get("total") or it.get("amount") or (qty * price))
                    r_name_idx = len(rows_58)
                    rows_58.append([Paragraph(esc(name), st_left_bold), ""])
                    tbl_style_58.append(("SPAN", (0, r_name_idx), (1, r_name_idx)))
                    unit_part = f" {unit}" if unit else ""
                    qty_detail = f"  {qty:g}{unit_part} x {price:.2f}"
                    rows_58.append([Paragraph(esc(qty_detail), st_left), Paragraph(f"<b>{total:.2f}</b>", st_right_bold)])
                    tbl_style_58.append(("BOTTOMPADDING", (0, r_name_idx), (-1, r_name_idx), 0))
                    tbl_style_58.append(("TOPPADDING", (0, r_name_idx + 1), (-1, r_name_idx + 1), 0))
                    tbl_style_58.append(("LINEBELOW", (0, r_name_idx + 1), (-1, r_name_idx + 1), 0.25, colors.HexColor("#cbd5e1")))

                item_tbl = Table(rows_58, colWidths=[pw * 0.62, pw * 0.38])
                item_tbl.setStyle(TableStyle(tbl_style_58))
                story.append(item_tbl)
            else:
                # 80mm Receipt: Clean compact 4-column table (46% | 14% | 18% | 22%)
                rows_80: List[List[Any]] = [[
                    Paragraph("<b>Item</b>", st_left_bold),
                    Paragraph("<b>Qty</b>", st_center_cell),
                    Paragraph("<b>Rate</b>", st_right_bold),
                    Paragraph("<b>Amt</b>", st_right_bold),
                ]]
                for it in raw_items:
                    name = str(it.get("item_name") or it.get("name", "Item")).strip()
                    qty = float(it.get("qty", 0.0) or 0.0)
                    unit = str(it.get("unit", "") or "").strip()
                    price = float(it.get("rate") or it.get("price", 0.0) or 0.0)
                    total = float(it.get("line_total") or it.get("total") or it.get("amount") or (qty * price))
                    qty_txt = f"{qty:g}" + (f" {unit}" if unit and len(unit) <= 4 else "")
                    rows_80.append([
                        Paragraph(esc(name), st_left),
                        Paragraph(esc(qty_txt), st_center_cell),
                        Paragraph(f"{price:.2f}", st_right),
                        Paragraph(f"<b>{total:.2f}</b>", st_right_bold),
                    ])
                item_tbl = Table(rows_80, colWidths=[pw * 0.45, pw * 0.15, pw * 0.18, pw * 0.22])
                item_tbl.setStyle(TableStyle([
                    ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#334155")),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#e2e8f0")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 1),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 1),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ]))
                story.append(item_tbl)

            story.append(_hr(0.5, [2, 2]))

            # 4. GST Summary & Totals
            sum_rows: List[List[Any]] = []
            if totals_cfg.get("show_taxable_amount", True):
                sum_rows.append([Paragraph("Taxable Amt:", st_left), Paragraph(f"{taxable:.2f}", st_right)])
            elif totals_cfg.get("show_subtotal", True):
                sum_rows.append([Paragraph("Subtotal:", st_left), Paragraph(f"{subtotal:.2f}", st_right)])
            if totals_cfg.get("show_discount_total", True) and disc_tot > 0:
                sum_rows.append([Paragraph("Discount:", st_left), Paragraph(f"-{disc_tot:.2f}", st_right)])
            if totals_cfg.get("show_cgst_total", True) and cgst_tot > 0:
                sum_rows.append([Paragraph("CGST:", st_left), Paragraph(f"{cgst_tot:.2f}", st_right)])
            if totals_cfg.get("show_sgst_total", True) and sgst_tot > 0:
                sum_rows.append([Paragraph("SGST:", st_left), Paragraph(f"{sgst_tot:.2f}", st_right)])
            if totals_cfg.get("show_igst_total", True) and igst_tot > 0:
                sum_rows.append([Paragraph("IGST:", st_left), Paragraph(f"{igst_tot:.2f}", st_right)])
            if totals_cfg.get("show_cess_total", True) and cess_tot > 0:
                sum_rows.append([Paragraph("Cess:", st_left), Paragraph(f"{cess_tot:.2f}", st_right)])
            if totals_cfg.get("show_total_tax", True) and total_tax > 0:
                sum_rows.append([Paragraph("<b>Total Tax:</b>", st_left_bold), Paragraph(f"<b>{total_tax:.2f}</b>", st_right_bold)])
            if totals_cfg.get("show_round_off", True) and round_off != 0:
                sum_rows.append([Paragraph("Round Off:", st_left), Paragraph(f"{round_off:+.2f}", st_right)])

            if sum_rows:
                sum_tbl = Table(sum_rows, colWidths=[pw * 0.58, pw * 0.42])
                sum_tbl.setStyle(TableStyle([
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 1),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]))
                story.append(sum_tbl)

            # Prominent Grand Total
            if totals_cfg.get("show_grand_total", True):
                gt_label = "TOTAL:" if is_58 else "GRAND TOTAL:"
                gt_tbl = Table(
                    [[Paragraph(gt_label, st_grand_l), Paragraph(f"Rs. {grand_tot:.2f}", st_grand_r)]],
                    colWidths=[pw * 0.52, pw * 0.48],
                )
                gt_tbl.setStyle(TableStyle([
                    ("LINEABOVE", (0, 0), (-1, 0), 1.0, colors.black),
                    ("LINEBELOW", (0, 0), (-1, 0), 1.0, colors.black),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]))
                story.append(Spacer(1, 2))
                story.append(gt_tbl)

            # Payment Details
            story.append(Spacer(1, 2))
            story.append(Paragraph(f"<b>Paid By:</b> {esc(pay_method)}", st_left))
            if totals_cfg.get("show_amount_in_words", True) and words:
                story.append(Spacer(1, 1.5))
                story.append(Paragraph(f"Words: {esc(words)}", st_small_italic))

            # Footer Notes
            notes = (footer_cfg.get("customer_notes") or "").strip()
            if footer_cfg.get("show_customer_notes", True) and notes:
                story.append(_hr(0.4, [2, 2]))
                story.append(Paragraph(esc(notes), st_center))
            return story

        # Measure exact rendered receipt height per copy so PDF page fits naturally with zero clipping!
        copy_stories: List[List[Any]] = []
        max_copy_h = 0.0
        for label in resolved_copy_labels:
            cs = _build_thermal_copy(label)
            copy_stories.append(cs)
            h_sum = 0.0
            for flowable in cs:
                _, fh = flowable.wrap(pw, 100000.0)
                h_sum += fh + getattr(flowable, "spaceBefore", 0) + getattr(flowable, "spaceAfter", 0)
            max_copy_h = max(max_copy_h, h_sum)

        # Exact continuous-roll PDF height = max copy content + top/bottom margins + Frame 12pt padding + 10pt safety buffer
        page_h_pt = max(140.0, max_copy_h + mt_pt + mb_pt + 24.0)
        page_h_mm = round(page_h_pt / mm, 2)
        printable_h_pt = max(80.0, page_h_pt - mt_pt - mb_pt)

        geom_out = dict(geom)
        geom_out["page_height_mm"] = page_h_mm
        geom_out["printable_height_mm"] = round(printable_h_pt / mm, 2)

        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_dir = config.DATA_DIR / "invoices"
        target_dir.mkdir(parents=True, exist_ok=True)
        out_file = Path(output_path) if output_path else (target_dir / f"invoice_{voucher_type}_{fmt}_{timestamp_str}.pdf")

        doc = SimpleDocTemplate(
            str(out_file),
            pagesize=(page_w_pt, page_h_pt),
            leftMargin=ml_pt,
            rightMargin=mr_pt,
            topMargin=mt_pt,
            bottomMargin=mb_pt,
        )

        elements: List[Any] = []
        for idx_c, cs in enumerate(copy_stories):
            if idx_c > 0:
                elements.append(PageBreak())
            elements.extend(cs)

        doc.build(elements)
        logger.info(f"Compiled {fmt} thermal receipt PDF at {out_file} ({geom['page_width_mm']}mm x {page_h_mm}mm)")

        return {
            "success": True,
            "file_path": str(out_file),
            "voucher_type": voucher_type,
            "paper_format": fmt,
            "orientation": "portrait",
            "printable_width": pw,
            "printable_height": printable_h_pt,
            "paper_geometry": geom_out,
            "layout_metrics": {
                "printable_width_pt": round(pw, 2),
                "printable_height_pt": round(printable_h_pt, 2),
                "is_monochrome": True,
                "color_mode": "monochrome",
                "a4_full_page_expanded": False,
                "table_height_controlled": False,
                "allocated_table_filler_pt": 0.0,
                "natural_content_height_pt": round(max_copy_h, 2),
                "rendered_content_height_pt": round(max_copy_h, 2),
                "page_width_mm": geom_out["page_width_mm"],
                "page_height_mm": geom_out["page_height_mm"],
                "printable_width_mm": geom_out["printable_width_mm"],
            },
            "copies": len(resolved_copy_labels),
            "copy_designations": resolved_copy_labels,
            "has_logo": decoded_logo is not None,
            "logo_dimensions": (
                {"width_mm": decoded_logo["draw_width_mm"], "height_mm": decoded_logo["draw_height_mm"], "aspect_ratio": decoded_logo["aspect_ratio"]}
                if decoded_logo else None
            ),
            "message": f"{voucher_type} {fmt} receipt PDF generated successfully.",
        }

    def compile_invoice_pdf(
        self,
        voucher_data: Dict[str, Any],
        company_id: str,
        voucher_type: str,
        paper_format: str = "a4",
        output_path: Optional[Path] = None,
        is_fast_billing: bool = False,
        orientation: Optional[str] = None,
        custom_width_mm: Optional[float] = None,
        custom_height_mm: Optional[float] = None,
        copy_designation: Optional[str] = None,
        copies: int = 1,
        copy_designations: Optional[List[str]] = None,
        extra_copy_designation: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Compiles a high-fidelity invoice PDF for ALL four paper formats (A4, A5, Thermal 80mm,
        Thermal 58mm) and Custom sizes using physical paper dimensions & margins from Phase 1
        and Bill Layout Configuration from Phase 2.
        """
        import html as html_lib
        from reportlab.lib import colors
        from reportlab import rl_config
        rl_config.allowTableBoundsErrors = 1
        from reportlab.platypus import (
            SimpleDocTemplate,
            Paragraph,
            Spacer,
            Table,
            TableStyle,
            PageBreak,
            KeepTogether,
            Image as ReportLabImage,
        )
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm

        def esc(val: Any) -> str:
            return html_lib.escape(str(val if val is not None else ""), quote=False)

        # Resolve copy designations strictly (validates > 3 copies rule)
        resolved_copy_labels = resolve_copy_designations(
            copies=copies,
            copy_designation=copy_designation,
            copy_designations=copy_designations,
            extra_copy_designation=extra_copy_designation,
        )

        # 1. Resolve physical paper geometry from Phase 1 Paper Configuration
        geom, paper_cfg = self._resolve_paper_geometry(
            company_id=company_id,
            paper_format=paper_format,
            is_fast_billing=is_fast_billing,
            orientation=orientation,
            custom_width_mm=custom_width_mm,
            custom_height_mm=custom_height_mm,
        )

        # 2. Load Bill Layout Settings from Phase 2
        if is_fast_billing:
            layout_cfg = self.get_fast_layout_config(company_id, voucher_type)
        else:
            layout_cfg = self.get_layout_config(company_id, voucher_type)

        # Dedicated Thermal 80mm / 58mm PDF compiler (never falls back to A4!)
        if geom["is_thermal"]:
            return self._compile_thermal_pdf(
                voucher_data=voucher_data,
                company_id=company_id,
                voucher_type=voucher_type,
                geom=geom,
                paper_cfg=paper_cfg,
                layout_cfg=layout_cfg,
                resolved_copy_labels=resolved_copy_labels,
                output_path=output_path,
            )

        fmt = geom["paper_format"]
        orient = geom["orientation"]
        pagesize = (geom["page_width_pt"], geom["page_height_pt"])
        margin_l = geom["margin_left_pt"]
        margin_r = geom["margin_right_pt"]
        margin_t = geom["margin_top_pt"]
        margin_b = geom["margin_bottom_pt"]
        printable_width = geom["printable_width_pt"]
        printable_height = geom["printable_height_pt"]
        is_a4_portrait = (fmt == "a4" and orient == "portrait")
        is_a4_landscape = (fmt == "a4" and orient == "landscape")
        is_a5_portrait = (fmt == "a5" and orient == "portrait")
        is_a5_landscape = (fmt == "a5" and orient == "landscape")
        layout_metrics: Dict[str, Any] = {
            "printable_width_pt": round(printable_width, 2),
            "printable_height_pt": round(printable_height, 2),
            "a4_full_page_expanded": False,
            "table_height_controlled": False,
            "allocated_table_filler_pt": 0.0,
            "natural_content_height_pt": 0.0,
            "rendered_content_height_pt": 0.0,
            "page_width_mm": geom["page_width_mm"],
            "page_height_mm": geom["page_height_mm"],
            "printable_width_mm": geom["printable_width_mm"],
            "printable_height_mm": geom["printable_height_mm"],
        }

        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_dir = config.DATA_DIR / "invoices"
        target_dir.mkdir(parents=True, exist_ok=True)
        out_file = Path(output_path) if output_path else (target_dir / f"invoice_{voucher_type}_{fmt}_{timestamp_str}.pdf")

        doc = SimpleDocTemplate(
            str(out_file),
            pagesize=pagesize,
            leftMargin=margin_l,
            rightMargin=margin_r,
            topMargin=margin_t,
            bottomMargin=margin_b,
        )

        styles = getSampleStyleSheet()
        style_cfg = layout_cfg.get("style_config", {})
        color_mode = str(style_cfg.get("color_mode") or "").strip().lower()
        is_monochrome = (color_mode != "color") and (
            color_mode == "monochrome"
            or not color_mode
            or style_cfg.get("header_bg_color", "").lower() in ("#ffffff", "white", "#1e40af", "")
        )

        if is_monochrome:
            primary_hex = "#000000"
            header_bg_hex = "#ffffff"
            header_text_hex = "#000000"
            border_hex = "#000000"
            info_bg_hex = "#ffffff"
            tax_summary_bg_hex = "#ffffff"
            words_bg_hex = "#ffffff"
            grand_total_hex = "#000000"
            terms_text_hex = "#000000"
        else:
            primary_hex = style_cfg.get("primary_color", "#1e40af")
            header_bg_hex = style_cfg.get("header_bg_color", "#1e40af")
            header_text_hex = style_cfg.get("header_text_color", "#ffffff")
            border_hex = style_cfg.get("border_color", "#cbd5e1")
            info_bg_hex = "#f8fafc"
            tax_summary_bg_hex = "#f1f5f9"
            words_bg_hex = "#f8fafc"
            grand_total_hex = "#047857"
            terms_text_hex = "#334155"

        layout_metrics["color_mode"] = "monochrome" if is_monochrome else "color"
        layout_metrics["is_monochrome"] = is_monochrome
        layout_metrics["header_bg_color"] = header_bg_hex
        layout_metrics["header_text_color"] = header_text_hex
        layout_metrics["border_color"] = border_hex
        is_a5 = (fmt == "a5")
        is_narrow = (printable_width < 380.0)
        base_font_sz = float(style_cfg.get("base_font_size", 9))
        if is_a5 or is_narrow:
            base_font_sz = max(7.0, base_font_sz - 1.5)

        header_cfg = layout_cfg.get("header_config", {})
        info_cfg = layout_cfg.get("invoice_info_config", {})
        totals_cfg = layout_cfg.get("totals_config", {})
        footer_cfg = layout_cfg.get("footer_config", {})

        # Load actual company information (never invent a sample GSTIN)
        company_details = self.get_company_details(company_id)
        comp_name = (company_details.get("company_name") or voucher_data.get("company_name") or "").strip()
        comp_gstin = (company_details.get("gstin") or voucher_data.get("company_gstin") or "").strip()
        comp_address = (company_details.get("address") or voucher_data.get("company_address") or "").strip()
        comp_city = (company_details.get("city") or "").strip()
        comp_state = (company_details.get("state") or voucher_data.get("company_state") or "").strip()
        comp_pin = (company_details.get("pincode") or "").strip()
        comp_phone = (company_details.get("phone") or voucher_data.get("company_phone") or "").strip()
        comp_email = (company_details.get("email") or voucher_data.get("company_email") or "").strip()
        comp_website = (company_details.get("website") or voucher_data.get("company_website") or "").strip()
        comp_code = (company_details.get("code") or "").strip()

        # Pre-validate logo once (preserving exact aspect ratio; clean logo-free layout if absent)
        decoded_logo: Optional[Dict[str, Any]] = None
        if header_cfg.get("show_logo", False) and (header_cfg.get("logo_data") or "").strip():
            try:
                max_lw = float(header_cfg.get("logo_width_mm", 30.0))
                max_lh = float(header_cfg.get("logo_height_mm", 20.0))
                if is_a5 or is_narrow:
                    max_lw = min(max_lw, 22.0)
                    max_lh = min(max_lh, 16.0)
                decoded_logo = validate_and_decode_image(header_cfg["logo_data"], max_lw, max_lh)
            except Exception as img_err:
                logger.warning(f"Skipping invalid logo image during PDF compile: {img_err}")
                decoded_logo = None

        # Pre-validate signature image once if uploaded
        decoded_sig: Optional[Dict[str, Any]] = None
        sig_space_mm = float(footer_cfg.get("signature_space_mm", 16.0))
        if (footer_cfg.get("signature_image_data") or "").strip():
            try:
                decoded_sig = validate_and_decode_image(
                    footer_cfg["signature_image_data"],
                    max_width_mm=36.0 if not is_a5 else 26.0,
                    max_height_mm=max(8.0, sig_space_mm),
                )
            except Exception as sig_err:
                logger.warning(f"Skipping invalid signature image during PDF compile: {sig_err}")
                decoded_sig = None

        # Extract authoritative saved voucher fields once (identical across all copies!)
        vch_no = str(voucher_data.get("vch_no") or voucher_data.get("voucher_number") or voucher_data.get("voucher_no") or "")
        vch_date = str(voucher_data.get("vch_date") or voucher_data.get("date") or "")
        due_date = str(voucher_data.get("due_date") or "")
        ref_no = str(voucher_data.get("reference_no") or voucher_data.get("order_no") or voucher_data.get("original_invoice_no") or "")
        place_of_supply = str(voucher_data.get("place_of_supply") or voucher_data.get("party_state") or comp_state or "")
        reverse_charge_raw = voucher_data.get("reverse_charge")
        if isinstance(reverse_charge_raw, bool):
            reverse_charge = "Yes" if reverse_charge_raw else "No"
        elif reverse_charge_raw is not None and str(reverse_charge_raw).strip():
            reverse_charge = str(reverse_charge_raw).strip()
        else:
            reverse_charge = "No"

        gr_rr_no = str(voucher_data.get("gr_rr_no") or voucher_data.get("gr_no") or "").strip()
        transport_name = str(voucher_data.get("transport_name") or voucher_data.get("transporter") or "").strip()
        vehicle_no = str(voucher_data.get("vehicle_no") or "").strip()
        station = str(voucher_data.get("station") or voucher_data.get("delivery_details") or "").strip()

        party_name = str(voucher_data.get("party_name") or voucher_data.get("customer_name") or voucher_data.get("supplier_name") or "Cash").strip()
        party_gstin = str(voucher_data.get("party_gstin") or voucher_data.get("supplier_gstin") or "").strip()
        party_state = str(voucher_data.get("party_state") or voucher_data.get("supplier_state") or "").strip()
        party_addr = str(voucher_data.get("party_address") or voucher_data.get("supplier_address") or "").strip()
        party_mobile = str(voucher_data.get("party_mobile") or voucher_data.get("party_phone") or "").strip()

        ship_name = str(voucher_data.get("shipped_to_name") or voucher_data.get("shipping_name") or party_name).strip()
        ship_addr = str(voucher_data.get("shipped_to_address") or voucher_data.get("shipping_address") or party_addr).strip()
        ship_gstin = str(voucher_data.get("shipped_to_gstin") or voucher_data.get("shipping_gstin") or party_gstin).strip()
        ship_state = str(voucher_data.get("shipped_to_state") or voucher_data.get("shipping_state") or party_state).strip()

        raw_items = voucher_data.get("items") or [
            {"name": "Standard Sample Item 01", "qty": 2.0, "unit": "Pcs", "list_price": 550.0, "discount": 50.0, "rate": 500.0, "taxable_amount": 1000.0, "cgst": 90.0, "sgst": 90.0, "total": 1180.0, "gst_rate": 18.0, "hsn": "8471"},
            {"name": "Standard Sample Item 02", "qty": 1.0, "unit": "Box", "list_price": 1200.0, "discount": 0.0, "rate": 1200.0, "taxable_amount": 1200.0, "cgst": 108.0, "sgst": 108.0, "total": 1416.0, "gst_rate": 18.0, "hsn": "8473"},
        ]

        # Authoritative saved totals (NEVER recalculate GST independently inside the print template)
        subtotal = float(voucher_data.get("subtotal", 0.0) or 0.0)
        disc_tot = float(voucher_data.get("discount_total", 0.0) or 0.0)
        taxable = float(voucher_data.get("taxable_amount", subtotal) or 0.0)
        cgst_tot = float(voucher_data.get("cgst_amount", 0.0) or 0.0)
        sgst_tot = float(voucher_data.get("sgst_amount", 0.0) or 0.0)
        igst_tot = float(voucher_data.get("igst_amount", 0.0) or 0.0)
        cess_tot = float(voucher_data.get("cess_amount", 0.0) or 0.0)
        total_tax = round(cgst_tot + sgst_tot + igst_tot + cess_tot, 2)
        round_off = float(voucher_data.get("round_off", 0.0) or 0.0)
        grand_tot = float(voucher_data.get("grand_total", taxable + total_tax + round_off) or 0.0)
        amt_paid = float(voucher_data.get("amount_paid", grand_tot) or 0.0)
        bal_due = float(voucher_data.get("balance_due", 0.0) or 0.0)
        words = voucher_data.get("amount_in_words") or amount_to_words_inr(grand_tot)

        # Build saved tax summary rows grouped by saved item tax_rate (pure aggregation of saved amounts)
        tax_rate_buckets: Dict[float, Dict[str, float]] = {}
        for it in raw_items:
            tr = float(it.get("tax_rate") if it.get("tax_rate") is not None else (it.get("gst_rate") or 0.0))
            it_taxable = float(it.get("taxable_amount") or 0.0)
            it_cgst = float(it.get("cgst_amount") if it.get("cgst_amount") is not None else (it.get("cgst") or 0.0))
            it_sgst = float(it.get("sgst_amount") if it.get("sgst_amount") is not None else (it.get("sgst") or 0.0))
            it_igst = float(it.get("igst_amount") if it.get("igst_amount") is not None else (it.get("igst") or 0.0))
            it_cess = float(it.get("cess_amount") if it.get("cess_amount") is not None else (it.get("cess") or 0.0))
            if tr not in tax_rate_buckets:
                tax_rate_buckets[tr] = {"taxable": 0.0, "cgst": 0.0, "sgst": 0.0, "igst": 0.0, "cess": 0.0}
            tax_rate_buckets[tr]["taxable"] += it_taxable
            tax_rate_buckets[tr]["cgst"] += it_cgst
            tax_rate_buckets[tr]["sgst"] += it_sgst
            tax_rate_buckets[tr]["igst"] += it_igst
            tax_rate_buckets[tr]["cess"] += it_cess

        def _build_copy_story(active_copy_label: str) -> List[Any]:
            story: List[Any] = []
            meta_font_sz = max(6.5, base_font_sz - 1.0)
            small_font_sz = max(6.0, base_font_sz - 1.5)
            comp_font_sz = float(header_cfg.get("company_name_font_size", 15))
            if is_a5 or is_narrow:
                comp_font_sz = max(10.0, comp_font_sz - 3.0)

            hdr_align_str = header_cfg.get("header_alignment", "center")
            hdr_align = 0 if hdr_align_str == "left" else (2 if hdr_align_str == "right" else 1)

            # ---------------------------------------------------------
            # Section A: Professional 3-Column Header
            # LEFT: Logo + Actual GSTIN | CENTER: Title + Company Identity | RIGHT: Copy Designation
            # ---------------------------------------------------------
            left_cell_flowables: List[Any] = []
            gstin_pos = header_cfg.get("gstin_position", "below_logo")
            show_gstin = header_cfg.get("show_gstin", True) and bool(comp_gstin)

            if decoded_logo:
                rl_logo = ReportLabImage(
                    io.BytesIO(decoded_logo["bytes"]),
                    width=decoded_logo["draw_width_pt"],
                    height=decoded_logo["draw_height_pt"],
                )
                rl_logo.hAlign = "LEFT"
                left_cell_flowables.append(rl_logo)

            if show_gstin and gstin_pos in ("below_logo", "adjacent_logo"):
                if decoded_logo:
                    left_cell_flowables.append(Spacer(1, 3))
                left_cell_flowables.append(
                    Paragraph(
                        f"<font size={int(meta_font_sz)} color='#0f172a'><b>GSTIN:</b> {esc(comp_gstin)}</font>",
                        ParagraphStyle("HdrGstinL", parent=styles["Normal"], fontSize=meta_font_sz, leading=meta_font_sz + 2, alignment=0),
                    )
                )
            if header_cfg.get("show_reg_details", True) and comp_code and not decoded_logo:
                left_cell_flowables.append(
                    Paragraph(
                        f"<font size={int(small_font_sz)} color='#475569'>Reg: {esc(comp_code)}</font>",
                        ParagraphStyle("HdrRegL", parent=styles["Normal"], fontSize=small_font_sz, leading=small_font_sz + 1.5, alignment=0),
                    )
                )

            # Center Area: TAX INVOICE heading + Company Name + Registered Address + City/State/PIN + Contact
            center_lines: List[str] = []
            if info_cfg.get("show_title", True):
                title_text = str(info_cfg.get("title") or VOUCHER_TITLES.get(voucher_type, "TAX INVOICE")).upper()
                center_lines.append(
                    f"<font size={int(base_font_sz + 1.5)} color='{primary_hex}'><b>{esc(title_text)}</b></font>"
                )
            if header_cfg.get("show_company_name", True) and comp_name:
                center_lines.append(
                    f"<font size={int(comp_font_sz)} color='#0f172a'><b>{esc(comp_name)}</b></font>"
                )
            if (header_cfg.get("custom_header_text") or "").strip():
                center_lines.append(
                    f"<font size={int(meta_font_sz)} color='#334155'><i>{esc(header_cfg['custom_header_text'].strip())}</i></font>"
                )
            if header_cfg.get("show_address", True) and comp_address:
                center_lines.append(f"<font size={int(meta_font_sz)} color='#334155'>{esc(comp_address)}</font>")

            loc_parts: List[str] = []
            if header_cfg.get("show_city_state_pin", True):
                if comp_city:
                    loc_parts.append(esc(comp_city))
                if header_cfg.get("show_state", True) and comp_state:
                    loc_parts.append(esc(comp_state))
                if comp_pin:
                    loc_parts.append(f"PIN: {esc(comp_pin)}")
            elif header_cfg.get("show_state", True) and comp_state:
                loc_parts.append(f"State: {esc(comp_state)}")
            if loc_parts:
                center_lines.append(f"<font size={int(meta_font_sz)} color='#475569'>{', '.join(loc_parts)}</font>")

            contact_parts: List[str] = []
            if header_cfg.get("show_phone", True) and comp_phone:
                contact_parts.append(f"Ph: {esc(comp_phone)}")
            if header_cfg.get("show_email", True) and comp_email:
                contact_parts.append(f"Email: {esc(comp_email)}")
            if header_cfg.get("show_website", True) and comp_website:
                contact_parts.append(f"Web: {esc(comp_website)}")
            if contact_parts:
                center_lines.append(f"<font size={int(small_font_sz)} color='#475569'>{' | '.join(contact_parts)}</font>")

            if show_gstin and gstin_pos == "header_center":
                center_lines.append(f"<font size={int(meta_font_sz)} color='#0f172a'><b>GSTIN: {esc(comp_gstin)}</b></font>")

            center_p = Paragraph(
                "<br/>".join(center_lines) if center_lines else "",
                ParagraphStyle("HdrCenter", parent=styles["Normal"], alignment=hdr_align, leading=base_font_sz + 3.5),
            )

            # Right Area: Copy Designation (SINGLE label per copy only!)
            right_cell_content: Any = ""
            if header_cfg.get("show_copy_designation", True) and active_copy_label:
                right_cell_content = Paragraph(
                    f"<font size={int(max(7, base_font_sz - 0.5))} color='#0f172a'><b>{esc(active_copy_label)}</b></font>",
                    ParagraphStyle("HdrCopyR", parent=styles["Normal"], alignment=2, leading=base_font_sz + 2),
                )

            left_w = printable_width * 0.24
            right_w = printable_width * 0.24
            center_w = printable_width - left_w - right_w

            header_table = Table(
                [[left_cell_flowables if left_cell_flowables else "", center_p, right_cell_content]],
                colWidths=[left_w, center_w, right_w],
            )
            hdr_pad = 3 if is_a5_landscape else (3.5 if is_a4_landscape else (4 if is_a5 else 5))
            header_table.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor(border_hex)),
                ("LEFTPADDING", (0, 0), (-1, -1), hdr_pad),
                ("RIGHTPADDING", (0, 0), (-1, -1), hdr_pad),
                ("TOPPADDING", (0, 0), (-1, -1), hdr_pad),
                ("BOTTOMPADDING", (0, 0), (-1, -1), hdr_pad),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
            ]))
            story.append(header_table)
            hdr_sp = (
                min(1.5, float(paper_cfg.get("header_spacing_mm", 3.0)))
                if is_a5_landscape
                else (min(2.5, float(paper_cfg.get("header_spacing_mm", 3.0))) if is_a4_landscape else max(1.0, float(paper_cfg.get("header_spacing_mm", 3.0))))
            )
            story.append(Spacer(1, hdr_sp * mm))

            # ---------------------------------------------------------
            # Section B: Bordered 2-Column Invoice Information Section
            # LEFT: Invoice No, Date, Place of Supply, Reverse Charge
            # RIGHT: GR/RR No, Transport Name, Vehicle No, Station/Delivery (hide empty optional)
            # ---------------------------------------------------------
            hide_empty = bool(info_cfg.get("hide_empty_optional_fields", True))
            inv_left_lines: List[str] = []
            if info_cfg.get("show_voucher_no", True) and (vch_no or not hide_empty):
                inv_left_lines.append(f"<b>{esc(info_cfg.get('voucher_no_label', 'Invoice No'))}:</b> {esc(vch_no or '-')}")
            if info_cfg.get("show_date", True) and (vch_date or not hide_empty):
                inv_left_lines.append(f"<b>{esc(info_cfg.get('date_label', 'Invoice Date'))}:</b> {esc(vch_date or '-')}")
            if info_cfg.get("show_place_of_supply", True) and (place_of_supply or not hide_empty):
                inv_left_lines.append(f"<b>Place of Supply:</b> {esc(place_of_supply or '-')}")
            if info_cfg.get("show_reverse_charge", True):
                inv_left_lines.append(f"<b>Reverse Charge:</b> {esc(reverse_charge)}")
            if info_cfg.get("show_due_date", True) and due_date and due_date != vch_date:
                inv_left_lines.append(f"<b>{esc(info_cfg.get('due_date_label', 'Due Date'))}:</b> {esc(due_date)}")

            inv_right_lines: List[str] = []
            if info_cfg.get("show_gr_rr_no", True) and (gr_rr_no or not hide_empty):
                inv_right_lines.append(f"<b>GR/RR No:</b> {esc(gr_rr_no or '-')}")
            if info_cfg.get("show_transport_name", True) and (transport_name or not hide_empty):
                inv_right_lines.append(f"<b>Transport:</b> {esc(transport_name or '-')}")
            if info_cfg.get("show_vehicle_no", True) and (vehicle_no or not hide_empty):
                inv_right_lines.append(f"<b>Vehicle No:</b> {esc(vehicle_no or '-')}")
            if info_cfg.get("show_station", True) and (station or not hide_empty):
                inv_right_lines.append(f"<b>Station / Delivery:</b> {esc(station or '-')}")
            if info_cfg.get("show_reference_no", True) and (ref_no and ref_no != "-"):
                inv_right_lines.append(f"<b>{esc(info_cfg.get('reference_no_label', 'Ref. / Order No'))}:</b> {esc(ref_no)}")

            meta_p_style = ParagraphStyle("InvMetaP", parent=styles["Normal"], fontSize=meta_font_sz, leading=meta_font_sz + (1.5 if (is_a5_landscape or is_a4_landscape) else 2.5))
            half_w = printable_width / 2.0
            meta_sep = " &nbsp;|&nbsp; " if (is_a5_landscape or is_a4_landscape) else "<br/>"
            info_table = Table(
                [[
                    Paragraph(meta_sep.join(inv_left_lines) if inv_left_lines else "", meta_p_style),
                    Paragraph(meta_sep.join(inv_right_lines) if inv_right_lines else "", meta_p_style),
                ]],
                colWidths=[half_w, half_w],
            )
            box_pad = 2.5 if (is_a5_landscape or is_a4_landscape) else 4
            info_table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(info_bg_hex)),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                ("PADDING", (0, 0), (-1, -1), box_pad),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(info_table)

            # ---------------------------------------------------------
            # Section C: Two Equal-Width Bordered Sections — BILLED TO & SHIPPED TO
            # ---------------------------------------------------------
            show_billed = bool(info_cfg.get("show_billed_to", True))
            show_shipped = bool(info_cfg.get("show_shipped_to", True))
            if show_billed or show_shipped:
                billed_hdr = info_cfg.get("billed_to_label") or VOUCHER_BILLED_TO_LABELS.get(voucher_type, "BILLED TO")
                shipped_hdr = info_cfg.get("shipped_to_label") or VOUCHER_SHIPPED_TO_LABELS.get(voucher_type, "SHIPPED TO")

                billed_lines: List[str] = [f"<font color='{primary_hex}'><b>{esc(billed_hdr)}</b></font>"]
                if info_cfg.get("show_party_name", True):
                    billed_lines.append(f"<b>{esc(party_name)}</b>")
                if info_cfg.get("show_party_address", True) and party_addr and party_addr != "-":
                    billed_lines.append(esc(party_addr))
                if info_cfg.get("show_party_gstin", True) and party_gstin and party_gstin != "-":
                    billed_lines.append(f"<b>GSTIN/UIN:</b> {esc(party_gstin)}")
                if info_cfg.get("show_party_state", True) and party_state and party_state != "-":
                    billed_lines.append(f"<b>State / Code:</b> {esc(party_state)}")
                if info_cfg.get("show_party_contact", True) and party_mobile:
                    billed_lines.append(f"<b>Ph:</b> {esc(party_mobile)}")

                shipped_lines: List[str] = [f"<font color='{primary_hex}'><b>{esc(shipped_hdr)}</b></font>"]
                if ship_name:
                    shipped_lines.append(f"<b>{esc(ship_name)}</b>")
                if info_cfg.get("show_party_address", True) and ship_addr and ship_addr != "-":
                    shipped_lines.append(esc(ship_addr))
                if info_cfg.get("show_party_gstin", True) and ship_gstin and ship_gstin != "-":
                    shipped_lines.append(f"<b>GSTIN/UIN:</b> {esc(ship_gstin)}")
                if info_cfg.get("show_party_state", True) and ship_state and ship_state != "-":
                    shipped_lines.append(f"<b>State / Code:</b> {esc(ship_state)}")

                if show_billed and show_shipped:
                    party_table = Table(
                        [[Paragraph("<br/>".join(billed_lines), meta_p_style), Paragraph("<br/>".join(shipped_lines), meta_p_style)]],
                        colWidths=[half_w, half_w],
                    )
                elif show_billed:
                    party_table = Table([[Paragraph("<br/>".join(billed_lines), meta_p_style)]], colWidths=[printable_width])
                else:
                    party_table = Table([[Paragraph("<br/>".join(shipped_lines), meta_p_style)]], colWidths=[printable_width])

                party_table.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                    ("PADDING", (0, 0), (-1, -1), 2.5 if is_a5_landscape else 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]))
                story.append(party_table)

            story.append(Spacer(1, 2 if is_a5_landscape else 4))

            # ---------------------------------------------------------
            # Section D: Configurable Product Table (repeatRows=1 for multi-page invoices!)
            # Dedicated A5 Portrait column strategy avoids crushing 9+ A4 columns into 132mm width.
            # ---------------------------------------------------------
            active_cols = [c for c in layout_cfg.get("columns_config", DEFAULT_COLUMNS) if c.get("visible", True)]
            if not active_cols:
                active_cols = [c for c in DEFAULT_COLUMNS if c["key"] in ("sl_no", "name", "qty", "rate", "total")]

            merge_unit_in_qty = False
            if is_a5_portrait:
                active_cols, merge_unit_in_qty = self._select_a5_portrait_columns(active_cols)

            total_active = len(active_cols)
            table_col_widths: List[float] = []
            for c in active_cols:
                w_str = str(c.get("width", "")).strip()
                if w_str.endswith("%"):
                    try:
                        pct = float(w_str[:-1]) / 100.0
                        table_col_widths.append(printable_width * pct)
                    except Exception:
                        table_col_widths.append(printable_width / total_active)
                else:
                    table_col_widths.append(printable_width / total_active)

            curr_sum = sum(table_col_widths)
            if curr_sum > 0:
                ratio = printable_width / curr_sum
                table_col_widths = [w * ratio for w in table_col_widths]

            tbl_font_sz = 6.5 if is_a5 else max(6.0, base_font_sz - 1.5)
            p_hdr_style = ParagraphStyle(
                "THdr",
                parent=styles["Normal"],
                fontName="Helvetica-Bold",
                fontSize=tbl_font_sz,
                leading=tbl_font_sz + 1.5,
                textColor=colors.HexColor(header_text_hex),
            )
            p_cell_left = ParagraphStyle("TCellL", parent=styles["Normal"], fontName="Helvetica", fontSize=tbl_font_sz, leading=tbl_font_sz + 1.5, alignment=0)
            p_cell_center = ParagraphStyle("TCellC", parent=styles["Normal"], fontName="Helvetica", fontSize=tbl_font_sz, leading=tbl_font_sz + 1.5, alignment=1)
            p_cell_right = ParagraphStyle("TCellR", parent=styles["Normal"], fontName="Helvetica", fontSize=tbl_font_sz, leading=tbl_font_sz + 1.5, alignment=2)

            header_row = []
            for c in active_cols:
                align = 2 if c.get("align") == "right" else (1 if c.get("align") == "center" else 0)
                h_style = ParagraphStyle(f"THdr_{c['key']}", parent=p_hdr_style, alignment=align)
                header_row.append(Paragraph(f"<b>{esc(c['label'])}</b>", h_style))

            items_data = [header_row]
            for idx, it in enumerate(raw_items, start=1):
                row = []
                for col in active_cols:
                    k = col["key"]
                    if k == "sl_no":
                        val_str = str(idx)
                    elif k == "name":
                        val_str = str(it.get("item_name") or it.get("name", "Item"))
                    elif k == "sku":
                        val_str = str(it.get("sku", "-"))
                    elif k == "hsn":
                        val_str = str(it.get("hsn_code") or it.get("hsn", "-"))
                    elif k == "barcode":
                        val_str = str(it.get("barcode", "-"))
                    elif k == "description":
                        val_str = str(it.get("description", "-"))
                    elif k == "qty":
                        q_s = f"{float(it.get('qty', 0.0) or 0.0):g}"
                        u_s = str(it.get("unit", "") or "").strip()
                        val_str = f"{q_s} {u_s}".strip() if (merge_unit_in_qty and u_s) else q_s
                    elif k == "unit":
                        val_str = str(it.get("unit", ""))
                    elif k == "list_price":
                        lp = it.get("list_price") if it.get("list_price") is not None else (it.get("mrp") if it.get("mrp") is not None else (it.get("rate") or it.get("price") or 0.0))
                        val_str = f"{float(lp):.2f}"
                    elif k == "rate":
                        val_str = f"{float(it.get('rate') or it.get('price', 0.0) or 0.0):.2f}"
                    elif k == "discount":
                        val_str = f"{float(it.get('discount') or it.get('discount_amount', 0.0) or 0.0):.2f}"
                    elif k == "taxable_amount":
                        val_str = f"{float(it.get('taxable_amount', 0.0) or 0.0):.2f}"
                    elif k == "cgst":
                        val_str = f"{float(it.get('cgst_amount') if it.get('cgst_amount') is not None else (it.get('cgst') or 0.0)):.2f}"
                    elif k == "sgst":
                        val_str = f"{float(it.get('sgst_amount') if it.get('sgst_amount') is not None else (it.get('sgst') or 0.0)):.2f}"
                    elif k == "igst":
                        val_str = f"{float(it.get('igst_amount') if it.get('igst_amount') is not None else (it.get('igst') or 0.0)):.2f}"
                    elif k == "gst_rate":
                        val_str = f"{float(it.get('tax_rate') if it.get('tax_rate') is not None else (it.get('gst_rate') or 0.0)):g}%"
                    elif k == "total":
                        val_str = f"{float(it.get('line_total') if it.get('line_total') is not None else (it.get('total') if it.get('total') is not None else (it.get('amount') or 0.0))):.2f}"
                    else:
                        val_str = "-"

                    align_mode = col.get("align", "left")
                    c_style = p_cell_right if align_mode == "right" else (p_cell_center if align_mode == "center" else p_cell_left)
                    row.append(Paragraph(esc(val_str), c_style))

                items_data.append(row)

            col_pad = 1.2 if (is_a5 or fmt == "custom") else 2.5
            prod_style = [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(header_bg_hex)),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                ("LEFTPADDING", (0, 0), (-1, -1), col_pad),
                ("RIGHTPADDING", (0, 0), (-1, -1), col_pad),
                ("TOPPADDING", (0, 0), (-1, -1), col_pad + 1.0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), col_pad + 1.0),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
            # Capture top region flowables (Header + Invoice Info + Billed To / Shipped To)
            top_flowables: List[Any] = list(story)

            # repeatRows=1 repeats column headings automatically on every page of multi-page invoices!
            prod_table = Table(items_data, colWidths=table_col_widths, repeatRows=1, style=TableStyle(prod_style))

            # ZERO spacer between product table and GST summary — GST summary starts immediately
            # below the product table's bottom border!
            bottom_flowables: List[Any] = []

            # ---------------------------------------------------------
            # Section E: Saved Tax Summary Table + Grand Total Box (Side-by-Side)
            # Uses ONLY authoritative saved tax values — no GST recalculation!
            # ---------------------------------------------------------
            tax_summary_flowable: Any = ""
            if totals_cfg.get("show_tax_summary_table", True) and (cgst_tot > 0 or sgst_tot > 0 or igst_tot > 0 or cess_tot > 0):
                ts_headers = ["Tax Rate", "Taxable"]
                if totals_cfg.get("show_cgst_total", True) and cgst_tot > 0:
                    ts_headers.append("CGST")
                if totals_cfg.get("show_sgst_total", True) and sgst_tot > 0:
                    ts_headers.append("SGST")
                if totals_cfg.get("show_igst_total", True) and igst_tot > 0:
                    ts_headers.append("IGST")
                if totals_cfg.get("show_cess_total", True) and cess_tot > 0:
                    ts_headers.append("Cess")
                if totals_cfg.get("show_total_tax", True):
                    ts_headers.append("Total Tax")

                ts_rows = [[Paragraph(f"<b>{esc(h)}</b>", p_cell_center) for h in ts_headers]]
                if tax_rate_buckets and any(v["cgst"] + v["sgst"] + v["igst"] + v["cess"] > 0 for v in tax_rate_buckets.values()):
                    for rate_k in sorted(tax_rate_buckets.keys()):
                        b = tax_rate_buckets[rate_k]
                        r_cells = [Paragraph(f"{rate_k:g}%", p_cell_center), Paragraph(f"{b['taxable']:.2f}", p_cell_right)]
                        if "CGST" in ts_headers:
                            r_cells.append(Paragraph(f"{b['cgst']:.2f}", p_cell_right))
                        if "SGST" in ts_headers:
                            r_cells.append(Paragraph(f"{b['sgst']:.2f}", p_cell_right))
                        if "IGST" in ts_headers:
                            r_cells.append(Paragraph(f"{b['igst']:.2f}", p_cell_right))
                        if "Cess" in ts_headers:
                            r_cells.append(Paragraph(f"{b['cess']:.2f}", p_cell_right))
                        if "Total Tax" in ts_headers:
                            r_cells.append(Paragraph(f"{(b['cgst'] + b['sgst'] + b['igst'] + b['cess']):.2f}", p_cell_right))
                        ts_rows.append(r_cells)
                else:
                    r_cells = [Paragraph("GST", p_cell_center), Paragraph(f"{taxable:.2f}", p_cell_right)]
                    if "CGST" in ts_headers:
                        r_cells.append(Paragraph(f"{cgst_tot:.2f}", p_cell_right))
                    if "SGST" in ts_headers:
                        r_cells.append(Paragraph(f"{sgst_tot:.2f}", p_cell_right))
                    if "IGST" in ts_headers:
                        r_cells.append(Paragraph(f"{igst_tot:.2f}", p_cell_right))
                    if "Cess" in ts_headers:
                        r_cells.append(Paragraph(f"{cess_tot:.2f}", p_cell_right))
                    if "Total Tax" in ts_headers:
                        r_cells.append(Paragraph(f"{total_tax:.2f}", p_cell_right))
                    ts_rows.append(r_cells)

                left_sum_ratio = 0.52 if is_a5_portrait else 0.57
                ts_w = max(80.0, printable_width * left_sum_ratio - 10.0)
                ts_col_w = [ts_w / len(ts_headers)] * len(ts_headers)
                tax_summary_flowable = Table(ts_rows, colWidths=ts_col_w)
                tax_summary_flowable.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(tax_summary_bg_hex)),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor(border_hex)),
                    ("PADDING", (0, 0), (-1, -1), 2.5),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]))

            tot_rows: List[List[str]] = []
            if totals_cfg.get("show_subtotal", True):
                tot_rows.append(["Subtotal:", f"Rs. {subtotal:.2f}"])
            if totals_cfg.get("show_discount_total", True) and disc_tot > 0:
                tot_rows.append(["Discount:", f"-Rs. {disc_tot:.2f}"])
            if totals_cfg.get("show_taxable_amount", True):
                tot_rows.append(["Taxable Amount:", f"Rs. {taxable:.2f}"])
            if totals_cfg.get("show_cgst_total", True) and cgst_tot > 0:
                tot_rows.append(["CGST:", f"Rs. {cgst_tot:.2f}"])
            if totals_cfg.get("show_sgst_total", True) and sgst_tot > 0:
                tot_rows.append(["SGST:", f"Rs. {sgst_tot:.2f}"])
            if totals_cfg.get("show_igst_total", True) and igst_tot > 0:
                tot_rows.append(["IGST:", f"Rs. {igst_tot:.2f}"])
            if totals_cfg.get("show_cess_total", True) and cess_tot > 0:
                tot_rows.append(["Cess:", f"Rs. {cess_tot:.2f}"])
            if totals_cfg.get("show_total_tax", True) and total_tax > 0:
                tot_rows.append(["Total Tax:", f"Rs. {total_tax:.2f}"])
            if totals_cfg.get("show_round_off", True) and round_off != 0:
                tot_rows.append(["Round Off:", f"Rs. {round_off:+.2f}"])
            if totals_cfg.get("show_grand_total", True):
                tot_rows.append(["Grand Total:", f"Rs. {grand_tot:.2f}"])
            if totals_cfg.get("show_amount_paid", True):
                tot_rows.append(["Amount Paid:", f"Rs. {amt_paid:.2f}"])
            if totals_cfg.get("show_balance_due", True) and bal_due > 0:
                tot_rows.append(["Balance Due:", f"Rs. {bal_due:.2f}"])

            tot_table_flowable: Any = ""
            if tot_rows:
                right_sum_ratio = 0.48 if is_a5_portrait else 0.43
                tot_box_w = max(80.0, printable_width * right_sum_ratio - 8.0)
                tot_table_flowable = Table(tot_rows, colWidths=[tot_box_w * 0.54, tot_box_w * 0.46], hAlign="RIGHT")
                tot_style = [
                    ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
                    ("FONTSIZE", (0, 0), (-1, -1), 6.5 if is_a5_landscape else int(max(7, base_font_sz - 0.5))),
                    ("PADDING", (0, 0), (-1, -1), 0.8 if is_a5_landscape else (1.3 if is_a4_landscape else 2)),
                ]
                for r_idx, r in enumerate(tot_rows):
                    if "Grand Total" in r[0]:
                        tot_style.extend([
                            ("FONTNAME", (0, r_idx), (-1, r_idx), "Helvetica-Bold"),
                            ("TEXTCOLOR", (0, r_idx), (-1, r_idx), colors.HexColor(grand_total_hex)),
                            ("LINEABOVE", (0, r_idx), (-1, r_idx), 1.5, colors.HexColor(grand_total_hex)),
                            ("LINEBELOW", (0, r_idx), (-1, r_idx), 1.5, colors.HexColor(grand_total_hex)),
                        ])
                tot_table_flowable.setStyle(TableStyle(tot_style))

            if tax_summary_flowable or tot_table_flowable:
                left_sum_ratio = 0.52 if is_a5_portrait else 0.57
                right_sum_ratio = 1.0 - left_sum_ratio
                summary_wrapper = Table(
                    [[tax_summary_flowable, tot_table_flowable]],
                    colWidths=[printable_width * left_sum_ratio, printable_width * right_sum_ratio],
                )
                sum_pad = 3 if is_a5 else 4
                summary_wrapper.setStyle(TableStyle([
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
                    ("LINEBEFORE", (0, 0), (0, -1), 0.5, colors.HexColor(border_hex)),
                    ("LINEAFTER", (-1, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                    ("LINEBELOW", (0, -1), (-1, -1), 0.5, colors.HexColor(border_hex)),
                    ("LEFTPADDING", (0, 0), (-1, -1), sum_pad),
                    ("RIGHTPADDING", (0, 0), (-1, -1), sum_pad),
                    ("TOPPADDING", (0, 0), (-1, -1), sum_pad),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), sum_pad),
                ]))
                bottom_flowables.append(summary_wrapper)
                bottom_flowables.append(Spacer(1, 4 if is_a5 else 6))

            # ---------------------------------------------------------
            # Section F: Amount in Words
            # ---------------------------------------------------------
            if totals_cfg.get("show_amount_in_words", True):
                words_tbl = Table(
                    [[Paragraph(f"<font size={int(meta_font_sz)}><b>Amount in Words:</b> <i>{esc(words)}</i></font>", styles["Normal"])]],
                    colWidths=[printable_width],
                )
                words_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(words_bg_hex)),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                    ("PADDING", (0, 0), (-1, -1), 2.5 if is_a5_landscape else 4),
                ]))
                bottom_flowables.append(words_tbl)
                bottom_flowables.append(Spacer(1, 2 if is_a5_landscape else 4))

            # ---------------------------------------------------------
            # Section G: Bank Details (Hidden automatically if not configured!)
            # ---------------------------------------------------------
            bank_lines: List[str] = []
            if footer_cfg.get("show_bank_details", True):
                b_name = (footer_cfg.get("bank_name") or "").strip()
                b_holder = (footer_cfg.get("account_holder_name") or "").strip()
                b_acc = (footer_cfg.get("account_number") or "").strip()
                b_ifsc = (footer_cfg.get("ifsc_code") or "").strip()
                b_branch = (footer_cfg.get("bank_branch") or "").strip()
                b_upi = (footer_cfg.get("upi_id") or "").strip()
                if b_name:
                    bank_lines.append(f"<b>Bank:</b> {esc(b_name)}")
                if b_holder:
                    bank_lines.append(f"<b>A/c Holder:</b> {esc(b_holder)}")
                if b_acc:
                    bank_lines.append(f"<b>A/c No:</b> {esc(b_acc)}")
                if b_ifsc:
                    bank_lines.append(f"<b>IFSC:</b> {esc(b_ifsc)}")
                if b_branch:
                    bank_lines.append(f"<b>Branch:</b> {esc(b_branch)}")
                if b_upi:
                    bank_lines.append(f"<b>UPI:</b> {esc(b_upi)}")

            if bank_lines:
                bank_tbl = Table(
                    [[Paragraph(f"<font size={int(small_font_sz)}><b>Bank Details:</b> {' &nbsp;|&nbsp; '.join(bank_lines)}</font>", styles["Normal"])]],
                    colWidths=[printable_width],
                )
                bank_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
                    ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                    ("PADDING", (0, 0), (-1, -1), 4),
                ]))
                bottom_flowables.append(bank_tbl)

            ftr_sp = min(1.5, float(footer_cfg.get("footer_spacing_mm", 4.0))) if is_a5_landscape else max(0.0, float(footer_cfg.get("footer_spacing_mm", 4.0)))
            if ftr_sp > 0:
                bottom_flowables.append(Spacer(1, ftr_sp * mm))

            # ---------------------------------------------------------
            # Section H: Balanced Two-Column Footer (Terms & Conditions | Signature Area)
            # ---------------------------------------------------------
            ftr_font_sz = 5.8 if is_a5_landscape else max(6.0, base_font_sz - 1.5)
            f_left_parts: List[str] = []
            if footer_cfg.get("show_terms", True):
                t_list = footer_cfg.get("terms_list")
                t_str = (footer_cfg.get("terms_and_conditions") or "").strip()
                if isinstance(t_list, list) and t_list:
                    rendered_terms = "<br/>".join(f"{i}. {esc(t)}" for i, t in enumerate(t_list, start=1))
                    f_left_parts.append(f"<b>Terms &amp; Conditions:</b><br/>{rendered_terms}")
                elif t_str:
                    f_left_parts.append(f"<b>Terms &amp; Conditions:</b><br/>{esc(t_str).replace(chr(10), '<br/>')}")

            if footer_cfg.get("show_customer_notes", True) and (footer_cfg.get("customer_notes") or "").strip():
                f_left_parts.append(f"<i>{esc(footer_cfg['customer_notes'].strip())}</i>")

            f_left_p = Paragraph(
                f"<font size={int(ftr_font_sz)} color='{terms_text_hex}'>" + "<br/><br/>".join(f_left_parts) + "</font>" if f_left_parts else "",
                ParagraphStyle("FtrTermsL", parent=styles["Normal"], fontSize=ftr_font_sz, leading=ftr_font_sz + 2),
            )

            # Right Signature Area: Receiver's Signature + For [Actual Company Name] + Signature/Space + Authorized Signatory
            sig_flowables: List[Any] = []
            sig_right_style = ParagraphStyle("SigRight", parent=styles["Normal"], fontSize=ftr_font_sz, leading=ftr_font_sz + 2, alignment=2)
            sig_left_style = ParagraphStyle("SigLeft", parent=styles["Normal"], fontSize=ftr_font_sz, leading=ftr_font_sz + 2, alignment=0)

            if footer_cfg.get("show_authorized_signatory", True):
                sig_flowables.append(Paragraph(f"<b>For {esc(comp_name or 'Company')}</b>", sig_right_style))
                if decoded_sig:
                    rl_sig = ReportLabImage(
                        io.BytesIO(decoded_sig["bytes"]),
                        width=decoded_sig["draw_width_pt"],
                        height=decoded_sig["draw_height_pt"],
                    )
                    rl_sig.hAlign = "RIGHT"
                    sig_flowables.append(Spacer(1, 2))
                    sig_flowables.append(rl_sig)
                    sig_flowables.append(Spacer(1, 2))
                else:
                    eff_sig_mm = (
                        min(5.0, sig_space_mm) if is_a5_landscape
                        else (min(9.0, sig_space_mm) if (is_a5 or is_a4_landscape) else max(8.0, sig_space_mm))
                    )
                    sig_flowables.append(Spacer(1, eff_sig_mm * mm))
                sig_flowables.append(Paragraph(f"<b>{esc(footer_cfg.get('signatory_title', 'Authorized Signatory'))}</b>", sig_right_style))

            if footer_cfg.get("show_receiver_signature", True):
                sig_flowables.append(Spacer(1, 2.5 if is_a5_landscape else (4 if is_a5 else 6)))
                sig_line = "Receiver's Sign: _______________" if is_a5_portrait else "Receiver's Signature: _____________________"
                sig_flowables.append(Paragraph(sig_line, sig_left_style))

            footer_table = Table(
                [[f_left_p, sig_flowables if sig_flowables else ""]],
                colWidths=[printable_width * 0.56, printable_width * 0.44],
            )
            footer_pad = 2.5 if is_a5_landscape else (3.5 if is_a5 else 5)
            footer_style = TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#ffffff")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor(border_hex)),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("PADDING", (0, 0), (-1, -1), footer_pad),
            ])
            footer_table.setStyle(footer_style)

            # Separate middle-bottom region (GST summary + Words + Bank) from Footer so we can
            # distribute any leftover single-page vertical space cleanly without over-stretching the table!
            pre_footer_flowables: List[Any] = list(bottom_flowables)
            bottom_flowables.append(footer_table)

            # ---------------------------------------------------------
            # Balanced 3-Band Full-Page Vertical Distribution (A4 Portrait & A5 Portrait)
            # ---------------------------------------------------------
            # SimpleDocTemplate Frame subtracts 6pt top + 6pt bottom default padding (12pt total).
            # 1. Keep product table at a controlled, proportionate height (~38% A4 / ~32% A5).
            # 2. Keep GST summary attached directly (0pt gap) below the product table.
            # 3. Distribute remaining single-page vertical space sensibly across:
            #    - subtle top breathing above the product table,
            #    - dignified footer signing-box height, and
            #    - clean pre-footer positioning so the footer sits close to the bottom printable margin
            #      with ZERO large blank area below the footer and ZERO oversized table cavern!
            if is_a4_portrait:
                target_ratio = 0.38
                max_table_ratio = 0.415
            elif is_a4_landscape:
                target_ratio = 0.28
                max_table_ratio = 0.32
            elif is_a5_portrait:
                target_ratio = 0.32
                max_table_ratio = 0.37
            else:
                target_ratio = 0.0
                max_table_ratio = 0.0

            target_table_h = printable_height * target_ratio
            max_table_h = printable_height * max_table_ratio
            frame_avail_h = max(100.0, printable_height - 14.0)
            top_h = sum(f.wrap(printable_width, frame_avail_h)[1] for f in top_flowables)
            prod_h = prod_table.wrap(printable_width, frame_avail_h * 30)[1]
            pre_footer_h = sum(f.wrap(printable_width, frame_avail_h)[1] for f in pre_footer_flowables)
            footer_h = footer_table.wrap(printable_width, frame_avail_h)[1]
            bottom_h = pre_footer_h + footer_h
            natural_total_h = top_h + prod_h + bottom_h

            layout_metrics["natural_content_height_pt"] = round(natural_total_h, 2)
            layout_metrics["target_table_height_pt"] = round(target_table_h, 2)

            if target_ratio > 0.0 and natural_total_h < (frame_avail_h - 4.0) and prod_h < (target_table_h - 4.0):
                desired_filler_h = max(0.0, target_table_h - prod_h)
                max_safe_filler_h = max(0.0, frame_avail_h - natural_total_h - 2.0)
                filler_h = min(desired_filler_h, max_safe_filler_h)
            else:
                filler_h = 0.0

            extra_top_gap = 0.0
            extra_footer_h = 0.0
            extra_prefooter_gap = 0.0

            # Distribute remaining vertical space on single-page A4 Portrait & A5 Portrait
            if (is_a4_portrait or is_a5_portrait) and (natural_total_h + filler_h) < (frame_avail_h - 4.0):
                rem = max(0.0, frame_avail_h - (natural_total_h + filler_h) - 2.0)
                # Band A: subtle breathing space above product table (never between table and GST summary!)
                max_top_extra = 6.0 if is_a4_portrait else 3.0
                extra_top_gap = min(max_top_extra, rem * 0.12)
                rem = max(0.0, rem - extra_top_gap)

                # Band B: dignified signing-box height inside footer_table
                max_ftr_extra = 26.0 if is_a4_portrait else 16.0
                extra_footer_h = min(max_ftr_extra, rem * 0.45)
                rem = max(0.0, rem - extra_footer_h)

                # Band C: clean pre-footer positioning spacer (capped to avoid a huge gap)
                max_pre_gap = 28.0 if is_a4_portrait else 18.0
                extra_prefooter_gap = min(max_pre_gap, rem)
                rem = max(0.0, rem - extra_prefooter_gap)

                # Band D: if a sparse invoice still has a small remainder, share safely up to max_table_h
                if rem > 1.0 and (prod_h + filler_h) < max_table_h:
                    table_room = max(0.0, max_table_h - (prod_h + filler_h))
                    add_tbl = min(table_room, rem)
                    filler_h += add_tbl
                    rem = max(0.0, rem - add_tbl)
                if rem > 1.0:
                    extra_prefooter_gap += rem

            if extra_footer_h >= 2.0:
                footer_table = Table(
                    [[f_left_p, sig_flowables if sig_flowables else ""]],
                    colWidths=[printable_width * 0.56, printable_width * 0.44],
                    rowHeights=[footer_h + extra_footer_h],
                )
                footer_table.setStyle(footer_style)

            final_top = list(top_flowables) + ([Spacer(1, extra_top_gap)] if extra_top_gap >= 1.0 else [])
            final_bottom = list(pre_footer_flowables) + ([Spacer(1, extra_prefooter_gap)] if extra_prefooter_gap >= 1.0 else []) + [footer_table]

            if filler_h >= 4.0:
                filler_style = [
                    ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor(border_hex)),
                    ("LINEBEFORE", (0, 0), (0, 0), 0.5, colors.HexColor(border_hex)),
                    ("LINEAFTER", (-1, 0), (-1, 0), 0.5, colors.HexColor(border_hex)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
                # Continue every interior vertical column border cleanly down to the bottom border
                for col_i in range(1, len(active_cols)):
                    filler_style.append(("LINEBEFORE", (col_i, 0), (col_i, 0), 0.5, colors.HexColor(border_hex)))

                filler_table = Table(
                    [[""] * len(active_cols)],
                    colWidths=table_col_widths,
                    rowHeights=[filler_h],
                    style=TableStyle(filler_style),
                )
                table_total_h = prod_h + filler_h
                total_rendered = natural_total_h + filler_h + extra_top_gap + extra_footer_h + extra_prefooter_gap
                layout_metrics["a4_full_page_expanded"] = bool(is_a4_portrait)
                layout_metrics["table_height_controlled"] = True
                layout_metrics["allocated_table_filler_pt"] = round(filler_h, 2)
                layout_metrics["allocated_prefooter_gap_pt"] = round(extra_prefooter_gap, 2)
                layout_metrics["allocated_footer_extra_pt"] = round(extra_footer_h, 2)
                layout_metrics["product_table_total_height_pt"] = round(table_total_h, 2)
                layout_metrics["product_table_height_ratio"] = round(table_total_h / printable_height, 4)
                layout_metrics["rendered_content_height_pt"] = round(total_rendered, 2)
                return final_top + [prod_table, filler_table] + final_bottom
            else:
                # Multi-page invoice, tall item list (>= target height), or A5 Landscape / Custom:
                # allow natural growth and pagination without artificial filler; keep totals + footer together.
                total_rendered = natural_total_h + extra_top_gap + extra_footer_h + extra_prefooter_gap
                layout_metrics["a4_full_page_expanded"] = False
                layout_metrics["table_height_controlled"] = False
                layout_metrics["allocated_table_filler_pt"] = 0.0
                layout_metrics["allocated_prefooter_gap_pt"] = round(extra_prefooter_gap, 2)
                layout_metrics["allocated_footer_extra_pt"] = round(extra_footer_h, 2)
                layout_metrics["product_table_total_height_pt"] = round(prod_h, 2)
                layout_metrics["product_table_height_ratio"] = round(prod_h / printable_height, 4)
                layout_metrics["rendered_content_height_pt"] = round(total_rendered, 2)
                if bottom_h < frame_avail_h and not is_a5_landscape:
                    return final_top + [prod_table, KeepTogether(final_bottom)]
                return final_top + [prod_table] + final_bottom

        elements: List[Any] = []
        for idx_copy, label in enumerate(resolved_copy_labels):
            if idx_copy > 0:
                elements.append(PageBreak())
            elements.extend(_build_copy_story(label))

        doc.build(elements)
        logger.info(
            f"Compiled invoice PDF at {out_file} ({len(resolved_copy_labels)} copy/copies: {', '.join(resolved_copy_labels)})"
        )

        return {
            "success": True,
            "file_path": str(out_file),
            "voucher_type": voucher_type,
            "paper_format": fmt,
            "orientation": orient,
            "printable_width": printable_width,
            "printable_height": printable_height,
            "paper_geometry": geom,
            "layout_metrics": layout_metrics,
            "copies": len(resolved_copy_labels),
            "copy_designations": resolved_copy_labels,
            "has_logo": decoded_logo is not None,
            "logo_dimensions": (
                {"width_mm": decoded_logo["draw_width_mm"], "height_mm": decoded_logo["draw_height_mm"], "aspect_ratio": decoded_logo["aspect_ratio"]}
                if decoded_logo else None
            ),
            "message": f"{voucher_type} invoice PDF generated successfully.",
        }

    def format_invoice_thermal(
        self,
        voucher_data: Dict[str, Any],
        company_id: str,
        voucher_type: str,
        paper_format: str = "thermal",
        is_fast_billing: bool = False,
        copy_designation: Optional[str] = None,
        copies: int = 1,
        copy_designations: Optional[List[str]] = None,
        extra_copy_designation: Optional[str] = None,
    ) -> str:
        """
        Formats a dedicated compact thermal receipt (58mm/80mm) adapting Bill Layout Configuration
        and Phase 1 physical thermal paper dimensions (printable_width_mm + hardware margins).
        - 80mm (printable ~72mm -> 48 cols): Compact 4-column table with word-wrapped item names.
        - 58mm (printable ~48mm -> 32 cols): Separate narrow stacked 2-line layout with vertically
          stacked metadata (never reuses 80mm column dimensions).
        Strictly enforces len(line) <= cols on every line to guarantee zero horizontal overflow.
        """
        import textwrap

        resolved_copy_labels = resolve_copy_designations(
            copies=copies,
            copy_designation=copy_designation,
            copy_designations=copy_designations,
            extra_copy_designation=extra_copy_designation,
        )

        # 1. Resolve physical thermal paper geometry (accounts for hardware margins & printable_width_mm)
        geom, paper_cfg = self._resolve_paper_geometry(
            company_id=company_id,
            paper_format=paper_format if "thermal" in (paper_format or "").lower() else "thermal",
            is_fast_billing=is_fast_billing,
        )

        # 2. Load Bill Layout Settings from Phase 2
        if is_fast_billing:
            layout_cfg = self.get_fast_layout_config(company_id, voucher_type)
        else:
            layout_cfg = self.get_layout_config(company_id, voucher_type)

        eff_printable_mm = float(geom["printable_width_mm"])
        is_58 = bool(geom["is_thermal_58"]) or eff_printable_mm <= 52.0
        cols = 32 if is_58 else (42 if eff_printable_mm <= 66.0 else 48)
        line_sep = "-" * cols
        double_sep = "=" * cols

        def _fit_lr(left_txt: str, right_txt: str) -> str:
            r = right_txt[:cols]
            max_l = max(1, cols - len(r) - 1)
            l = left_txt[:max_l]
            sp = max(1, cols - len(l) - len(r))
            return f"{l}{' ' * sp}{r}"[:cols]

        company_details = self.get_company_details(company_id)
        comp_name = (company_details.get("company_name") or voucher_data.get("company_name") or "").strip().upper()
        comp_gstin = (company_details.get("gstin") or voucher_data.get("company_gstin") or "").strip()
        comp_addr = (company_details.get("address") or voucher_data.get("company_address") or "").strip()
        comp_phone = (company_details.get("phone") or voucher_data.get("company_phone") or "").strip()
        comp_email = (company_details.get("email") or voucher_data.get("company_email") or "").strip()
        header_cfg = layout_cfg.get("header_config", {})
        info_cfg = layout_cfg.get("invoice_info_config", {})
        title = str(info_cfg.get("title") or VOUCHER_TITLES.get(voucher_type, "TAX INVOICE")).upper()

        vch_no = str(voucher_data.get("vch_no") or voucher_data.get("voucher_number") or voucher_data.get("voucher_no") or "001")
        vch_date = str(voucher_data.get("vch_date") or datetime.now().strftime("%d-%m-%Y"))
        party = str(voucher_data.get("party_name") or voucher_data.get("customer_name") or voucher_data.get("supplier_name") or "CASH").strip()
        party_gstin = str(voucher_data.get("party_gstin") or voucher_data.get("supplier_gstin") or "").strip()
        pay_method = str(voucher_data.get("payment_method") or voucher_data.get("payment_mode") or "CASH").strip()

        raw_items = voucher_data.get("items") or [
            {"name": "Standard Sample Item 01", "qty": 2.0, "rate": 500.0, "total": 1000.0},
            {"name": "Standard Sample Item 02", "qty": 1.0, "rate": 1200.0, "total": 1200.0},
        ]

        totals_cfg = layout_cfg.get("totals_config", {})
        subtotal = float(voucher_data.get("subtotal", 0.0) or 0.0)
        disc_amt = float(voucher_data.get("discount_total", 0.0) or 0.0)
        taxable_amt = float(voucher_data.get("taxable_amount", subtotal) or 0.0)
        cgst_amt = float(voucher_data.get("cgst_amount", 0.0) or 0.0)
        sgst_amt = float(voucher_data.get("sgst_amount", 0.0) or 0.0)
        igst_amt = float(voucher_data.get("igst_amount", 0.0) or 0.0)
        cess_amt = float(voucher_data.get("cess_amount", 0.0) or 0.0)
        total_tax = round(cgst_amt + sgst_amt + igst_amt + cess_amt, 2)
        round_off = float(voucher_data.get("round_off", 0.0) or 0.0)
        grand_total = float(voucher_data.get("grand_total", taxable_amt + total_tax + round_off) or 0.0)
        footer_cfg = layout_cfg.get("footer_config", {})

        all_copy_streams: List[str] = []
        for active_copy_label in resolved_copy_labels:
            lines: List[str] = []
            # Centered Company Identity (word-wrapped cleanly within cols)
            if header_cfg.get("show_company_name", True) and comp_name:
                for wline in textwrap.wrap(comp_name, width=cols) or [comp_name[:cols]]:
                    lines.append(wline.center(cols))
            if header_cfg.get("show_address", True) and comp_addr:
                for wline in textwrap.wrap(comp_addr, width=cols):
                    lines.append(wline.center(cols))
            if header_cfg.get("show_phone", True) and comp_phone:
                lines.append(f"Ph: {comp_phone}"[:cols].center(cols))
            if header_cfg.get("show_email", True) and comp_email:
                lines.append(comp_email[:cols].center(cols))
            if header_cfg.get("show_gstin", True) and comp_gstin:
                lines.append(f"GSTIN: {comp_gstin}"[:cols].center(cols))

            lines.append(title[:cols].center(cols))
            if header_cfg.get("show_copy_designation", True) and active_copy_label:
                lines.append(f"[ {active_copy_label} ]"[:cols].center(cols))

            lines.append(line_sep)
            # Metadata: vertically stacked on 58mm; compact 2-side on 80mm
            if is_58:
                lines.append(f"Bill No: {vch_no}"[:cols])
                lines.append(f"Date: {vch_date}"[:cols])
                for pline in textwrap.wrap(f"Party: {party}", width=cols):
                    lines.append(pline)
                if party_gstin:
                    lines.append(f"GSTIN: {party_gstin}"[:cols])
            else:
                lines.append(_fit_lr(f"Bill: {vch_no}", f"Date: {vch_date}"))
                for pline in textwrap.wrap(f"Party: {party}", width=cols):
                    lines.append(pline)
                if party_gstin:
                    lines.append(f"Party GSTIN: {party_gstin}"[:cols])
            lines.append(line_sep)

            # Product Table — Dedicated 80mm (4-column) vs 58mm (stacked 2-line)
            if not is_58:
                # Exact column allocation summing to cols (e.g., 48 = 21 + 1 + 5 + 1 + 9 + 1 + 10)
                w_amt = 10
                w_rate = 9
                w_qty = 5
                w_name = cols - (w_qty + w_rate + w_amt + 3)
                lines.append(f"{'Item':<{w_name}} {'Qty':>{w_qty}} {'Rate':>{w_rate}} {'Amt':>{w_amt}}"[:cols])
                lines.append(line_sep)
                for it in raw_items:
                    name = str(it.get("item_name") or it.get("name", "Item")).strip()
                    qty = float(it.get("qty", 0.0) or 0.0)
                    price = float(it.get("rate") or it.get("price", 0.0) or 0.0)
                    total = float(it.get("line_total") or it.get("total") or it.get("amount") or (qty * price))
                    qty_s = f"{qty:g}"[:w_qty]
                    rate_s = f"{price:.2f}"[:w_rate]
                    amt_s = f"{total:.2f}"[:w_amt]
                    wrapped_name = textwrap.wrap(name, width=w_name) or [name[:w_name]]
                    lines.append(f"{wrapped_name[0]:<{w_name}} {qty_s:>{w_qty}} {rate_s:>{w_rate}} {amt_s:>{w_amt}}"[:cols])
                    for cont in wrapped_name[1:]:
                        lines.append(f"  {cont}"[:cols])
            else:
                lines.append(_fit_lr("Item", "Amount"))
                lines.append(line_sep)
                for it in raw_items:
                    name = str(it.get("item_name") or it.get("name", "Item")).strip()
                    qty = float(it.get("qty", 0.0) or 0.0)
                    unit_str = str(it.get("unit", "") or "").strip()
                    price = float(it.get("rate") or it.get("price", 0.0) or 0.0)
                    total = float(it.get("line_total") or it.get("total") or it.get("amount") or (qty * price))
                    for nline in textwrap.wrap(name, width=cols) or [name[:cols]]:
                        lines.append(nline[:cols])
                    unit_part = f" {unit_str}" if unit_str else ""
                    q_p = f"  {qty:g}{unit_part} x {price:.2f}"
                    lines.append(_fit_lr(q_p, f"{total:.2f}"))

            lines.append(line_sep)

            # GST Breakdown & Totals
            if totals_cfg.get("show_taxable_amount", True):
                lines.append(_fit_lr("Taxable Amt:", f"{taxable_amt:.2f}"))
            elif totals_cfg.get("show_subtotal", True):
                lines.append(_fit_lr("Subtotal:", f"{subtotal:.2f}"))
            if totals_cfg.get("show_discount_total", True) and disc_amt > 0:
                lines.append(_fit_lr("Discount:", f"-{disc_amt:.2f}"))
            if totals_cfg.get("show_cgst_total", True) and cgst_amt > 0:
                lines.append(_fit_lr("CGST:", f"{cgst_amt:.2f}"))
            if totals_cfg.get("show_sgst_total", True) and sgst_amt > 0:
                lines.append(_fit_lr("SGST:", f"{sgst_amt:.2f}"))
            if totals_cfg.get("show_igst_total", True) and igst_amt > 0:
                lines.append(_fit_lr("IGST:", f"{igst_amt:.2f}"))
            if totals_cfg.get("show_cess_total", True) and cess_amt > 0:
                lines.append(_fit_lr("Cess:", f"{cess_amt:.2f}"))
            if totals_cfg.get("show_total_tax", True) and total_tax > 0:
                lines.append(_fit_lr("Total Tax:", f"{total_tax:.2f}"))
            if totals_cfg.get("show_round_off", True) and round_off != 0:
                lines.append(_fit_lr("Round Off:", f"{round_off:+.2f}"))

            if totals_cfg.get("show_grand_total", True):
                lines.extend([
                    double_sep,
                    _fit_lr("TOTAL:" if is_58 else "GRAND TOTAL:", f"{grand_total:.2f}"),
                    double_sep,
                ])

            lines.append(f"Paid By: {pay_method}"[:cols])

            if totals_cfg.get("show_amount_in_words", True):
                words = voucher_data.get("amount_in_words") or amount_to_words_inr(grand_total)
                for wline in textwrap.wrap(f"Words: {words}", width=cols):
                    lines.append(wline[:cols])

            if footer_cfg.get("show_customer_notes", True) and (footer_cfg.get("customer_notes") or "").strip():
                for nline in textwrap.wrap(footer_cfg["customer_notes"].strip(), width=cols):
                    lines.append(nline[:cols].center(cols))

            if paper_cfg.get("auto_cut", True):
                lines.extend(["", "[ === PAPER CUT === ]"[:cols].center(cols), ""])

            all_copy_streams.append("\n".join(lines))

        return "\n".join(all_copy_streams)


bill_layout_service = BillLayoutConfigService()
