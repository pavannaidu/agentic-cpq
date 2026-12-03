"""Public workspace links for the guide, derived from deployment bindings."""
from __future__ import annotations

import os
import re
from urllib.parse import quote, urlsplit

from fastapi import APIRouter

from .config import get_settings


router = APIRouter()


def workspace_asset_links(host: str, genie_space_id: str | None) -> list[dict[str, str]]:
    host, space = host.strip(), (genie_space_id or "").strip()
    if not host or not space or re.search(r"[\s\\]", host):
        return []
    try:
        origin = urlsplit(host if "://" in host else "https://" + host)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.password is not None or origin.query or origin.fragment
                or origin.path not in {"", "/"}):
            return []
        # Validate the port without exposing malformed configuration to the UI.
        origin.port
    except ValueError:
        return []
    return [{"label": "Open Genie space", "url": f"https://{origin.netloc}/genie/rooms/{quote(space, safe='')}"}]


@router.get("/api/workspace-assets")
def workspace_assets() -> dict[str, list[dict[str, str]]]:
    return {"links": workspace_asset_links(os.environ.get("DATABRICKS_HOST", ""), get_settings().genie_space_id)}
