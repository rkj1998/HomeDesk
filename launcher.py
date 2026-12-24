"""HomeDesk Windows GUI launcher and system tray control panel."""

from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from typing import Any, Callable

if os.name == "nt":
    from ctypes import wintypes

import customtkinter as ctk
import psutil
import qrcode
from cryptography import x509
from PIL import Image, ImageDraw

try:
    import pystray
except Exception:  # pragma: no cover - optional at import time on headless envs
    pystray = None

BASE_DIR = Path(__file__).resolve().parent
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
DEFAULT_PORT = 8443
ALL_INTERFACES_LABEL = "All Interfaces (0.0.0.0)"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9


def acquire_single_instance_mutex(
    name: str = "Local\\HomeDeskLauncherSingleInstance",
) -> tuple[bool, Any]:
    """Acquire a named Windows mutex to prevent duplicate launcher instances."""
    if os.name != "nt":
        return True, None

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, name)
    last_error = ctypes.get_last_error()
    if not handle:
        return False, None
    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False, None
    return True, handle


def _focus_existing_window(title: str = "HomeDesk Control Panel") -> bool:
    """Restore and focus an existing launcher window by title."""
    if os.name != "nt":
        return False

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True

_VPN_KEYWORDS = (
    "vpn",
    "tailscale",
    "zerotier",
    "wireguard",
    "wg",
    "tap",
    "tun",
    "virtual",
    "vethernet",
    "hyper-v",
    "vmware",
    "vbox",
    "docker",
    "wsl",
    "nord",
    "proton",
    "mullvad",
    "loopback",
    "hamachi",
    "radmin",
)
_WIFI_KEYWORDS = ("wi-fi", "wifi", "wlan", "wireless")
_ETH_KEYWORDS = ("ethernet", "eth", "lan")


def _classify_interface(name: str) -> str:
    lower = name.lower()
    if "tailscale" in lower:
        return "Tailscale"
    if any(k in lower for k in _WIFI_KEYWORDS):
        return "Wi-Fi"
    if any(k in lower for k in _VPN_KEYWORDS):
        return "VPN/Virtual"
    if any(k in lower for k in _ETH_KEYWORDS):
        return "Ethernet"
    return "LAN"


