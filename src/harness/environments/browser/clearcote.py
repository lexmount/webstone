"""Clearcote: a Chromium build with engine-level fingerprint controls.

Unpack a release from https://github.com/clearcotelabs/clearcote-browser/releases and set
``CLEARCOTE_BINARY`` to its ``chrome`` executable. The open build needs no account or key.
For a container, build ``examples/trajectory_replay/public_webarena/docker/clearcote.Dockerfile``.
"""

from __future__ import annotations

from harness.environments.browser import (
    CONTEXT_REQUEST_COOKIE_SHARING,
    HOST_RESOLVER_RULES,
    MULTIPLE_PAGES,
    NETWORK_RESET_CDP,
    STORAGE_CDP,
    BrowserAdapter,
    register_browser,
)

# One seed is one machine identity. It is fixed so that every trial presents the same one.
# The container's start-clearcote.sh passes the same seed.
FINGERPRINT_SEED = 7423


def local_command(
    binary: str, port: int, profile: str, host_resolver_rules: str | None
) -> list[str]:
    command = [
        str(binary),
        "--headless=new",
        "--no-first-run",
        "--no-default-browser-check",
        # Keep the configured HTTP fixture origins, as the Chromium adapter does.
        "--disable-features=HttpsUpgrades,HttpsFirstBalancedMode,HttpsFirstModeIncognito",
        f"--fingerprint={FINGERPRINT_SEED}",
        "--fingerprint-platform=linux",
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        "about:blank",
    ]
    if host_resolver_rules:
        if not isinstance(host_resolver_rules, str) or "\n" in host_resolver_rules:
            raise ValueError("Clearcote host resolver rules must be one line")
        command.insert(-1, f"--host-resolver-rules={host_resolver_rules}")
    return command


ADAPTER = register_browser(
    BrowserAdapter(
        name="clearcote",
        label="Clearcote",
        flags=frozenset(
            {
                MULTIPLE_PAGES,
                NETWORK_RESET_CDP,
                STORAGE_CDP,
                CONTEXT_REQUEST_COOKIE_SHARING,
                HOST_RESOLVER_RULES,
            }
        ),
        image="lex-webstone-clearcote:local",
        image_env="WEBSTONE_CLEARCOTE_IMAGE",
        cdp_port=9223,
        # Opt-in: a run measures it only when --engines or a profile names it.
        measured_by_default=False,
        version_command=("clearcote", "--version"),
        local_command=local_command,
        binary_env="CLEARCOTE_BINARY",
        local_executables=("clearcote",),
    )
)
