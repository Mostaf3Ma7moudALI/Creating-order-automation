from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Mapping

from .models import Draft, find_mobile_numbers, strip_mobile_numbers
from .regions import normalize_arabic, normalize_digits, resolve_region_option, starts_with_governorate, strip_diacritics


_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_EDGE_DECOR_RE = re.compile(r"^[\s\-–—•*·~|:،;,.]+|[\s\-–—•*·~|:،;,]+$")
_ARABIC_OR_LATIN_RE = re.compile(r"[\u0600-\u06ffA-Za-z]")
_NUMBER_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_REGION_MARKER_RE = re.compile(r"^(?:ال)?(?:محافظة|محافظه)\s*[:\-]?\s*(.+)$")
_ADDRESS_MARKER_RE = re.compile(r"^(?:العنوان|عنوان)\s*[:\-]?\s*(.*)$")
_NAME_LABEL_RE = re.compile(r"^(?:الاسم|اسم العميل|اسم المستلم|اسم الزبون|العميل)\s*[:\-]?\s*(.+)$")
_PRODUCT_LABEL_RE = re.compile(r"^(?:اسم المنتج|المنتج|منتج)\s*[:\-]?\s*(.+)$")
_NOTES_LABEL_RE = re.compile(r"^(?:الملاحظات|ملاحظات|الملاحظه|ملاحظه)\s*[:\-]?\s*(.+)$")
_ATTR_LABEL_RE = re.compile(
    r"^(اللون|لون|المقاس|مقاس|الخامه|خامه|الموديل|موديل|النوع|نوع|الكميه|كميه|العدد|عدد|الماركه|ماركه|الستايل|ستايل|القطعه|قطعه)\s*[:\-]?\s*(.+)$"
)

_PRICE_LABELS = (
    "سعر المنتج",
    "قيمه المنتج",
    "السعر",
    "سعر",
    "الثمن",
    "ثمن",
)
_SHIPPING_LABELS = (
    "مصاريف الشحن",
    "تكلفه الشحن",
    "قيمه الشحن",
    "الشحن",
    "شحن",
)
_TOTAL_LABELS = (
    "التوتال",
    "توتال",
    "الاجمالي",
    "اجمالي",
    "المجموع",
    "مجموع",
    "الكلي",
    "كلي",
)


def _labels_pattern(labels: tuple[str, ...]) -> str:
    normalized = sorted({normalize_arabic(label) for label in labels}, key=len, reverse=True)
    return "(?:" + "|".join(re.escape(label) for label in normalized) + ")"


def _labels_regex(labels: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)" + _labels_pattern(labels) + r"(?!\w)")


_PRICE_RE = _labels_regex(_PRICE_LABELS)
_SHIPPING_RE = _labels_regex(_SHIPPING_LABELS)
_TOTAL_RE = _labels_regex(_TOTAL_LABELS)
_ANY_AMOUNT_RE = re.compile(
    r"(?<!\w)(?:"
    + _labels_pattern(_PRICE_LABELS)
    + "|"
    + _labels_pattern(_SHIPPING_LABELS)
    + "|"
    + _labels_pattern(_TOTAL_LABELS)
    + r")(?!\w)"
)

