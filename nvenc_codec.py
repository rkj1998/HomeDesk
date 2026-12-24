"""RTX NVENC H.264 hardware encoder integration and bitrate tuning for aiortc."""

from __future__ import annotations

from collections.abc import Iterator
from fractions import Fraction
import logging
from typing import Any

import av
from av.video.frame import PictureType
import aiortc.codecs.h264 as h264_codec
import aiortc.codecs.vpx as vpx_codec

logger = logging.getLogger("homedesk.codec")

_nvenc_available_cache: bool | None = None
_active_codec_state: dict[str, Any] = {
    "nvenc_enabled": False,
    "default_bitrate": h264_codec.DEFAULT_BITRATE,
    "max_bitrate": h264_codec.MAX_BITRATE,
    "max_fps": h264_codec.MAX_FRAME_RATE,
}

_NVENC_OPTIONS: dict[str, str] = {
    "preset": "p1",
    "tune": "ull",
    "zerolatency": "1",
    "rc": "cbr",
    "bf": "0",
    "delay": "0",
    "forced-idr": "1",
    "profile": "baseline",
}

_X264_OPTIONS: dict[str, str] = {
    "preset": "ultrafast",
    "tune": "zerolatency",
}


def probe_nvenc_available() -> bool:
    """Probe whether h264_nvenc can open and encode a tiny frame. Result is cached."""
    global _nvenc_available_cache
    if _nvenc_available_cache is not None:
        return _nvenc_available_cache

    try:
        ctx = av.CodecContext.create("h264_nvenc", "w")
        ctx.width = 256
        ctx.height = 256
        ctx.pix_fmt = "yuv420p"
        ctx.framerate = Fraction(60, 1)
        ctx.time_base = Fraction(1, 60)
        ctx.bit_rate = 1_000_000
        ctx.max_b_frames = 0
        ctx.options = {
            "preset": "p1",
            "tune": "ull",
            "zerolatency": "1",
            "delay": "0",
            "bf": "0",
        }
        ctx.open()
        _nvenc_available_cache = True
        logger.info("NVENC probe succeeded: h264_nvenc hardware encoding is available")
    except Exception as exc:
        _nvenc_available_cache = False
        logger.info("NVENC probe failed (%s); will fall back to libx264", exc)

    return _nvenc_available_cache


def _create_h264_context(
    width: int,
    height: int,
    target_bitrate: int,
    max_fps: int,
    use_nvenc: bool,
) -> tuple[av.CodecContext, bool]:
    """Create and open an H.264 encoder context (h264_nvenc with libx264 fallback)."""
    if use_nvenc:
        try:
            ctx = av.CodecContext.create("h264_nvenc", "w")
            ctx.width = width
            ctx.height = height
            ctx.bit_rate = target_bitrate
            ctx.pix_fmt = "yuv420p"
            ctx.framerate = Fraction(max_fps, 1)
            ctx.time_base = Fraction(1, max_fps)
            ctx.max_b_frames = 0
            ctx.options = dict(_NVENC_OPTIONS)
            ctx.open()
            logger.info(
                "Opened h264_nvenc encoder (%dx%d @ %dfps, %.2f Mbps)",
                width,
                height,
                max_fps,
                target_bitrate / 1_000_000,
            )
            return ctx, True
        except Exception as exc:
            logger.warning(
                "Failed to open h264_nvenc (%dx%d): %s; falling back to libx264",
                width,
                height,
                exc,
            )

    ctx = av.CodecContext.create("libx264", "w")
    ctx.width = width
    ctx.height = height
    ctx.bit_rate = target_bitrate
    ctx.pix_fmt = "yuv420p"
    ctx.framerate = Fraction(max_fps, 1)
    ctx.time_base = Fraction(1, max_fps)
    ctx.max_b_frames = 0
    ctx.options = dict(_X264_OPTIONS)
    ctx.profile = "Baseline"
    ctx.open()
    logger.info(
        "Opened libx264 encoder (%dx%d @ %dfps, %.2f Mbps)",
        width,
        height,
        max_fps,
        target_bitrate / 1_000_000,
    )
    return ctx, False


def configure_codecs(
    prefer_nvenc: bool = True,
    default_bitrate: int = 8_000_000,
    max_bitrate: int = 25_000_000,
    max_fps: int = 120,
) -> dict[str, Any]:
    """Raise WebRTC bitrate/FPS limits and patch H264Encoder to use h264_nvenc when available."""
    default_br = max(500_000, int(default_bitrate))
    max_br = max(default_br, int(max_bitrate))
    fps_limit = max(1, int(max_fps))

    h264_codec.DEFAULT_BITRATE = default_br
    h264_codec.MAX_BITRATE = max_br
    h264_codec.MAX_FRAME_RATE = fps_limit

    vpx_codec.DEFAULT_BITRATE = 4_000_000
    vpx_codec.MAX_BITRATE = 15_000_000

    use_nvenc = bool(prefer_nvenc) and probe_nvenc_available()

    def _encode_frame(
        self: h264_codec.H264Encoder,
        frame: av.VideoFrame,
        *,
        force_keyframe: bool,
        target_bitrate: int,
    ) -> Iterator[bytes]:
        if self.codec and (
            frame.width != self.codec.width
            or frame.height != self.codec.height
            or (
                self.codec.bit_rate
                and abs(target_bitrate - self.codec.bit_rate) / self.codec.bit_rate > 0.1
            )
        ):
            self.reset()

        if force_keyframe:
            frame.pict_type = PictureType.I
        else:
            frame.pict_type = PictureType.NONE

        if self.codec is None:
            self.codec, _used_nvenc = _create_h264_context(
                width=frame.width,
                height=frame.height,
                target_bitrate=target_bitrate,
                max_fps=fps_limit,
                use_nvenc=use_nvenc,
            )

        data_to_send = b""
        for packet in self.codec.encode(frame):
            data_to_send += bytes(packet)

        if data_to_send:
            yield from self._split_bitstream(data_to_send)

    h264_codec.H264Encoder._encode_frame = _encode_frame  # type: ignore[method-assign]

    _active_codec_state.update(
        {
            "nvenc_enabled": use_nvenc,
            "default_bitrate": default_br,
            "max_bitrate": max_br,
            "max_fps": fps_limit,
        }
    )
    logger.info(
        "Configured WebRTC codecs: h264_nvenc=%s, default_bitrate=%.1f Mbps, "
        "max_bitrate=%.1f Mbps, max_fps=%d",
        use_nvenc,
        default_br / 1_000_000,
        max_br / 1_000_000,
        fps_limit,
    )
    return dict(_active_codec_state)