def detect_tailscale_info() -> dict[str, str] | None:
    """Return Tailscale IPv4 and MagicDNS name when Tailscale is running."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 2,
    }
    if os.name == "nt" and CREATE_NO_WINDOW:
        kwargs["creationflags"] = CREATE_NO_WINDOW

    try:
        proc = subprocess.run(["tailscale", "status", "--json"], **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0:
        return None

    try:
        data = json.loads(proc.stdout)
    except (TypeError, ValueError):
        return None

    if not isinstance(data, dict) or data.get("BackendState") != "Running":
        return None

    self_info = data.get("Self")
    if not isinstance(self_info, dict):
        return None

    ipv4 = ""
    raw_ips = self_info.get("TailscaleIPs")
    if isinstance(raw_ips, list):
        for raw_ip in raw_ips:
            candidate = str(raw_ip).strip()
            try:
                addr = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Address):
                ipv4 = str(addr)
                break

    dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".")
    if not ipv4 and not dns_name:
        return None
    return {"ip": ipv4, "dns_name": dns_name}


def _is_usable_ipv4(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return (
        isinstance(addr, ipaddress.IPv4Address)
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_unspecified
        and not addr.is_multicast
    )


def detect_network_interfaces() -> list[dict[str, str]]:
    """Detect active, non-loopback, non-link-local IPv4 network interfaces."""
    entries: list[dict[str, str]] = []
    seen_ips: set[str] = set()

    try:
        addrs = psutil.net_if_addrs()
        stats = psutil.net_if_stats()
        for name, addr_list in addrs.items():
            if_stat = stats.get(name)
            if if_stat is not None and not if_stat.isup:
                continue
            for snic in addr_list:
                if snic.family != socket.AF_INET:
                    continue
                ip = snic.address
                if not _is_usable_ipv4(ip) or ip in seen_ips:
                    continue
                seen_ips.add(ip)
                kind = _classify_interface(name)
                entries.append(
                    {
                        "label": f"{kind} — {ip}",
                        "ip": ip,
                        "name": name,
                        "kind": kind,
                    }
                )
    except Exception:
        pass

    # Fallback via socket if psutil yielded nothing.
    if not entries:
        fallback_ips: list[str] = []
        try:
            hostname = socket.gethostname()
            for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
                ip = info[4][0]
                if _is_usable_ipv4(ip) and ip not in fallback_ips:
                    fallback_ips.append(ip)
        except OSError:
            pass
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                ip = sock.getsockname()[0]
                if _is_usable_ipv4(ip) and ip not in fallback_ips:
                    fallback_ips.insert(0, ip)
        except OSError:
            pass

        for ip in fallback_ips:
            if ip not in seen_ips:
                seen_ips.add(ip)
                entries.append(
                    {
                        "label": f"LAN — {ip}",
                        "ip": ip,
                        "name": "LAN",
                        "kind": "LAN",
                    }
                )

    priority = {"Wi-Fi": 0, "Ethernet": 1, "Tailscale": 2, "LAN": 3, "VPN/Virtual": 4}
    entries.sort(key=lambda item: (priority.get(item["kind"], 9), item["ip"]))

    entries.append(
        {
            "label": ALL_INTERFACES_LABEL,
            "ip": "0.0.0.0",
            "name": "All Interfaces",
            "kind": "All",
        }
    )
    return entries


def get_primary_lan_ip(interfaces: list[dict[str, str]] | None = None) -> str:
    """Return the preferred LAN IPv4 address for display/QR codes."""
    ifaces = interfaces if interfaces is not None else detect_network_interfaces()
    for item in ifaces:
        ip = item.get("ip", "")
        if ip and ip != "0.0.0.0":
            return ip
    return "127.0.0.1"


def generate_pin() -> str:
    """Generate a CSPRNG 8-character uppercase hex PIN."""
    return secrets.token_hex(4).upper()


def validate_pin(pin: str) -> tuple[bool, str]:
    """Validate a custom access PIN (4-32 printable non-whitespace ASCII chars)."""
    if not isinstance(pin, str) or len(pin) < 4:
        return False, "PIN must be at least 4 characters long."
    if len(pin) > 32:
        return False, "PIN must be 32 characters or fewer."
    if any(ch.isspace() for ch in pin):
        return False, "PIN cannot contain spaces or whitespace."
    if not all(33 <= ord(ch) <= 126 for ch in pin):
        return False, "PIN must contain only printable ASCII characters."
    return True, ""


def load_or_init_config(base_dir: Path) -> dict[str, Any]:
    """Load config.local.json, initializing from config.example.json if missing."""
    local_path = base_dir / "config.local.json"
    example_path = base_dir / "config.example.json"

    if local_path.is_file():
        with local_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"Configuration in {local_path} must be a JSON object.")
        return data

    if example_path.is_file():
        with example_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"Configuration in {example_path} must be a JSON object.")
    else:
        data = {
            "host": "0.0.0.0",
            "port": DEFAULT_PORT,
            "pin": "",
            "cert_file": "certs/homedesk.pem",
            "key_file": "certs/homedesk.key",
            "fps": 60,
            "max_width": 2560,
            "max_height": 1440,
            "monitor_index": 0,
        }

    data["pin"] = generate_pin()
    save_config(base_dir, data)
    return data


def save_config(base_dir: Path, config: dict[str, Any]) -> Path:
    """Persist configuration dictionary to config.local.json as UTF-8 JSON."""
    local_path = base_dir / "config.local.json"
    local_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(config, indent=2) + "\n"
    local_path.write_text(text, encoding="utf-8")
    return local_path


def cert_covers_ip(cert_path: Path, ip: str) -> bool:
    """Return True if the PEM certificate exists and its SAN covers ip."""
    if not cert_path.is_file():
        return False

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        san_ips = san.get_values_for_type(x509.IPAddress)
    except Exception:
        return False

    if not san_ips:
        return False

    if ip == "0.0.0.0":
        return any(not addr.is_unspecified for addr in san_ips)

    try:
        target = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return target in san_ips


def cert_covers_dns(cert_path: Path, dns_name: str) -> bool:
    """Return True if the PEM certificate exists and its SAN covers dns_name."""
    cleaned = dns_name.strip().rstrip(".").lower()
    if not cleaned or not cert_path.is_file():
        return False

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        san_dns = {name.strip().rstrip(".").lower() for name in san.get_values_for_type(x509.DNSName)}
    except Exception:
        return False

    return cleaned in san_dns


def _resolve_config_path(base_dir: Path, value: str, default: str) -> Path:
    path = Path(value or default)
    return path if path.is_absolute() else base_dir / path


def ensure_cert_for_ip(
    base_dir: Path,
    config: dict[str, Any],
    target_ip: str,
    python_exe: Path,
    extra_dns: list[str] | None = None,
) -> tuple[bool, str]:
    """Ensure the TLS cert and key exist and cover target_ip (and Tailscale SANs when applicable)."""
    cert_path = _resolve_config_path(
        base_dir, str(config.get("cert_file", "")), "certs/homedesk.pem"
    )
    key_path = _resolve_config_path(
        base_dir, str(config.get("key_file", "")), "certs/homedesk.key"
    )

    required_ips: list[str] = []
    if target_ip and target_ip != "0.0.0.0":
        required_ips.append(target_ip)

    required_dns: list[str] = []
    seen_dns: set[str] = set()
    if extra_dns:
        for raw_dns in extra_dns:
            cleaned = str(raw_dns).strip().rstrip(".")
            if cleaned and cleaned.lower() not in seen_dns:
                seen_dns.add(cleaned.lower())
                required_dns.append(cleaned)

    ts_info = detect_tailscale_info()
    if ts_info:
        ts_ip = ts_info.get("ip", "")
        ts_dns = ts_info.get("dns_name", "")
        bind_host = str(config.get("host", "")).strip()
        include_tailscale = (
            target_ip == "0.0.0.0"
            or bind_host == "0.0.0.0"
            or (bool(ts_ip) and (target_ip == ts_ip or bind_host == ts_ip))
        )
        if include_tailscale:
            if ts_ip and ts_ip not in required_ips:
                required_ips.append(ts_ip)
            if ts_dns and ts_dns.lower() not in seen_dns:
                seen_dns.add(ts_dns.lower())
                required_dns.append(ts_dns)

    cert_ok = (
        cert_path.is_file()
        and key_path.is_file()
        and cert_covers_ip(cert_path, target_ip)
        and all(cert_covers_ip(cert_path, ip) for ip in required_ips)
        and all(cert_covers_dns(cert_path, dns) for dns in required_dns)
    )
    if cert_ok:
        return False, f"TLS certificate already covers {target_ip}."

    gen_script = base_dir / "scripts" / "gen_cert.py"
    if not gen_script.is_file():
        raise FileNotFoundError(f"Certificate generator script not found: {gen_script}")

    cmd = [
        str(python_exe),
        str(gen_script),
        "--cert",
        str(cert_path),
        "--key",
        str(key_path),
    ]
    for ip in required_ips or [target_ip]:
        cmd.extend(["--ip", ip])
    for dns in required_dns:
        cmd.extend(["--dns", dns])

    proc = subprocess.run(
        cmd,
        cwd=str(base_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"Certificate generation failed (exit {proc.returncode}): {detail}"
        )

    msg = f"Generated TLS certificate covering {target_ip}."
    return True, msg


def generate_qr_image(url: str, size: int = 180) -> Image.Image:
    """Render a crisp QR code image for the given URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    if img.size != (size, size):
        img = img.resize((size, size), Image.Resampling.NEAREST)
    return img


