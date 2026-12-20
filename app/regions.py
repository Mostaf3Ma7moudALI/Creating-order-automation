from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Mapping


_DIGIT_TRANSLATION = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)
_DIACRITICS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_NON_WORD_RE = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)

GOVERNORATES = (
    "القاهرة",
    "الجيزة",
    "الإسكندرية",
    "القليوبية",
    "الشرقية",
    "الغربية",
    "المنوفية",
    "البحيرة",
    "كفر الشيخ",
    "الدقهلية",
    "دمياط",
    "بورسعيد",
    "الإسماعيلية",
    "السويس",
    "شمال سيناء",
    "جنوب سيناء",
    "بني سويف",
    "الفيوم",
    "المنيا",
    "أسيوط",
    "سوهاج",
    "قنا",
    "الأقصر",
    "أسوان",
    "البحر الأحمر",
    "الوادي الجديد",
    "مطروح",
)

_REGION_STOPWORDS = {
    "محافظه",
    "محافظة",
    "مدينه",
    "مدينة",
    "مركز",
    "بندر",
    "قسم",
    "حي",
    "من",
    "في",
    "الى",
    "إلى",
    "عن",
}


def normalize_digits(text: str) -> str:
    return (text or "").translate(_DIGIT_TRANSLATION)


def strip_diacritics(text: str) -> str:
    text = _DIACRITICS_RE.sub("", text or "")
    return unicodedata.normalize("NFC", text)


def normalize_arabic(text: str) -> str:
    """Normalize Arabic for matching while keeping word order and meaning."""
    text = strip_diacritics(normalize_digits(text or ""))
    replacements = {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ؤ": "و",
        "ة": "ه",
        "ـ": "",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return unicodedata.normalize("NFC", text)


def _strip_al(token: str) -> str:
    if len(token) > 3 and token.startswith("ال"):
        return token[2:]
    return token


def match_tokens(text: str) -> list[str]:
    normalized = normalize_arabic(text).lower()
    normalized = _NON_WORD_RE.sub(" ", normalized)
    tokens: list[str] = []
    for raw in normalized.split():
        if raw.isdigit():
            if len(raw) >= 1:
                tokens.append(raw)
            continue
        if raw in _REGION_STOPWORDS:
            continue
        token = _strip_al(raw)
        if token in _REGION_STOPWORDS:
            continue
        if len(token) < 2:
            continue
        tokens.append(token)
    return tokens


def normalize_region_key(text: str) -> str:
    return " ".join(match_tokens(text))


def starts_with_governorate(line: str) -> bool:
    normalized = normalize_arabic(line).strip()
    normalized = _NON_WORD_RE.sub(" ", normalized)
    for governorate in GOVERNORATES:
        prefix = _NON_WORD_RE.sub(" ", normalize_arabic(governorate)).strip()
        if normalized == prefix or normalized.startswith(prefix + " "):
            return True
    return False


@dataclass
class RegionResolution:
    option: str | None = None
    candidates: list[str] = field(default_factory=list)
    reason: str = ""
    matched_by: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.option)


def _find_alias(region_raw: str, aliases: Mapping[str, str]) -> tuple[str | None, str]:
    raw_norm = normalize_region_key(region_raw)
    raw_tokens = match_tokens(region_raw)
    if not raw_norm:
        return None, ""

    exact: list[tuple[str, str]] = []
    subset: list[tuple[int, str, str]] = []
    raw_set = set(raw_tokens)
    for key, target in aliases.items():
        if not target.strip():
            continue
        key_tokens = match_tokens(key)
        if not key_tokens:
            continue
        key_norm = " ".join(key_tokens)
        if key_norm == raw_norm:
            exact.append((target, key))
            continue
        if set(key_tokens).issubset(raw_set):
            subset.append((len(key_tokens), target, key))

    if exact:
        targets = {target for target, _ in exact}
        if len(targets) == 1:
            return exact[0][0], exact[0][1]
        return None, "ambiguous-alias"

    if subset:
        subset.sort(key=lambda item: item[0], reverse=True)
        best_len = subset[0][0]
        best = [item for item in subset if item[0] == best_len]
        targets = {item[1] for item in best}
        if len(targets) == 1:
            return best[0][1], best[0][2]
        return None, "ambiguous-alias"
    return None, ""


