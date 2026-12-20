from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from .regions import normalize_digits


PHONE_LOCAL_RE = re.compile(r"^01[0125]\d{8}$")
_MOBILE_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:(?:(?:\+|00)20|20)[\s\-]?1[0125](?:[\s\-]?\d){8}|01[0125](?:[\s\-]?\d){8})(?!\d)"
)
AMOUNT_FIELDS = ("product_price", "shipping_cost", "cod_amount")


def normalize_phone(value: str) -> str | None:
    digits = re.sub(r"\D", "", normalize_digits(value or ""))
    if not digits:
        return None
    if digits.startswith("0020"):
        local = "0" + digits[4:]
    elif digits.startswith("20") and len(digits) == 12:
        local = "0" + digits[2:]
    elif len(digits) == 10 and digits.startswith("1"):
        local = "0" + digits
    else:
        local = digits
    if PHONE_LOCAL_RE.fullmatch(local):
        return local
    return None


def find_mobile_numbers(text: str) -> list[str]:
    found: list[str] = []
    for match in _MOBILE_CANDIDATE_RE.finditer(normalize_digits(text or "")):
        normalized = normalize_phone(match.group(0))
        if normalized and normalized not in found:
            found.append(normalized)
    return found


def strip_mobile_numbers(text: str) -> str:
    return _MOBILE_CANDIDATE_RE.sub(" ", normalize_digits(text or ""))


def _coerce_amount(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Amount must be a number")
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        cleaned = normalize_digits(value).strip()
        cleaned = re.sub(r"[,\u066c\s]", "", cleaned)
        cleaned = re.sub(r"(?:جنيه|ج\.?م|EGP|LE)$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"(?:جنيه|ج\.?م|EGP|LE)$", "", cleaned, flags=re.IGNORECASE)
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError as exc:
            raise ValueError(f"'{value}' is not a valid amount") from exc
    raise ValueError("Amount must be a number")


class Draft(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    customer_name: str = ""
    phone1: str = ""
    phone2: str = ""
    region_raw: str = ""
    region_option: str = ""
    address: str = ""
    product_price: float | None = None
    shipping_cost: float | None = None
    cod_amount: float | None = None
    product_name: str = ""
    description: str = ""
    notes: str = ""
    service_type: str = ""
    order_ref: str = ""
    weight: str = ""
    size: str = ""
    quantity: str = ""
    print_label: bool = False

    @field_validator("customer_name", "phone1", "phone2", "region_raw", "region_option", "address")
    @classmethod
    def _collapse_inline_whitespace(cls, value: str) -> str:
        return re.sub(r"[ \t]+", " ", value or "").strip()

    @field_validator("address", mode="before")
    @classmethod
    def _address_cleanup(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in value.splitlines()]
        return "\n".join(line for line in lines if line)

    @field_validator("phone1", "phone2", mode="after")
    @classmethod
    def _normalize_phone_if_valid(cls, value: str) -> str:
        return normalize_phone(value) or value

    @field_validator(*AMOUNT_FIELDS, mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Any:
        return _coerce_amount(value)

    @field_validator("weight", "size", "quantity", mode="before")
    @classmethod
    def _stringify_dimension(cls, value: Any) -> Any:
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("print_label", mode="before")
    @classmethod
    def _checkbox_bool(cls, value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)


def validate_draft(draft: Draft) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if not draft.customer_name.strip():
        errors.append("Customer name (الاسم) is required.")
    if not draft.phone1.strip():
        errors.append("Mobile 1 (موبايل 1) is required.")
    elif not PHONE_LOCAL_RE.fullmatch(draft.phone1):
        errors.append("Mobile 1 must be a valid Egyptian mobile number (01xxxxxxxxx).")
    if draft.phone2 and not PHONE_LOCAL_RE.fullmatch(draft.phone2):
        errors.append("Mobile 2 must be a valid Egyptian mobile number (01xxxxxxxxx) or empty.")
    if not (draft.region_option.strip() or draft.region_raw.strip()):
        errors.append("Region is required. Add the site region option or the region text from the message.")
    if not draft.address.strip():
        errors.append("Address (العنوان) is required.")
    if draft.cod_amount is None:
        errors.append("Collection amount (مبلغ التحصيل) is required.")
    elif draft.cod_amount <= 0:
        errors.append("Collection amount (مبلغ التحصيل) must be greater than zero.")
    if draft.shipping_cost is not None and draft.shipping_cost < 0:
        errors.append("Shipping cost cannot be negative.")
    if draft.product_price is not None and draft.product_price < 0:
        errors.append("Product price cannot be negative.")

    if (
        draft.cod_amount is not None
        and draft.product_price is not None
        and draft.shipping_cost is not None
    ):
        expected = draft.product_price + draft.shipping_cost
        if abs(draft.cod_amount - expected) > 0.009:
            warnings.append(
                "Collection amount does not equal product price + shipping "
                f"({format_amount(draft.cod_amount)} vs {format_amount(expected)}). "
                "Check before submitting."
            )
    return errors, warnings


def format_amount(value: float | int | None) -> str:
    if value is None:
        return ""
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")
