from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import (  # noqa: E402
    AppSettings,
    BrowserSettings,
    Settings,
    ShippingSettings,
    WhatsAppSettings,
)
from app.web import create_app  # noqa: E402


SAMPLE_MESSAGE = """حسناء
01100843206
01151533969
محافظة القليوبية بنها
العنوان منية السباع عند جامع ابو جمعه
اللي في منية السباع
بنى
السعر 750
الشحن 75
التوتال 825
تم الحجز نورتنا ❤️"""

SECOND_MESSAGE = """سارة
01100843206
محافظة القليوبية بنها
العنوان شارع الجمهورية بجوار البنك
أزرق
السعر 200
الشحن 50
التوتال 250
تم الحجز نورتنا"""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        app=AppSettings(
            host="127.0.0.1",
            port=8787,
            db_path=str(tmp_path / "data" / "orders.db"),
            artifacts_dir=str(tmp_path / "data" / "artifacts"),
            browser_profile=str(tmp_path / "data" / "browser-profile"),
        ),
        browser=BrowserSettings(headless=True),
        whatsapp=WhatsAppSettings(recent_limit=30),
        shipping=ShippingSettings(service_type="تسليم و تحصيل"),
        regions={},
        root=tmp_path,
    )


class FakeGateway:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.calls: list[tuple[str, Any]] = []
        self.fetch_messages: list[dict[str, Any]] = []
        self.inspect_result: dict[str, Any] = {
            "generated_at": "2026-12-20T12:00:00+00:00",
            "url": settings.shipping.add_url,
            "title": "إضافة شحنة",
            "controls": [{"index": 0}, {"index": 1}],
            "buttons": [{"index": 0}],
            "headings": ["إضافة شحنة"],
            "matches": {"customer_name": {"label": "الاسم"}, "region": {"label": "المنطقة"}},
            "match_errors": {},
            "submit_button": {"index": 0, "text": "إضافة", "forced": False},
            "region_options": ["القليوبية - بنها", "القاهرة - مدينة نصر"],
            "selector_errors": {},
        }
        self.fill_handler: Callable[[dict[str, Any], bool], dict[str, Any]] | None = None
        self._status: dict[str, Any] = {
            "whatsapp_logged_in": True,
            "shipping_logged_in": True,
            "last_error": None,
            "last_checked": None,
            "browser_open": True,
            "browser_busy": False,
            "headless": True,
        }

    def status(self) -> dict[str, Any]:
        return dict(self._status)

    def open_login(self) -> dict[str, Any]:
        self.calls.append(("open_login", None))
        self._status.update(browser_open=True, whatsapp_logged_in=False, shipping_logged_in=False)
        return {"whatsapp_logged_in": False, "shipping_logged_in": False, "shipping_url": "login"}

    def check_sessions(self) -> dict[str, Any]:
        self.calls.append(("check_sessions", None))
        self._status.update(whatsapp_logged_in=True, shipping_logged_in=True)
        return self.status()

    def fetch_recent(self) -> list[dict[str, Any]]:
        self.calls.append(("fetch_recent", None))
        return list(self.fetch_messages)

    def inspect_shipping(self) -> dict[str, Any]:
        self.calls.append(("inspect_shipping", None))
        return dict(self.inspect_result)

    def fill_shipping(
        self,
        draft_data: dict[str, Any],
        *,
        submit: bool,
        order_id: int | None = None,
        prefix: str = "order",
    ) -> dict[str, Any]:
        self.calls.append(
            ("fill_shipping", {"draft": draft_data, "submit": submit, "order_id": order_id, "prefix": prefix})
        )
        if self.fill_handler is not None:
            return self.fill_handler(draft_data, submit)
        if submit:
            return {
                "ok": True,
                "mode": "create",
                "kind": "success",
                "message": "تم إضافة الشحنة بنجاح",
                "reference": "RIV-1001",
                "shipment_id": "RIV-1001",
                "region_option": "القليوبية - بنها",
                "filled": {"customer_name": draft_data.get("customer_name", "")},
                "url": self.settings.shipping.add_url,
                "dialogs": [],
                "messages": [{"text": "تم إضافة الشحنة بنجاح", "level": "success"}],
                "screenshot_path": None,
                "warnings": [],
            }
        return {
            "ok": True,
            "mode": "fill_only",
            "filled": {"customer_name": draft_data.get("customer_name", "")},
            "region_option": "القليوبية - بنها",
            "warnings": [],
            "url": self.settings.shipping.add_url,
            "screenshot_path": None,
        }


@pytest.fixture
def fake_gateway(settings: Settings) -> FakeGateway:
    return FakeGateway(settings)


@pytest.fixture
def client(settings: Settings, fake_gateway: FakeGateway):
    app = create_app(settings=settings, gateway=fake_gateway)
    with TestClient(app) as test_client:
        test_client.fake_gateway = fake_gateway  # type: ignore[attr-defined]
        test_client.settings = settings  # type: ignore[attr-defined]
        yield test_client
