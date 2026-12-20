from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import Settings
from .errors import FormAutomationError, SessionNotLoggedIn
from .models import Draft, format_amount
from .regions import match_tokens, normalize_arabic, normalize_digits, resolve_region_option


TAG_SELECTORS_JS = r"""
(selectors) => {
  document.querySelectorAll('[data-rivaf-cfg]').forEach(el => el.removeAttribute('data-rivaf-cfg'));
  const result = {};
  for (const [key, selector] of Object.entries(selectors || {})) {
    if (!selector) continue;
    try {
      const elements = document.querySelectorAll(selector);
      if (elements.length > 0) {
        elements[0].setAttribute('data-rivaf-cfg', key);
        result[key] = elements.length;
      } else {
        result[key] = 0;
      }
    } catch (error) {
      result[key] = -1;
    }
  }
  return result;
}
"""


DISCOVERY_JS = r"""
() => {
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const labelsFor = (el) => {
    const labels = [];
    const seen = new Set();
    const push = (value) => {
      const text = clean(value);
      if (!text || text.length > 120 || seen.has(text)) return;
      seen.add(text);
      labels.push(text);
    };
    if (el.id) {
      document.querySelectorAll('label[for]').forEach(label => {
        if (label.getAttribute('for') === el.id) push(label.innerText);
      });
    }
    const wrapping = el.closest('label');
    if (wrapping) push(wrapping.innerText);
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      labelledBy.split(/\s+/).forEach(id => {
        const node = document.getElementById(id);
        if (node) push(node.innerText);
      });
    }
    push(el.getAttribute('aria-label'));

    const labelLike = (node) => {
      if (!node) return false;
      if (!['LABEL', 'TH', 'TD', 'SPAN', 'P', 'B', 'STRONG', 'DIV', 'SMALL', 'DT'].includes(node.tagName)) return false;
      // Never treat a container that holds other form controls as a label.
      return !node.querySelector('input, select, textarea, button');
    };
    const pushNode = (node, maxLen, limit) => {
      if (limit !== 0 && labels.length >= limit) return;
      if (!labelLike(node)) return;
      const text = clean(node.innerText);
      if (text && text.length <= maxLen) push(text);
    };

    const collectNeighbours = (direction) => {
      const prop = direction === 'prev' ? 'previousElementSibling' : 'nextElementSibling';
      const limit = labels.length; // only fill gaps; explicitly associated labels win
      let sibling = el[prop];
      let guard = 0;
      while (sibling && guard < 2) {
        pushNode(sibling, 90, limit);
        sibling = sibling[prop];
        guard += 1;
      }
      const cell = el.closest('td, th');
      if (cell && cell.parentElement) {
        const cellProp = cell[prop];
        // Stay inside the same table row: only the immediately adjacent cell.
        if (cellProp && ['TD', 'TH'].includes(cellProp.tagName)) {
          pushNode(cellProp, 120, limit);
        }
      }
      if (!cell) {
        let parent = el.parentElement;
        let level = 0;
        while (parent && level < 2 && !['FORM', 'TR', 'TBODY', 'TABLE', 'BODY', 'HTML'].includes(parent.tagName)) {
          const node = parent[prop];
          if (node) pushNode(node, 90, limit);
          parent = parent.parentElement;
          level += 1;
        }
      }
    };
    collectNeighbours('prev');
    if (!labels.length) collectNeighbours('next');
    return labels;
  };

  document.querySelectorAll('[data-rivaf-field]').forEach(el => el.removeAttribute('data-rivaf-field'));
  document.querySelectorAll('[data-rivaf-button]').forEach(el => el.removeAttribute('data-rivaf-button'));

  const controls = [];
  const elements = [...document.querySelectorAll('input, select, textarea')];
  for (const el of elements) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase();
    if (tag === 'input' && ['hidden', 'submit', 'button', 'reset', 'file', 'image'].includes(type)) continue;
    const index = controls.length;
    el.setAttribute('data-rivaf-field', String(index));
    const options = tag === 'select'
      ? [...el.options].map(option => ({
          value: option.value,
          text: clean(option.textContent),
          selected: option.selected,
          disabled: option.disabled,
        }))
      : [];
    controls.push({
      index,
      tag,
      type,
      id: el.id || '',
      name: el.getAttribute('name') || '',
      placeholder: clean(el.getAttribute('placeholder')),
      title: clean(el.getAttribute('title')),
      labels: labelsFor(el),
      required: !!(el.required || el.getAttribute('aria-required') === 'true'),
      disabled: !!el.disabled,
      hidden: !visible(el),
      readonly: !!el.readOnly,
      value: tag === 'select' ? el.value : (el.value || ''),
      checked: !!el.checked,
      cfg_key: el.getAttribute('data-rivaf-cfg') || '',
      options,
    });
  }

  const buttons = [];
  const buttonElements = [
    ...document.querySelectorAll('button, input[type="submit"], input[type="button"], a.btn, a.button, a[role="button"]')
  ];
  for (const el of buttonElements) {
    const index = buttons.length;
    el.setAttribute('data-rivaf-button', String(index));
    buttons.push({
      index,
      tag: el.tagName.toLowerCase(),
      type: (el.getAttribute('type') || '').toLowerCase(),
      text: clean(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title')),
      value: clean(el.value),
      id: el.id || '',
      name: el.getAttribute('name') || '',
      cfg_key: el.getAttribute('data-rivaf-cfg') || '',
      disabled: !!el.disabled,
      hidden: !visible(el),
      in_form: !!el.closest('form'),
    });
  }

  const headings = [
    ...document.querySelectorAll('h1, h2, h3, h4, h5, legend, .card-title, .card-header, .panel-heading')
  ].filter(visible).map(node => clean(node.innerText)).filter(Boolean).slice(0, 30);

  return { url: location.href, title: document.title, controls, buttons, headings };
}
"""


