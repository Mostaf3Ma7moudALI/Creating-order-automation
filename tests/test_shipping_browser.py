from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.browser import BrowserSession
from app.config import Settings
from app.errors import FormAutomationError
from app.parser import parse_order_message
from app.shipping import (
    _classify_result,
    _extract_reference,
    fill_shipping,
    inspect_shipping_page,
)

from conftest import SAMPLE_MESSAGE


MOCK_FORM = """<!doctype html>
<html lang="ar" dir="rtl">
<head><meta charset="utf-8"><title>إضافة شحنة</title></head>
<body>
<h1>إضافة شحنة جديدة</h1>
<form id="add-form">
  <table>
    <tr><td><label for="sender_branch">اسم الراسل الفرعي</label></td><td><input id="sender_branch" name="sender_branch"></td></tr>
    <tr><td><label for="customer_name">الاسم</label></td><td><input id="customer_name" name="customer_name" required></td></tr>
    <tr><td><label for="phone1">موبايل 1</label></td><td><input id="phone1" name="phone1" required></td></tr>
    <tr><td><label for="phone2">موبايل 2</label></td><td><input id="phone2" name="phone2"></td></tr>
    <tr><td><label for="region">المنطقة</label></td><td>
      <select id="region" name="region" required>
        <option value="">-- اختر --</option>
        <option value="1">القاهرة - مدينة نصر</option>
        <option value="2">القاهرة - حلوان</option>
        <option value="3">الجيزة - الدقي</option>
        <option value="4">القليوبية - بنها</option>
        <option value="5">القليوبية - القناطر</option>
      </select></td></tr>
    <tr><td><label for="address">العنوان</label></td><td><textarea id="address" name="address" required></textarea></td></tr>
    <tr><td><label for="service_type">نوع الخدمة</label></td><td>
      <select id="service_type" name="service_type" required>
        <option value="">اختر</option>
        <option value="1">تسليم و تحصيل</option>
        <option value="2">استلام فقط</option>
      </select></td></tr>
    <tr><td><label for="cod_amount">مبلغ التحصيل</label></td><td><input id="cod_amount" name="cod_amount" type="number" step="0.01" required></td></tr>
    <tr><td><label for="shipping_cost">تكلفة الشحن</label></td><td><input id="shipping_cost" name="shipping_cost" type="number" step="0.01"></td></tr>
    <tr><td><label for="product_name">اسم المنتج</label></td><td><input id="product_name" name="product_name"></td></tr>
    <tr><td><label for="description">الوصف</label></td><td><input id="description" name="description"></td></tr>
    <tr><td><label for="notes">الملاحظات</label></td><td><textarea id="notes" name="notes"></textarea></td></tr>
    <tr><td><label for="weight">الوزن</label></td><td><input id="weight" name="weight"></td></tr>
    <tr><td><label for="size">الحجم</label></td><td><input id="size" name="size"></td></tr>
    <tr><td><label for="quantity">العدد</label></td><td><input id="quantity" name="quantity"></td></tr>
    <tr><td><label for="print_label">طباعة بوليصة</label></td><td><input id="print_label" name="print_label" type="checkbox"></td></tr>
    <tr><td><label for="order_ref">رقم الطلب</label></td><td><input id="order_ref" name="order_ref"></td></tr>
  </table>
  <button type="submit" id="submit-btn">إضافة</button>
  <button type="button" id="search-btn">بحث</button>
  <div id="feedback"></div>
</form>
<script>
  document.getElementById('add-form').addEventListener('submit', function (event) {
    event.preventDefault();
    var name = document.getElementById('customer_name').value.trim();
    var feedback = document.getElementById('feedback');
    feedback.className = '';
    feedback.textContent = '';
    if (name === 'FAIL') {
      feedback.className = 'alert alert-danger';
      feedback.textContent = 'خطأ: البيانات غير صحيحة';
      return;
    }
    if (name === 'QUIET') { return; }
    if (name === 'CONFIRM' && !window.confirm('هل تريد إضافة الشحنة؟')) { return; }
    var ref = document.getElementById('order_ref').value || '98765';
    feedback.className = 'alert alert-success';
    feedback.textContent = 'تم إضافة الشحنة بنجاح - رقم البوليصة: ' + ref;
  });
</script>
</body>
</html>
"""


