"""Tests for NVENC H.264 encoder configuration and encoding."""

from __future__ import annotations

from fractions import Fraction
import unittest

import av
import numpy as np
from aiortc.codecs.base import EncoderConfig
import aiortc.codecs.h264 as h264_codec
import aiortc.codecs.vpx as vpx_codec

from nvenc_codec import configure_codecs, probe_nvenc_available


def _make_yuv420p_frame(width: int, height: int, pts: int, fill_value: int = 80) -> av.VideoFrame:
    rgb = np.full((height, width, 3), fill_value, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(
        width=width, height=height, format="yuv420p"
    )
    frame.pts = pts
    frame.time_base = Fraction(1, 90000)
    return frame


class TestNvencCodec(unittest.TestCase):
    def test_configure_codecs_raises_limits(self) -> None:
        info = configure_codecs(
            prefer_nvenc=True,
            default_bitrate=8_000_000,
            max_bitrate=25_000_000,
            max_fps=120,
        )
        self.assertEqual(h264_codec.DEFAULT_BITRATE, 8_000_000)
        self.assertEqual(h264_codec.MAX_BITRATE, 25_000_000)
        self.assertEqual(h264_codec.MAX_FRAME_RATE, 120)
        self.assertEqual(vpx_codec.DEFAULT_BITRATE, 4_000_000)
        self.assertEqual(vpx_codec.MAX_BITRATE, 15_000_000)
        self.assertEqual(info["default_bitrate"], 8_000_000)
        self.assertEqual(info["max_bitrate"], 25_000_000)
        self.assertEqual(info["max_fps"], 120)
        self.assertEqual(info["nvenc_enabled"], probe_nvenc_available())

    def test_h264_encoder_1440p_and_midstream_resize(self) -> None:
        info = configure_codecs(
            prefer_nvenc=True,
            default_bitrate=8_000_000,
            max_bitrate=25_000_000,
            max_fps=120,
        )
        encoder = h264_codec.H264Encoder()
        cfg = EncoderConfig(target_bitrate=12_000_000, max_payload_size=1200)

        frame_1440 = _make_yuv420p_frame(2560, 1440, pts=0, fill_value=64)
        payloads, timestamp = encoder.encode(frame_1440, config=cfg, force_keyframe=True)
        self.assertTrue(payloads, "Expected non-empty RTP payloads for 2560x1440 keyframe")
        self.assertEqual(timestamp, 0)
        self.assertIsNotNone(encoder.codec)
        self.assertEqual(encoder.codec.width, 2560)
        self.assertEqual(encoder.codec.height, 1440)
        if info["nvenc_enabled"]:
            self.assertEqual(encoder.codec.name, "h264_nvenc")

        # Mid-stream resize to 1280x720 + bitrate change >10%.
        cfg_720 = EncoderConfig(target_bitrate=6_000_000, max_payload_size=1200)
        frame_720 = _make_yuv420p_frame(1280, 720, pts=750, fill_value=140)
        payloads_720, ts_720 = encoder.encode(frame_720, config=cfg_720, force_keyframe=True)
        self.assertTrue(payloads_720, "Expected non-empty RTP payloads after resize to 1280x720")
        self.assertEqual(ts_720, 750)
        self.assertEqual(encoder.codec.width, 1280)
        self.assertEqual(encoder.codec.height, 720)
        self.assertEqual(encoder.codec.bit_rate, 6_000_000)

        encoder.reset()
        self.assertIsNone(encoder.codec)

    def test_libx264_fallback_when_nvenc_disabled(self) -> None:
        info = configure_codecs(prefer_nvenc=False)
        self.assertFalse(info["nvenc_enabled"])
        encoder = h264_codec.H264Encoder()
        cfg = EncoderConfig(target_bitrate=4_000_000, max_payload_size=1200)
        frame = _make_yuv420p_frame(640, 360, pts=0, fill_value=100)
        payloads, _ts = encoder.encode(frame, config=cfg, force_keyframe=True)
        self.assertTrue(payloads)
        self.assertEqual(encoder.codec.name, "libx264")
        encoder.reset()


if __name__ == "__main__":
    unittest.main()
