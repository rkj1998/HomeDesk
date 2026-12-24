"""Update a DuckDNS dynamic DNS record for HomeDesk."""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.local.json"
DUCKDNS_SUFFIX = ".duckdns.org"


def normalize_duckdns_domain(domain: str) -> str:
    """Normalize a DuckDNS domain by stripping whitespace, trailing dots, and '.duckdns.org'."""
    cleaned = domain.strip().rstrip(".").lower()
    if cleaned.endswith(DUCKDNS_SUFFIX):
        cleaned = cleaned[: -len(DUCKDNS_SUFFIX)].rstrip(".")
    return cleaned


def _sanitize_error(message: str, token: str) -> str:
    """Ensure the DuckDNS token never appears in returned/logged error messages."""
    if token:
        return message.replace(token, "***")
    return message


def update_duckdns(
    domain: str,
    token: str,
    opener: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Send a DuckDNS IP update request and return (ok, message) without exposing the token."""
    subdomain = normalize_duckdns_domain(domain)
    if not subdomain:
        return False, "DuckDNS domain is empty."

    cleaned_token = token.strip()
    if not cleaned_token:
        return False, "DuckDNS token is empty."

    query = urllib.parse.urlencode(
        {
            "domains": subdomain,
            "token": cleaned_token,
            "ip": "",
        }
    )
    url = f"https://www.duckdns.org/update?{query}"
    http_open = opener if opener is not None else urllib.request.urlopen

    try:
        with http_open(url, timeout=15) as resp:
            raw = resp.read()
        if isinstance(raw, bytes):
            body = raw.decode("utf-8", errors="replace").strip()
        else:
            body = str(raw).strip()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"DuckDNS update failed: {_sanitize_error(str(exc), cleaned_token)}"
    except Exception as exc:
        return False, f"DuckDNS update error: {_sanitize_error(str(exc), cleaned_token)}"

    if body.upper() == "OK":
        return True, f"Updated {subdomain}{DUCKDNS_SUFFIX}"
    if body.upper() == "KO":
        return False, f"DuckDNS rejected update for {subdomain}{DUCKDNS_SUFFIX} (KO)"
    return False, f"Unexpected DuckDNS response for {subdomain}{DUCKDNS_SUFFIX}: {_sanitize_error(body, cleaned_token)}"


def _load_duckdns_config(config_path: Path) -> tuple[str, str]:
    """Read duckdns.domain and duckdns.token from a JSON config file if it exists."""
    if not config_path.is_file():
        return "", ""
    with config_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return "", ""
    duckdns = data.get("duckdns")
    if not isinstance(duckdns, dict):
        return "", ""
    domain = str(duckdns.get("domain") or "").strip()
    token = str(duckdns.get("token") or "").strip()
    return domain, token


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update a DuckDNS subdomain with this PC's current public IPv4 address."
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="Path to JSON config file (default: config.local.json).",
    )
    parser.add_argument(
        "--domain",
        default=None,
        help="DuckDNS subdomain override (with or without .duckdns.org).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="DuckDNS token override.",
    )
    parser.add_argument(
        "--loop",
        type=float,
        default=0.0,
        help="Repeat update every N seconds (0 runs once and exits).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config_path = Path(args.config)
    cfg_domain, cfg_token = _load_duckdns_config(config_path)

    domain = args.domain if args.domain is not None else cfg_domain
    token = args.token if args.token is not None else cfg_token

    if not normalize_duckdns_domain(domain) or not token.strip():
        print(
            "Error: duckdns.domain and duckdns.token must be set in config.local.json "
            "or passed via --domain and --token.",
            file=sys.stderr,
        )
        return 1

    if args.loop and args.loop > 0:
        interval = float(args.loop)
        print(f"Starting DuckDNS updater loop (interval={interval:.0f}s)")
        while True:
            ok, message = update_duckdns(domain, token)
            status = "OK" if ok else "ERROR"
            print(f"[{status}] {message}", flush=True)
            time.sleep(interval)

    ok, message = update_duckdns(domain, token)
    print(message, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
