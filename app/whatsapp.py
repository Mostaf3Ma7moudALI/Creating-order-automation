from __future__ import annotations

from typing import Any

from .config import Settings
from .errors import AutomationError, SessionNotLoggedIn
from .regions import normalize_arabic, normalize_digits


WHATSAPP_STATE_JS = r"""
() => {
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const pane = document.querySelector('#pane-side');
  const main = document.querySelector('#main');
  const qrCandidates = [
    ...document.querySelectorAll('[data-testid="qrcode"], [data-testid="link-device-qrcode"], canvas, [data-ref]')
  ];
  const qrVisible = qrCandidates.some(visible);
  const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 3000);
  const loginHint = /scan this qr|link a device|link with phone number|log in with phone number/i.test(bodyText);
  const paneVisible = pane ? visible(pane) : false;
  return {
    url: location.href,
    has_pane: !!pane,
    pane_visible: paneVisible,
    has_main: !!main,
    qr_visible: qrVisible,
    login_hint: loginHint,
    logged_in: paneVisible || !!main,
    loading: !paneVisible && !qrVisible && !loginHint,
  };
}
"""


FIND_SEARCH_BOX_JS = r"""
() => {
  document.querySelectorAll('[data-rivaf-search]').forEach(el => el.removeAttribute('data-rivaf-search'));
  const selectors = [
    '[data-testid="chat-list-search"] div[contenteditable="true"]',
    '#side div[contenteditable="true"][data-tab="3"]',
    '#side div[contenteditable="true"]',
    'div[contenteditable="true"][data-tab="3"]',
    '#side [role="textbox"][contenteditable="true"]',
    'div[role="textbox"][contenteditable="true"]'
  ];
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  for (const selector of selectors) {
    for (const el of document.querySelectorAll(selector)) {
      if (!visible(el)) continue;
      el.setAttribute('data-rivaf-search', '1');
      return {found: true, selector};
    }
  }
  return {found: false};
}
"""


MARK_GROUP_RESULT_JS = r"""
(groupName) => {
  document.querySelectorAll('[data-rivaf-group]').forEach(el => el.removeAttribute('data-rivaf-group'));
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const target = clean(groupName);
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const mark = (cell) => {
    const targetEl = cell.closest('[role="listitem"], [role="option"], [data-testid="cell-frame-container"], li') || cell;
    targetEl.setAttribute('data-rivaf-group', '1');
    targetEl.scrollIntoView({ block: 'center' });
    return true;
  };

  const panes = [...document.querySelectorAll('#pane-side, [data-testid="chat-list"]')].filter(visible);
  const pane = panes[0] || document;
  const titleNodes = [...pane.querySelectorAll('span[title], [title]')];
  for (const node of titleNodes) {
    if (clean(node.getAttribute('title')) === target && visible(node)) {
      mark(node);
      return {found: true, via: 'title'};
    }
  }
  const cells = [...pane.querySelectorAll('[role="listitem"], [role="option"], [data-testid="cell-frame-container"]')];
  for (const cell of cells) {
    if (visible(cell) && clean(cell.innerText).includes(target)) {
      mark(cell);
      return {found: true, via: 'text'};
    }
  }
  return {found: false, hint: clean(pane.innerText || '').slice(0, 400)};
}
"""


GROUP_OPEN_JS = r"""
(groupName) => {
  const main = document.querySelector('#main');
  if (!main) return {open: false};
  const header = main.querySelector('header');
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
  const titles = header ? [...header.querySelectorAll('[title]')].map(el => clean(el.getAttribute('title'))) : [];
  const text = clean(header ? header.innerText : '');
  const target = clean(groupName);
  return {
    open: titles.includes(target) || text.includes(target),
    titles: titles.slice(0, 6),
    header_text: text.slice(0, 200),
    has_messages_panel: !!main.querySelector('[data-testid="conversation-panel-messages"], div[role="application"]'),
  };
}
"""


SCROLL_TO_BOTTOM_JS = r"""
() => {
  const main = document.querySelector('#main');
  if (!main) return {scrolled: false};
  const candidates = [...main.querySelectorAll('div')].filter(el => {
    const style = window.getComputedStyle(el);
    return /(auto|scroll)/.test(style.overflowY) && el.clientHeight > 0;
  });
  candidates.sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
  const scroller = candidates[0] || main.querySelector('[data-testid="conversation-panel-messages"]') || main;
  scroller.scrollTop = scroller.scrollHeight;
  scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
  return {
    scrolled: true,
    scrollHeight: scroller.scrollHeight,
    clientHeight: scroller.clientHeight,
    overflow: candidates.length > 0,
  };
}
"""


