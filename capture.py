"""DXCam screen capture VideoStreamTrack for HomeDesk WebRTC streaming."""

from __future__ import annotations

import asyncio
from fractions import Fraction
import logging
import threading
import time
from typing import Any

import av
import dxcam
import numpy as np
from aiortc import VideoStreamTrack
from aiortc.mediastreams import MediaStreamError

logger = logging.getLogger("homedesk.capture")

VIDEO_CLOCK_RATE = 90000
VIDEO_TIME_BASE = Fraction(1, VIDEO_CLOCK_RATE)


def compute_target_size(
    src_width: int,
    src_height: int,
    max_width: int | None,
    max_height: int | None,
) -> tuple[int, int]:
    """Compute aspect-ratio-preserving even dimensions without upscaling."""
    scale = 1.0
    if max_width is not None and max_width > 0 and src_width > max_width:
        scale = min(scale, max_width / src_width)
    if max_height is not None and max_height > 0 and src_height > max_height:
        scale = min(scale, max_height / src_height)

    target_w = max(2, int(src_width * scale) & ~1)
    target_h = max(2, int(src_height * scale) & ~1)
    return target_w, target_h


class _CameraEntry:
    __slots__ = ("camera", "ref_count", "width", "height")

    def __init__(self, camera: Any) -> None:
        self.camera = camera
        self.ref_count = 1
        self.width = int(camera.width)
        self.height = int(camera.height)