LOGIN_STATE_JS = r"""
() => {
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const passwordVisible = [...document.querySelectorAll('input[type="password"]')].some(visible);
  return {
    url: location.href,
    title: document.title,
    password_visible: passwordVisible,
    ready_state: document.readyState,
  };
}
"""


FEEDBACK_JS = r"""
() => {
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const selectors = [
    '.alert', '.alert-success', '.alert-danger', '.alert-warning', '.alert-info',
    '.toast', '.toast-body', '.swal2-popup', '.bootbox-body',
    '.error', '.success', '.message', '.msg', '.invalid-feedback',
    '[role="alert"]', '#msg', '#message', '.validation-errors', '.error-message', '.success-message'
  ];
  const seen = new Set();
  const messages = [];
  for (const selector of selectors) {
    document.querySelectorAll(selector).forEach(el => {
      if (!visible(el)) return;
      const text = clean(el.innerText);
      if (!text || text.length > 700 || seen.has(text)) return;
      seen.add(text);
      const classes = String(el.className || '') + ' ' + selector;
      let level = 'neutral';
      if (/danger|error|invalid|failed/i.test(classes)) level = 'error';
      else if (/success|valid|(^|[\s-])ok([\s-]|$)/i.test(classes)) level = 'success';
      messages.push({ text, cls: String(el.className || ''), selector, level });
    });
  }
  const invalid = [...document.querySelectorAll(':invalid')]
    .filter(visible)
    .map(el => el.getAttribute('name') || el.id || el.tagName.toLowerCase());
  return {
    url: location.href,
    title: document.title,
    messages,
    invalid,
    success_icons: document.querySelectorAll('.alert-success, .swal2-success, .toast-success').length,
    error_icons: document.querySelectorAll('.alert-danger, .swal2-error, .toast-error').length,
  };
}
"""


WRITE_VALUE_JS = r"""
(el, value) => {
  el.focus();
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
  if (descriptor && descriptor.set) descriptor.set.call(el, value);
  else el.value = value;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.dispatchEvent(new Event('blur', { bubbles: true }));
}
"""


WRITE_SELECT_JS = r"""
(el, value) => {
  const proto = HTMLSelectElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, 'value');
  if (descriptor && descriptor.set) descriptor.set.call(el, value);
  else el.value = value;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.dispatchEvent(new Event('blur', { bubbles: true }));
}
"""


WRITE_CHECKBOX_JS = r"""
(el, checked) => {
  const proto = HTMLInputElement.prototype;
  const descriptor = Object.getOwnPropertyDescriptor(proto, 'checked');
  if (descriptor && descriptor.set) descriptor.set.call(el, checked);
  else el.checked = checked;
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.dispatchEvent(new Event('click', { bubbles: true }));
}
"""


class _Spec:
    __slots__ = ("labels", "avoid", "types")

    def __init__(self, labels: tuple[str, ...], avoid: tuple[str, ...] = (), types: tuple[str, ...] | None = None):
        self.labels: list[tuple[str, list[str]]] = [(label, match_tokens(label)) for label in labels]
        self.avoid: set[str] = {token for label in avoid for token in match_tokens(label)}
        self.types = set(types) if types else None


FIELD_SPECS: dict[str, _Spec] = {
    "sender_branch": _Spec(("اسم الراسل الفرعى", "اسم الراسل الفرعي", "اسم الراسل")),
    "sender_phone": _Spec(("رقم الراسل الفرعى", "رقم الراسل الفرعي")),
    "sender_address": _Spec(("عنوان الراسل الفرعى", "عنوان الراسل الفرعي")),
    "sender_region": _Spec(("منطقة الراسل الفرعى", "منطقة الراسل الفرعي")),
    "customer_name": _Spec(
        ("الاسم", "اسم المستلم", "اسم العميل", "اسم الزبون", "اسم"),
        avoid=("الراسل", "الفرعى", "الفرعي", "المنتج", "كود"),
    ),
    "phone1": _Spec(("موبايل 1", "موبايل1", "الموبايل 1", "الهاتف 1", "هاتف 1", "الجوال 1", "رقم الموبايل 1", "رقم الهاتف 1")),
    "phone2": _Spec(("موبايل 2", "موبايل2", "الموبايل 2", "الهاتف 2", "هاتف 2", "الجوال 2", "رقم الموبايل 2", "رقم الهاتف 2")),
    "region": _Spec(
        ("المنطقة", "المنطقه", "المحافظة", "المحافظه", "المدينة", "المدينه"),
        avoid=("الراسل", "الفرعى", "الفرعي"),
    ),
    "address": _Spec(
        ("العنوان", "عنوان المستلم", "العنوان الكامل"),
        avoid=("الراسل", "الفرعى", "الفرعي", "الموقع", "رابط"),
    ),
    "cod_amount": _Spec(("مبلغ التحصيل", "مبلغ التحصيل *", "التحصيل")),
    "shipping_cost": _Spec(("تكلفة الشحن", "تكلفه الشحن", "قيمة الشحن", "مصاريف الشحن")),
    "product_name": _Spec(("اسم المنتج", "المنتج")),
    "description": _Spec(("الوصف", "وصف المنتج")),
    "notes": _Spec(("الملاحظات", "ملاحظات")),
    "service_type": _Spec(("نوع الخدمة", "نوع الخدمه")),
    "order_ref": _Spec(("رقم الطلب", "رقم الاوردر", "رقم الأوردر")),
    "weight": _Spec(("الوزن",)),
    "size": _Spec(("الحجم",)),
    "quantity": _Spec(("العدد",)),
    "print_label": _Spec(("طباعة", "طباعه", "طباعة بوليصة", "طباعه بوليصة"), types=("checkbox",)),
}