def create_tray_icon_image(running: bool) -> Image.Image:
    """Draw a 64x64 system tray icon with monitor silhouette and status dot."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded badge background
    draw.rounded_rectangle(
        (2, 2, size - 3, size - 3),
        radius=14,
        fill=(24, 28, 36, 255),
        outline=(55, 65, 81, 255),
        width=2,
    )

    # Monitor screen bezel
    draw.rounded_rectangle(
        (12, 14, 52, 41),
        radius=4,
        fill=(38, 46, 61, 255),
        outline=(203, 213, 225, 255),
        width=2,
    )
    # Monitor stand neck & base
    draw.rectangle((29, 41, 35, 48), fill=(203, 213, 225, 255))
    draw.rounded_rectangle((22, 48, 42, 52), radius=2, fill=(203, 213, 225, 255))

    # Status indicator dot (green when running, gray when stopped)
    dot_color = (34, 197, 94, 255) if running else (107, 114, 128, 255)
    draw.ellipse(
        (42, 6, 58, 22),
        fill=dot_color,
        outline=(24, 28, 36, 255),
        width=2,
    )
    return img


def find_python_executable(base_dir: Path) -> Path:
    """Return the venv python.exe if present, else the current interpreter."""
    venv_py = base_dir / "venv" / "Scripts" / "python.exe"
    if venv_py.is_file():
        return venv_py
    return Path(sys.executable)


class ServerController:
    """Manages server.py as a background subprocess with live log streaming."""

    def __init__(
        self,
        base_dir: Path,
        python_exe: Path | None = None,
        on_log: Callable[[str], None] | None = None,
        on_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.python_exe = Path(python_exe) if python_exe else find_python_executable(self.base_dir)
        self._on_log = on_log
        self._on_state_change = on_state_change
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    def _emit_log(self, line: str) -> None:
        if self._on_log is not None:
            self._on_log(line.rstrip("\r\n"))

    def _emit_state(self, running: bool) -> None:
        if self._on_state_change is not None:
            self._on_state_change(running)

    def start(self) -> bool:
        """Start server.py if not already running. Returns True if newly started."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return False

            server_script = self.base_dir / "server.py"
            if not server_script.is_file():
                raise FileNotFoundError(f"Server script not found: {server_script}")

            cmd = [str(self.python_exe), "-u", str(server_script)]
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.base_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            self._process = proc

            reader = threading.Thread(
                target=self._read_output,
                args=(proc,),
                name="homedesk-server-log",
                daemon=True,
            )
            self._reader_thread = reader
            reader.start()

        self._emit_log(f"[launcher] Started server (PID {proc.pid}).")
        self._emit_state(True)
        return True

    def _read_output(self, proc: subprocess.Popen[str]) -> None:
        stream = proc.stdout
        if stream is not None:
            try:
                for line in iter(stream.readline, ""):
                    if not line:
                        break
                    self._emit_log(line)
            except Exception:
                pass
            finally:
                try:
                    stream.close()
                except Exception:
                    pass

        exit_code = proc.wait()
        became_stopped = False
        with self._lock:
            if self._process is proc:
                self._process = None
                became_stopped = True

        if became_stopped:
            self._emit_log(f"[launcher] Server exited with code {exit_code}.")
            self._emit_state(False)

    def stop(self, timeout: float = 5.0) -> bool:
        """Gracefully terminate server.py, force-killing after timeout."""
        with self._lock:
            proc = self._process
            if proc is None or proc.poll() is not None:
                self._process = None
                return False

        self._emit_log(f"[launcher] Stopping server (PID {proc.pid})...")
        try:
            proc.terminate()
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._emit_log(f"[launcher] Server did not exit in {timeout:.0f}s; killing...")
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass
        except OSError:
            pass

        with self._lock:
            if self._process is proc:
                self._process = None

        self._emit_log("[launcher] Server stopped.")
        self._emit_state(False)
        return True

    def restart(self, timeout: float = 5.0) -> None:
        """Stop server.py if running and start a fresh instance."""
        self.stop(timeout=timeout)
        self.start()


