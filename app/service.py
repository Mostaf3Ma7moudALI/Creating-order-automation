from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import ValidationError as PydanticValidationError

from .config import Settings
from .db import Database, utcnow
from .errors import (
    AppError,
    ConflictError,
    DuplicateWarningError,
    NotFoundError,
    ValidationError,
)
from .models import Draft, find_mobile_numbers, normalize_phone, validate_draft
from .parser import parse_order_message
from .regions import normalize_arabic, normalize_digits, resolve_region_option

logger = logging.getLogger(__name__)


ORDER_LIKELY_KEYWORDS = ("السعر", "الشحن", "التوتال", "الاجمالي", "الإجمالي", "العنوان", "تم الحجز")
EDITABLE_STATUSES = {"draft", "needs_review", "failed"}


def _clean_pasted_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _pydantic_errors(exc: PydanticValidationError) -> list[str]:
    errors: list[str] = []
    for item in exc.errors():
        location = ".".join(str(part) for part in item.get("loc", ()))
        message = str(item.get("msg", "Invalid value"))
        errors.append(f"{location}: {message}" if location else message)
    return errors or ["Invalid draft data."]


class OrderService:
    def __init__(self, settings: Settings, db: Database, gateway: Any):
        self.settings = settings
        self.db = db
        self.gateway = gateway

    # ------------------------------------------------------------ serialization

    def _draft(self, row: dict[str, Any]) -> Draft:
        raw = json.loads(row["draft_json"])
        return Draft.model_validate(raw)

    def _apply_defaults(self, draft: Draft) -> Draft:
        data = draft.model_dump()
        shipping = self.settings.shipping
        if not data.get("service_type"):
            data["service_type"] = shipping.service_type
        if not data.get("product_name"):
            data["product_name"] = shipping.default_product_name
        if not data.get("description"):
            data["description"] = shipping.default_description
        if not data.get("notes"):
            data["notes"] = shipping.default_notes
        data["print_label"] = bool(data.get("print_label") or shipping.print_label)
        return Draft.model_validate(data)

    def _prefill_region_option(self, draft: Draft) -> Draft:
        if draft.region_option.strip() or not draft.region_raw.strip():
            return draft
        options = self.db.get_state("region_options", []) or []
        if not options:
            return draft
        resolution = resolve_region_option(
            draft.region_raw,
            options=[str(item) for item in options],
            aliases=self.settings.regions,
        )
        if resolution.ok and resolution.option:
            return Draft.model_validate({**draft.model_dump(), "region_option": resolution.option})
        return draft

    def _suggest_regions_for_open_orders(self, options: list[str]) -> None:
        if not options:
            return
        for item in self.db.list_orders(limit=200):
            if item["status"] not in EDITABLE_STATUSES:
                continue
            row = self.db.get_order(int(item["id"]))
            if row is None:
                continue
            draft = self._draft(row)
            if draft.region_option.strip() or not draft.region_raw.strip():
                continue
            resolution = resolve_region_option(
                draft.region_raw, options=options, aliases=self.settings.regions
            )
            if resolution.ok and resolution.option:
                updated = Draft.model_validate(
                    {**draft.model_dump(), "region_option": resolution.option}
                )
                self.db.update_order(
                    int(row["id"]),
                    draft_json=json.dumps(updated.model_dump(), ensure_ascii=False),
                )

    def _submission_view(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            detail = json.loads(row.get("detail_json") or "{}")
        except json.JSONDecodeError:
            detail = {}
        path = row.get("screenshot_path")
        name = Path(path).name if path else None
        return {
            "id": row["id"],
            "order_id": row["order_id"],
            "mode": row["mode"],
            "ok": bool(row["ok"]),
            "message": row["message"],
            "created_at": row["created_at"],
            "finished_at": row.get("finished_at"),
            "screenshot_url": f"/api/artifacts/{quote(name)}" if name else None,
            "detail": detail,
        }

    def _duplicate_warnings(self, row: dict[str, Any], draft: Draft) -> list[str]:
        if row["status"] == "created":
            return []
        warnings: list[str] = []
        try:
            attempts = self.db.count_submissions(int(row["id"]), mode="create")
        except Exception:
            attempts = 0
        if attempts > 0:
            warnings.append(
                "This order already has a create-shipment attempt. The shipment may already exist on the site; "
                "verify it before retrying."
            )
        if draft.phone1:
            since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
            recent = self.db.find_recent_created_same_phone(draft.phone1, int(row["id"]), since)
            for item in recent:
                ref = item.get("site_ref") or item.get("site_shipment_id") or "no site reference"
                warnings.append(
                    f"Order #{item['id']} for the same mobile was already created in the last 24 hours "
                    f"(site reference: {ref}). Check for a duplicate before creating another shipment."
                )
        return warnings

    def get_order_detail(self, order_id: int) -> dict[str, Any]:
        row = self.db.get_order(order_id)
        if row is None:
            raise NotFoundError(f"Order #{order_id} was not found.")
        draft = self._draft(row)
        validation_errors, validation_warnings = validate_draft(draft)
        issues = json.loads(row.get("issues_json") or "[]")
        parser_warnings = json.loads(row.get("warnings_json") or "[]")
        duplicate_warnings = self._duplicate_warnings(row, draft)
        submissions = [self._submission_view(item) for item in self.db.list_submissions(order_id)]
        message = self.db.get_message(int(row["message_id"]))
        can_edit = row["status"] in EDITABLE_STATUSES
        return {
            "id": row["id"],
            "status": row["status"],
            "source_text": row["source_text"],
            "draft": draft.model_dump(),
            "issues": issues,
            "warnings": parser_warnings,
            "confidence": row["confidence"],
            "confidence_label": row["confidence_label"],
            "validation_errors": validation_errors,
            "validation_warnings": validation_warnings,
            "duplicate_warnings": duplicate_warnings,
            "site_ref": row.get("site_ref"),
            "site_shipment_id": row.get("site_shipment_id"),
            "last_error": row.get("last_error"),
            "dry_run_ok": bool(row.get("dry_run_ok")),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "submitted_at": row.get("submitted_at"),
            "can_edit": can_edit,
            "can_fill": can_edit and not validation_errors,
            "can_submit": can_edit and not validation_errors,
            "submissions": submissions,
            "message": {
                "id": message["id"],
                "wa_message_id": message["wa_message_id"],
                "sender": message["sender"],
                "sent_at": message["sent_at"],
                "has_media": bool(message["has_media"]),
                "source": message["source"],
                "group_name": message["group_name"],
            }
            if message
            else None,
        }

    def list_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.list_orders(limit=limit)

    def list_messages(self, limit: int = 30) -> list[dict[str, Any]]:
        messages = self.db.list_messages(limit=limit)
        for message in messages:
            message["likely_order"] = self._is_likely_order(message["raw_text"])
            message["has_media"] = bool(message.get("has_media"))
        return messages

    @staticmethod
    def _is_likely_order(text: str) -> bool:
        normalized = normalize_arabic(normalize_digits(text or ""))
        hits = 0
        for keyword in ORDER_LIKELY_KEYWORDS:
            if normalize_arabic(keyword) in normalized:
                hits += 1
        has_mobile = bool(find_mobile_numbers(text or ""))
        return hits >= 2 or (has_mobile and hits >= 1)

    def status(self) -> dict[str, Any]:
        data = self.gateway.status()
        data["region_options"] = self.db.get_state("region_options", [])
        data["form_inspection"] = self.db.get_state("form_inspection", None)
        return data

    def bootstrap(self) -> dict[str, Any]:
        shipping = self.settings.shipping
        return {
            "config": {
                "group_name": self.settings.whatsapp.group_name,
                "add_url": shipping.add_url,
                "service_type": shipping.service_type,
                "print_label": shipping.print_label,
                "sender_branch": shipping.sender_branch,
                "region_aliases": len(self.settings.regions),
                "recent_limit": self.settings.whatsapp.recent_limit,
                "headless": self.settings.browser.headless,
            },
            "status": self.status(),
            "orders": self.list_orders(),
            "messages": self.list_messages(),
        }

    # -------------------------------------------------------------- browser ops

    def open_login(self) -> dict[str, Any]:
        try:
            return self.gateway.open_login()
        except AppError as exc:
            exc.detail.setdefault("status", self.status())
            raise

    def check_sessions(self) -> dict[str, Any]:
        self.gateway.check_sessions()
        return self.status()

    def fetch_messages(self) -> list[dict[str, Any]]:
        fetched = self.gateway.fetch_recent()
        limit = self.settings.whatsapp.recent_limit
        for item in reversed(fetched):  # store oldest first so newer messages have higher IDs
            raw_text = _clean_pasted_text(str(item.get("raw_text", "")))
            if not raw_text:
                continue
            self.db.upsert_message(
                wa_message_id=str(item["wa_message_id"]),
                group_name=self.settings.whatsapp.group_name,
                sender=str(item.get("sender", "") or ""),
                sent_at=str(item.get("sent_at", "") or ""),
                raw_text=raw_text,
                has_media=bool(item.get("has_media")),
                source="whatsapp",
            )
        return self.list_messages(limit=max(limit, 30))

    def inspect_shipping(self) -> dict[str, Any]:
        discovery = self.gateway.inspect_shipping()
        options = list(discovery.get("region_options") or [])
        artifact_dir = self.settings.artifacts_path
        artifact_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        artifact_path = artifact_dir / f"form-discovery-{stamp}.json"
        artifact_path.write_text(json.dumps(discovery, ensure_ascii=False, indent=2), encoding="utf-8")
        (artifact_dir / "form-discovery-latest.json").write_text(
            json.dumps(discovery, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        summary = {
            "at": discovery.get("generated_at") or utcnow(),
            "url": discovery.get("url", ""),
            "title": discovery.get("title", ""),
            "controls_count": len(discovery.get("controls") or []),
            "buttons_count": len(discovery.get("buttons") or []),
            "matches": discovery.get("matches") or {},
            "match_errors": discovery.get("match_errors") or {},
            "submit_button": discovery.get("submit_button"),
            "region_options_count": len(options),
            "region_options": options,
            "headings": discovery.get("headings") or [],
            "artifact_path": str(artifact_path),
            "selector_errors": discovery.get("selector_errors") or {},
        }
        self.db.set_state("region_options", options)
        self.db.set_state("form_inspection", summary)
        self._suggest_regions_for_open_orders(options)
        return summary

    # ------------------------------------------------------------- parsing flows

    def parse_message(self, message_id: int) -> dict[str, Any]:
        message = self.db.get_message(message_id)
        if message is None:
            raise NotFoundError(f"Message #{message_id} was not found.")
        existing = self.db.get_order_by_message(message_id)
        if existing is not None:
            return self.get_order_detail(int(existing["id"]))

        raw_text = message["raw_text"]
        result = parse_order_message(raw_text, regions=self.settings.regions)
        draft = self._prefill_region_option(self._apply_defaults(result.draft))
        draft_data = draft.model_dump()
        try:
            row = self.db.create_order(
                message_id=message_id,
                source_text=raw_text,
                draft=draft_data,
                issues=result.issues,
                warnings=result.warnings,
                confidence=result.confidence,
                confidence_label=result.confidence_label,
                status="draft",
            )
        except Exception as exc:
            existing = self.db.get_order_by_message(message_id)
            if existing is not None:
                return self.get_order_detail(int(existing["id"]))
            raise exc
        return self.get_order_detail(int(row["id"]))

    def paste_message(self, text: str) -> dict[str, Any]:
        cleaned = _clean_pasted_text(text)
        if not cleaned:
            raise ValidationError("Paste a WhatsApp order message first.", errors=["Message text is empty."])
        if len(cleaned) > 20000:
            raise ValidationError(
                "The pasted text is too long.", errors=["Message text must be 20,000 characters or fewer."]
            )
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:24]
        wa_message_id = f"paste-{digest}"
        existing_message = self.db.get_message_by_wa_id(wa_message_id)
        if existing_message is not None:
            existing_order = self.db.get_order_by_message(int(existing_message["id"]))
            if existing_order is not None:
                return self.get_order_detail(int(existing_order["id"]))
        message = self.db.upsert_message(
            wa_message_id=wa_message_id,
            group_name="Pasted",
            sender="manual",
            sent_at=utcnow(),
            raw_text=cleaned,
            has_media=False,
            source="paste",
        )
        return self.parse_message(int(message["id"]))

    # ------------------------------------------------------------------- editing

    def _validate_payload(self, draft_data: dict[str, Any]) -> Draft:
        try:
            return Draft.model_validate(draft_data or {})
        except PydanticValidationError as exc:
            raise ValidationError("Some fields contain invalid values.", errors=_pydantic_errors(exc)) from exc

    def _validate_for_action(self, draft: Draft) -> None:
        errors, warnings = validate_draft(draft)
        if errors:
            raise ValidationError("Fix the highlighted order fields before continuing.", errors=errors, warnings=warnings)

    def _persist_draft(
        self,
        row: dict[str, Any],
        draft: Draft,
        *,
        reset_status: bool,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        values: dict[str, Any] = {
            "draft_json": json.dumps(draft.model_dump(), ensure_ascii=False),
            "customer_name": draft.customer_name,
            "phone1": draft.phone1,
            "cod_amount": draft.cod_amount,
            "dry_run_ok": 0,
        }
        if reset_status and row["status"] == "failed":
            values["status"] = "draft"
            values["last_error"] = None
        if extra:
            values.update(extra)
        updated = self.db.update_order(int(row["id"]), **values)
        if updated is None:
            raise NotFoundError(f"Order #{row['id']} was not found.")
        return updated

    def _editable_order(self, order_id: int) -> dict[str, Any]:
        row = self.db.get_order(order_id)
        if row is None:
            raise NotFoundError(f"Order #{order_id} was not found.")
        if row["status"] == "submitting":
            raise ConflictError("This order is already being processed.")
        if row["status"] == "created":
            raise ConflictError("This order was already created and can no longer be edited.")
        if row["status"] == "rejected":
            raise ConflictError("This order was rejected and can no longer be edited.")
        return row

    def update_draft(self, order_id: int, draft_data: dict[str, Any]) -> dict[str, Any]:
        row = self._editable_order(order_id)
        draft = self._validate_payload(draft_data)
        self._persist_draft(row, draft, reset_status=True)
        return self.get_order_detail(order_id)

    def reject_order(self, order_id: int) -> dict[str, Any]:
        row = self.db.get_order(order_id)
        if row is None:
            raise NotFoundError(f"Order #{order_id} was not found.")
        if row["status"] in {"created", "submitting"}:
            raise ConflictError(f"Order #{order_id} is {row['status']} and cannot be rejected.")
        if row["status"] != "rejected":
            if not self.db.reject_order(order_id):
                raise ConflictError("This order changed state. Reload and try again.")
        return self.get_order_detail(order_id)

    # -------------------------------------------------------------- fill / submit

    def _finalize_fill_only(
        self,
        order_id: int,
        submission_id: int,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        ok = bool(result.get("ok"))
        message = (
            str(result.get("message") or "Dry run filled the shipping form; stopped before submit.")
            if ok
            else str(result.get("message") or result.get("error") or "Dry run failed.")
        )
        self.db.finish_submission(
            submission_id,
            ok=ok,
            message=message,
            detail=result,
            screenshot_path=result.get("screenshot_path"),
        )
        row = self.db.get_order(order_id)
        assert row is not None
        extra: dict[str, Any] = {
            "status": "draft" if row["status"] == "submitting" else row["status"],
            "dry_run_ok": 1 if ok else 0,
            "last_error": None if ok else message,
        }
        # Region resolution is a safe improvement to keep even on dry-run failures.
        region_option = result.get("region_option")
        if region_option:
            current = self._draft(row)
            if not current.region_option:
                current = Draft.model_validate({**current.model_dump(), "region_option": region_option})
                extra["draft_json"] = json.dumps(current.model_dump(), ensure_ascii=False)
        self.db.update_order(order_id, **extra)
        return self.get_order_detail(order_id)

    def fill_only(self, order_id: int, draft_data: dict[str, Any] | None = None) -> dict[str, Any]:
        row = self._editable_order(order_id)
        if draft_data is not None:
            draft = self._validate_payload(draft_data)
        else:
            draft = self._draft(row)
        self._validate_for_action(draft)
        row = self._persist_draft(row, draft, reset_status=True)
        if not self.db.begin_submission(order_id):
            raise ConflictError("This order is already being processed or was already created.")
        submission_id = self.db.start_submission(order_id, "fill_only")
        result: dict[str, Any]
        try:
            result = self.gateway.fill_shipping(
                draft.model_dump(), submit=False, order_id=order_id, prefix="fill"
            )
        except AppError as exc:
            result = {"ok": False, "mode": "fill_only", "code": exc.code, "message": exc.message, "detail": exc.detail}
        except Exception as exc:  # keep the order retryable on unexpected browser errors
            logger.exception("Unexpected error during dry-run fill for order %s", order_id)
            result = {"ok": False, "mode": "fill_only", "code": "unexpected_error", "message": f"Unexpected error: {exc}"}
        order = self._finalize_fill_only(order_id, submission_id, result)
        return {"ok": bool(result.get("ok")), "order": order, "result": result}

    def submit_order(self, order_id: int, draft_data: dict[str, Any] | None = None, *, confirm_duplicate: bool = False) -> dict[str, Any]:
        row = self._editable_order(order_id)
        if draft_data is not None:
            draft = self._validate_payload(draft_data)
        else:
            draft = self._draft(row)
        self._validate_for_action(draft)
        row = self._persist_draft(row, draft, reset_status=True)

        # Duplicate warnings are evaluated against the saved, validated draft.
        warnings = self._duplicate_warnings(row, draft)
        if warnings and not confirm_duplicate:
            raise DuplicateWarningError(
                "Possible duplicate shipment. Confirm before creating it.",
                warnings=warnings,
                order=self.get_order_detail(order_id),
            )

        if not self.db.begin_submission(order_id):
            raise ConflictError("This order is already being processed or was already created.")
        submission_id = self.db.start_submission(order_id, "create")
        result: dict[str, Any]
        try:
            result = self.gateway.fill_shipping(
                draft.model_dump(), submit=True, order_id=order_id, prefix="create"
            )
        except AppError as exc:
            result = {"ok": False, "mode": "create", "code": exc.code, "message": exc.message, "detail": exc.detail}
        except Exception as exc:
            logger.exception("Unexpected error during submission for order %s", order_id)
            result = {
                "ok": False,
                "mode": "create",
                "code": "uncertain",
                "message": (
                    "Unexpected error during submission. Verify the shipment on the shipping site before retrying. "
                    f"Detail: {exc}"
                ),
            }

        ok = bool(result.get("ok"))
        if ok:
            reference = str(result.get("reference") or result.get("url") or "")
            shipment_id = str(result.get("shipment_id") or reference)
            submission_message = str(result.get("message") or "Shipment created.")
            extra: dict[str, Any] = {
                "status": "created",
                "site_ref": reference or None,
                "site_shipment_id": shipment_id or None,
                "last_error": None,
                "submitted_at": utcnow(),
            }
        else:
            submission_message = str(result.get("message") or result.get("error") or "Submission failed.")
            if not result.get("code"):
                result["code"] = "uncertain" if "did not clearly confirm" in submission_message else "submission_failed"
            extra = {
                "status": "failed",
                "last_error": submission_message,
            }

        region_option = result.get("region_option")
        if region_option:
            current = self._draft(row)
            if not current.region_option:
                current = Draft.model_validate({**current.model_dump(), "region_option": region_option})
                extra["draft_json"] = json.dumps(current.model_dump(), ensure_ascii=False)

        self.db.finish_submission(
            submission_id,
            ok=ok,
            message=submission_message,
            detail=result,
            screenshot_path=result.get("screenshot_path"),
        )
        self.db.update_order(order_id, **extra)
        order = self.get_order_detail(order_id)
        return {"ok": ok, "order": order, "result": result}
