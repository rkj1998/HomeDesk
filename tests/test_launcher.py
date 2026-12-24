"""Unit and integration tests for HomeDesk launcher module."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import uuid
from pathlib import Path
from unittest import mock

if os.name == "nt":
    from ctypes import wintypes

from cryptography import x509
from PIL import Image

import launcher
from scripts import gen_cert

BASE_DIR = Path(__file__).resolve().parent.parent


class TestLauncherHelpers(unittest.TestCase):
    def test_detect_network_interfaces_includes_all_interfaces(self) -> None:
        ifaces = launcher.detect_network_interfaces()
        self.assertIsInstance(ifaces, list)
        self.assertGreaterEqual(len(ifaces), 1)
        for item in ifaces:
            self.assertIn("label", item)
            self.assertIn("ip", item)
            self.assertIn("name", item)
            self.assertIn("kind", item)
        ips = [item["ip"] for item in ifaces]
        self.assertIn("0.0.0.0", ips)

    def test_classify_interface_tailscale(self) -> None:
        self.assertEqual(launcher._classify_interface("Tailscale"), "Tailscale")
        self.assertEqual(launcher._classify_interface("Tailscale Tunnel"), "Tailscale")

    def test_detect_tailscale_info_mocked(self) -> None:
        payload = json.dumps(
            {
                "BackendState": "Running",
                "Self": {
                    "TailscaleIPs": ["100.116.27.22", "fd7a:115c:a1e0::1"],
                    "DNSName": "wolfe.tail9afb30.ts.net.",
                },
            }
        )
        completed = subprocess.CompletedProcess(
            args=["tailscale", "status", "--json"],
            returncode=0,
            stdout=payload,
            stderr="",
        )
        with mock.patch("launcher.subprocess.run", return_value=completed):
            info = launcher.detect_tailscale_info()
        self.assertEqual(
            info,
            {"ip": "100.116.27.22", "dns_name": "wolfe.tail9afb30.ts.net"},
        )

        stopped = subprocess.CompletedProcess(
            args=["tailscale", "status", "--json"],
            returncode=0,
            stdout=json.dumps({"BackendState": "Stopped"}),
            stderr="",
        )
        with mock.patch("launcher.subprocess.run", return_value=stopped):
            self.assertIsNone(launcher.detect_tailscale_info())

    def test_gen_cert_includes_extra_dns_san(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cert_path = tmp_path / "cert.pem"
            key_path = tmp_path / "key.pem"
            dns_names, _ = gen_cert.generate_self_signed_cert(
                cert_path=cert_path,
                key_path=key_path,
                extra_ips=["100.116.27.22"],
                days=30,
                extra_dns=["wolfe.tail9afb30.ts.net"],
            )
            self.assertIn("wolfe.tail9afb30.ts.net", dns_names)
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            san_dns = san.get_values_for_type(x509.DNSName)
            self.assertIn("localhost", san_dns)
            self.assertIn("wolfe.tail9afb30.ts.net", san_dns)

    def test_load_or_init_and_save_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            example = tmp_path / "config.example.json"
            example.write_text(
                json.dumps({"host": "0.0.0.0", "port": 9443, "pin": "PLACEHOLDER"}),
                encoding="utf-8",
            )

            cfg = launcher.load_or_init_config(tmp_path)
            self.assertEqual(cfg["port"], 9443)
            self.assertEqual(len(cfg["pin"]), 8)
            self.assertNotEqual(cfg["pin"], "PLACEHOLDER")
            self.assertTrue((tmp_path / "config.local.json").is_file())

            cfg["port"] = 9555
            launcher.save_config(tmp_path, cfg)
            reloaded = launcher.load_or_init_config(tmp_path)
            self.assertEqual(reloaded["port"], 9555)
            self.assertEqual(reloaded["pin"], cfg["pin"])

    def test_cert_covers_ip_and_ensure_cert_for_ip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            scripts_dir = tmp_path / "scripts"
            scripts_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BASE_DIR / "scripts" / "gen_cert.py", scripts_dir / "gen_cert.py")

            cfg = {
                "cert_file": "certs/test.pem",
                "key_file": "certs/test.key",
            }
            cert_path = tmp_path / "certs" / "test.pem"
            py_exe = Path(sys.executable)

            self.assertFalse(launcher.cert_covers_ip(cert_path, "192.0.2.10"))

            regen1, msg1 = launcher.ensure_cert_for_ip(tmp_path, cfg, "192.0.2.10", py_exe)
            self.assertTrue(regen1)
            self.assertIn("192.0.2.10", msg1)
            self.assertTrue(launcher.cert_covers_ip(cert_path, "192.0.2.10"))
            self.assertTrue(launcher.cert_covers_ip(cert_path, "0.0.0.0"))
            self.assertFalse(launcher.cert_covers_ip(cert_path, "198.51.100.42"))

            regen2, _ = launcher.ensure_cert_for_ip(tmp_path, cfg, "192.0.2.10", py_exe)
            self.assertFalse(regen2)

            regen3, _ = launcher.ensure_cert_for_ip(tmp_path, cfg, "198.51.100.42", py_exe)
            self.assertTrue(regen3)
            self.assertTrue(launcher.cert_covers_ip(cert_path, "198.51.100.42"))

    def test_validate_pin(self) -> None:
        invalid_pins = [
            "",
            "123",
            "a" * 33,
            "good pin",
            "pin\twith\ttab",
            "pin\nnewline",
            "bad\x00pin",
            "café",
        ]
        for pin in invalid_pins:
            ok, msg = launcher.validate_pin(pin)
            self.assertFalse(ok, f"Expected PIN {pin!r} to be rejected")
            self.assertTrue(msg, f"Expected error message for PIN {pin!r}")

        valid_pins = [
            "1234",
            "ABCD1234",
            "My-Desk_2026!",
            "x" * 32,
        ]
        for pin in valid_pins:
            ok, msg = launcher.validate_pin(pin)
            self.assertTrue(ok, f"Expected PIN {pin!r} to be accepted, got: {msg}")
            self.assertEqual(msg, "")

    def test_generate_qr_image_and_tray_icon(self) -> None:
        qr = launcher.generate_qr_image("https://192.168.1.10:8443", size=180)
        self.assertIsInstance(qr, Image.Image)
        self.assertEqual(qr.size, (180, 180))

        icon_on = launcher.create_tray_icon_image(True)
        icon_off = launcher.create_tray_icon_image(False)
        self.assertIsInstance(icon_on, Image.Image)
        self.assertIsInstance(icon_off, Image.Image)
        self.assertEqual(icon_on.size, (64, 64))
        self.assertEqual(icon_off.size, (64, 64))
        self.assertNotEqual(icon_on.tobytes(), icon_off.tobytes())

    def test_acquire_single_instance_mutex(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows mutex test")
        mutex_name = f"Local\\HomeDeskLauncherTest_{uuid.uuid4().hex}"
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        first_ok, first_handle = launcher.acquire_single_instance_mutex(mutex_name)
        try:
            self.assertTrue(first_ok)
            self.assertTrue(first_handle)

            second_ok, second_handle = launcher.acquire_single_instance_mutex(mutex_name)
            try:
                self.assertFalse(second_ok)
            finally:
                if second_handle:
                    kernel32.CloseHandle(second_handle)
        finally:
            if first_handle:
                kernel32.CloseHandle(first_handle)


class TestLauncherGUI(unittest.TestCase):
    def test_app_renders_and_toggles_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shutil.copy2(BASE_DIR / "config.example.json", tmp_path / "config.example.json")

            app = launcher.HomeDeskLauncherApp(base_dir=tmp_path, enable_tray=False)
            try:
                app.update_idletasks()
                self.assertFalse(app._pin_visible)
                self.assertFalse(app._logs_visible)

                app._toggle_pin_visibility()
                app.update_idletasks()
                self.assertTrue(app._pin_visible)

                app._toggle_logs()
                app.append_log("test log entry")
                app.update_idletasks()
                self.assertTrue(app._logs_visible)

                app._toggle_logs()
                app.update_idletasks()
                self.assertFalse(app._logs_visible)
            finally:
                app._quit_app()

    def test_custom_pin_save_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shutil.copy2(BASE_DIR / "config.example.json", tmp_path / "config.example.json")

            app = launcher.HomeDeskLauncherApp(base_dir=tmp_path, enable_tray=False)
            try:
                app.update_idletasks()
                original_pin = str(app.config_data["pin"])

                # Invalid PIN should fail and leave saved PIN unchanged.
                app.pin_entry.delete(0, "end")
                app.pin_entry.insert(0, "a b")
                self.assertFalse(app._save_custom_pin())
                self.assertEqual(app.config_data["pin"], original_pin)
                reloaded = launcher.load_or_init_config(tmp_path)
                self.assertEqual(reloaded["pin"], original_pin)

                # Toggling visibility should preserve unsaved edits in pin_entry.
                app.pin_entry.delete(0, "end")
                app.pin_entry.insert(0, "Custom!2026")
                app._toggle_pin_visibility()
                self.assertEqual(app.pin_entry.get(), "Custom!2026")
                self.assertEqual(app.pin_entry.cget("show"), "")
                app._toggle_pin_visibility()
                self.assertEqual(app.pin_entry.get(), "Custom!2026")
                self.assertEqual(app.pin_entry.cget("show"), "•")

                # Valid custom PIN should persist to config.local.json.
                self.assertTrue(app._save_custom_pin())
                self.assertEqual(app.config_data["pin"], "Custom!2026")
                reloaded = launcher.load_or_init_config(tmp_path)
                self.assertEqual(reloaded["pin"], "Custom!2026")
            finally:
                app._quit_app()

    def test_port_in_use_log_detection_updates_badge_and_expands_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shutil.copy2(BASE_DIR / "config.example.json", tmp_path / "config.example.json")

            app = launcher.HomeDeskLauncherApp(base_dir=tmp_path, enable_tray=False)
            try:
                app.update_idletasks()
                port = app._configured_port()
                self.assertFalse(app._logs_visible)
                self.assertFalse(app._port_in_use_error)

                app.append_log(
                    "ERROR: [Errno 10048] error while attempting to bind on address ('0.0.0.0', 8443)"
                )
                app.update_idletasks()

                self.assertTrue(app._port_in_use_error)
                self.assertTrue(app._logs_visible)
                expected_badge = f"● Port {port} already in use"
                self.assertEqual(app.status_badge.cget("text"), expected_badge)
                self.assertEqual(app.status_badge.cget("text_color"), "#f87171")

                # Preserved when _update_status_ui(False) runs as server.py exits.
                app._update_status_ui(False)
                self.assertEqual(app.status_badge.cget("text"), expected_badge)
                self.assertEqual(app.status_badge.cget("text_color"), "#f87171")

                # Cleared when server successfully transitions to running.
                app._update_status_ui(True)
                self.assertFalse(app._port_in_use_error)
            finally:
                app._quit_app()


class TestServerController(unittest.TestCase):
    def test_start_health_check_and_stop(self) -> None:
        logs: list[str] = []
        cfg = launcher.load_or_init_config(BASE_DIR)
        port = int(cfg.get("port", 8443))

        controller = launcher.ServerController(
            base_dir=BASE_DIR,
            python_exe=launcher.find_python_executable(BASE_DIR),
            on_log=logs.append,
        )
        try:
            started = controller.start()
            self.assertTrue(started)
            self.assertTrue(controller.is_running)

            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE

            deadline = time.monotonic() + 15.0
            status_code = None
            last_error: Exception | None = None
            while time.monotonic() < deadline:
                if not controller.is_running:
                    self.fail(f"server.py exited prematurely. Logs:\n" + "\n".join(logs))
                try:
                    with urllib.request.urlopen(
                        f"https://127.0.0.1:{port}/health",
                        context=ctx,
                        timeout=2.0,
                    ) as resp:
                        status_code = resp.status
                        break
                except Exception as exc:
                    last_error = exc
                    time.sleep(0.25)

            self.assertEqual(
                status_code,
                200,
                f"Expected HTTPS GET /health to return 200 (last_error={last_error}). Logs:\n"
                + "\n".join(logs),
            )
        finally:
            controller.stop(timeout=5.0)

        self.assertFalse(controller.is_running)


if __name__ == "__main__":
    unittest.main()