SPEC_ORDER = (
    "sender_branch",
    "sender_phone",
    "sender_address",
    "sender_region",
    "service_type",
    "customer_name",
    "phone1",
    "phone2",
    "region",
    "address",
    "cod_amount",
    "shipping_cost",
    "product_name",
    "description",
    "notes",
    "order_ref",
    "weight",
    "size",
    "quantity",
    "print_label",
)

PLACEHOLDER_OPTION_PREFIXES = ("-", "اختار", "اختر")
SUBMIT_TEXTS = (
    "اضافه",
    "اضف",
    "حفظ",
    "تاكيد",
    "تسجيل",
    "submit",
    "add",
    "save",
)
SUBMIT_AVOID = ("بحث", "سحب", "الغاء", "رجوع", "حذف", "مسح", "تعديل", "عرض", "تصدير", "طباعه")
SUCCESS_PHRASES = (
    "تم اضافه",
    "تمت اضافه",
    "تم اضافه الشحنه",
    "تم حفظ",
    "تم الحفظ",
    "تم التسجيل",
    "تم بنجاح",
    "بنجاح",
    "successfully",
    "added successfully",
    "saved successfully",
    "تم انشاء",
    "تم تسجيل",
)
ERROR_PHRASES = (
    "خطا",
    "خطأ",
    "error",
    "مطلوب",
    "يجب",
    "فشل",
    "غير صحيح",
    "مسجل",
    "مكرر",
    "غير متاح",
    "حدث خطا",
    "invalid",
    "required",
    "failed",
)
AMBIGUOUS_PHRASES = ("هل تريد", "هل انت متاكد", "هل أنت متأكد", "confirm")


def _tag_explicit_selectors(page: Any, settings: Settings) -> dict[str, int]:
    return page.evaluate(TAG_SELECTORS_JS, settings.shipping.selectors)


def discover_form(page: Any, settings: Settings) -> dict[str, Any]:
    tagged = _tag_explicit_selectors(page, settings)
    discovery = page.evaluate(DISCOVERY_JS)
    discovery["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    discovery["selector_errors"] = {
        key: "selector matched nothing" if count == 0 else "invalid selector"
        for key, count in tagged.items()
        if count <= 0
    }
    discovery["config_selectors"] = dict(settings.shipping.selectors)
    return discovery


def _label_match_score(label_tokens: list[str], keyword_tokens: list[str]) -> int:
    if not label_tokens or not keyword_tokens:
        return 0
    size = len(keyword_tokens)
    if label_tokens == keyword_tokens:
        return 100 + size
    if len(label_tokens) < size:
        return 0
    for start in range(len(label_tokens) - size + 1):
        if label_tokens[start : start + size] == keyword_tokens:
            extra = len(label_tokens) - size
            return 80 + size * 2 - extra * 5
    return 0


def _control_score(control: dict[str, Any], spec: _Spec) -> int:
    if spec.types and control.get("type") not in spec.types:
        return 0
    best = 0
    candidates = list(control.get("labels") or [])
    if control.get("placeholder"):
        candidates.append(control["placeholder"])
    if control.get("title"):
        candidates.append(control["title"])
    for text in candidates:
        tokens = match_tokens(text)
        if not tokens:
            continue
        if spec.avoid and any(token in spec.avoid for token in tokens):
            continue
        for _label, keyword_tokens in spec.labels:
            score = _label_match_score(tokens, keyword_tokens)
            if text in (control.get("placeholder"), control.get("title")):
                score = max(0, score - 15)
            best = max(best, score)
    return best


