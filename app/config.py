from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.toml"

SELECTOR_KEYS = {
    "sender_branch",
    "sender_phone",
    "sender_address",
    "sender_region",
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
    "service_type",
    "order_ref",
    "weight",
    "size",
    "quantity",
    "print_label",
    "print_label_option",
    "submit_button",
}


class ConfigError(ValueError):
    pass


@dataclass
class AppSettings:
    host: str = "127.0.0.1"
    port: int = 8787
    db_path: str = "data/orders.db"
    artifacts_dir: str = "data/artifacts"
    browser_profile: str = "data/browser-profile"


@dataclass
class BrowserSettings:
    headless: bool = False


@dataclass
class WhatsAppSettings:
    group_name: str = "اوردرات رفاق 2026"
    url: str = "https://web.whatsapp.com/"
    recent_limit: int = 30


@dataclass
class ShippingSettings:
    add_url: str = "https://mega-technology.info/admin-area/shippings.php?action=add"
    login_url: str = "https://mega-technology.info/admin-area/index.php"
    service_type: str = "تسليم و تحصيل"
    default_product_name: str = ""
    default_description: str = ""
    default_notes: str = ""
    print_label: bool = False
    print_label_option: str = ""
    sender_branch: str = ""
    sender_phone: str = ""
    sender_address: str = ""
    sender_region: str = ""
    selectors: dict[str, str] = field(default_factory=dict)


@dataclass
class Settings:
    app: AppSettings = field(default_factory=AppSettings)
    browser: BrowserSettings = field(default_factory=BrowserSettings)
    whatsapp: WhatsAppSettings = field(default_factory=WhatsAppSettings)
    shipping: ShippingSettings = field(default_factory=ShippingSettings)
    regions: dict[str, str] = field(default_factory=dict)
    root: Path = PROJECT_ROOT

    @property
    def db_file(self) -> Path:
        return self._resolve(self.app.db_path)

    @property
    def artifacts_path(self) -> Path:
        return self._resolve(self.app.artifacts_dir)

    @property
    def browser_profile_path(self) -> Path:
        return self._resolve(self.app.browser_profile)

    def _resolve(self, value: str) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.root / path
        return path


def _known_values(cls: type, data: dict[str, Any], section: str) -> dict[str, Any]:
    allowed = {f.name: f for f in fields(cls)}
    values: dict[str, Any] = {}
    for key, value in data.items():
        if key not in allowed:
            raise ConfigError(f"Unknown key '{key}' in [{section}]")
        default = allowed[key].default
        if isinstance(default, bool):
            if not isinstance(value, bool):
                raise ConfigError(f"[{section}].{key} must be true or false")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ConfigError(f"[{section}].{key} must be an integer")
        elif isinstance(default, str):
            if not isinstance(value, str):
                raise ConfigError(f"[{section}].{key} must be a string")
        values[key] = value
    return values


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def load_config(path: str | Path | None = None) -> Settings:
    env_path = os.environ.get("RIVAF_CONFIG")
    config_path = Path(path or env_path or DEFAULT_CONFIG_PATH).expanduser().resolve()
    raw: dict[str, Any] = {}
    if config_path.exists():
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)

    base_dir = config_path.parent

    app_settings = AppSettings(**_known_values(AppSettings, _table(raw, "app"), "app"))
    browser_settings = BrowserSettings(**_known_values(BrowserSettings, _table(raw, "browser"), "browser"))
    whatsapp_settings = WhatsAppSettings(
        **_known_values(WhatsAppSettings, _table(raw, "whatsapp"), "whatsapp")
    )

    shipping_raw = dict(_table(raw, "shipping"))
    selectors_raw = shipping_raw.pop("selectors", {})
    if not isinstance(selectors_raw, dict):
        raise ConfigError("[shipping.selectors] must be a table")
    unknown_selectors = sorted(set(selectors_raw) - SELECTOR_KEYS)
    if unknown_selectors:
        raise ConfigError(
            "Unknown selector key(s) in [shipping.selectors]: " + ", ".join(unknown_selectors)
        )
    selectors = {
        str(key): str(value).strip()
        for key, value in selectors_raw.items()
        if isinstance(value, str) and value.strip()
    }
    shipping_settings = ShippingSettings(
        **_known_values(ShippingSettings, shipping_raw, "shipping"),
        selectors=selectors,
    )

    regions_raw = _table(raw, "regions")
    regions: dict[str, str] = {}
    for key, value in regions_raw.items():
        if not isinstance(value, str):
            raise ConfigError(f"[regions].{key} must be a string")
        regions[str(key).strip()] = value.strip()

    if whatsapp_settings.recent_limit < 1 or whatsapp_settings.recent_limit > 100:
        raise ConfigError("[whatsapp].recent_limit must be between 1 and 100")

    return Settings(
        app=app_settings,
        browser=browser_settings,
        whatsapp=whatsapp_settings,
        shipping=shipping_settings,
        regions=regions,
        root=base_dir,
    )
