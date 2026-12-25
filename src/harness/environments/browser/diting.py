"""Diting: a multi-page Rust + V8 CDP browser started from a local binary."""

from __future__ import annotations

import ipaddress
from pathlib import Path

from harness.environments.browser import (
    CONTEXT_REQUEST_COOKIE_SHARING,
    HOST_RESOLVER_RULES,
    MULTIPLE_PAGES,
    NETWORK_RESET_CDP,
    BrowserAdapter,
    register_browser,
)


def _host_map(host_resolver_rules: str | None) -> str | None:
    """Translate Chromium-style ``MAP`` / ``EXCLUDE`` rules to ``DITING_HOST_MAP``."""

    if not host_resolver_rules:
        return None
    if not isinstance(host_resolver_rules, str) or "\n" in host_resolver_rules:
        raise ValueError("Diting host resolver rules must be one line")
    entries: list[str] = []
    for raw_clause in host_resolver_rules.split(","):
        clause = raw_clause.strip()
        if not clause:
            continue
        parts = clause.split()
        if len(parts) == 3 and parts[0].upper() == "MAP":
            pattern, address = parts[1], parts[2]
            if not pattern or "=" in pattern or "!" in pattern:
                raise ValueError(f"invalid Diting MAP host pattern: {pattern!r}")
            try:
                ipaddress.ip_address(address)
            except ValueError:
                raise ValueError(
                    f"Diting MAP target must be an IP address: {address!r}"
                ) from None
            entries.append(f"{pattern}={address}")
        elif len(parts) == 2 and parts[0].upper() == "EXCLUDE":
            pattern = parts[1]
            if not pattern or "=" in pattern or "!" in pattern:
                raise ValueError(f"invalid Diting EXCLUDE host pattern: {pattern!r}")
            entries.append(f"!{pattern}")
        else:
            raise ValueError(f"unsupported Diting host resolver rule: {clause!r}")
    if not entries:
        raise ValueError("Diting host resolver rules must not be empty")
    return ",".join(entries)


def local_command(
    binary: str, port: int, profile: str, host_resolver_rules: str | None
) -> list[str]:
    _host_map(host_resolver_rules)
    return [
        str(binary),
        "--allow-private-network",
    ]


def local_env(
    port: int, profile: str, host_resolver_rules: str | None
) -> dict[str, str | None]:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise ValueError(f"Diting CDP port must be in 0..=65535: {port!r}")
    profile_path = Path(profile)
    env: dict[str, str | None] = {
        "DITING_BIND": f"127.0.0.1:{port}",
        "DITING_EPHEMERAL": "1",
        "DITING_NO_PLUGINS": "1",
        "DITING_RESTORE_SESSIONS": "0",
        "DITING_STORE_PATH": str(profile_path / "cache.db"),
        "DITING_COOKIE_STORE_DIR": str(profile_path),
        "DITING_STORAGE_DIR": str(profile_path / "storage"),
        # Clear ambient auth/injection/routing overrides so local CDP startup stays isolated.
        "DITING_TOKEN": None,
        "DITING_INIT_SCRIPT": None,
        "DITING_HOST_MAP": None,
    }
    host_map = _host_map(host_resolver_rules)
    if host_map is not None:
        env["DITING_HOST_MAP"] = host_map
        env["DITING_PROXY"] = "none"
    return env


ADAPTER = register_browser(
    BrowserAdapter(
        name="diting",
        label="Diting",
        flags=frozenset(
            {
                MULTIPLE_PAGES,
                NETWORK_RESET_CDP,
                CONTEXT_REQUEST_COOKIE_SHARING,
                HOST_RESOLVER_RULES,
            }
        ),
        version_command=("diting", "--version"),
        local_command=local_command,
        local_env=local_env,
        binary_env="DITING_BINARY",
        local_executables=("diting",),
    )
)
