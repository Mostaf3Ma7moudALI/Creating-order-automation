from __future__ import annotations

import argparse
import logging

import uvicorn

from .config import ConfigError, load_config
from .web import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local Rivaf Order Desk.")
    parser.add_argument("--config", help="Path to config.toml (default: ./config.toml)")
    parser.add_argument("--host", help="Override [app].host")
    parser.add_argument("--port", type=int, help="Override [app].port")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    try:
        settings = load_config(args.config)
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}")

    host = args.host or settings.app.host
    port = args.port or settings.app.port
    app = create_app(settings=settings)
    print(f"Rivaf Order Desk: http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