class HomeDeskLauncherApp(ctk.CTk):
    """Dark-mode Windows control panel for HomeDesk."""

    def __init__(
        self,
        base_dir: Path | None = None,
        enable_tray: bool = True,
    ) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        super().__init__()

        self.base_dir = Path(base_dir) if base_dir else BASE_DIR
        self.python_exe = find_python_executable(self.base_dir)
        self.enable_tray = enable_tray and (pystray is not None)
        self._quitting = False
        self._pin_visible = False
        self._logs_visible = False
        self._port_in_use_error = False
        self._qr_mode = "lan"
        self._qr_ctk_image: ctk.CTkImage | None = None
        self._tray_icon: Any | None = None
        self._tray_thread: threading.Thread | None = None

        self.config_data = load_or_init_config(self.base_dir)
        self.interfaces = detect_network_interfaces()
        self.tailscale_info = detect_tailscale_info()
        self.controller = ServerController(
            base_dir=self.base_dir,
            python_exe=self.python_exe,
            on_log=self._on_server_log_threadsafe,
            on_state_change=self._on_server_state_threadsafe,
        )

        self.title("HomeDesk Control Panel")
        self.geometry("480x780")
        self.minsize(440, 680)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

        self._build_ui()
        self._sync_interface_menu()
        self._refresh_access_display()
        self._update_status_ui(False)

        if self.enable_tray:
            self._start_tray_icon()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)

        # Header & Status Card
        header = ctk.CTkFrame(self, corner_radius=12)
        header.grid(row=0, column=0, padx=16, pady=(16, 8), sticky="ew")
        header.grid_columnconfigure(0, weight=1)

        title_lbl = ctk.CTkLabel(
            header,
            text="HomeDesk",
            font=ctk.CTkFont(size=22, weight="bold"),
        )
        title_lbl.grid(row=0, column=0, padx=16, pady=(12, 2), sticky="w")

        self.status_badge = ctk.CTkLabel(
            header,
            text="● Stopped",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#9ca3af",
        )
        self.status_badge.grid(row=1, column=0, padx=16, pady=(0, 12), sticky="w")

        # Network Interface Card
        net_frame = ctk.CTkFrame(self, corner_radius=12)
        net_frame.grid(row=1, column=0, padx=16, pady=8, sticky="ew")
        net_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            net_frame,
            text="Network Interface",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, padx=14, pady=(10, 4), sticky="w")

        self.iface_var = ctk.StringVar(value=ALL_INTERFACES_LABEL)
        self.iface_menu = ctk.CTkOptionMenu(
            net_frame,
            variable=self.iface_var,
            values=[item["label"] for item in self.interfaces],
            command=self._on_interface_selected,
        )
        self.iface_menu.grid(row=1, column=0, padx=(14, 6), pady=(0, 10), sticky="ew")

        self.port_var = ctk.StringVar(value=str(self.config_data.get("port", DEFAULT_PORT)))
        self.port_entry = ctk.CTkEntry(
            net_frame,
            textvariable=self.port_var,
            width=74,
            placeholder_text="8443",
        )
        self.port_entry.grid(row=1, column=1, padx=4, pady=(0, 10))
        self.port_entry.bind("<FocusOut>", lambda _e: self._on_port_changed())
        self.port_entry.bind("<Return>", lambda _e: self._on_port_changed())

        self.refresh_btn = ctk.CTkButton(
            net_frame,
            text="Refresh",
            width=76,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._refresh_interfaces,
        )
        self.refresh_btn.grid(row=1, column=2, padx=(6, 14), pady=(0, 10))

        # Access & Pairing Card
        pair_frame = ctk.CTkFrame(self, corner_radius=12)
        pair_frame.grid(row=2, column=0, padx=16, pady=8, sticky="ew")
        pair_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            pair_frame,
            text="Access & Pairing",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, padx=14, pady=(10, 4), sticky="w")

        # URL Row
        self.url_entry = ctk.CTkEntry(pair_frame, state="readonly")
        self.url_entry.grid(row=1, column=0, columnspan=2, padx=(14, 6), pady=4, sticky="ew")

        self.copy_url_btn = ctk.CTkButton(
            pair_frame,
            text="Copy URL",
            width=92,
            command=self._copy_url,
        )
        self.copy_url_btn.grid(row=1, column=2, padx=(4, 14), pady=4)

        # Remote (Tailscale) URL Row (shown when Tailscale is running)
        self.remote_frame = ctk.CTkFrame(pair_frame, fg_color="transparent")
        self.remote_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self.remote_frame,
            text="Remote (Tailscale)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#93c5fd",
        ).grid(row=0, column=0, columnspan=3, pady=(2, 2), sticky="w")

        self.remote_url_entry = ctk.CTkEntry(self.remote_frame, state="readonly")
        self.remote_url_entry.grid(row=1, column=0, padx=(0, 6), pady=2, sticky="ew")

        self.copy_remote_btn = ctk.CTkButton(
            self.remote_frame,
            text="Copy Remote",
            width=96,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._copy_remote_url,
        )
        self.copy_remote_btn.grid(row=1, column=1, padx=(0, 4), pady=2)

        self.qr_toggle_btn = ctk.CTkButton(
            self.remote_frame,
            text="QR",
            width=44,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._toggle_qr_mode,
        )
        self.qr_toggle_btn.grid(row=1, column=2, pady=2)

        self.remote_note_lbl = ctk.CTkLabel(
            self.remote_frame,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#fbbf24",
        )
        self.remote_note_lbl.grid(row=2, column=0, columnspan=3, pady=(2, 0), sticky="w")

        # PIN Row (editable entry + Save PIN on row 0; secondary actions on row 1)
        pin_row = ctk.CTkFrame(pair_frame, fg_color="transparent")
        pin_row.grid(row=3, column=0, columnspan=3, padx=14, pady=4, sticky="ew")
        pin_row.grid_columnconfigure((0, 1, 2), weight=1)

        self.pin_entry = ctk.CTkEntry(
            pin_row,
            show="•",
            placeholder_text="Custom PIN (4-32 chars)",
        )
        self.pin_entry.grid(row=0, column=0, columnspan=2, padx=(0, 6), pady=(0, 6), sticky="ew")
        self.pin_entry.bind("<Return>", lambda _e: self._save_custom_pin())

        self.save_pin_btn = ctk.CTkButton(
            pin_row,
            text="Save PIN",
            width=92,
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._save_custom_pin,
        )
        self.save_pin_btn.grid(row=0, column=2, pady=(0, 6), sticky="ew")

        self.toggle_pin_btn = ctk.CTkButton(
            pin_row,
            text="Show",
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._toggle_pin_visibility,
        )
        self.toggle_pin_btn.grid(row=1, column=0, padx=(0, 3), sticky="ew")

        self.copy_pin_btn = ctk.CTkButton(
            pin_row,
            text="Copy PIN",
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._copy_pin,
        )
        self.copy_pin_btn.grid(row=1, column=1, padx=3, sticky="ew")

        self.regen_pin_btn = ctk.CTkButton(
            pin_row,
            text="Regenerate",
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._regenerate_pin,
        )
        self.regen_pin_btn.grid(row=1, column=2, padx=(3, 0), sticky="ew")

        self.pin_note_lbl = ctk.CTkLabel(
            pair_frame,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#fbbf24",
        )
        self.pin_note_lbl.grid(row=4, column=0, columnspan=3, padx=14, pady=(0, 2), sticky="w")

        # QR Code
        self.qr_label = ctk.CTkLabel(pair_frame, text="", width=180, height=180)
        self.qr_label.grid(row=5, column=0, columnspan=3, pady=(6, 12))

        # Server Control Buttons
        ctrl_frame = ctk.CTkFrame(self, fg_color="transparent")
        ctrl_frame.grid(row=3, column=0, padx=16, pady=6, sticky="ew")
        ctrl_frame.grid_columnconfigure((0, 1, 2), weight=1)

        self.start_btn = ctk.CTkButton(
            ctrl_frame,
            text="Start",
            fg_color="#16a34a",
            hover_color="#15803d",
            command=self._start_server_async,
        )
        self.start_btn.grid(row=0, column=0, padx=(0, 6), sticky="ew")

        self.stop_btn = ctk.CTkButton(
            ctrl_frame,
            text="Stop",
            fg_color="#dc2626",
            hover_color="#b91c1c",
            command=self._stop_server_async,
        )
        self.stop_btn.grid(row=0, column=1, padx=3, sticky="ew")

        self.restart_btn = ctk.CTkButton(
            ctrl_frame,
            text="Restart",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self._restart_server_async,
        )
        self.restart_btn.grid(row=0, column=2, padx=(6, 0), sticky="ew")

        # Collapsible Live Log Pane
        log_header = ctk.CTkFrame(self, fg_color="transparent")
        log_header.grid(row=4, column=0, padx=16, pady=(6, 2), sticky="ew")
        log_header.grid_columnconfigure(0, weight=1)

        self.toggle_logs_btn = ctk.CTkButton(
            log_header,
            text="Show Logs",
            width=110,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._toggle_logs,
        )
        self.toggle_logs_btn.grid(row=0, column=0, sticky="w")

        self.clear_logs_btn = ctk.CTkButton(
            log_header,
            text="Clear",
            width=68,
            fg_color="#374151",
            hover_color="#4b5563",
            command=self._clear_logs,
        )
        self.clear_logs_btn.grid(row=0, column=1, sticky="e")

        self.log_frame = ctk.CTkFrame(self, corner_radius=12)
        self.log_frame.grid_columnconfigure(0, weight=1)
        self.log_frame.grid_rowconfigure(0, weight=1)

        self.log_box = ctk.CTkTextbox(
            self.log_frame,
            height=160,
            font=ctk.CTkFont(family="Consolas", size=11),
            state="disabled",
            wrap="word",
        )
        self.log_box.grid(row=0, column=0, padx=8, pady=8, sticky="nsew")

    def _configured_host(self) -> str:
        return str(self.config_data.get("host", "0.0.0.0")).strip() or "0.0.0.0"

    def _configured_port(self) -> int:
        try:
            port = int(self.config_data.get("port", DEFAULT_PORT))
            if 1 <= port <= 65535:
                return port
        except (TypeError, ValueError):
            pass
        return DEFAULT_PORT

    def _display_ip(self) -> str:
        host = self._configured_host()
        if host == "0.0.0.0":
            return get_primary_lan_ip(self.interfaces)
        return host

    def current_url(self) -> str:
        return f"https://{self._display_ip()}:{self._configured_port()}"

    def remote_url(self) -> str | None:
        if not self.tailscale_info:
            return None
        host = self.tailscale_info.get("dns_name") or self.tailscale_info.get("ip")
        if not host:
            return None
        return f"https://{host}:{self._configured_port()}"

    def _sync_interface_menu(self) -> None:
        labels = [item["label"] for item in self.interfaces]
        self.iface_menu.configure(values=labels)
        current_host = self._configured_host()
        selected = ALL_INTERFACES_LABEL
        for item in self.interfaces:
            if item["ip"] == current_host:
                selected = item["label"]
                break
        self.iface_var.set(selected)

    def _refresh_interfaces(self) -> None:
        self.interfaces = detect_network_interfaces()
        self.tailscale_info = detect_tailscale_info()
        self._sync_interface_menu()
        self._refresh_access_display()
        self.append_log("[launcher] Refreshed network interfaces.")

    def _on_interface_selected(self, label: str) -> None:
        chosen_ip = "0.0.0.0"
        for item in self.interfaces:
            if item["label"] == label:
                chosen_ip = item["ip"]
                break
        self.config_data["host"] = chosen_ip
        save_config(self.base_dir, self.config_data)
        self._refresh_access_display()
        if self.controller.is_running:
            self.append_log(
                f"[launcher] Host updated to {chosen_ip}. Restart server to apply."
            )
        else:
            self.append_log(f"[launcher] Host set to {chosen_ip}.")

    def _on_port_changed(self) -> None:
        raw = self.port_var.get().strip()
        try:
            port = int(raw)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            self.port_var.set(str(self._configured_port()))
            self.append_log("[launcher] Invalid port; must be 1-65535.")
            return

        if port != self._configured_port():
            self.config_data["port"] = port
            save_config(self.base_dir, self.config_data)
            self._refresh_access_display()
            if self.controller.is_running:
                self.append_log(
                    f"[launcher] Port updated to {port}. Restart server to apply."
                )
            else:
                self.append_log(f"[launcher] Port set to {port}.")

    def _set_readonly_entry(self, entry: ctk.CTkEntry, value: str) -> None:
        entry.configure(state="normal")
        entry.delete(0, tk.END)
        entry.insert(0, value)
        entry.configure(state="readonly")

    def _refresh_access_display(self) -> None:
        url = self.current_url()
        self._set_readonly_entry(self.url_entry, url)

        remote = self.remote_url()
        if remote and self.tailscale_info:
            self.remote_frame.grid(row=2, column=0, columnspan=3, padx=14, pady=(2, 4), sticky="ew")
            self._set_readonly_entry(self.remote_url_entry, remote)
            host = self._configured_host()
            ts_ip = self.tailscale_info.get("ip", "")
            if host not in ("0.0.0.0", ts_ip):
                self.remote_note_lbl.configure(
                    text='Select "All Interfaces (0.0.0.0)" or Tailscale to enable remote access'
                )
            else:
                self.remote_note_lbl.configure(text="")
            qr_url = remote if self._qr_mode == "remote" else url
            self.qr_toggle_btn.configure(
                text="LAN" if self._qr_mode == "remote" else "QR",
                fg_color="#2563eb" if self._qr_mode == "remote" else "#374151",
                hover_color="#1d4ed8" if self._qr_mode == "remote" else "#4b5563",
            )
        else:
            self._qr_mode = "lan"
            self.remote_frame.grid_forget()
            self.remote_note_lbl.configure(text="")
            qr_url = url

        pin = str(self.config_data.get("pin", ""))
        self.pin_entry.configure(state="normal")
        self.pin_entry.delete(0, tk.END)
        self.pin_entry.insert(0, pin)
        self.pin_entry.configure(show="" if self._pin_visible else "•")
        self.toggle_pin_btn.configure(text="Hide" if self._pin_visible else "Show")

        qr_img = generate_qr_image(qr_url, size=180)
        self._qr_ctk_image = ctk.CTkImage(
            light_image=qr_img,
            dark_image=qr_img,
            size=(180, 180),
        )
        self.qr_label.configure(image=self._qr_ctk_image, text="")

        if self.controller.is_running:
            self._update_status_ui(True)

    def _copy_to_clipboard(self, text: str, label: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()
        self.append_log(f"[launcher] Copied {label} to clipboard.")

    def _copy_url(self) -> None:
        self._copy_to_clipboard(self.current_url(), "URL")

    def _copy_remote_url(self) -> None:
        remote = self.remote_url()
        if remote:
            self._copy_to_clipboard(remote, "Remote URL")

    def _toggle_qr_mode(self) -> None:
        if not self.remote_url():
            self._qr_mode = "lan"
            return
        self._qr_mode = "remote" if self._qr_mode == "lan" else "lan"
        self._refresh_access_display()

    def _copy_pin(self) -> None:
        self._copy_to_clipboard(str(self.config_data.get("pin", "")), "PIN")

    def _toggle_pin_visibility(self) -> None:
        self._pin_visible = not self._pin_visible
        self.pin_entry.configure(show="" if self._pin_visible else "•")
        self.toggle_pin_btn.configure(text="Hide" if self._pin_visible else "Show")

    def _save_custom_pin(self) -> bool:
        candidate = self.pin_entry.get()
        ok, err = validate_pin(candidate)
        if not ok:
            self.pin_note_lbl.configure(text=err, text_color="#f87171")
            self.append_log(f"[launcher] Invalid PIN: {err}")
            return False

        self.config_data["pin"] = candidate
        save_config(self.base_dir, self.config_data)
        self.pin_entry.configure(show="" if self._pin_visible else "•")
        if self.controller.is_running:
            self.pin_note_lbl.configure(
                text="PIN saved — restarting server to apply...",
                text_color="#fbbf24",
            )
            self.append_log("[launcher] Custom PIN saved. Restarting server to apply...")
            self._restart_server_async()
        else:
            self.pin_note_lbl.configure(text="PIN saved.", text_color="#4ade80")
            self.append_log("[launcher] Custom PIN saved to config.local.json.")
        return True

    def _regenerate_pin(self) -> None:
        new_pin = generate_pin()
        self.config_data["pin"] = new_pin
        save_config(self.base_dir, self.config_data)
        self._refresh_access_display()
        if self.controller.is_running:
            self.pin_note_lbl.configure(
                text="Restart server for the new PIN to take effect.",
                text_color="#fbbf24",
            )
            self.append_log("[launcher] Generated new PIN. Restart server to apply.")
        else:
            self.pin_note_lbl.configure(
                text="New PIN saved to config.local.json.",
                text_color="#4ade80",
            )
            self.append_log("[launcher] Generated new PIN and saved config.")

    def _toggle_logs(self) -> None:
        self._logs_visible = not self._logs_visible
        if self._logs_visible:
            self.log_frame.grid(row=5, column=0, padx=16, pady=(2, 14), sticky="nsew")
            self.grid_rowconfigure(5, weight=1)
            self.toggle_logs_btn.configure(text="Hide Logs")
        else:
            self.log_frame.grid_forget()
            self.grid_rowconfigure(5, weight=0)
            self.toggle_logs_btn.configure(text="Show Logs")

    def _clear_logs(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state="disabled")

    def append_log(self, line: str) -> None:
        if not self.winfo_exists():
            return
        self.log_box.configure(state="normal")
        self.log_box.insert(tk.END, f"{line}\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state="disabled")
        lower = line.lower()
        if "10048" in lower or "address already in use" in lower:
            self._port_in_use_error = True
            self.status_badge.configure(
                text=f"● Port {self._configured_port()} already in use",
                text_color="#f87171",
            )
            if not self._logs_visible:
                self._toggle_logs()

    def _on_server_log_threadsafe(self, line: str) -> None:
        if self._quitting:
            return
        try:
            self.after(0, self.append_log, line)
        except Exception:
            pass

    def _on_server_state_threadsafe(self, running: bool) -> None:
        if self._quitting:
            return
        try:
            self.after(0, self._update_status_ui, running)
        except Exception:
            pass

    def _update_status_ui(self, running: bool) -> None:
        if not self.winfo_exists():
            return
        if running:
            self._port_in_use_error = False
            self.status_badge.configure(
                text=f"● Running — {self.current_url()}",
                text_color="#22c55e",
            )
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.restart_btn.configure(state="normal")
        else:
            if self._port_in_use_error:
                self.status_badge.configure(
                    text=f"● Port {self._configured_port()} already in use",
                    text_color="#f87171",
                )
            else:
                self.status_badge.configure(
                    text="● Stopped",
                    text_color="#9ca3af",
                )
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.restart_btn.configure(state="normal")

        if self._tray_icon is not None:
            try:
                self._tray_icon.icon = create_tray_icon_image(running)
                self._tray_icon.update_menu()
            except Exception:
                pass

    def _prepare_cert_and_start(self, restart: bool = False) -> None:
        self._port_in_use_error = False
        self._on_port_changed()
        target_ip = self._display_ip()
        config_snapshot = dict(self.config_data)

        def worker() -> None:
            try:
                if restart:
                    self.controller.stop()
                regenerated, msg = ensure_cert_for_ip(
                    self.base_dir, config_snapshot, target_ip, self.python_exe
                )
                self._on_server_log_threadsafe(f"[launcher] {msg}")
                if regenerated:
                    self._on_server_log_threadsafe(
                        "[launcher] Certificate updated for selected interface."
                    )
                self.controller.start()
                if not self._quitting:
                    self.after(0, lambda: self.pin_note_lbl.configure(text=""))
            except Exception as exc:
                self._on_server_log_threadsafe(f"[launcher] ERROR: {exc}")
                self._on_server_state_threadsafe(self.controller.is_running)

        threading.Thread(target=worker, daemon=True).start()

    def _start_server_async(self) -> None:
        self._prepare_cert_and_start(restart=False)

    def _restart_server_async(self) -> None:
        self._prepare_cert_and_start(restart=True)

    def _stop_server_async(self) -> None:
        threading.Thread(target=self.controller.stop, daemon=True).start()

    def _start_tray_icon(self) -> None:
        if pystray is None:
            return

        def is_running(_item: Any) -> bool:
            return self.controller.is_running

        menu = pystray.Menu(
            pystray.MenuItem(
                "Open Control Panel",
                lambda _icon, _item: self.after(0, self._show_window),
                default=True,
            ),
            pystray.MenuItem(
                "Stop Server",
                lambda _icon, _item: self.after(0, self._stop_server_async),
                visible=is_running,
            ),
            pystray.MenuItem(
                "Start Server",
                lambda _icon, _item: self.after(0, self._start_server_async),
                visible=lambda _item: not self.controller.is_running,
            ),
            pystray.MenuItem(
                "Copy URL",
                lambda _icon, _item: self.after(0, self._copy_url),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Quit",
                lambda _icon, _item: self.after(0, self._quit_app),
            ),
        )

        self._tray_icon = pystray.Icon(
            "homedesk",
            create_tray_icon_image(self.controller.is_running),
            "HomeDesk",
            menu,
        )
        self._tray_thread = threading.Thread(
            target=self._tray_icon.run,
            name="homedesk-tray",
            daemon=True,
        )
        self._tray_thread.start()

    def _show_window(self) -> None:
        self.deiconify()
        self.lift()
        self.focus_force()

    def _on_close_requested(self) -> None:
        if self.enable_tray and self._tray_icon is not None:
            self.withdraw()
        else:
            self._quit_app()

    def _quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self.controller.stop()
        except Exception:
            pass
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        try:
            self.destroy()
        except Exception:
            pass


def main() -> int:
    acquired, mutex_handle = acquire_single_instance_mutex()
    if not acquired:
        _focus_existing_window()
        return 0
    try:
        app = HomeDeskLauncherApp()
        app.mainloop()
        return 0
    finally:
        if os.name == "nt" and mutex_handle:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