EXTRACT_MESSAGES_JS = r"""
() => {
  const main = document.querySelector('#main');
  if (!main) return {error: 'no-main', messages: []};
  const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();

  let nodes = [...main.querySelectorAll('div.message-in, div.message-out')];
  if (!nodes.length) {
    const holder = main.querySelector('[data-testid="conversation-panel-messages"]') || main;
    nodes = [...holder.querySelectorAll('[data-id]')];
  }

  const extractText = (el) => {
    const rawInner = (el.innerText || '').trim();
    const rawContent = (el.textContent || '').replace(/[\u200e\u200f\u202a-\u202e]/g, '').trim();
    if (rawContent && rawContent.split('\n').length > rawInner.split('\n').length) return rawContent;
    return rawInner || rawContent;
  };

  const seen = new Set();
  const messages = [];
  for (const node of nodes) {
    const holder = node.closest('[data-id]') || node.querySelector('[data-id]') || node;
    let dataId = node.getAttribute('data-id') || holder.getAttribute('data-id') || '';
    if (!dataId) {
      const related = node.closest('[data-id]') || node.querySelector('[data-id]');
      if (related) dataId = related.getAttribute('data-id') || '';
    }
    const outgoing = node.classList.contains('message-out') || !!node.closest('.message-out');

    const metaEl = node.querySelector('.copyable-text[data-pre-plain-text]') || node.closest('.copyable-text[data-pre-plain-text]');
    let sentAt = '';
    let sender = '';
    if (metaEl) {
      const rawMeta = metaEl.getAttribute('data-pre-plain-text') || '';
      const match = rawMeta.match(/^\[(.*?)\]\s*(.*?):\s*$/);
      if (match) {
        sentAt = match[1];
        sender = match[2];
      } else {
        sentAt = rawMeta;
      }
    }
    if (!sentAt) {
      const metaNode = node.querySelector('[data-testid="msg-meta"]');
      if (metaNode) sentAt = clean(metaNode.innerText);
    }

    const textEls = [
      ...node.querySelectorAll('.copyable-text span.selectable-text, span.selectable-text.copyable-text, [data-testid="msg-text"], span.selectable-text')
    ];
    let bestText = '';
    let bestScore = -1000;
    for (const el of textEls) {
      const text = extractText(el);
      if (!text) continue;
      let score = 0;
      if (el.closest('.copyable-text[data-pre-plain-text]')) score += 10;
      if (el.matches('[data-testid="msg-text"]')) score += 5;
      if (el.closest('[data-testid="quoted-message"], [aria-label*="Quote"], [aria-label*="quoted"], [data-testid="quoted-message"]')) score -= 20;
      if (score > bestScore) {
        bestScore = score;
        bestText = text;
      }
    }
    const hasMedia = !!node.querySelector(
      'img[src^="blob:"], [data-testid="media-container"], [data-testid="image-thumb"], [data-testid="document-thumb"], video, audio'
    );
    if (!bestText) {
      const copy = node.querySelector('.copyable-text');
      if (copy) bestText = extractText(copy);
    }
    if (!bestText && !hasMedia) continue;

    let key = dataId;
    if (!key) {
      let hash = 0;
      const base = (sender || '') + '|' + (sentAt || '') + '|' + bestText;
      for (let i = 0; i < base.length; i++) {
        hash = ((hash << 5) - hash + base.charCodeAt(i)) | 0;
      }
      key = 'synth_' + Math.abs(hash).toString(36) + '_' + bestText.length;
    }
    if (seen.has(key)) continue;
    seen.add(key);
    messages.push({
      wa_message_id: key,
      text: bestText,
      sender: sender || (outgoing ? 'You' : ''),
      sent_at: sentAt || '',
      outgoing,
      has_media: hasMedia,
    });
  }
  return { messages, url: location.href };
}
"""


def whatsapp_login_state(page: Any) -> dict[str, Any]:
    state = page.evaluate(WHATSAPP_STATE_JS)
    state["logged_in"] = bool(state.get("logged_in"))
    return state