def _score_option(raw_tokens: list[str], option: str) -> tuple[float, int, int] | None:
    option_tokens = match_tokens(option)
    if not option_tokens or not raw_tokens:
        return None
    raw_set = set(raw_tokens)
    option_set = set(option_tokens)
    overlap = len(raw_set & option_set)
    if overlap == 0:
        return None
    missing_option = len(option_set) - overlap
    missing_raw = len(raw_set) - overlap
    coverage_raw = overlap / len(raw_set)
    coverage_option = overlap / len(option_set)
    if not (coverage_raw == 1.0 or coverage_option == 1.0):
        return None
    score = overlap * 2.0 - missing_option * 0.75 - missing_raw * 0.4
    return score, overlap, -missing_option


def _match_against_options(text: str, options: Iterable[str]) -> RegionResolution:
    option_list = list(dict.fromkeys(str(item).strip() for item in options if str(item).strip()))
    raw_tokens = match_tokens(text)
    if not raw_tokens:
        return RegionResolution(reason="The region text is empty.")

    raw_norm = " ".join(raw_tokens)
    exact = [opt for opt in option_list if normalize_region_key(opt) == raw_norm]
    if len(exact) == 1:
        return RegionResolution(option=exact[0], candidates=exact, reason="Exact match.", matched_by="exact")

    scored: list[tuple[float, str]] = []
    for opt in option_list:
        result = _score_option(raw_tokens, opt)
        if result is not None:
            scored.append((result[0], opt))
    if not scored:
        return RegionResolution(reason="No shipping-site region option matched the message region.")

    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_option = scored[0]
    close = [opt for score, opt in scored if best_score - score < 0.75]
    close_unique = list(dict.fromkeys(close))
    if len(close_unique) > 1:
        return RegionResolution(
            candidates=close_unique,
            reason="More than one region option is a close match. Choose one manually.",
        )
    return RegionResolution(
        option=best_option,
        candidates=[option for _, option in scored[:5]],
        reason="Matched by region name.",
        matched_by="fuzzy",
    )


def resolve_region_option(
    region_raw: str,
    options: Iterable[str] | None = None,
    aliases: Mapping[str, str] | None = None,
) -> RegionResolution:
    """Resolve free-text region to an exact shipping-site option.

    Passing live options enables validation against the real dropdown. Passing
    aliases only enables a best-effort prefill for the review screen.
    """
    option_list = [str(item).strip() for item in (options or []) if str(item).strip()]
    alias_target, alias_key = _find_alias(region_raw or "", aliases or {})
    if alias_key == "ambiguous-alias":
        return RegionResolution(reason="Region alias mapping is ambiguous.")

    if alias_target:
        if not option_list:
            return RegionResolution(
                option=alias_target,
                candidates=[alias_target],
                reason=f"Configured region alias: {alias_key}",
                matched_by="alias",
            )
        alias_match = _match_against_options(alias_target, option_list)
        if alias_match.ok:
            alias_match.matched_by = "alias"
            alias_match.reason = f"Configured region alias: {alias_key}"
            return alias_match
        return RegionResolution(
            candidates=alias_match.candidates,
            reason=(
                f"The region alias '{alias_target}' was not found in the shipping-site options. "
                "Update [regions] in config.toml or type the exact option."
            ),
        )

    if not option_list:
        return RegionResolution(reason="No shipping-site region options are available yet.")

    direct = _match_against_options(region_raw or "", option_list)
    if direct.ok:
        return direct

    stripped = normalize_arabic(region_raw or "")
    stripped = re.sub(r"^\s*(?:محافظه|محافظة)\s+", "", stripped).strip()
    if stripped and stripped != normalize_arabic(region_raw or "").strip():
        return _match_against_options(stripped, option_list)
    return direct