def pick_control(
    controls: list[dict[str, Any]],
    key: str,
    used: set[int] | None = None,
    *,
    forced: bool = True,
) -> dict[str, Any] | None:
    """Pick a control by config override or Arabic label matching.

    Raises FormAutomationError when the auto-matcher finds an ambiguous tie.
    """
    used = used if used is not None else set()
    if forced:
        tagged = [control for control in controls if control.get("cfg_key") == key]
        if tagged:
            return tagged[0]

    spec = FIELD_SPECS.get(key)
    if spec is None:
        return None

    scored: list[tuple[int, dict[str, Any]]] = []
    for control in controls:
        if control.get("disabled") or control.get("cfg_key"):
            continue
        if control["index"] in used:
            continue
        control_type = (control.get("type") or "").lower()
        if key == "print_label" and control_type != "checkbox":
            continue
        score = _control_score(control, spec)
        if score >= 40:
            scored.append((score, control))

    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]["index"]))
    top_score, top_control = scored[0]
    rivals = [control for score, control in scored[1:] if score == top_score]
    if rivals:
        labels = "; ".join(
            f"#{item['index']} {(item.get('labels') or [item.get('placeholder') or item.get('name') or item['tag']])[0]}"
            for item in [top_control, *rivals]
        )
        raise FormAutomationError(
            f"More than one field looks like '{key}': {labels}. "
            "Set the matching selector under [shipping.selectors] in config.toml."
        )
    return top_control


def _is_placeholder_option(option: dict[str, Any]) -> bool:
    value = str(option.get("value", "")).strip()
    if value in {"", "0", "-1", "null", "none"}:
        return True
    text = normalize_arabic(option.get("text", "")).strip()
    if not text:
        return True
    return text.startswith(PLACEHOLDER_OPTION_PREFIXES)


def valid_options(control: dict[str, Any]) -> list[dict[str, Any]]:
    return [option for option in control.get("options", []) if not option.get("disabled") and not _is_placeholder_option(option)]


def _region_control(discovery: dict[str, Any]) -> dict[str, Any] | None:
    controls = discovery.get("controls", [])
    return pick_control(controls, "region")


def region_options_from_discovery(discovery: dict[str, Any]) -> list[str]:
    control = _region_control(discovery)
    if not control or control.get("tag") != "select":
        return []
    return [str(option["text"]) for option in valid_options(control)]


