"""Browser-context settings shared by source observers and their callers."""

import re


def capture_locale(value):
    """Validate the optional browser-context locale before launching Chromium."""
    if value is not None and (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", value)
    ):
        raise ValueError("Invalid browser observation locale policy")
    return value
