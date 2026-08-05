"""Startup guard that refuses to run with weak or default secrets.

This runs at process startup (not at import/config time) so it never breaks
the test suite or local imports. For local development you may bypass it by
exporting ALLOW_INSECURE_SECRETS=1, but never do that in production.
"""

import os

# Common weak/placeholder values that must never reach production.
_WEAK_VALUES = {
    "",
    "changeme",
    "change_me",
    "interview",
    "postgres",
    "password",
    "passwd",
    "admin",
    "root",
    "test",
    "secret",
}


class InsecureConfigurationError(RuntimeError):
    """Raised when a required secret is unset or uses a weak/default value."""


def _is_weak(value: str | None) -> bool:
    return value is None or value.strip().lower() in _WEAK_VALUES


def _bypass_enabled() -> bool:
    return os.environ.get("ALLOW_INSECURE_SECRETS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def assert_secure_secrets(*, require_admin: bool = False) -> None:
    """Fail fast if critical secrets are missing or weak.

    Always checks POSTGRES_PASSWORD. When ``require_admin`` is True (admin web
    app), ADMIN_PASSWORD is also enforced.
    """
    if _bypass_enabled():
        return

    problems: list[str] = []
    if _is_weak(os.environ.get("POSTGRES_PASSWORD")):
        problems.append("POSTGRES_PASSWORD is unset or uses a weak/default value")
    if require_admin and _is_weak(os.environ.get("ADMIN_PASSWORD")):
        problems.append("ADMIN_PASSWORD is unset or uses a weak/default value")

    if problems:
        raise InsecureConfigurationError(
            "Refusing to start with insecure secrets:\n  - "
            + "\n  - ".join(problems)
            + "\n\nSet strong, unique values in the environment/.env. "
            "For LOCAL development only you may export ALLOW_INSECURE_SECRETS=1."
        )