@pytest.fixture
def mock_site():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/admin-area/shippings.php") and "action=add" in self.path:
                body = MOCK_FORM.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def site_settings(settings: Settings, mock_site: str) -> Settings:
    settings.shipping.add_url = f"{mock_site}/admin-area/shippings.php?action=add"
    return settings


@pytest.fixture
def browser_session(site_settings: Settings):
    session = BrowserSession(site_settings)
    session.launch(headless=True)
    try:
        yield session
    finally:
        session.close()


def _draft() -> dict:
    draft = parse_order_message(SAMPLE_MESSAGE).draft
    data = draft.model_dump()
    data["service_type"] = "تسليم و تحصيل"
    return data


def test_classify_result_rules():
    add = "https://mega-technology.info/admin-area/shippings.php?action=add"
    assert (
        _classify_result(
            {"url": add, "messages": [{"text": "تم إضافة الشحنة بنجاح", "level": "success"}]},
            [],
            add,
            add,
        )[0]
        == "success"
    )
    assert (
        _classify_result(
            {"url": add, "messages": [{"text": "خطأ في البيانات", "level": "error"}]},
            [],
            add,
            add,
        )[0]
        == "error"
    )
    assert (
        _classify_result(
            {"url": add, "messages": [{"text": "خطأ: الاسم مطلوب", "level": "neutral"}]},
            [],
            add,
            add,
        )[0]
        == "error"
    )
    # A static generic hint must not turn into a false error on a neutral element.
    assert (
        _classify_result(
            {"url": add, "messages": [{"text": "من فضلك ادخل الاسم", "level": "neutral"}]},
            [],
            add,
            add,
        )[0]
        == "uncertain"
    )
    assert _classify_result({"url": add, "messages": [], "invalid": ["customer_name"]}, [], add, add)[0] == "error"
    assert _classify_result({"url": "https://example.test/shippings.php", "messages": []}, [], add, add)[0] == "success"
    assert _classify_result({"url": "https://example.test/login.php", "messages": []}, [], add, add)[0] == "error"
    dialogs = [{"type": "alert", "message": "تم إضافة الشحنة بنجاح - رقم البوليصة: 12345"}]
    assert _classify_result({"url": add, "messages": []}, dialogs, add, add)[0] == "success"
    assert _extract_reference({"url": add, "messages": []}, dialogs) == ("12345", "12345")
    assert _extract_reference({"url": add + "&shipment_id=77", "messages": []}, [])[0] == "77"


@pytest.mark.browser
def test_inspect_mock_form(browser_session, site_settings):
    discovery = inspect_shipping_page(browser_session, site_settings)
    assert discovery["region_options"] == [
        "القاهرة - مدينة نصر",
        "القاهرة - حلوان",
        "الجيزة - الدقي",
        "القليوبية - بنها",
        "القليوبية - القناطر",
    ]
    matches = discovery["matches"]
    expected_keys = {
        "sender_branch",
        "customer_name",
        "phone1",
        "phone2",
        "region",
        "address",
        "service_type",
        "cod_amount",
        "shipping_cost",
        "product_name",
        "description",
        "notes",
        "weight",
        "size",
        "quantity",
        "order_ref",
        "print_label",
    }
    assert expected_keys.issubset(matches.keys())
    assert discovery["match_errors"] == {}
    assert discovery["submit_button"]["text"] == "إضافة"
    assert discovery["submit_button"]["forced"] is False
    assert matches["customer_name"]["label"] == "الاسم"
    assert matches["region"]["label"] == "المنطقة"


@pytest.mark.browser
def test_configured_selector_overrides_discovery(browser_session, site_settings):
    site_settings.shipping.selectors = {"customer_name": "#customer_name", "region": "#region"}
    discovery = inspect_shipping_page(browser_session, site_settings)
    assert discovery["matches"]["customer_name"]["forced"] is True
    assert discovery["matches"]["region"]["forced"] is True
    assert discovery["selector_errors"] == {}


