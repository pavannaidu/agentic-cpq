"""Inspect principal-filtered effective UC access without importing Spark."""
from __future__ import annotations

from typing import Any


def _field(value: Any, name: str, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def has_effective_privilege(
    workspace: Any,
    *,
    securable_type: str,
    full_name: str,
    principal: str,
    privilege: str,
) -> bool:
    """Return proven access; inspection failures never become a skipped grant.

    UC's mandatory principal filter resolves group membership. Inherited grants
    may therefore name the contributing group instead of the requested SP.
    """
    if not isinstance(principal, str) or not principal.strip():
        raise ValueError("A non-empty principal is required for effective-permission inspection.")
    required = privilege.upper().replace(" ", "_")
    observed: set[str] = set()
    page_token = None
    seen_tokens: set[str] = set()
    while True:
        try:
            response = workspace.grants.get_effective(
                securable_type=securable_type,
                full_name=full_name,
                principal=principal,
                max_results=0,
                **({"page_token": page_token} if page_token else {}),
            )
        except Exception as exc:
            raise RuntimeError(f"Cannot inspect effective {required} on {securable_type} {full_name} for the app principal.") from exc
        if response is None or not isinstance(response, dict) and not hasattr(response, "privilege_assignments"):
            raise RuntimeError(f"Invalid effective-permissions response for {securable_type} {full_name}.")
        assignments = _field(response, "privilege_assignments", []) or []
        if not isinstance(assignments, (list, tuple)):
            raise RuntimeError(f"Invalid effective-permissions response for {securable_type} {full_name}.")
        for assignment in assignments:
            privileges = _field(assignment, "privileges", []) or []
            if not isinstance(privileges, (list, tuple)):
                raise RuntimeError(f"Invalid effective privileges for {securable_type} {full_name}.")
            for effective in privileges:
                value = _field(effective, "privilege")
                value = getattr(value, "value", value)
                if value is not None:
                    observed.add(str(value).upper().replace(" ", "_"))
        page_token = _field(response, "next_page_token")
        if not page_token:
            break
        if not isinstance(page_token, str) or page_token in seen_tokens:
            raise RuntimeError("Effective-permissions pagination did not advance.")
        seen_tokens.add(page_token)
    # ALL PRIVILEGES excludes MANAGE and external-use grants. Only expand it
    # for the bounded read/use privileges needed by these bootstrap flows.
    covered_by_all = {"USE_CATALOG", "USE_SCHEMA", "SELECT", "READ_VOLUME"}
    return required in observed or "ALL_PRIVILEGES" in observed and required in covered_by_all