def _wait_for_whatsapp(page: Any, timeout_ms: int = 30000) -> dict[str, Any]:
    waited = 0
    step = 500
    last_state: dict[str, Any] = {}
    while waited <= timeout_ms:
        try:
            last_state = page.evaluate(WHATSAPP_STATE_JS)
        except Exception:
            page.wait_for_timeout(step)
            waited += step
            continue
        if last_state.get("logged_in"):
            return last_state
        if last_state.get("qr_visible") or last_state.get("login_hint"):
            raise SessionNotLoggedIn(
                "WhatsApp Web is not logged in. Click 'Open login windows', scan the QR code in the opened browser, then try again.",
                detail={"url": str(last_state.get("url", ""))},
            )
        page.wait_for_timeout(step)
        waited += step
    raise AutomationError(
        "WhatsApp Web did not finish loading. Check the browser window and try again.",
        detail={"url": str(last_state.get("url", ""))},
    )


def _open_group(page: Any, group_name: str) -> None:
    for attempt in range(3):
        result = page.evaluate(FIND_SEARCH_BOX_JS)
        if result.get("found"):
            box = page.locator('[data-rivaf-search="1"]').first
            try:
                box.click(timeout=5000)
            except Exception:
                page.evaluate(
                    "() => { const el = document.querySelector('[data-rivaf-search=\"1\"]'); if (el) el.focus(); }"
                )
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            page.keyboard.insert_text(group_name)
            page.wait_for_timeout(1400 + attempt * 500)
            marked = page.evaluate(MARK_GROUP_RESULT_JS, group_name)
            if marked.get("found"):
                page.locator('[data-rivaf-group="1"]').first.click(timeout=8000)
                break
            if attempt == 2:
                raise AutomationError(
                    f"WhatsApp group '{group_name}' was not found in the search results. "
                    "Check [whatsapp].group_name in config.toml and make sure the browser is logged in.",
                    detail={"hint": str(marked.get("hint", ""))},
                )
        else:
            page.wait_for_timeout(1000)
            if attempt == 2:
                raise AutomationError("Could not find the WhatsApp search box. The WhatsApp Web layout may have changed.")

    for _ in range(24):
        opened = page.evaluate(GROUP_OPEN_JS, group_name)
        if opened.get("open"):
            page.wait_for_timeout(800)
            return
        page.wait_for_timeout(500)
    raise AutomationError(
        f"Clicked the WhatsApp search result, but the chat header did not show '{group_name}'.",
        detail=page.evaluate(GROUP_OPEN_JS, group_name),
    )


def _whatsapp_match(settings: Settings) -> str:
    from urllib.parse import urlparse

    return urlparse(settings.whatsapp.url).netloc or "whatsapp.com"


def fetch_recent_group_messages(session: Any, settings: Settings) -> list[dict[str, Any]]:
    group_name = settings.whatsapp.group_name
    page = session.page_for("whatsapp", settings.whatsapp.url, _whatsapp_match(settings))
    if _whatsapp_match(settings) not in str(page.url):
        page.goto(settings.whatsapp.url, wait_until="domcontentloaded", timeout=60000)

    _wait_for_whatsapp(page)
    _open_group(page, group_name)
    page.evaluate(SCROLL_TO_BOTTOM_JS)
    page.wait_for_timeout(900)
    page.evaluate(SCROLL_TO_BOTTOM_JS)
    page.wait_for_timeout(500)

    extracted = page.evaluate(EXTRACT_MESSAGES_JS)
    if extracted.get("error"):
        raise AutomationError(
            "Could not read messages from the open WhatsApp chat. Try opening the group manually in the tool's browser and fetch again."
        )
    messages = list(extracted.get("messages") or [])
    messages_unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for message in reversed(messages):
        key = str(message.get("wa_message_id", ""))
        text = str(message.get("text", "")).strip()
        if not key or not text or key in seen:
            continue
        seen.add(key)
        messages_unique.append(
            {
                "wa_message_id": key,
                "raw_text": text,
                "sender": str(message.get("sender", "") or ""),
                "sent_at": str(message.get("sent_at", "") or ""),
                "has_media": bool(message.get("has_media")),
            }
        )
        if len(messages_unique) >= settings.whatsapp.recent_limit:
            break
    return messages_unique


def is_likely_order(text: str, keywords: tuple[str, ...] = ("السعر", "الشحن", "التوتال", "الاجمالي", "الإجمالي", "العنوان", "تم الحجز")) -> bool:
    normalized = normalize_arabic(normalize_digits(text or ""))
    hits = sum(1 for keyword in keywords if normalize_arabic(keyword) in normalized)
    has_phone = bool(normalize_digits(text or "").replace(" ", "").find("01") >= 0 and len(normalize_digits(text or "")) >= 20)
    return hits >= 2 or (has_phone and hits >= 1)