def match_summary(discovery: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    controls = discovery.get("controls", [])
    used: set[int] = set()
    matches: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key in SPEC_ORDER:
        try:
            control = pick_control(controls, key, used)
        except FormAutomationError as exc:
            errors[key] = exc.message
            continue
        if control is None:
            continue
        used.add(control["index"])
        matches[key] = {
            "index": control["index"],
            "tag": control["tag"],
            "type": control["type"],
            "hidden": control["hidden"],
            "label": (control.get("labels") or [control.get("placeholder") or control.get("name") or ""])[0],
            "id": control.get("id", ""),
            "name": control.get("name", ""),
            "forced": bool(control.get("cfg_key")),
        }
    return matches, errors


def _find_submit_button(discovery: dict[str, Any]) -> dict[str, Any]:
    buttons = discovery.get("buttons", [])
    forced = [button for button in buttons if button.get("cfg_key") == "submit_button"]
    if forced:
        if forced[0].get("hidden"):
            raise FormAutomationError("The configured submit button selector matched a hidden element.")
        return forced[0]

    scored: list[tuple[int, dict[str, Any]]] = []
    for button in buttons:
        if button.get("tag") not in {"button", "input"}:
            continue
        if button.get("disabled") or button.get("hidden"):
            continue
        raw_text = button.get("text") or button.get("value") or ""
        normalized = normalize_arabic(normalize_digits(raw_text)).lower().strip()
        normalized = re.sub(r"\s+", " ", normalized)
        if not normalized:
            continue
        if any(avoid in normalized for avoid in SUBMIT_AVOID):
            continue
        for rank, target in enumerate(SUBMIT_TEXTS):
            target_norm = normalize_arabic(target)
            if normalized == target_norm:
                scored.append((100 - rank, button))
                break
        else:
            for rank, target in enumerate(SUBMIT_TEXTS):
                target_norm = normalize_arabic(target)
                if normalized.startswith(target_norm + " ") or normalized.endswith(" " + target_norm):
                    if len(normalized.split()) <= 4:
                        scored.append((70 - rank, button))
                        break
    if not scored:
        visible = ", ".join(f"'{b.get('text')}'" for b in buttons if not b.get("hidden"))[:300]
        raise FormAutomationError(
            "Could not find the add/submit button. Set [shipping.selectors].submit_button. "
            f"Visible buttons: {visible}"
        )
    scored.sort(key=lambda item: (-item[0], item[1]["index"]))
    top_score, top_button = scored[0]
    rivals = [button for score, button in scored[1:] if score == top_score]
    if rivals:
        names = ", ".join(f"'{b.get('text')}'" for b in [top_button, *rivals])
        raise FormAutomationError(
            f"More than one button looks like the submit button: {names}. "
            "Set [shipping.selectors].submit_button in config.toml."
        )
    return top_button


def _ensure_add_page(page: Any, settings: Settings) -> dict[str, Any]:
    page.goto(settings.shipping.add_url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=4000)
    except Exception:
        pass
    page.wait_for_timeout(500)
    state = page.evaluate(LOGIN_STATE_JS)
    url = str(state.get("url", ""))
    is_add_url = "shippings.php" in url and "action=add" in url
    if state.get("password_visible") or not is_add_url:
        raise SessionNotLoggedIn(
            "The shipping site is not logged in. Click 'Open login windows', sign in, then try again.",
            detail={"url": url},
        )
    return state


def _site_match(settings: Settings) -> str:
    return urlparse(settings.shipping.add_url).netloc or "mega-technology.info"


def inspect_shipping_page(session: Any, settings: Settings) -> dict[str, Any]:
    page = session.page_for("shipping", settings.shipping.add_url, _site_match(settings))
    _ensure_add_page(page, settings)
    discovery = discover_form(page, settings)
    options = region_options_from_discovery(discovery)
    matches, errors = match_summary(discovery)
    discovery["region_options"] = options
    discovery["matches"] = matches
    discovery["match_errors"] = errors
    discovery["submit_button"] = None
    try:
        button = _find_submit_button(discovery)
        discovery["submit_button"] = {
            "index": button["index"],
            "tag": button["tag"],
            "text": button.get("text") or button.get("value") or "",
            "in_form": button.get("in_form", False),
            "forced": bool(button.get("cfg_key")),
        }
    except FormAutomationError as exc:
        discovery["match_errors"]["submit_button"] = exc.message
    return discovery


def _config_region(settings: Settings) -> list[str]:
    value = settings.shipping.sender_region
    return [value] if value else []


def _active_field_plan(draft: Draft, settings: Settings) -> list[tuple[str, Any]]:
    plan: list[tuple[str, Any]] = []
    sender_values = {
        "sender_branch": settings.shipping.sender_branch,
        "sender_phone": settings.shipping.sender_phone,
        "sender_address": settings.shipping.sender_address,
        "sender_region": settings.shipping.sender_region,
    }
    for key, value in sender_values.items():
        if value:
            plan.append((key, value))

    service_type = draft.service_type or settings.shipping.service_type
    if service_type and not draft.service_type and settings.shipping.service_type:
        plan.append(("service_type", service_type))
    elif service_type:
        plan.append(("service_type", service_type))

    plan.extend(
        [
            ("customer_name", draft.customer_name),
            ("phone1", draft.phone1),
        ]
    )
    if draft.phone2:
        plan.append(("phone2", draft.phone2))
    plan.append(("region", None))  # handled separately
    plan.append(("address", draft.address))
    plan.append(("cod_amount", format_amount(draft.cod_amount)))
    if draft.shipping_cost is not None:
        plan.append(("shipping_cost", format_amount(draft.shipping_cost)))
    product_name = draft.product_name or settings.shipping.default_product_name
    if product_name:
        plan.append(("product_name", product_name))
    description = draft.description or settings.shipping.default_description
    if description:
        plan.append(("description", description))
    notes = draft.notes or settings.shipping.default_notes
    if notes:
        plan.append(("notes", notes))
    for key, value in (
        ("order_ref", draft.order_ref),
        ("weight", draft.weight),
        ("size", draft.size),
        ("quantity", draft.quantity),
    ):
        if value:
            plan.append((key, value))
    return plan


def _save_screenshot(settings: Settings, page: Any, prefix: str) -> str | None:
    try:
        settings.artifacts_path.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", prefix).strip("-") or "attempt"
        path = settings.artifacts_path / f"{stamp}-{safe}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception:
        return None


def _resolve_region_for_fill(control: dict[str, Any], draft: Draft, settings: Settings) -> tuple[str, str]:
    """Returns (chosen_text, option_value) for the region control."""
    if control.get("tag") != "select":
        value = draft.region_option.strip() or draft.region_raw.strip()
        if not value:
            raise FormAutomationError("Region is empty.", detail={"field": "region"})
        return value, value

    options = valid_options(control)
    texts = [str(option["text"]) for option in options]
    query = draft.region_option.strip() or draft.region_raw.strip()
    resolution = resolve_region_option(query, options=texts, aliases=settings.regions)
    # If the user typed a site option but aliases intercepted it, retry directly on the text.
    if not resolution.ok and draft.region_option.strip():
        resolution = resolve_region_option(draft.region_option.strip(), options=texts, aliases={})
    if not resolution.ok or not resolution.option:
        candidates = resolution.candidates[:8]
        message = resolution.reason or "Region could not be matched to a shipping-site option."
        if candidates:
            message += " Candidates: " + " | ".join(candidates)
        raise FormAutomationError(
            message,
            detail={"field": "region", "candidates": candidates, "region_raw": draft.region_raw},
        )
    chosen_text = resolution.option
    chosen_option = next((option for option in options if option["text"] == chosen_text), None)
    if chosen_option is None:
        raise FormAutomationError(
            "Region option disappeared from the shipping-site dropdown. Reload and try again.",
            detail={"field": "region"},
        )
    return chosen_text, str(chosen_option["value"])


def _option_for_text(control: dict[str, Any], text: str, field: str) -> dict[str, Any]:
    wanted = " ".join(match_tokens(text))
    options = valid_options(control)
    exact = [option for option in options if option["text"] == text]
    if exact:
        return exact[0]
    matches = [option for option in options if " ".join(match_tokens(option["text"])) == wanted]
    if len(matches) == 1:
        return matches[0]
    normalized_matches = [
        option for option in options if " ".join(match_tokens(str(option["value"]))) == wanted
    ]
    if len(normalized_matches) == 1:
        return normalized_matches[0]
    available = " | ".join(option["text"] for option in options[:15])
    raise FormAutomationError(
        f"Option '{text}' was not found for '{field}'. Available: {available}",
        detail={"field": field, "options": [option["text"] for option in options[:30]]},
    )


def _set_select(page: Any, control: dict[str, Any], option_value: str) -> None:
    selector = f'[data-rivaf-field="{control["index"]}"]'
    if control.get("hidden"):
        page.eval_on_selector(selector, WRITE_SELECT_JS, option_value)
    else:
        page.locator(selector).select_option(value=option_value)


def _set_text(page: Any, control: dict[str, Any], value: str) -> None:
    selector = f'[data-rivaf-field="{control["index"]}"]'
    if control.get("hidden") or control.get("readonly"):
        page.eval_on_selector(selector, WRITE_VALUE_JS, value)
    else:
        page.locator(selector).fill(value)


def _set_checkbox(page: Any, control: dict[str, Any], checked: bool) -> None:
    selector = f'[data-rivaf-field="{control["index"]}"]'
    if control.get("hidden"):
        page.eval_on_selector(selector, WRITE_CHECKBOX_JS, checked)
    else:
        page.locator(selector).set_checked(checked)


def _read_core_values(page: Any, controls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexes = [control["index"] for control in controls]
    return page.evaluate(
        r"""
        (indexes) => indexes.map(index => {
          const el = document.querySelector(`[data-rivaf-field="${index}"]`);
          if (!el) return { index, missing: true, value: null };
          return {
            index,
            missing: false,
            tag: el.tagName.toLowerCase(),
            type: (el.getAttribute('type') || '').toLowerCase(),
            value: el.tagName === 'SELECT' ? el.value : (el.value || ''),
            checked: !!el.checked,
            selected_text: el.tagName === 'SELECT' && el.selectedOptions[0] ? el.selectedOptions[0].textContent.trim() : '',
          };
        })
        """,
        indexes,
    )


def _classify_result(
    feedback: dict[str, Any],
    dialogs: list[dict[str, str]],
    before_url: str,
    add_url: str,
) -> tuple[str, str]:
    messages = feedback.get("messages", []) or []
    entries: list[tuple[str, str, str]] = []
    for item in messages:
        text = str(item.get("text", "") or "").strip()
        if not text:
            continue
        entries.append((text, normalize_arabic(normalize_digits(text)).lower(), str(item.get("level", "neutral"))))
    for dialog in dialogs:
        text = str(dialog.get("message", "") or "").strip()
        if not text:
            continue
        entries.append((text, normalize_arabic(normalize_digits(text)).lower(), "neutral"))

    success_hits = [
        original
        for original, normalized, level in entries
        if level != "error" and any(phrase in normalized for phrase in SUCCESS_PHRASES)
    ]
    error_hits: list[str] = []
    for original, normalized, level in entries:
        phrase_hit = any(phrase in normalized for phrase in ERROR_PHRASES)
        if level == "error" or (level != "success" and phrase_hit):
            error_hits.append(original)

    invalid = feedback.get("invalid") or []
    url = str(feedback.get("url", "") or "")
    url_norm = url.lower()
    on_add_page = "shippings.php" in url_norm and "action=add" in url_norm

    if error_hits:
        return "error", "; ".join(error_hits[:3])
    if success_hits:
        return "success", "; ".join(success_hits[:3])
    if invalid:
        return "error", "Required or invalid site fields: " + ", ".join(str(item) for item in invalid[:8])
    if not on_add_page and url and url != before_url:
        if "login" in url_norm or "password" in url_norm:
            return "error", "The site redirected to the login page. Sign in again."
        return "success", f"Site redirected after submit to {url}"
    return "uncertain", "The site did not show a clear success or error message."


def _extract_reference(feedback: dict[str, Any], dialogs: list[dict[str, str]]) -> tuple[str, str]:
    url = str(feedback.get("url", "") or "")
    query = parse_qs(urlparse(url).query)
    for key in ("shipment_id", "shippment_id", "id", "order_id", "ref", "tracking", "awb", "waybill"):
        values = query.get(key)
        if values and values[0].strip():
            value = values[0].strip()
            if value not in {"add", "list"}:
                return value, value
    texts = [str(item.get("text", "")) for item in feedback.get("messages", [])]
    texts.extend(dialog.get("message", "") for dialog in dialogs if dialog.get("message"))
    joined = "\n".join(texts)
    digits_text = normalize_digits(joined)
    label_re = re.compile(
        r"(?:رقم\s+(?:البوليصة|البوليصه|الشحنة|الشحنه|الطلب|الاضافة|الاضافه|الشيبمنت)|"
        r"shipment\s*(?:id|no)|order\s*(?:id|no)|tracking\s*(?:number|no)|waybill|awb)"
        r"\s*[:#\-]?\s*([A-Za-z0-9][A-Za-z0-9\-/]{1,30})",
        re.IGNORECASE,
    )
    match = label_re.search(digits_text)
    if match:
        value = match.group(1).strip()
        return value, value
    standalone = re.search(r"(?<![\d/])(\d{3,12})(?![\d/])", digits_text)
    if standalone:
        value = standalone.group(1)
        return value, value
    return url or "", ""


def _click_submit(page: Any, discovery: dict[str, Any], before_url: str) -> tuple[dict[str, Any], list[dict[str, str]], str]:
    button = _find_submit_button(discovery)
    selector = f'[data-rivaf-button="{button["index"]}"]'
    dialogs: list[dict[str, str]] = []

    def on_dialog(dialog: Any) -> None:
        dialogs.append({"type": dialog.type, "message": dialog.message})
        try:
            dialog.accept()
        except Exception:
            pass

    page.on("dialog", on_dialog)
    click_error = ""
    try:
        locator = page.locator(selector).first
        if not locator.count():
            raise FormAutomationError("The submit button disappeared before it could be clicked.")
        locator.click(timeout=15000)
        click_error = ""
    except FormAutomationError:
        raise
    except Exception as exc:
        click_error = str(exc).splitlines()[0]

    page.wait_for_timeout(700)
    feedback: dict[str, Any] = {}
    for _ in range(12):
        try:
            feedback = page.evaluate(FEEDBACK_JS)
        except Exception:
            page.wait_for_timeout(500)
            continue
        normalized_dialogs = [normalize_arabic(d.get("message", "")).lower() for d in dialogs]
        confirm_only = all(
            any(phrase in message for phrase in AMBIGUOUS_PHRASES) and not any(phrase in message for phrase in SUCCESS_PHRASES)
            for message in normalized_dialogs
        ) if normalized_dialogs else True
        on_add = "shippings.php" in str(feedback.get("url", "")).lower() and "action=add" in str(feedback.get("url", "")).lower()
        if dialogs and confirm_only and on_add and len(dialogs) == 1 and not feedback.get("messages") and not feedback.get("invalid"):
            pass  # confirmation dialog was accepted; keep waiting for the real result
        else:
            kind, _ = _classify_result(feedback, dialogs, before_url, "")
            if kind in {"success", "error"}:
                break
            if not on_add and feedback.get("url") and feedback.get("url") != before_url:
                break
        page.wait_for_timeout(500)

    page.remove_listener("dialog", on_dialog)
    if not feedback:
        try:
            feedback = page.evaluate(FEEDBACK_JS)
        except Exception:
            feedback = {"url": page.url, "messages": [], "invalid": []}
    return feedback, dialogs, click_error


def fill_shipping(
    session: Any,
    settings: Settings,
    draft_data: dict[str, Any],
    *,
    submit: bool,
    order_id: int | None = None,
    prefix: str = "order",
) -> dict[str, Any]:
    draft = Draft.model_validate(draft_data)
    page = session.page_for("shipping", settings.shipping.add_url, _site_match(settings))
    _ensure_add_page(page, settings)

    def check_selectors(discovery_data: dict[str, Any]) -> None:
        selector_errors = discovery_data.get("selector_errors", {})
        invalid_selectors = [key for key, msg in selector_errors.items() if msg == "invalid selector"]
        if invalid_selectors:
            raise FormAutomationError(
                "Invalid CSS selector(s) in config.toml: " + ", ".join(invalid_selectors),
                detail={"fields": invalid_selectors},
            )

    filled: dict[str, str] = {}
    warnings: list[str] = []
    plan = _active_field_plan(draft, settings)
    plan_map = dict(plan)
    required_keys = {"customer_name", "phone1", "region", "address", "cod_amount", "service_type"}
    plan_keys = {key for key, _ in plan}

    def resolve_controls(
        discovery_data: dict[str, Any],
    ) -> tuple[dict[str, dict[str, Any]], set[int]]:
        controls_list = discovery_data.get("controls", [])
        used_indexes: set[int] = set()
        resolved: dict[str, dict[str, Any]] = {}
        for key, value in plan:
            control = pick_control(controls_list, key, used_indexes)
            if control is None:
                if key in required_keys or (key in plan_keys and value not in (None, "")):
                    raise FormAutomationError(
                        f"Could not find the site field for '{key}'. Run 'Inspect form' and set "
                        f"[shipping.selectors].{key} in config.toml if needed.",
                        detail={"field": key},
                    )
                continue
            used_indexes.add(control["index"])
            resolved[key] = control
        return resolved, used_indexes

    discovery = discover_form(page, settings)
    check_selectors(discovery)
    controls_by_key, used = resolve_controls(discovery)
    controls = discovery.get("controls", [])

    # Service type is chosen first because some forms reset fields when it changes.
    if "service_type" in controls_by_key:
        service_control = controls_by_key["service_type"]
        service_value = str(plan_map["service_type"])
        if service_control.get("tag") == "select":
            option = _option_for_text(service_control, service_value, "service_type")
            _set_select(page, service_control, str(option["value"]))
            filled["service_type"] = option["text"]
        else:
            _set_text(page, service_control, service_value)
            filled["service_type"] = service_value
        page.wait_for_timeout(450)

        # The site may rebuild parts of the form after the service type changes.
        discovery = discover_form(page, settings)
        check_selectors(discovery)
        controls = discovery.get("controls", [])
        controls_by_key, used = resolve_controls(discovery)
        service_control = controls_by_key.get("service_type")
        if service_control is not None:
            field_selector = f'[data-rivaf-field="{service_control["index"]}"]'
            if service_control.get("tag") == "select":
                option = _option_for_text(service_control, service_value, "service_type")
                desired = str(option["value"])
                current_value = page.evaluate(
                    "(sel) => { const el = document.querySelector(sel); return el ? el.value : null; }",
                    field_selector,
                )
                if str(current_value) != desired:
                    _set_select(page, service_control, desired)
                    page.wait_for_timeout(300)
            else:
                current_value = page.evaluate(
                    "(sel) => { const el = document.querySelector(sel); return el ? el.value : null; }",
                    field_selector,
                )
                if str(current_value or "") != service_value:
                    _set_text(page, service_control, service_value)
                    page.wait_for_timeout(300)

    core_controls: list[dict[str, Any]] = []
    filled_region = ""
    for key, value in plan:
        if key == "service_type":
            continue
        control = controls_by_key.get(key)
        if control is None:
            continue
        if key == "region":
            chosen_text, option_value = _resolve_region_for_fill(control, draft, settings)
            if control.get("tag") == "select":
                _set_select(page, control, option_value)
            else:
                _set_text(page, control, option_value)
            filled_region = chosen_text
            filled["region"] = chosen_text
            core_controls.append(control)
            page.wait_for_timeout(250)
            continue
        text_value = str(value) if value is not None else ""
        if not text_value:
            continue
        _set_text(page, control, text_value)
        filled[key] = text_value
        if key in {"customer_name", "phone1", "address", "cod_amount"}:
            core_controls.append(control)

    # Print label checkbox and optional label template.
    print_control = None
    try:
        print_control = pick_control(controls, "print_label", used)
    except FormAutomationError:
        raise
    if print_control is not None:
        _set_checkbox(page, print_control, bool(draft.print_label))
        filled["print_label"] = "yes" if draft.print_label else "no"
    elif draft.print_label:
        raise FormAutomationError(
            "Print label is enabled but the print checkbox was not found. Set [shipping.selectors].print_label."
        )

    if draft.print_label and settings.shipping.print_label_option:
        try:
            option_control = pick_control(controls, "print_label_option", used, forced=True)
        except FormAutomationError:
            option_control = None
        if option_control is None:
            raise FormAutomationError(
                "print_label is enabled with print_label_option configured, but the template field was not found. "
                "Set [shipping.selectors].print_label_option."
            )
        if option_control.get("tag") == "select":
            option = _option_for_text(option_control, settings.shipping.print_label_option, "print_label_option")
            _set_select(page, option_control, str(option["value"]))
            filled["print_label_option"] = option["text"]
        else:
            _set_text(page, option_control, settings.shipping.print_label_option)
            filled["print_label_option"] = settings.shipping.print_label_option

    # Verify that the site kept the core values.
    page.wait_for_timeout(300)
    verification = _read_core_values(page, core_controls)
    empty_fields: list[str] = []
    index_to_key = {control["index"]: key for key, control in controls_by_key.items()}
    for item in verification:
        if item.get("missing"):
            empty_fields.append(index_to_key.get(item["index"], str(item["index"])))
            continue
        value = str(item.get("value") or "").strip()
        if item.get("tag") == "select":
            if not value or value in {"0", "-1"}:
                empty_fields.append(index_to_key.get(item["index"], str(item["index"])))
        elif not value:
            empty_fields.append(index_to_key.get(item["index"], str(item["index"])))
    if empty_fields:
        raise FormAutomationError(
            "The site did not keep these values after filling: " + ", ".join(empty_fields),
            detail={"fields": empty_fields, "filled": filled},
        )

    prefix_slug = f"order-{order_id}-{prefix}" if order_id is not None else prefix
    if not submit:
        page.wait_for_timeout(300)
        screenshot = _save_screenshot(settings, page, prefix_slug + "-fill-only")
        return {
            "ok": True,
            "mode": "fill_only",
            "filled": filled,
            "region_option": filled_region,
            "warnings": warnings,
            "url": page.url,
            "screenshot_path": screenshot,
        }

    # Re-tag the live DOM right before submit so the button reference is fresh.
    before_url = page.url
    discovery = discover_form(page, settings)
    feedback, dialogs, click_error = _click_submit(page, discovery, before_url)
    kind, summary = _classify_result(feedback, dialogs, before_url, settings.shipping.add_url)
    reference, shipment_id = _extract_reference(feedback, dialogs)
    screenshot = _save_screenshot(settings, page, prefix_slug + "-submit")
    result: dict[str, Any] = {
        "ok": kind == "success",
        "mode": "create",
        "kind": kind,
        "message": summary,
        "filled": filled,
        "region_option": filled_region,
        "url": str(feedback.get("url", page.url)),
        "dialogs": dialogs,
        "messages": feedback.get("messages", []),
        "invalid_fields": feedback.get("invalid", []),
        "reference": reference,
        "shipment_id": shipment_id,
        "screenshot_path": screenshot,
        "click_error": click_error,
        "warnings": warnings,
    }
    if kind == "uncertain":
        result["code"] = "uncertain"
        result["message"] = (
            "The site did not clearly confirm whether the shipment was created. "
            "Open the shipping site and verify before retrying. "
            + (f"Detail: {summary}" if summary else "")
        ).strip()
    elif kind == "error":
        result["code"] = "site_error"
    return result
