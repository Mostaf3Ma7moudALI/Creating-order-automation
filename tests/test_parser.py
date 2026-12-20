from __future__ import annotations

import pytest

from app.models import Draft, find_mobile_numbers, normalize_phone, validate_draft
from app.parser import parse_order_message
from app.regions import resolve_region_option

from conftest import SAMPLE_MESSAGE


def test_sample_order_message():
    result = parse_order_message(SAMPLE_MESSAGE)
    assert result.issues == []
    draft = result.draft
    assert draft.customer_name == "حسناء"
    assert draft.phone1 == "01100843206"
    assert draft.phone2 == "01151533969"
    assert draft.region_raw == "القليوبية بنها"
    assert draft.region_option == ""
    assert draft.address.splitlines() == [
        "منية السباع عند جامع ابو جمعه",
        "اللي في منية السباع",
    ]
    assert draft.product_price == 750
    assert draft.shipping_cost == 75
    assert draft.cod_amount == 825
    assert draft.description == "بنى"
    assert draft.product_name == ""
    assert any("Region is not mapped" in warning for warning in result.warnings)
    assert result.confidence_label == "high"


def test_arabic_digits_and_phone_normalization():
    raw = """محمد علي
٠١٠٠١٢٣٤٥٦٧
+20 111 234 5678
محافظة الجيزة الدقي
العنوان شارع التحرير أمام محطة المترو
السعر ٣٠٠
الشحن ٥٠
التوتال ٣٥٠
تم الحجز نورتنا"""
    result = parse_order_message(raw)
    draft = result.draft
    assert draft.customer_name == "محمد علي"
    assert draft.phone1 == "01001234567"
    assert draft.phone2 == "01112345678"
    assert draft.region_raw == "الجيزة الدقي"
    assert draft.product_price == 300
    assert draft.shipping_cost == 50
    assert draft.cod_amount == 350
    # "تم الحجز نورتنا" is ignored and the address is not polluted.
    assert "نورتنا" not in draft.address
    assert "نورتنا" not in draft.description


def test_total_mismatch_is_warned_and_message_total_used():
    raw = """أحمد
01001234567
محافظة القاهرة مدينة نصر
العنوان شارع عباس العقاد
السعر 200
الشحن 50
التوتال 300"""
    result = parse_order_message(raw)
    assert result.draft.cod_amount == 300
    assert any("Total does not equal" in warning for warning in result.warnings)


def test_missing_total_is_calculated():
    raw = """منى
01112345678
محافظة القاهرة المعادي
العنوان شارع 9
السعر 150
الشحن 40"""
    result = parse_order_message(raw)
    assert result.draft.cod_amount == 190
    assert any("price + shipping = 190" in warning for warning in result.warnings)


def test_labelled_fields_and_attributes():
    raw = """أوردر جديد
الاسم: كريم سمير
01098765432
المحافظة: القليوبية - قليوب
العنوان: شارع المدرسة
اللون: أسود
المقاس: XL
المنتج: تيشيرت
الملاحظات: الاتصال قبل التوصيل
سعر المنتج: 400 جنيه
مصاريف الشحن: 60
الإجمالي: 460
شكرا لتعاملكم"""
    result = parse_order_message(raw)
    draft = result.draft
    assert draft.customer_name == "كريم سمير"
    assert draft.phone1 == "01098765432"
    assert draft.phone2 == ""
    assert draft.region_raw == "القليوبية - قليوب"
    assert draft.address == "شارع المدرسة"
    assert draft.product_name == "تيشيرت"
    assert "اللون: أسود" in draft.description
    assert "المقاس: XL" in draft.description
    assert draft.notes == "الاتصال قبل التوصيل"
    assert draft.product_price == 400
    assert draft.shipping_cost == 60
    assert draft.cod_amount == 460
    assert result.issues == []


def test_region_alias_used_for_prefill():
    aliases = {"محافظة القليوبية بنها": "القليوبية - بنها"}
    result = parse_order_message(SAMPLE_MESSAGE, regions=aliases)
    assert result.draft.region_option == "القليوبية - بنها"
    assert not any("Region is not mapped" in warning for warning in result.warnings)


def test_missing_fields_become_issues():
    result = parse_order_message("رسالة عادية بدون بيانات")
    assert result.draft.customer_name
    assert result.issues
    assert result.confidence_label == "low"
    assert any("mobile" in issue.lower() for issue in result.issues)


def test_phone_helpers():
    assert normalize_phone("٠١٠٠١٢٣٤٥٦٧") == "01001234567"
    assert normalize_phone("+201112345678") == "01112345678"
    assert normalize_phone("00201001234567") == "01001234567"
    assert normalize_phone("12345") is None
    numbers = find_mobile_numbers("اتصل 01001234567 أو 01112345678 أو 01001234567")
    assert numbers == ["01001234567", "01112345678"]


def test_draft_validation_and_coercion():
    draft = Draft(
        customer_name="حسناء",
        phone1="٠١١٠٠٨٤٣٢٠٦",
        region_raw="القليوبية بنها",
        address="منية السباع",
        product_price="750",
        shipping_cost="75 جنيه",
        cod_amount="825",
        print_label="false",
    )
    assert draft.phone1 == "01100843206"
    assert draft.cod_amount == 825
    assert draft.print_label is False
    errors, warnings = validate_draft(draft)
    assert errors == []
    assert warnings == []

    mismatch = Draft(
        customer_name="حسناء",
        phone1="01100843206",
        region_raw="القليوبية",
        address="عنوان",
        product_price=750,
        shipping_cost=75,
        cod_amount=700,
    )
    errors, warnings = validate_draft(mismatch)
    assert errors == []
    assert any("does not equal product price + shipping" in warning for warning in warnings)

    invalid = Draft(customer_name="", phone1="123", phone2="456", address="", cod_amount=0)
    errors, _ = validate_draft(invalid)
    assert len(errors) >= 5
    with pytest.raises(ValueError):
        Draft(customer_name="x", phone1="01001234567", region_raw="r", address="a", cod_amount="abc")


def test_region_resolution_modes():
    options = [
        "القاهرة - مدينة نصر",
        "القاهرة - حلوان",
        "القليوبية - بنها",
        "القليوبية - القناطر",
    ]
    exact = resolve_region_option("محافظة القليوبية بنها", options=options)
    assert exact.ok and exact.option == "القليوبية - بنها"

    ambiguous = resolve_region_option("محافظة القليوبية", options=options)
    assert not ambiguous.ok
    assert set(ambiguous.candidates) == {"القليوبية - بنها", "القليوبية - القناطر"}

    none = resolve_region_option("محافظة أسوان", options=options)
    assert not none.ok

    alias = resolve_region_option("منية السباع", options=options, aliases={"منية السباع": "القليوبية - بنها"})
    assert alias.ok and alias.option == "القليوبية - بنها"
    assert alias.matched_by == "alias"

    alias_missing = resolve_region_option(
        "منية السباع", options=options, aliases={"منية السباع": "منطقة غير موجودة"}
    )
    assert not alias_missing.ok
    assert "was not found" in alias_missing.reason

    prefill = resolve_region_option("محافظة القليوبية بنها", aliases={"محافظة القليوبية بنها": "القليوبية - بنها"})
    assert prefill.ok and prefill.option == "القليوبية - بنها"
    assert prefill.matched_by == "alias"

    assert resolve_region_option("", options=options).ok is False