_FOOTER_MARKERS = (
    "تم الحجز",
    "نورتنا",
    "تم تاكيد الطلب",
    "تم تأكيد الطلب",
    "شكرا لتعاملكم",
    "شكراً لتعاملكم",
)
_GREETING_LINES = {
    normalize_arabic(text)
    for text in (
        "السلام عليكم",
        "سلام عليكم",
        "صباح الخير",
        "مساء الخير",
        "صباح النور",
        "مساء النور",
        "اوردر جديد",
        "أوردر جديد",
        "طلب جديد",
        "اوردر",
        "أوردر",
        "طلب",
        "بيانات العميل",
        "بيانات الاستلام",
        "بيانات المستلم",
        "بيانات الشحن",
        "معلومات العميل",
    )
}
_STRUCTURAL_PREFIXES = (
    "العنوان",
    "عنوان",
    "محافظه",
    "الاسم",
    "اسم العميل",
    "اسم المستلم",
    "اسم الزبون",
    "اسم المنتج",
    "المنتج",
    "منتج",
    "الملاحظات",
    "ملاحظات",
    "الملاحظه",
    "ملاحظه",
    "اللون",
    "لون",
    "المقاس",
    "مقاس",
    "الخامه",
    "خامه",
    "الموديل",
    "موديل",
    "النوع",
    "نوع",
    "الكميه",
    "كميه",
    "العدد",
    "عدد",
    "الماركه",
    "ماركه",
    "الستايل",
    "ستايل",
    "القطعه",
    "قطعه",
    "السعر",
    "سعر",
    "الثمن",
    "ثمن",
    "الشحن",
    "شحن",
    "مصاريف الشحن",
    "تكلفه الشحن",
    "قيمه الشحن",
    "التوتال",
    "توتال",
    "الاجمالي",
    "اجمالي",
    "المجموع",
    "مجموع",
    "الكلي",
    "كلي",
)

_COLOR_WORDS = {
    normalize_arabic(word)
    for word in (
        "بني",
        "بنى",
        "بيج",
        "أسود",
        "اسود",
        "أبيض",
        "ابيض",
        "رمادي",
        "رصاصي",
        "أزرق",
        "ازرق",
        "أخضر",
        "اخضر",
        "أحمر",
        "احمر",
        "وردي",
        "بمبي",
        "كحلي",
        "موف",
        "بنفسجي",
        "أصفر",
        "اصفر",
        "برتقالي",
        "لبني",
        "سكري",
        "تركواز",
        "فيروزي",
        "هافان",
        "جملي",
        "زيتي",
        "نبيتي",
        "خمري",
        "فضي",
        "ذهبي",
        "مطفي",
        "لامع",
        "فوشيا",
        "سلمون",
        "كريمي",
        "أوف وايت",
        "اوف وايت",
        "عسلي",
        "طوبي",
        "غامق",
        "فاتح",
        "مقلم",
        "مشجر",
        "منقط",
        "سادة",
        "ساده",
        "مطبوع",
        "مطرز",
        "بيج غامق",
        "بيج فاتح",
        "ازرق غامق",
        "اخضر زيتي",
        "رمادي غامق",
    )
}

_ADDRESS_KEYWORDS = (
    "شارع",
    "برج",
    "عماره",
    "شقه",
    "بجوار",
    "جوار",
    "بجانب",
    "امام",
    "خلف",
    "ورا",
    "ميدان",
    "كمبوند",
    "عزبه",
    "قريه",
    "مساكن",
    "مبني",
    "عقار",
    "دور",
    "الدور",
    "الطابق",
    "تقاطع",
    "ناصيه",
    "حي",
    "مدينه",
)
_ADDRESS_CONNECTORS = {
    normalize_arabic(word)
    for word in (
        "اللي",
        "اللى",
        "الذي",
        "التي",
        "شارع",
        "ش",
        "عمارة",
        "عماره",
        "برج",
        "بجوار",
        "جوار",
        "بجانب",
        "جانب",
        "أمام",
        "امام",
        "خلف",
        "ورا",
        "دور",
        "الدور",
        "شقة",
        "شقه",
        "الطابق",
        "الحي",
        "حي",
        "ميدان",
        "كفر",
        "عزبة",
        "عزبه",
        "قرية",
        "قريه",
        "مدينة",
        "مدينه",
        "مركز",
        "بندر",
        "كمبوند",
        "تجمع",
        "مساكن",
        "مبنى",
        "مبني",
        "عقار",
        "الوحدة",
        "الوحده",
        "بوابة",
        "بوابه",
        "ناصية",
        "ناصيه",
        "تقاطع",
        "مقابل",
        "فوق",
        "تحت",
        "بعد",
        "جمب",
        "جنب",
        "عند",
        "قرب",
        "أول",
        "اول",
        "ثاني",
        "ثالث",
        "تالت",
        "أرضي",
        "ارضي",
        "بدروم",
        "روف",
        "بجوار",
    )
}


