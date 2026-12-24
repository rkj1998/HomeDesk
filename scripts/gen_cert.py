"""Generate a self-signed TLS certificate and private key for HomeDesk."""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import os
import socket
import subprocess
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def detect_local_ipv4_addresses() -> list[str]:
    """Detect local non-loopback IPv4 addresses."""
    found: set[str] = set()

    # Probe hostname resolution
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
            ip = info[4][0]
            addr = ipaddress.ip_address(ip)
            if not addr.is_loopback and not addr.is_unspecified:
                found.add(str(addr))
    except OSError:
        pass

    # Probe default outbound route without sending packets
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            addr = ipaddress.ip_address(ip)
            if not addr.is_loopback and not addr.is_unspecified:
                found.add(str(addr))
    except OSError:
        pass

    return sorted(found)


def detect_tailscale_dns_name() -> str | None:
    """Return the local Tailscale MagicDNS name (without trailing dot) if running."""
    kwargs: dict[str, object] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 2,
    }
    if os.name == "nt":
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window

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

    dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".")
    return dns_name or None


def detect_configured_public_domains(base_dir: Path) -> list[str]:
    """Read public_domain and duckdns.domain from config.local.json if present."""
    config_path = base_dir / "config.local.json"
    if not config_path.is_file():
        return []

    try:
        with config_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []

    if not isinstance(data, dict):
        return []

    domains: list[str] = []
    public_domain = str(data.get("public_domain") or "").strip().rstrip(".")
    if public_domain:
        domains.append(public_domain)

    duckdns = data.get("duckdns")
    if isinstance(duckdns, dict):
        raw_duck = str(duckdns.get("domain") or "").strip().rstrip(".")
        if raw_duck:
            if "." not in raw_duck:
                domains.append(f"{raw_duck}.duckdns.org")
            else:
                domains.append(raw_duck)

    return domains


def generate_self_signed_cert(
    cert_path: Path,
    key_path: Path,
    extra_ips: list[str],
    days: int,
    extra_dns: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Generate an RSA-2048 self-signed cert and write PEM files."""
    if days <= 0:
        raise ValueError("--days must be a positive integer")

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "HomeDesk"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HomeDesk Local"),
        ]
    )

    dns_names: list[str] = ["localhost"]
    seen_dns: set[str] = {"localhost"}
    dns_candidates: list[str] = []
    if extra_dns:
        dns_candidates.extend(extra_dns)
    dns_candidates.extend(detect_configured_public_domains(Path(__file__).resolve().parent.parent))
    ts_dns = detect_tailscale_dns_name()
    if ts_dns:
        dns_candidates.append(ts_dns)

    for raw_dns in dns_candidates:
        cleaned = raw_dns.strip().rstrip(".")
        if cleaned and cleaned.lower() not in seen_dns:
            seen_dns.add(cleaned.lower())
            dns_names.append(cleaned)

    ip_strings: list[str] = ["127.0.0.1"]
    seen_ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = {
        ipaddress.ip_address("127.0.0.1")
    }

    for raw_ip in [*detect_local_ipv4_addresses(), *extra_ips]:
        addr = ipaddress.ip_address(raw_ip.strip())
        if addr not in seen_ips:
            seen_ips.add(addr)
            ip_strings.append(str(addr))

    san_entries: list[x509.GeneralName] = [x509.DNSName(name) for name in dns_names]
    san_entries.extend(
        x509.IPAddress(ipaddress.ip_address(ip_str)) for ip_str in ip_strings
    )

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=0),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )

    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)

    key_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = cert.public_bytes(serialization.Encoding.PEM)

    key_path.write_bytes(key_bytes)
    cert_path.write_bytes(cert_bytes)

    return dns_names, ip_strings


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a self-signed TLS certificate for HomeDesk."
    )
    parser.add_argument(
        "--cert",
        default="certs/homedesk.pem",
        help="Output path for the PEM certificate (default: certs/homedesk.pem).",
    )
    parser.add_argument(
        "--key",
        default="certs/homedesk.key",
        help="Output path for the PEM private key (default: certs/homedesk.key).",
    )
    parser.add_argument(
        "--ip",
        action="append",
        default=[],
        help="Additional IP address to include in SAN (may be passed multiple times).",
    )
    parser.add_argument(
        "--dns",
        action="append",
        default=[],
        help="Additional DNS name to include in SAN (may be passed multiple times).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=825,
        help="Certificate validity period in days (default: 825).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cert_path = Path(args.cert)
    key_path = Path(args.key)

    dns_names, ip_strings = generate_self_signed_cert(
        cert_path=cert_path,
        key_path=key_path,
        extra_ips=args.ip,
        days=args.days,
        extra_dns=args.dns,
    )

    print(f"Generated certificate: {cert_path}")
    print(f"Generated private key: {key_path}")
    print(f"Valid for: {args.days} days")
    print(f"SAN DNS: {', '.join(dns_names)}")
    print(f"SAN IP:  {', '.join(ip_strings)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