class SharedCameraManager:
    """Reference-counted DXCam manager keyed by monitor_index.

    Prevents DXGI Desktop Duplication conflicts across reconnects or
    overlapping peer connections.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[int, _CameraEntry] = {}

    def acquire(self, monitor_index: int) -> tuple[int, int]:
        """Acquire a shared camera for monitor_index and return (width, height)."""
        with self._lock:
            entry = self._entries.get(monitor_index)
            if entry is not None:
                entry.ref_count += 1
                logger.debug(
                    "Reusing DXCam for monitor %d (refs=%d)",
                    monitor_index,
                    entry.ref_count,
                )
                return entry.width, entry.height

            logger.info(
                "Creating DXCam for monitor %d (output_color=RGB, processor_backend=numpy)",
                monitor_index,
            )
            cam = dxcam.create(
                output_idx=monitor_index,
                output_color="RGB",
                processor_backend="numpy",
            )
            entry = _CameraEntry(cam)
            self._entries[monitor_index] = entry
            logger.info(
                "DXCam ready for monitor %d (%dx%d)",
                monitor_index,
                entry.width,
                entry.height,
            )
            return entry.width, entry.height

    def grab(self, monitor_index: int) -> np.ndarray | None:
        """Grab the latest RGB frame or None if desktop has not changed."""
        with self._lock:
            entry = self._entries.get(monitor_index)
            if entry is None:
                return None
            return entry.camera.grab()

    def release(self, monitor_index: int) -> None:
        """Decrement refcount and release DXCam when unused."""
        with self._lock:
            entry = self._entries.get(monitor_index)
            if entry is None:
                return
            entry.ref_count -= 1
            if entry.ref_count <= 0:
                self._entries.pop(monitor_index, None)
                try:
                    entry.camera.release()
                except Exception as exc:
                    logger.warning(
                        "Error releasing DXCam for monitor %d: %s",
                        monitor_index,
                        exc,
                    )
                else:
                    logger.info("Released DXCam for monitor %d", monitor_index)
            else:
                logger.debug(
                    "Decremented DXCam refcount for monitor %d (refs=%d)",
                    monitor_index,
                    entry.ref_count,
                )


camera_manager = SharedCameraManager()


class ScreenVideoTrack(VideoStreamTrack):
    """WebRTC VideoStreamTrack capturing a Windows monitor via dxcam."""

    kind = "video"

    def __init__(
        self,
        monitor_index: int = 0,
        fps: int = 60,
        max_width: int | None = 2560,
        max_height: int | None = 1440,
    ) -> None:
        super().__init__()
        self._monitor_index = int(monitor_index)
        self._native_width, self._native_height = camera_manager.acquire(
            self._monitor_index
        )
        self._fps = max(1, min(120, int(fps)))
        self._max_width = int(max_width) if max_width is not None else None
        self._max_height = int(max_height) if max_height is not None else None
        self._last_frame: np.ndarray | None = None
        self._last_formatted_frame: av.VideoFrame | None = None
        self._last_target_size: tuple[int, int] | None = None
        self._stopped = False

        self._start_time: float | None = None
        self._next_frame_time: float | None = None
        self._last_pts: int = -1

    @property
    def native_size(self) -> tuple[int, int]:
        return self._native_width, self._native_height

    @property
    def profile(self) -> dict[str, int | None]:
        return {
            "max_width": self._max_width,
            "max_height": self._max_height,
            "fps": self._fps,
        }

    def set_profile(
        self,
        max_width: int | None = None,
        max_height: int | None = None,
        fps: int | None = None,
    ) -> dict[str, int | None]:
        """Dynamically update target max dimensions and frame rate."""
        if max_width is not None:
            self._max_width = max(2, int(max_width))
        if max_height is not None:
            self._max_height = max(2, int(max_height))
        if fps is not None:
            self._fps = max(1, min(120, int(fps)))
            self._next_frame_time = time.monotonic()

        target_w, target_h = compute_target_size(
            self._native_width,
            self._native_height,
            self._max_width,
            self._max_height,
        )
        if (target_w, target_h) != self._last_target_size:
            self._last_formatted_frame = None
            self._last_target_size = None
        logger.info(
            "Updated ScreenVideoTrack profile: max=%sx%s -> target=%dx%d @ %d fps",
            self._max_width,
            self._max_height,
            target_w,
            target_h,
            self._fps,
        )
        return {
            "max_width": self._max_width,
            "max_height": self._max_height,
            "fps": self._fps,
            "width": target_w,
            "height": target_h,
        }

    def _capture_and_format_frame(self) -> av.VideoFrame:
        captured = camera_manager.grab(self._monitor_index)
        if captured is not None:
            self._last_frame = captured
            src_h, src_w = captured.shape[0], captured.shape[1]
            target_w, target_h = compute_target_size(
                src_w, src_h, self._max_width, self._max_height
            )
            frame = av.VideoFrame.from_ndarray(captured, format="rgb24")
            if target_w != frame.width or target_h != frame.height:
                frame = frame.reformat(width=target_w, height=target_h)
            self._last_formatted_frame = frame
            self._last_target_size = (target_w, target_h)
            return frame

        if self._last_frame is not None:
            src_h, src_w = self._last_frame.shape[0], self._last_frame.shape[1]
        else:
            src_w, src_h = self._native_width, self._native_height

        target_w, target_h = compute_target_size(
            src_w, src_h, self._max_width, self._max_height
        )
        if (
            self._last_formatted_frame is not None
            and self._last_target_size == (target_w, target_h)
        ):
            return self._last_formatted_frame

        if self._last_frame is None:
            self._last_frame = np.zeros(
                (self._native_height, self._native_width, 3), dtype=np.uint8
            )

        frame = av.VideoFrame.from_ndarray(self._last_frame, format="rgb24")
        if target_w != frame.width or target_h != frame.height:
            frame = frame.reformat(width=target_w, height=target_h)
        self._last_formatted_frame = frame
        self._last_target_size = (target_w, target_h)
        return frame

    async def recv(self) -> av.VideoFrame:
        if self._stopped or self.readyState != "live":
            raise MediaStreamError

        frame_interval = 1.0 / self._fps
        now = time.monotonic()
        if self._start_time is None:
            self._start_time = now
            self._next_frame_time = now
            await asyncio.sleep(0)
        elif self._next_frame_time is not None:
            wait = self._next_frame_time - now
            if wait > 0:
                await asyncio.sleep(wait)
            else:
                await asyncio.sleep(0.003)
            now = time.monotonic()

        if self._stopped or self.readyState != "live":
            raise MediaStreamError

        # Advance next scheduled frame time without runaway catch-up bursts.
        if self._next_frame_time is None or now - self._next_frame_time > frame_interval:
            self._next_frame_time = now + frame_interval
        else:
            self._next_frame_time += frame_interval

        frame = await asyncio.to_thread(self._capture_and_format_frame)

        if self._stopped or self.readyState != "live":
            raise MediaStreamError

        pts = int((now - self._start_time) * VIDEO_CLOCK_RATE)
        if pts <= self._last_pts:
            pts = self._last_pts + 1
        self._last_pts = pts

        frame.pts = pts
        frame.time_base = VIDEO_TIME_BASE
        return frame

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        camera_manager.release(self._monitor_index)
        super().stop()
