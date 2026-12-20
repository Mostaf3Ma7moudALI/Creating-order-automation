from __future__ import annotations

from pathlib import Path

import pytest

from app.config import ConfigError, load_config


def test_load_config_missing_file_uses_defaults(tmp_path: Path):
    settings = load_config(tmp_path / "missing.toml")
    assert settings.app.host == "127.0.0.1"
    assert settings.app.port == 8787
    assert settings.browser.headless is False
    assert settings.whatsapp.group_name == "اوردرات رفاق 2026"
    assert settings.whatsapp.recent_limit == 30
    assert settings.shipping.service_type == "تسليم و تحصيل"
    assert settings.shipping.print_label is False
    assert settings.shipping.selectors == {}
    assert settings.db_file == tmp_path / "data" / "orders.db"
    assert settings.browser_profile_path == tmp_path / "data" / "browser-profile"
    assert settings.artifacts_path == tmp_path / "data" / "artifacts"


def test_load_config_full_file(tmp_path: Path):
    config = tmp_path / "custom.toml"
    config.write_text(
        """
[app]
host = "127.0.0.1"
port = 9000
db_path = "db/custom.db"
artifacts_dir = "shots"
browser_profile = "profile"

[browser]
headless = true

[whatsapp]
group_name = "مجموعة تجريبية"
url = "https://web.whatsapp.com/"
recent_limit = 10

[shipping]
add_url = "https://example.test/admin/shippings.php?action=add"
login_url = "https://example.test/admin/index.php"
service_type = "خدمة"
default_product_name = "منتج"
default_description = "وصف"
default_notes = "ملاحظات"
print_label = true
print_label_option = "A4"
sender_branch = "الفرع"
sender_phone = "01000000000"
sender_address = "العنوان"
sender_region = "المنطقة"

[shipping.selectors]
customer_name = "#name"
phone1 = "  #phone1  "
region = ""

[regions]
"محافظة القليوبية بنها" = "القليوبية - بنها"
""",
        encoding="utf-8",
    )
    settings = load_config(config)
    assert settings.root == tmp_path
    assert settings.app.port == 9000
    assert settings.db_file == tmp_path / "db" / "custom.db"
    assert settings.browser_profile_path == tmp_path / "profile"
    assert settings.artifacts_path == tmp_path / "shots"
    assert settings.browser.headless is True
    assert settings.whatsapp.group_name == "مجموعة تجريبية"
    assert settings.whatsapp.recent_limit == 10
    assert settings.shipping.default_product_name == "منتج"
    assert settings.shipping.print_label is True
    assert settings.shipping.print_label_option == "A4"
    assert settings.shipping.sender_branch == "الفرع"
    assert settings.shipping.selectors == {"customer_name": "#name", "phone1": "#phone1"}
    assert settings.regions == {"محافظة القليوبية بنها": "القليوبية - بنها"}


def test_config_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "env.toml"
    config.write_text('[app]\nport = 8123\n', encoding="utf-8")
    monkeypatch.setenv("RIVAF_CONFIG", str(config))
    settings = load_config()
    assert settings.app.port == 8123
    assert settings.root == tmp_path


@pytest.mark.parametrize(
    "content, fragment",
    [
        ('[app]\nunknown = 1\n', "Unknown key 'unknown'"),
        ('[shipping.selectors]\nnot_a_field = "#x"\n', "Unknown selector key"),
        ('[app]\nport = "eight"\n', "must be an integer"),
        ('[browser]\nheadless = "no"\n', "must be true or false"),
        ('[whatsapp]\nrecent_limit = 0\n', "recent_limit"),
        ('[whatsapp]\nrecent_limit = 101\n', "recent_limit"),
        ('[regions]\n"x" = 5\n', "must be a string"),
        ('whatsapp = 5\n', "must be a table"),
    ],
)
def test_config_validation_errors(tmp_path: Path, content: str, fragment: str):
    config = tmp_path / "bad.toml"
    config.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert fragment in str(excinfo.value)


def test_project_config_file_loads():
    settings = load_config()
    assert settings.whatsapp.group_name == "اوردرات رفاق 2026"
    assert settings.shipping.add_url.endswith("shippings.php?action=add")
    assert settings.shipping.service_type == "تسليم و تحصيل"
    assert settings.browser.headless is False
    assert settings.shipping.print_label is False