@dataclass
class ParseResult:
    draft: Draft
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    confidence: float = 0.0
    confidence_label: str = "low"


def _strip_emojis(text: str) -> str:
    output: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category in {"So", "Sk", "Cs", "Cf"}:
            continue
        if char in {"\ufe0e", "\ufe0f", "\u20e3"}:
            continue
        output.append(char)
    return "".join(output)


def _clean_line(line: str) -> str:
    line = _INVISIBLE_RE.sub("", line or "")
    line = _strip_emojis(line)
    line = _EDGE_DECOR_RE.sub("", line)
    line = re.sub(r"[ \t]+", " ", line)
    return line.strip()


def _clean_lines(raw: str) -> list[str]:
    lines: list[str] = []
    for source_line in (raw or "").splitlines():
        clean = _clean_line(source_line)
        clean = clean.strip()
        if clean and _ARABIC_OR_LATIN_RE.search(clean):
            lines.append(clean)
    return lines


def _norm_text(text: str) -> str:
    return normalize_arabic(strip_diacritics(normalize_digits(text or ""))).lower()


def _money(number_text: str) -> int | float:
    value = float(number_text.replace(",", ""))
    return int(value) if value.is_integer() else value


def _match_amount(line: str, regex: re.Pattern[str]) -> int | float | None:
    normalized = _norm_text(line)
    match = regex.search(normalized)
    if not match:
        return None
    tail = normalized[match.end() :]
    next_label = _ANY_AMOUNT_RE.search(tail)
    if next_label:
        tail = tail[: next_label.start()]
    number = _NUMBER_RE.search(tail)
    if number:
        return _money(number.group(0))
    head = normalized[: match.start()]
    last_label = None
    for candidate in _ANY_AMOUNT_RE.finditer(head):
        last_label = candidate
    if last_label:
        head = head[last_label.end() :]
    numbers = list(_NUMBER_RE.finditer(head))
    if numbers:
        return _money(numbers[-1].group(0))
    return None


def _is_footer(normalized: str) -> bool:
    return any(normalize_arabic(marker) in normalized for marker in _FOOTER_MARKERS)


def _is_color_line(line: str) -> bool:
    normalized = _norm_text(line)
    tokens = [token for token in re.split(r"[\s\-/,،]+", normalized) if token]
    if not tokens or len(tokens) > 4:
        return False
    return all(token in _COLOR_WORDS for token in tokens)


def _is_structural(normalized: str) -> bool:
    for prefix in _STRUCTURAL_PREFIXES:
        prefix_norm = normalize_arabic(prefix)
        if normalized == prefix_norm or normalized.startswith(prefix_norm + " ") or normalized.startswith(prefix_norm + ":"):
            return True
    return False


def _looks_like_address_continuation(line: str) -> bool:
    normalized = _norm_text(line)
    if not normalized:
        return False
    first = re.split(r"\s+", normalized)[0]
    if first in _ADDRESS_CONNECTORS:
        return True
    if re.match(r"^\d+\s+\S", normalized) and _ARABIC_OR_LATIN_RE.search(normalized):
        return True
    return any(keyword in normalized for keyword in _ADDRESS_KEYWORDS)


def _looks_like_address_line(line: str) -> bool:
    normalized = _norm_text(line)
    if _ADDRESS_MARKER_RE.match(normalized):
        return False
    if re.match(r"^\d+\s+\S", normalized) and _ARABIC_OR_LATIN_RE.search(normalized):
        return True
    return any(keyword in normalized for keyword in _ADDRESS_KEYWORDS)


def _strip_prefix_original(line: str, marker_re: re.Pattern[str]) -> str | None:
    cleaned = strip_diacritics(normalize_digits(line)).strip()
    match = marker_re.match(cleaned)
    if match:
        return match.group(1).strip(" :-–—")
    return None


