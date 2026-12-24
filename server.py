"""HomeDesk HTTPS + PIN-gated WebSocket signaling & WebRTC server."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import ssl
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web
from aiortc import (
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCRtpSender,
    RTCSessionDescription,
)
from aiortc.sdp import candidate_from_sdp

from capture import ScreenVideoTrack
from input_win import WinInputInjector
from nvenc_codec import configure_codecs

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
CONFIG_CANDIDATES = (
    BASE_DIR / "config.local.json",
    BASE_DIR / "config.json",
    BASE_DIR / "config.example.json",
)
DEFAULT_PIN = "CHANGE_ME_123456"
AUTH_TIMEOUT_SECONDS = 10.0
ICE_GATHER_TIMEOUT_SECONDS = 5.0
DEFAULT_ICE_SERVERS: list[dict[str, Any]] = [
    {
        "urls": [
            "stun:stun.l.google.com:19302",
            "stun:stun.cloudflare.com:3478",
        ]
    }
]


class AuthRateLimiter:
    """Sliding-window per-IP authentication brute-force rate limiter."""

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: float = 300.0,
        lockout_seconds: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max(1, int(max_failures))
        self.window_seconds = max(1.0, float(window_seconds))
        self.lockout_seconds = max(1.0, float(lockout_seconds))
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def is_locked(self, ip: str) -> tuple[bool, int]:
        """Return (locked, retry_after_seconds) for the given IP."""
        now = self._clock()
        locked_until = self._locked_until.get(ip)
        if locked_until is not None:
            remaining = locked_until - now
            if remaining > 0:
                return True, max(1, int(math.ceil(remaining)))
            self._locked_until.pop(ip, None)
            self._failures.pop(ip, None)
        return False, 0

    def record_failure(self, ip: str) -> tuple[bool, int]:
        """Record a failed auth attempt and return (now_locked, retry_after_seconds)."""
        locked, retry_after = self.is_locked(ip)
        if locked:
            return True, retry_after

        now = self._clock()
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures.get(ip, []) if ts > cutoff]
        recent.append(now)

        if len(recent) >= self.max_failures:
            self._locked_until[ip] = now + self.lockout_seconds
            self._failures.pop(ip, None)
            return True, max(1, int(math.ceil(self.lockout_seconds)))

        self._failures[ip] = recent
        return False, 0

    def record_success(self, ip: str) -> None:
        """Clear recorded failures and any lockout for the given IP."""
        self._failures.pop(ip, None)
        self._locked_until.pop(ip, None)


def build_rtc_configuration(
    config: dict[str, Any],
) -> tuple[RTCConfiguration, list[dict[str, Any]]]:
    """Parse config['ice_servers'] into (RTCConfiguration, browser_ice_servers_json)."""
    if "ice_servers" not in config or config["ice_servers"] is None:
        raw_servers = DEFAULT_ICE_SERVERS
    else:
        raw_servers = config["ice_servers"]
        if not isinstance(raw_servers, list):
            raise ValueError("Configuration 'ice_servers' must be a list.")

    rtc_servers: list[RTCIceServer] = []
    json_servers: list[dict[str, Any]] = []

    for entry in raw_servers:
        if not isinstance(entry, dict):
            raise ValueError("Each entry in 'ice_servers' must be a JSON object.")

        raw_urls = entry.get("urls")
        if isinstance(raw_urls, str):
            cleaned_url = raw_urls.strip()
            if not cleaned_url:
                continue
            urls_value: str | list[str] = cleaned_url
        elif isinstance(raw_urls, list):
            cleaned_urls = [str(u).strip() for u in raw_urls if isinstance(u, str) and u.strip()]
            if not cleaned_urls:
                continue
            urls_value = cleaned_urls
        else:
            raise ValueError("Each 'ice_servers' entry must define 'urls' as a string or list of strings.")

        username_raw = entry.get("username")
        credential_raw = entry.get("credential")
        username = str(username_raw) if username_raw is not None and str(username_raw) != "" else None
        credential = str(credential_raw) if credential_raw is not None and str(credential_raw) != "" else None

        json_entry: dict[str, Any] = {"urls": urls_value}
        if username is not None:
            json_entry["username"] = username
        if credential is not None:
            json_entry["credential"] = credential

        rtc_servers.append(
            RTCIceServer(urls=urls_value, username=username, credential=credential)
        )
        json_servers.append(json_entry)

    return RTCConfiguration(iceServers=rtc_servers), json_servers

_log_handlers: list[logging.Handler] = [logging.StreamHandler()]
try:
    _log_handlers.append(
        RotatingFileHandler(
            BASE_DIR / "homedesk.log",
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
    )
except OSError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=_log_handlers,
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


async def _wait_for_ice_gathering(
    pc: RTCPeerConnection, timeout: float = ICE_GATHER_TIMEOUT_SECONDS
) -> None:
    """Wait until ICE gathering completes or timeout expires."""
    if pc.iceGatheringState == "complete":
        return

    done = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def on_icegatheringstatechange() -> None:
        if pc.iceGatheringState == "complete":
            done.set()

    try:
        await asyncio.wait_for(done.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("ICE gathering timed out after %.1fs; proceeding with gathered candidates", timeout)


def _release_all_input(injector: WinInputInjector | None) -> None:
    """Release all stuck remote keys/buttons if an injector is available."""
    if injector is None:
        return
    try:
        injector.release_all()
    except Exception as exc:
        logger.warning("Failed to release remote input state: %s", exc)


async def _close_peer_connection(
    pc: RTCPeerConnection | None,
    track: ScreenVideoTrack | None,
    pcs: dict[RTCPeerConnection, ScreenVideoTrack | None],
    injector: WinInputInjector | None = None,
) -> None:
    """Stop a ScreenVideoTrack, release stuck inputs, and close its RTCPeerConnection idempotently."""
    _release_all_input(injector)
    if track is not None:
        track.stop()
    if pc is not None:
        pcs.pop(pc, None)
        if pc.connectionState != "closed":
            await pc.close()


async def _on_shutdown(app: web.Application) -> None:
    """Close all remaining peer connections cleanly on server shutdown."""
    _release_all_input(app.get("input_injector"))
    pcs: dict[RTCPeerConnection, ScreenVideoTrack | None] = app.get("pcs", {})
    if not pcs:
        return
    logger.info("Shutting down %d active peer connection(s)", len(pcs))
    items = list(pcs.items())
    pcs.clear()
    coros = []
    for pc, track in items:
        if track is not None:
            track.stop()
        if pc.connectionState != "closed":
            coros.append(pc.close())
    if coros:
        await asyncio.gather(*coros, return_exceptions=True)


async def handle_index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB_DIR / "index.html")


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def _handle_ice_candidate(pc: RTCPeerConnection | None, payload: dict[str, Any]) -> None:
    """Apply an incoming trickle ICE candidate to the active RTCPeerConnection."""
    if pc is None:
        return
    raw_candidate = payload.get("candidate")
    if not raw_candidate:
        return

    if isinstance(raw_candidate, dict):
        sdp_mid = raw_candidate.get("sdpMid")
        sdp_mline_index = raw_candidate.get("sdpMLineIndex")
        cand_str = raw_candidate.get("candidate")
    else:
        sdp_mid = payload.get("sdpMid")
        sdp_mline_index = payload.get("sdpMLineIndex")
        cand_str = raw_candidate

    if not isinstance(cand_str, str) or not cand_str.strip():
        return
    if cand_str.startswith("candidate:"):
        cand_str = cand_str[len("candidate:") :]

    candidate = candidate_from_sdp(cand_str)
    candidate.sdpMid = sdp_mid
    candidate.sdpMLineIndex = sdp_mline_index
    await pc.addIceCandidate(candidate)


def _prefer_h264_codec(pc: RTCPeerConnection) -> None:
    """Reorder video transceiver codec preferences so H.264 precedes VP8/VP9."""
    try:
        capabilities = RTCRtpSender.getCapabilities("video")
        if capabilities is None or not capabilities.codecs:
            return
        h264_codecs = [c for c in capabilities.codecs if c.mimeType.lower() == "video/h264"]
        if not h264_codecs:
            return
        other_codecs = [c for c in capabilities.codecs if c.mimeType.lower() != "video/h264"]
        preferred = h264_codecs + other_codecs
        for transceiver in pc.getTransceivers():
            if transceiver.kind == "video":
                transceiver.setCodecPreferences(preferred)
    except Exception as exc:
        logger.warning("Could not set H.264 codec preference: %s", exc)


def _attach_input_datachannel(pc: RTCPeerConnection, injector: WinInputInjector | None, remote: Any) -> None:
    """Attach a listener for the 'input' WebRTC DataChannel."""

    @pc.on("datachannel")
    def on_datachannel(channel: Any) -> None:
        if getattr(channel, "label", None) != "input":
            logger.debug("Ignoring unexpected DataChannel %r from %s", getattr(channel, "label", None), remote)
            return
        logger.info("Input DataChannel opened from %s", remote)

        @channel.on("close")
        def on_close() -> None:
            logger.info("Input DataChannel closed from %s; releasing stuck keys", remote)
            _release_all_input(injector)

        @channel.on("message")
        def on_message(message: Any) -> None:
            if injector is None:
                return
            if isinstance(message, bytes):
                try:
                    raw = message.decode("utf-8")
                except UnicodeDecodeError:
                    return
            elif isinstance(message, str):
                raw = message
            else:
                return

            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                logger.debug("Ignoring invalid JSON on input DataChannel from %s", remote)
                return

            if not isinstance(payload, dict):
                return

            try:
                response = injector.handle_event(payload)
            except Exception as exc:
                logger.warning("Error handling input event from %s: %s", remote, exc)
                return

            if response is not None and getattr(channel, "readyState", None) == "open":
                try:
                    channel.send(json.dumps(response))
                except Exception as exc:
                    logger.warning("Failed to send DataChannel response to %s: %s", remote, exc)


async def handle_ws(request: web.Request) -> web.StreamResponse:
    expected_pin = str(request.app["pin"])
    config: dict[str, Any] = request.app["config"]
    pcs: dict[RTCPeerConnection, ScreenVideoTrack | None] = request.app["pcs"]
    input_injector: WinInputInjector | None = request.app.get("input_injector")
    rate_limiter: AuthRateLimiter = request.app["rate_limiter"]
    rtc_config, ice_servers_json = build_rtc_configuration(config)
    remote_ip = request.remote or "unknown"

    # If ?pin=... query param is supplied, check lockout and reject immediately on mismatch.
    if "pin" in request.query:
        locked, retry_after = rate_limiter.is_locked(remote_ip)
        if locked:
            logger.warning("Rejected locked WS query auth from %s (%ds remaining)", remote_ip, retry_after)
            return web.json_response(
                {"error": "Too many failed attempts", "retry_after": retry_after},
                status=429,
                headers={"Retry-After": str(retry_after)},
            )
        supplied_pin = request.query["pin"]
        if not verify_pin(supplied_pin, expected_pin):
            now_locked, retry_after = rate_limiter.record_failure(remote_ip)
            if now_locked:
                logger.warning("Locked out %s after invalid query PIN (%ds)", remote_ip, retry_after)
                return web.json_response(
                    {"error": "Too many failed attempts", "retry_after": retry_after},
                    status=429,
                    headers={"Retry-After": str(retry_after)},
                )
            logger.warning("Rejected WS connection from %s (invalid query PIN)", remote_ip)
            return web.json_response({"error": "Unauthorized"}, status=401)
        rate_limiter.record_success(remote_ip)
        pre_authenticated = True
    else:
        pre_authenticated = False

    ws = web.WebSocketResponse(heartbeat=15.0)
    await ws.prepare(request)

    if not pre_authenticated:
        locked, retry_after = rate_limiter.is_locked(remote_ip)
        if locked:
            logger.warning("Closing locked WS from %s (%ds remaining)", remote_ip, retry_after)
            await ws.send_json(
                {
                    "type": "error",
                    "message": f"Too many failed attempts. Try again in {retry_after}s.",
                }
            )
            await ws.close(code=4429, message=b"Too many failed attempts")
            return ws

        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=AUTH_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("Closing WS from %s (auth timeout)", remote_ip)
            await ws.close(code=4401, message=b"Authentication timeout")
            return ws

        if msg.type != WSMsgType.TEXT:
            logger.warning("Closing WS from %s (missing auth frame)", remote_ip)
            await ws.close(code=4401, message=b"Missing auth frame")
            return ws

        try:
            payload = json.loads(msg.data)
        except json.JSONDecodeError:
            logger.warning("Closing WS from %s (invalid auth JSON)", remote_ip)
            await ws.close(code=4401, message=b"Invalid auth frame")
            return ws

        supplied_pin = payload.get("pin") if isinstance(payload, dict) else None
        msg_type = payload.get("type") if isinstance(payload, dict) else None
        if msg_type != "auth" or not isinstance(supplied_pin, str) or not verify_pin(supplied_pin, expected_pin):
            now_locked, retry_after = rate_limiter.record_failure(remote_ip)
            if now_locked:
                logger.warning("Locked out %s after invalid auth PIN (%ds)", remote_ip, retry_after)
                await ws.send_json(
                    {
                        "type": "error",
                        "message": f"Too many failed attempts. Try again in {retry_after}s.",
                    }
                )
                await ws.close(code=4429, message=b"Too many failed attempts")
                return ws
            logger.warning("Closing WS from %s (invalid auth PIN)", remote_ip)
            await ws.close(code=4401, message=b"Unauthorized")
            return ws

        rate_limiter.record_success(remote_ip)

    logger.info("WS client authenticated from %s", remote_ip)
    await ws.send_json({"type": "auth_ok", "iceServers": ice_servers_json})

    pc: RTCPeerConnection | None = None
    video_track: ScreenVideoTrack | None = None
    cleanup_tasks: set[asyncio.Task[Any]] = set()

    def schedule_cleanup(target_pc: RTCPeerConnection, target_track: ScreenVideoTrack) -> None:
        task = asyncio.create_task(_close_peer_connection(target_pc, target_track, pcs, input_injector))
        cleanup_tasks.add(task)
        task.add_done_callback(cleanup_tasks.discard)

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    await ws.send_json({"type": "echo", "data": msg.data})
                    continue

                if not isinstance(data, dict):
                    await ws.send_json({"type": "echo", "data": data})
                    continue

                msg_type = data.get("type")

                if msg_type == "offer":
                    sdp = data.get("sdp")
                    sdp_type = data.get("sdpType") or "offer"
                    if not isinstance(sdp, str) or not sdp.strip():
                        await ws.send_json({"type": "error", "message": "Invalid SDP offer"})
                        continue

                    # Replace any previous peer connection on this WebSocket.
                    if pc is not None or video_track is not None:
                        await _close_peer_connection(pc, video_track, pcs, input_injector)
                        pc = None
                        video_track = None

                    try:
                        video_track = ScreenVideoTrack(
                            monitor_index=int(config.get("monitor_index", 0)),
                            fps=int(config.get("fps", 60)),
                            max_width=config.get("max_width", 2560),
                            max_height=config.get("max_height", 1440),
                        )
                    except Exception as exc:
                        logger.error("Failed to create ScreenVideoTrack: %s", exc)
                        await ws.send_json({"type": "error", "message": f"Capture error: {exc}"})
                        continue

                    current_pc = RTCPeerConnection(configuration=rtc_config)
                    current_track = video_track
                    pc = current_pc
                    pcs[current_pc] = current_track

                    @current_pc.on("iceconnectionstatechange")
                    def on_iceconnectionstatechange() -> None:
                        state = current_pc.iceConnectionState
                        logger.info("ICE connection state for %s: %s", request.remote, state)
                        if state in ("failed", "closed"):
                            schedule_cleanup(current_pc, current_track)

                    @current_pc.on("connectionstatechange")
                    def on_connectionstatechange() -> None:
                        state = current_pc.connectionState
                        logger.info("PC connection state for %s: %s", request.remote, state)
                        if state in ("failed", "closed"):
                            schedule_cleanup(current_pc, current_track)

                    current_pc.addTrack(current_track)
                    _prefer_h264_codec(current_pc)
                    _attach_input_datachannel(current_pc, input_injector, request.remote)
                    try:
                        await current_pc.setRemoteDescription(
                            RTCSessionDescription(sdp=sdp, type=sdp_type)
                        )
                        answer = await current_pc.createAnswer()
                        await current_pc.setLocalDescription(answer)
                        await _wait_for_ice_gathering(current_pc)
                    except Exception as exc:
                        logger.error("WebRTC negotiation failed for %s: %s", request.remote, exc)
                        await _close_peer_connection(current_pc, current_track, pcs, input_injector)
                        if pc is current_pc:
                            pc = None
                            video_track = None
                        await ws.send_json({"type": "error", "message": f"Negotiation failed: {exc}"})
                        continue

                    if current_pc.localDescription is not None:
                        await ws.send_json(
                            {
                                "type": "answer",
                                "sdp": current_pc.localDescription.sdp,
                                "sdpType": current_pc.localDescription.type,
                            }
                        )
                        logger.info("Sent SDP answer to %s", request.remote)

                elif msg_type == "ice":
                    try:
                        await _handle_ice_candidate(pc, data)
                    except Exception as exc:
                        logger.warning("Ignoring invalid ICE candidate from %s: %s", request.remote, exc)

                elif msg_type == "quality":
                    if video_track is None:
                        await ws.send_json({"type": "error", "message": "No active video track"})
                        continue
                    try:
                        profile = video_track.set_profile(
                            max_width=data.get("max_width"),
                            max_height=data.get("max_height"),
                            fps=data.get("fps"),
                        )
                    except (TypeError, ValueError) as exc:
                        await ws.send_json({"type": "error", "message": f"Invalid quality profile: {exc}"})
                        continue
                    await ws.send_json({"type": "quality_ack", **profile})

                else:
                    await ws.send_json({"type": "echo", "data": data})

            elif msg.type == WSMsgType.ERROR:
                logger.warning("WS error from %s: %s", request.remote, ws.exception())
                break
    finally:
        await _close_peer_connection(pc, video_track, pcs, input_injector)
        if cleanup_tasks:
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)

    logger.info("WS client disconnected from %s (close_code=%s)", request.remote, ws.close_code)
    return ws


def create_app(config: dict[str, Any]) -> web.Application:
    app = web.Application()
    pin = str(config.get("pin", ""))
    if not pin:
        raise ValueError("Configuration must define a non-empty 'pin'.")
    app["config"] = config
    app["pin"] = pin
    app["pcs"] = {}
    app["codec_info"] = configure_codecs(
        prefer_nvenc=bool(config.get("prefer_nvenc", True)),
        default_bitrate=int(config.get("default_bitrate", 8_000_000)),
        max_bitrate=int(config.get("max_bitrate", 25_000_000)),
        max_fps=int(config.get("max_fps", 120)),
    )
    rl_cfg = config.get("auth_rate_limit")
    if isinstance(rl_cfg, dict):
        app["rate_limiter"] = AuthRateLimiter(
            max_failures=int(rl_cfg.get("max_failures", 5)),
            window_seconds=float(rl_cfg.get("window_seconds", 300)),
            lockout_seconds=float(rl_cfg.get("lockout_seconds", 900)),
        )
    else:
        app["rate_limiter"] = AuthRateLimiter()
    try:
        app["input_injector"] = WinInputInjector()
    except Exception as exc:
        logger.warning("Failed to initialize WinInputInjector: %s", exc)
        app["input_injector"] = None
    app.on_shutdown.append(_on_shutdown)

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