@pytest.mark.browser
def test_fill_only_mock_form(browser_session, site_settings):
    draft = _draft()
    result = fill_shipping(browser_session, site_settings, draft, submit=False, order_id=1)
    assert result["ok"] is True
    assert result["mode"] == "fill_only"
    assert result["region_option"] == "القليوبية - بنها"
    assert result["filled"]["customer_name"] == "حسناء"
    assert result["filled"]["print_label"] == "no"
    assert result["screenshot_path"] and Path(result["screenshot_path"]).exists()

    page = browser_session.existing_page(str(site_settings.shipping.add_url.split("/")[2]))
    assert page is not None
    assert page.locator("#customer_name").input_value() == "حسناء"
    assert page.locator("#phone1").input_value() == "01100843206"
    assert page.locator("#phone2").input_value() == "01151533969"
    assert page.locator("#region").input_value() == "4"
    assert page.locator("#address").input_value() == "منية السباع عند جامع ابو جمعه\nاللي في منية السباع"
    assert page.locator("#cod_amount").input_value() == "825"
    assert page.locator("#shipping_cost").input_value() == "75"
    assert page.locator("#description").input_value() == "بنى"
    assert page.locator("#service_type").input_value() == "1"
    assert page.locator("#print_label").is_checked() is False
    assert page.locator("#feedback").inner_text().strip() == ""


@pytest.mark.browser
def test_sender_defaults_and_print_label(browser_session, site_settings):
    site_settings.shipping.sender_branch = "فرع بنها"
    draft = _draft()
    draft["print_label"] = True
    result = fill_shipping(browser_session, site_settings, draft, submit=False)
    assert result["ok"] is True
    assert result["filled"]["sender_branch"] == "فرع بنها"
    assert result["filled"]["print_label"] == "yes"
    page = browser_session.existing_page(str(site_settings.shipping.add_url.split("/")[2]))
    assert page is not None
    assert page.locator("#sender_branch").input_value() == "فرع بنها"
    assert page.locator("#print_label").is_checked() is True


@pytest.mark.browser
def test_submit_success_mock_form(browser_session, site_settings):
    draft = _draft()
    draft["order_ref"] = "A-55"
    result = fill_shipping(browser_session, site_settings, draft, submit=True, order_id=5)
    assert result["ok"] is True
    assert result["kind"] == "success"
    assert result["reference"] == "A-55"
    assert result["shipment_id"] == "A-55"
    assert "تم إضافة الشحنة بنجاح" in result["message"]
    assert result["screenshot_path"] and Path(result["screenshot_path"]).exists()


@pytest.mark.browser
def test_submit_accepts_confirmation_dialog(browser_session, site_settings):
    draft = _draft()
    draft["customer_name"] = "CONFIRM"
    result = fill_shipping(browser_session, site_settings, draft, submit=True, order_id=7)
    assert result["ok"] is True
    assert result["kind"] == "success"
    assert result["dialogs"] and "هل تريد" in result["dialogs"][0]["message"]


@pytest.mark.browser
def test_submit_site_error_mock_form(browser_session, site_settings):
    draft = _draft()
    draft["customer_name"] = "FAIL"
    result = fill_shipping(browser_session, site_settings, draft, submit=True, order_id=6)
    assert result["ok"] is False
    assert result["kind"] == "error"
    assert result["code"] == "site_error"
    assert "خطأ" in result["message"]
    assert result["screenshot_path"] and Path(result["screenshot_path"]).exists()


@pytest.mark.browser
def test_region_failure_raises_form_error(browser_session, site_settings):
    draft = _draft()
    draft["region_raw"] = "محافظة أسوان"
    draft["region_option"] = ""
    with pytest.raises(FormAutomationError) as no_match:
        fill_shipping(browser_session, site_settings, draft, submit=False)
    assert "region" in no_match.value.message.lower()

    draft["region_option"] = "منطقة غير موجودة"
    with pytest.raises(FormAutomationError):
        fill_shipping(browser_session, site_settings, draft, submit=False)


@pytest.mark.browser
def test_service_option_missing_raises(browser_session, site_settings):
    draft = _draft()
    draft["service_type"] = "خدمة غير موجودة"
    with pytest.raises(FormAutomationError) as excinfo:
        fill_shipping(browser_session, site_settings, draft, submit=False)
    assert "service_type" in excinfo.value.message