def _join_description(parts: list[str]) -> str:
    unique: list[str] = []
    for part in parts:
        part = part.strip()
        if part and part not in unique:
            unique.append(part)
    return " - ".join(unique)


def parse_order_message(raw_text: str, regions: Mapping[str, str] | None = None) -> ParseResult:
    regions = regions or {}
    issues: list[str] = []
    warnings: list[str] = []

    phones = find_mobile_numbers(raw_text or "")
    phone1 = phones[0] if phones else ""
    phone2 = phones[1] if len(phones) > 1 else ""
    if not phones:
        issues.append("No Egyptian mobile number was found in the message.")
    elif len(phones) > 2:
        warnings.append("More than two mobile numbers were found; only the first two were kept.")
    if not phone2 and len(phones) == 1:
        phone2 = ""

    # Remove phone digits from lines so phone-only lines disappear and name/address stay usable.
    lines: list[str] = []
    for source_line in (raw_text or "").splitlines():
        without_phone = strip_mobile_numbers(_INVISIBLE_RE.sub("", source_line))
        clean = _clean_line(without_phone)
        if clean and _ARABIC_OR_LATIN_RE.search(clean):
            lines.append(clean)

    consumed: set[int] = set()
    normalized = [_norm_text(line) for line in lines]

    # 1. Price block and footers.
    price_hits: list[tuple[int, int | float]] = []
    shipping_amount: int | float | None = None
    total_amount: int | float | None = None
    price_line_indices: set[int] = set()

    for index, line in enumerate(lines):
        line_norm = normalized[index]
        if _is_footer(line_norm):
            consumed.add(index)
            continue
        line_matched = False
        price = _match_amount(line, _PRICE_RE)
        shipping = _match_amount(line, _SHIPPING_RE)
        total = _match_amount(line, _TOTAL_RE)
        if price is not None:
            price_hits.append((index, price))
            line_matched = True
        if shipping is not None:
            shipping_amount = shipping
            line_matched = True
        if total is not None:
            total_amount = total
            line_matched = True
        if line_matched:
            price_line_indices.add(index)
            consumed.add(index)

    product_price: int | float | None = None
    if price_hits:
        product_price = price_hits[-1][1]

    product_name = ""
    description_parts: list[str] = []
    notes_parts: list[str] = []

    # 2. Region line with explicit marker.
    region_raw = ""
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        remainder = _strip_prefix_original(line, _REGION_MARKER_RE)
        if remainder:
            region_raw = remainder
            consumed.add(index)
            break

    # 3. Name.
    greetings_consumed: list[int] = []
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        if normalized[index] in _GREETING_LINES:
            consumed.add(index)
            greetings_consumed.append(index)

    name = ""
    name_index: int | None = None
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        line_norm = normalized[index]
        if not _ARABIC_OR_LATIN_RE.search(line_norm):
            continue
        label_remainder = _strip_prefix_original(line, _NAME_LABEL_RE)
        if label_remainder is not None:
            candidate = label_remainder.strip()
        else:
            if _is_structural(line_norm) or _is_footer(line_norm) or _is_color_line(line):
                continue
            candidate = line.strip()
        if not candidate or len(candidate) > 80:
            continue
        name = candidate
        name_index = index
        consumed.add(index)
        break

    # 4. Explicit attributes, product name and notes.
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        line_norm = normalized[index]
        product_remainder = _strip_prefix_original(line, _PRODUCT_LABEL_RE)
        if product_remainder is not None:
            if product_remainder:
                if not product_name:
                    product_name = product_remainder
                else:
                    description_parts.append(product_remainder)
            consumed.add(index)
            continue
        notes_remainder = _strip_prefix_original(line, _NOTES_LABEL_RE)
        if notes_remainder is not None:
            if notes_remainder:
                notes_parts.append(notes_remainder)
            consumed.add(index)
            continue
        attr_match = _ATTR_LABEL_RE.match(line_norm)
        if attr_match:
            description_parts.append(line.strip())
            consumed.add(index)
            continue
        if _is_color_line(line):
            description_parts.append(line.strip())
            consumed.add(index)

    # 5. Region fallback without the word محافظة.
    if not region_raw:
        for index, line in enumerate(lines):
            if index in consumed:
                continue
            if index == name_index:
                continue
            line_norm = normalized[index]
            if len(line_norm.split()) <= 6 and starts_with_governorate(line):
                region_raw = line.strip(" :-–—")
                consumed.add(index)
                break

    # 6. Address.
    address_parts: list[str] = []
    address_marker_index: int | None = None
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        if _ADDRESS_MARKER_RE.match(normalized[index]):
            remainder = _strip_prefix_original(line, _ADDRESS_MARKER_RE) or ""
            if remainder:
                address_parts.append(remainder)
            address_marker_index = index
            consumed.add(index)
            break

    if address_marker_index is not None:
        for index in range(address_marker_index + 1, len(lines)):
            if index in consumed:
                continue
            line = lines[index]
            if _is_footer(normalized[index]):
                consumed.add(index)
                continue
            if _looks_like_address_continuation(line):
                address_parts.append(line.strip())
                consumed.add(index)
    else:
        inferred = [index for index, line in enumerate(lines) if index not in consumed and _looks_like_address_line(line)]
        if inferred:
            for index in inferred:
                address_parts.append(lines[index].strip())
                consumed.add(index)
            warnings.append("Address label (العنوان) was not found; the address was inferred from the message.")

    address = "\n".join(part for part in address_parts if part).strip()

    # 7. Anything still unclassified becomes description text with a warning.
    for index, line in enumerate(lines):
        if index in consumed:
            continue
        text = line.strip()
        if not text:
            continue
        description_parts.append(text)
        consumed.add(index)
        warnings.append(f"Unrecognised line was placed in Description: {text}")

    # 8. Totals.
    cod_amount: int | float | None = None
    if total_amount is not None:
        cod_amount = total_amount
        if product_price is not None and shipping_amount is not None:
            expected = product_price + shipping_amount
            if abs(float(total_amount) - float(expected)) > 0.009:
                warnings.append(
                    "Total does not equal product price + shipping "
                    f"({total_amount} vs {expected}); the message total was used."
                )
    elif product_price is not None and shipping_amount is not None:
        cod_amount = product_price + shipping_amount
        warnings.append(
            "Total (التوتال / الإجمالي) was not found; collection amount was calculated as "
            f"price + shipping = {cod_amount}."
        )
    elif product_price is not None:
        cod_amount = product_price
        warnings.append(
            "Total and shipping were not found; collection amount was set to the product price."
        )
    else:
        issues.append("Collection amount was not found (expected التوتال / الإجمالي with a number).")

    if not name:
        issues.append("Customer name was not found. Add it manually.")
    if not region_raw:
        issues.append("Region was not found. Add it manually.")
    if not address:
        issues.append("Address was not found (expected a line starting with العنوان).")

    region_option = ""
    if region_raw:
        resolution = resolve_region_option(region_raw, options=None, aliases=regions)
        if resolution.ok and resolution.option:
            region_option = resolution.option
        else:
            warnings.append(
                "Region is not mapped in config.toml; it will be matched against the shipping-site dropdown, "
                "or choose the exact option in the review screen."
            )

    draft = Draft(
        customer_name=name,
        phone1=phone1,
        phone2=phone2,
        region_raw=region_raw,
        region_option=region_option,
        address=address,
        product_price=product_price,
        shipping_cost=shipping_amount,
        cod_amount=cod_amount,
        product_name=product_name,
        description=_join_description(description_parts),
        notes="\n".join(notes_parts),
    )

    score = 1.0 - 0.22 * len(issues) - 0.05 * min(len(warnings), 4)
    score = round(max(0.1, min(1.0, score)), 2)
    if score >= 0.85:
        label = "high"
    elif score >= 0.6:
        label = "medium"
    else:
        label = "low"

    return ParseResult(
        draft=draft,
        issues=issues,
        warnings=warnings,
        confidence=score,
        confidence_label=label,
    )
