"""HomeDesk HTTPS + PIN-gated WebSocket echo server."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import ssl
import sys
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
CONFIG_CANDIDATES = (
    BASE_DIR / "config.local.json",
    BASE_DIR / "config.json",
    BASE_DIR / "config.example.json",
)
DEFAULT_PIN = "CHANGE_ME_123456"
AUTH_TIMEOUT_SECONDS = 10.0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("homedesk")


def load_config() -> tuple[dict[str, Any], Path]:
    """Load config from config.local.json, config.json, or config.example.json."""
    for path in CONFIG_CANDIDATES:
        if path.is_file():
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError(f"Configuration in {path} must be a JSON object.")
            return data, path
    raise FileNotFoundError(
        "No configuration file found (expected config.local.json, config.json, "
        "or config.example.json)."
    )


def build_ssl_context(config: dict[str, Any]) -> ssl.SSLContext:
    """Create a TLS server SSLContext from configured cert and key files."""
    cert_file = Path(str(config.get("cert_file", "certs/homedesk.pem")))
    key_file = Path(str(config.get("key_file", "certs/homedesk.key")))

    if not cert_file.is_absolute():
        cert_file = BASE_DIR / cert_file
    if not key_file.is_absolute():
        key_file = BASE_DIR / key_file

    missing: list[str] = []
    if not cert_file.is_file():
        missing.append(str(cert_file))
    if not key_file.is_file():
        missing.append(str(key_file))

    if missing:
        raise FileNotFoundError(
            f"Missing TLS file(s): {', '.join(missing)}. "
            "Run 'python scripts/gen_cert.py' to generate a self-signed certificate."
        )

    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    return ssl_ctx


def verify_pin(candidate: str, expected: str) -> bool:
    """Constant-time PIN comparison."""
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


async def handle_index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "index.html")


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def handle_ws(request: web.Request) -> web.StreamResponse:
    expected_pin = str(request.app["pin"])

    # If ?pin=... query param is supplied, reject immediately with HTTP 401 on mismatch.
    if "pin" in request.query:
        supplied_pin = request.query["pin"]
        if not verify_pin(supplied_pin, expected_pin):
            logger.warning("Rejected WS connection from %s (invalid query PIN)", request.remote)
            return web.json_response({"error": "Unauthorized"}, status=401)
        pre_authenticated = True
    else:
        pre_authenticated = False

    ws = web.WebSocketResponse()
    await ws.prepare(request)

    if not pre_authenticated:
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=AUTH_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("Closing WS from %s (auth timeout)", request.remote)
            await ws.close(code=4401, message=b"Authentication timeout")
            return ws

        if msg.type != WSMsgType.TEXT:
            logger.warning("Closing WS from %s (missing auth frame)", request.remote)
            await ws.close(code=4401, message=b"Missing auth frame")
            return ws

        try:
            payload = json.loads(msg.data)
        except json.JSONDecodeError:
            logger.warning("Closing WS from %s (invalid auth JSON)", request.remote)
            await ws.close(code=4401, message=b"Invalid auth frame")
            return ws

        supplied_pin = payload.get("pin") if isinstance(payload, dict) else None
        msg_type = payload.get("type") if isinstance(payload, dict) else None
        if msg_type != "auth" or not isinstance(supplied_pin, str) or not verify_pin(supplied_pin, expected_pin):
            logger.warning("Closing WS from %s (invalid auth PIN)", request.remote)
            await ws.close(code=4401, message=b"Unauthorized")
            return ws

    logger.info("WS client authenticated from %s", request.remote)
    await ws.send_json({"type": "auth_ok"})

    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            try:
                data = json.loads(msg.data)
            except json.JSONDecodeError:
                data = msg.data
            await ws.send_json({"type": "echo", "data": data})
        elif msg.type == WSMsgType.ERROR:
            logger.warning("WS error from %s: %s", request.remote, ws.exception())
            break

    logger.info("WS client disconnected from %s", request.remote)
    return ws


def create_app(config: dict[str, Any]) -> web.Application:
    app = web.Application()
    pin = str(config.get("pin", ""))
    if not pin:
        raise ValueError("Configuration must define a non-empty 'pin'.")
    app["config"] = config
    app["pin"] = pin

    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/ws", handle_ws)
    app.router.add_static("/", WEB_DIR, show_index=False)
    return app


def main() -> int:
    try:
        config, config_path = load_config()
    except Exception as exc:
        logger.error("Failed to load config: %s", exc)
        return 1

    pin = str(config.get("pin", ""))
    logger.info("Loaded config from %s", config_path.name)
    if pin == DEFAULT_PIN or config_path.name == "config.example.json":
        logger.warning(
            "Using default/example PIN configuration (%s). "
            "Create config.local.json with a strong PIN for real use.",
            config_path.name,
        )

    try:
        ssl_ctx = build_ssl_context(config)
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1

    host = str(config.get("host", "0.0.0.0"))
    port = int(config.get("port", 8443))
    app = create_app(config)

    logger.info("Starting HomeDesk HTTPS server on https://%s:%d", host, port)
    web.run_app(app, host=host, port=port, ssl_context=ssl_ctx, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
