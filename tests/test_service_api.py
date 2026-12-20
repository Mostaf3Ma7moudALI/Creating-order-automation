from __future__ import annotations

from conftest import SAMPLE_MESSAGE, SECOND_MESSAGE
from app.db import Database


def _paste(client, text: str = SAMPLE_MESSAGE) -> dict:
    response = client.post("/api/messages/paste", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()["order"]


def test_index_static_and_bootstrap(client):
    index = client.get("/")
    assert index.status_code == 200
    assert '<html lang="en" dir="ltr">' in index.text
    assert "Rivaf Order Desk" in index.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "/api/orders/" in script.text
    style = client.get("/static/style.css")
    assert style.status_code == 200

    boot = client.get("/api/bootstrap").json()
    assert boot["config"]["group_name"] == "اوردرات رفاق 2026"
    assert boot["config"]["service_type"] == "تسليم و تحصيل"
    assert boot["config"]["print_label"] is False
    assert boot["orders"] == []
    assert boot["messages"] == []
    assert boot["status"]["region_options"] == []
    assert boot["status"]["form_inspection"] is None


def test_paste_parses_order_and_is_idempotent(client):
    order = _paste(client)
    draft = order["draft"]
    assert order["status"] == "draft"
    assert draft["customer_name"] == "حسناء"
    assert draft["phone1"] == "01100843206"
    assert draft["phone2"] == "01151533969"
    assert draft["region_raw"] == "القليوبية بنها"
    assert draft["address"] == "منية السباع عند جامع ابو جمعه\nاللي في منية السباع"
    assert draft["cod_amount"] == 825
    assert draft["shipping_cost"] == 75
    assert draft["product_price"] == 750
    assert draft["description"] == "بنى"
    assert draft["product_name"] == ""
    assert draft["service_type"] == "تسليم و تحصيل"
    assert draft["print_label"] is False
    assert order["validation_errors"] == []
    assert order["can_fill"] is True
    assert order["can_submit"] is True
    assert order["message"]["source"] == "paste"

    again = _paste(client)
    assert again["id"] == order["id"]
    assert len(client.get("/api/bootstrap").json()["orders"]) == 1
    assert len(client.get("/api/bootstrap").json()["messages"]) == 1

    empty = client.post("/api/messages/paste", json={"text": "   "})
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "validation_error"


def test_update_validate_and_fill_only(client, fake_gateway):
    order = _paste(client)
    order_id = order["id"]
    draft = dict(order["draft"])
    draft["region_option"] = "القليوبية - بنها"
    draft["phone1"] = "12345"

    saved = client.put(f"/api/orders/{order_id}", json={"draft": draft})
    assert saved.status_code == 200
    saved_order = saved.json()["order"]
    assert any("Mobile 1 must be" in error for error in saved_order["validation_errors"])
    assert saved_order["can_fill"] is False
    assert saved_order["can_submit"] is False

    blocked = client.post(f"/api/orders/{order_id}/fill", json={"draft": draft})
    assert blocked.status_code == 422
    assert blocked.json()["error"]["code"] == "validation_error"
    assert not any(call[0] == "fill_shipping" for call in fake_gateway.calls)

    draft["phone1"] = "01100843206"
    filled = client.post(f"/api/orders/{order_id}/fill", json={"draft": draft})
    assert filled.status_code == 200, filled.text
    data = filled.json()
    assert data["ok"] is True
    assert data["order"]["dry_run_ok"] is True
    assert data["order"]["status"] == "draft"
    assert data["order"]["last_error"] is None
    assert data["order"]["submissions"][0]["mode"] == "fill_only"
    assert data["order"]["submissions"][0]["ok"] is True
    call = [item for item in fake_gateway.calls if item[0] == "fill_shipping"][-1]
    assert call[1]["submit"] is False
    assert call[1]["draft"]["region_option"] == "القليوبية - بنها"
    assert call[1]["draft"]["cod_amount"] == 825

    bad_payload = client.put(f"/api/orders/{order_id}", json={"draft": {"cod_amount": "abc"}})
    assert bad_payload.status_code == 422
    assert bad_payload.json()["error"]["code"] == "validation_error"


def test_failed_dry_run_is_recorded_and_retryable(client, fake_gateway):
    order = _paste(client)
    order_id = order["id"]
    fake_gateway.fill_handler = lambda draft, submit: {
        "ok": False,
        "mode": "fill_only",
        "code": "form_error",
        "message": "Could not find the site field for 'region'.",
        "screenshot_path": None,
    }
    failed = client.post(f"/api/orders/{order_id}/fill", json={"draft": order["draft"]})
    assert failed.status_code == 200
    data = failed.json()
    assert data["ok"] is False
    assert data["order"]["status"] == "draft"
    assert data["order"]["dry_run_ok"] is False
    assert data["order"]["last_error"].startswith("Could not find")
    assert data["order"]["submissions"][0]["ok"] is False
    assert data["order"]["can_fill"] is True

    fake_gateway.fill_handler = None
    retried = client.post(f"/api/orders/{order_id}/fill", json={"draft": order["draft"]})
    assert retried.json()["ok"] is True
    assert retried.json()["order"]["dry_run_ok"] is True
    assert retried.json()["order"]["last_error"] is None
    assert len(retried.json()["order"]["submissions"]) == 2


def test_submit_success_locks_order(client, fake_gateway):
    order = _paste(client)
    order_id = order["id"]
    submitted = client.post(
        f"/api/orders/{order_id}/submit", json={"draft": order["draft"], "confirm_duplicate": False}
    )
    assert submitted.status_code == 200, submitted.text
    data = submitted.json()
    assert data["ok"] is True
    assert data["order"]["status"] == "created"
    assert data["order"]["site_ref"] == "RIV-1001"
    assert data["order"]["site_shipment_id"] == "RIV-1001"
    assert data["order"]["submitted_at"]
    assert data["order"]["can_edit"] is False
    assert data["order"]["submissions"][0]["mode"] == "create"
    assert data["order"]["submissions"][0]["ok"] is True
    assert data["order"]["submissions"][0]["detail"]["reference"] == "RIV-1001"
    assert data["order"]["duplicate_warnings"] == []

    again = client.post(f"/api/orders/{order_id}/submit", json={"draft": order["draft"]})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "conflict"
    assert client.put(f"/api/orders/{order_id}", json={"draft": order["draft"]}).status_code == 409
    assert client.post(f"/api/orders/{order_id}/reject").status_code == 409
    assert client.post(f"/api/orders/{order_id}/fill", json={"draft": order["draft"]}).status_code == 409
    assert len([call for call in fake_gateway.calls if call[0] == "fill_shipping"]) == 1


def test_submit_validation_error_does_not_call_gateway(client, fake_gateway):
    order = _paste(client)
    draft = dict(order["draft"])
    draft["address"] = ""
    blocked = client.post(f"/api/orders/{order['id']}/submit", json={"draft": draft})
    assert blocked.status_code == 422
    error = blocked.json()["error"]
    assert error["code"] == "validation_error"
    assert any("Address" in item for item in error["detail"]["errors"])
    assert not any(call[0] == "fill_shipping" for call in fake_gateway.calls)


def test_duplicate_warning_requires_confirmation(client, fake_gateway):
    first_order = _paste(client, SAMPLE_MESSAGE)
    second_order = _paste(client, SECOND_MESSAGE)
    assert first_order["id"] != second_order["id"]
    created = client.post(
        f"/api/orders/{first_order['id']}/submit", json={"draft": first_order["draft"]}
    )
    assert created.status_code == 200 and created.json()["ok"] is True

    detail = client.get(f"/api/orders/{second_order['id']}").json()["order"]
    assert detail["duplicate_warnings"]
    assert any("same mobile" in warning for warning in detail["duplicate_warnings"])

    blocked = client.post(
        f"/api/orders/{second_order['id']}/submit", json={"draft": second_order["draft"]}
    )
    assert blocked.status_code == 409
    error = blocked.json()["error"]
    assert error["code"] == "duplicate_warning"
    assert error["detail"]["warnings"]
    assert error["detail"]["order"]["id"] == second_order["id"]
    assert client.get(f"/api/orders/{second_order['id']}").json()["order"]["status"] == "draft"
    assert len([call for call in fake_gateway.calls if call[0] == "fill_shipping"]) == 1

    confirmed = client.post(
        f"/api/orders/{second_order['id']}/submit",
        json={"draft": second_order["draft"], "confirm_duplicate": True},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["ok"] is True
    assert confirmed.json()["order"]["status"] == "created"
    assert len([call for call in fake_gateway.calls if call[0] == "fill_shipping"]) == 2


def test_failed_create_requires_confirmation_on_retry(client, fake_gateway):
    order = _paste(client)
    order_id = order["id"]
    fake_gateway.fill_handler = lambda draft, submit: {
        "ok": False,
        "mode": "create",
        "code": "site_error",
        "message": "خطأ: البيانات غير صحيحة",
        "screenshot_path": None,
    }
    failed = client.post(f"/api/orders/{order_id}/submit", json={"draft": order["draft"]})
    assert failed.status_code == 200
    data = failed.json()
    assert data["ok"] is False
    assert data["order"]["status"] == "failed"
    assert data["order"]["last_error"] == "خطأ: البيانات غير صحيحة"
    assert data["order"]["submissions"][0]["ok"] is False
    assert data["order"]["can_edit"] is True

    fake_gateway.fill_handler = None
    blocked = client.post(f"/api/orders/{order_id}/submit", json={"draft": order["draft"]})
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "duplicate_warning"
    assert any(
        "already has a create-shipment attempt" in warning
        for warning in blocked.json()["error"]["detail"]["warnings"]
    )

    retry = client.post(
        f"/api/orders/{order_id}/submit",
        json={"draft": order["draft"], "confirm_duplicate": True},
    )
    assert retry.status_code == 200
    assert retry.json()["ok"] is True
    assert retry.json()["order"]["status"] == "created"
    assert len(retry.json()["order"]["submissions"]) == 2


def test_unexpected_create_error_is_marked_uncertain(client, fake_gateway):
    order = _paste(client)
    order_id = order["id"]

    def boom(draft, submit):
        raise RuntimeError("worker crashed mid submit")

    fake_gateway.fill_handler = boom
    failed = client.post(f"/api/orders/{order_id}/submit", json={"draft": order["draft"]})
    assert failed.status_code == 200
    data = failed.json()
    assert data["ok"] is False
    assert data["order"]["status"] == "failed"
    assert "Verify the shipment on the shipping site before retrying" in data["order"]["last_error"]
    assert data["result"]["code"] == "uncertain"


def test_reject_is_read_only(client):
    order = _paste(client)
    order_id = order["id"]
    rejected = client.post(f"/api/orders/{order_id}/reject")
    assert rejected.status_code == 200
    assert rejected.json()["order"]["status"] == "rejected"
    assert rejected.json()["order"]["can_edit"] is False
    assert rejected.json()["order"]["can_submit"] is False

    again = client.post(f"/api/orders/{order_id}/reject")
    assert again.status_code == 200
    assert again.json()["order"]["status"] == "rejected"
    assert client.put(f"/api/orders/{order_id}", json={"draft": order["draft"]}).status_code == 409
    assert client.post(f"/api/orders/{order_id}/fill", json={"draft": order["draft"]}).status_code == 409
    assert client.post(f"/api/orders/{order_id}/submit", json={"draft": order["draft"]}).status_code == 409
    assert client.post("/api/orders/9999/reject").status_code == 404
    assert client.get("/api/orders/9999").status_code == 404


def test_fetch_and_parse_messages(client, fake_gateway):
    fake_gateway.fetch_messages = [
        {
            "wa_message_id": "wa-2",
            "raw_text": SECOND_MESSAGE,
            "sender": "منية السباع",
            "sent_at": "15:05",
            "has_media": False,
        },
        {
            "wa_message_id": "wa-1",
            "raw_text": "السلام عليكم",
            "sender": "منية السباع",
            "sent_at": "15:00",
            "has_media": True,
        },
    ]
    fetched = client.post("/api/whatsapp/fetch")
    assert fetched.status_code == 200, fetched.text
    messages = fetched.json()["messages"]
    assert [message["wa_message_id"] for message in messages] == ["wa-2", "wa-1"]
    assert messages[0]["likely_order"] is True
    assert messages[1]["likely_order"] is False
    assert messages[1]["has_media"] is True
    assert fetched.json()["status"]["whatsapp_logged_in"] is True

    wa2 = next(message for message in messages if message["wa_message_id"] == "wa-2")
    parsed = client.post(f"/api/messages/{wa2['id']}/parse")
    assert parsed.status_code == 200, parsed.text
    order = parsed.json()["order"]
    assert order["draft"]["customer_name"] == "سارة"
    assert order["message"]["wa_message_id"] == "wa-2"
    assert len(parsed.json()["orders"]) == 1

    again = client.post(f"/api/messages/{wa2['id']}/parse")
    assert again.json()["order"]["id"] == order["id"]
    assert len(again.json()["orders"]) == 1

    boot = client.get("/api/bootstrap").json()
    linked = next(message for message in boot["messages"] if message["wa_message_id"] == "wa-2")
    assert linked["order_id"] == order["id"]
    assert linked["order_status"] == "draft"
    assert client.post("/api/messages/9999/parse").status_code == 404


def test_session_and_inspect_endpoints(client, fake_gateway):
    opened = client.post("/api/session/open")
    assert opened.status_code == 200
    assert opened.json()["status"]["whatsapp_logged_in"] is False
    assert opened.json()["status"]["shipping_logged_in"] is False

    checked = client.post("/api/session/check")
    assert checked.status_code == 200
    assert checked.json()["status"]["whatsapp_logged_in"] is True
    assert checked.json()["status"]["shipping_logged_in"] is True

    order = _paste(client)
    assert order["draft"]["region_option"] == ""
    inspected = client.post("/api/shipping/inspect")
    assert inspected.status_code == 200, inspected.text
    inspection = inspected.json()["inspection"]
    assert inspection["region_options_count"] == 2
    assert inspection["controls_count"] == 2
    assert inspection["region_options"] == ["القليوبية - بنها", "القاهرة - مدينة نصر"]

    artifact = client.settings.artifacts_path / "form-discovery-latest.json"
    assert artifact.exists()
    assert "region_options" in artifact.read_text(encoding="utf-8")

    updated = client.get(f"/api/orders/{order['id']}").json()["order"]
    assert updated["draft"]["region_option"] == "القليوبية - بنها"

    status = client.get("/api/status").json()["status"]
    assert status["region_options"] == ["القليوبية - بنها", "القاهرة - مدينة نصر"]
    assert status["form_inspection"]["controls_count"] == 2


def test_configured_region_alias_prefills_on_paste(client):
    client.settings.regions["محافظة القليوبية بنها"] = "القليوبية - بنها"
    order = _paste(client)
    assert order["draft"]["region_option"] == "القليوبية - بنها"
    assert not any("Region is not mapped" in warning for warning in order["warnings"])


def test_artifact_endpoint_blocks_traversal(client):
    artifacts = client.settings.artifacts_path
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "shot.png").write_bytes(b"fakepng")
    (client.settings.root / "secret.txt").write_text("secret", encoding="utf-8")

    ok = client.get("/api/artifacts/shot.png")
    assert ok.status_code == 200
    assert ok.content == b"fakepng"
    assert client.get("/api/artifacts/..%2Fsecret.txt").status_code == 404
    assert client.get("/api/artifacts/missing.png").status_code == 404


def test_interrupted_submission_recovered_on_startup(settings):
    db = Database(settings.db_file)
    message = db.upsert_message(
        wa_message_id="m1",
        group_name="g",
        sender="s",
        sent_at="t",
        raw_text=SAMPLE_MESSAGE,
    )
    order = db.create_order(
        message_id=message["id"],
        source_text=SAMPLE_MESSAGE,
        draft={"customer_name": "حسناء"},
        issues=[],
        warnings=[],
        confidence=0.9,
        confidence_label="high",
    )
    assert db.begin_submission(order["id"]) is True
    assert db.begin_submission(order["id"]) is False
    submission_id = db.start_submission(order["id"], "create")

    recovered = Database(settings.db_file)
    row = recovered.get_order(order["id"])
    assert row["status"] == "failed"
    assert "interrupted" in row["last_error"].lower()
    submission = recovered.get_submission(submission_id)
    assert submission["finished_at"] is not None
    assert submission["ok"] == 0
    assert "Interrupted" in submission["message"]
    assert recovered.begin_submission(order["id"]) is True
