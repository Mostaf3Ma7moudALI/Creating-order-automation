from __future__ import annotations

import pytest

from app.whatsapp import (
    EXTRACT_MESSAGES_JS,
    GROUP_OPEN_JS,
    MARK_GROUP_RESULT_JS,
    SCROLL_TO_BOTTOM_JS,
    WHATSAPP_STATE_JS,
    is_likely_order,
)

from conftest import SAMPLE_MESSAGE


WHATSAPP_DOM = """
<!doctype html>
<html><head><meta charset="utf-8"><style>
#app { display: flex; width: 1200px; height: 800px; }
#pane-side { width: 360px; height: 800px; overflow: auto; }
#main { flex: 1; height: 800px; display: flex; flex-direction: column; }
#scroller { flex: 1; overflow-y: auto; height: 600px; }
.bubble { height: 120px; }
</style></head>
<body>
<div id="app">
  <div id="pane-side">
    <div role="listitem" id="group-row"><span title="اوردرات رفاق 2026">اوردرات رفاق 2026</span></div>
    <div role="listitem" id="other-row"><span title="مجموعة تانية">مجموعة تانية</span></div>
  </div>
  <div id="main">
    <header><span title="اوردرات رفاق 2026">اوردرات رفاق 2026</span></header>
    <div data-testid="conversation-panel-messages" id="scroller">
      <div class="message-in" data-id="true_1@c.us_AAA">
        <div class="copyable-text" data-pre-plain-text="[15:04, 20/12/2026] منية السباع: ">
          <div data-testid="quoted-message"><span class="selectable-text">الرسالة المقتبسة</span></div>
          <span class="selectable-text copyable-text" data-testid="msg-text">__SAMPLE__</span>
          <div data-testid="msg-meta">15:04</div>
        </div>
      </div>
      <div class="message-out" data-id="true_2@c.us_BBB">
        <div class="copyable-text" data-pre-plain-text="[15:05, 20/12/2026] أنت: ">
          <span class="selectable-text" data-testid="msg-text">تم</span>
        </div>
      </div>
      <div class="message-in" data-id="true_1@c.us_AAA">
        <div class="copyable-text" data-pre-plain-text="[15:04, 20/12/2026] منية السباع: ">
          <span class="selectable-text" data-testid="msg-text">__SAMPLE__</span>
        </div>
      </div>
      <div class="message-in" data-id="true_3@c.us_CCC">
        <div class="copyable-text" data-pre-plain-text="[15:06, 20/12/2026] منية السباع: ">
          <img src="blob:https://web.whatsapp.com/fake-image" alt="صورة">
        </div>
      </div>
      <div class="message-in" data-id="true_4@c.us_DDD">
        <div class="copyable-text" data-pre-plain-text="[15:07, 20/12/2026] منية السباع: ">
          <span class="selectable-text" data-testid="msg-text">السلام عليكم</span>
        </div>
      </div>
    </div>
  </div>
</div>
</body></html>
"""


@pytest.mark.browser
def test_extract_messages_from_synthetic_whatsapp_dom():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_content(WHATSAPP_DOM.replace("__SAMPLE__", SAMPLE_MESSAGE))

        state = page.evaluate(WHATSAPP_STATE_JS)
        assert state["logged_in"] is True
        assert state["qr_visible"] is False

        scrolled = page.evaluate(SCROLL_TO_BOTTOM_JS)
        assert scrolled["scrolled"] is True

        extracted = page.evaluate(EXTRACT_MESSAGES_JS)
        assert "error" not in extracted
        messages = extracted["messages"]
        ids = [message["wa_message_id"] for message in messages]
        assert ids == ["true_1@c.us_AAA", "true_2@c.us_BBB", "true_3@c.us_CCC", "true_4@c.us_DDD"]

        first = messages[0]
        assert first["text"] == SAMPLE_MESSAGE.strip()
        assert "الرسالة المقتبسة" not in first["text"]
        assert first["sender"] == "منية السباع"
        assert first["sent_at"] == "15:04, 20/12/2026"
        assert first["outgoing"] is False
        assert first["has_media"] is False

        second = messages[1]
        assert second["text"] == "تم"
        assert second["sender"] == "أنت"
        assert second["outgoing"] is True

        third = messages[2]
        assert third["has_media"] is True
        assert third["text"] == ""
        # The media-only node has no text but is still captured as a media message.

        group_open = page.evaluate(GROUP_OPEN_JS, "اوردرات رفاق 2026")
        assert group_open["open"] is True
        assert group_open["has_messages_panel"] is True

        marked = page.evaluate(MARK_GROUP_RESULT_JS, "اوردرات رفاق 2026")
        assert marked["found"] is True
        assert page.locator("#group-row").get_attribute("data-rivaf-group") == "1"
        assert page.locator("#other-row").get_attribute("data-rivaf-group") is None

        browser.close()


@pytest.mark.browser
def test_whatsapp_login_state_detects_qr_screen():
    from playwright.sync_api import sync_playwright

    qr_dom = """
    <html><body>
      <div style="width:300px;height:300px">Scan this QR code to log in</div>
      <canvas width="264" height="264" data-testid="qrcode" style="width:264px;height:264px"></canvas>
    </body></html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 800, "height": 600})
        page.set_content(qr_dom)
        state = page.evaluate(WHATSAPP_STATE_JS)
        assert state["logged_in"] is False
        assert state["qr_visible"] is True
        assert state["login_hint"] is True
        browser.close()


def test_is_likely_order_heuristic():
    assert is_likely_order(SAMPLE_MESSAGE) is True
    assert is_likely_order("السلام عليكم") is False
    assert is_likely_order("العنوان شارع كذا والتوتال 300 و 01001234567") is True
