"""What Radarr and Sonarr adds share: targets checked against the live app, and errors.

Actionable failures are ``ValueError``, which MCP tools pass through unmasked.
"""

import json
from typing import Any, Dict, List, NoReturn


def root_folder_path(app: str, folders: List[Dict[str, Any]], path: str) -> str:
    for folder in folders:
        if folder["path"] == path:
            if not folder["accessible"]:
                raise ValueError(f"{app} can't access its root folder {path!r}")
            return path
    available = [folder["path"] for folder in folders]
    raise ValueError(f"{app} has no root folder {path!r}; it has {available}")


def quality_profile_id(app: str, profiles: List[Dict[str, Any]], name: str) -> int:
    for profile in profiles:
        if profile["name"] == name:
            profile_id: int = profile["id"]
            return profile_id
    available = [profile["name"] for profile in profiles]
    raise ValueError(f"{app} has no quality profile {name!r}; it has {available}")


def require_created(app: str, reply: Any) -> None:
    """Check that an add's reply is the new item.

    ``requests`` follows a redirect by turning the POST into a GET, which lists the
    library with a 200 and adds nothing.
    """
    if not isinstance(reply, dict) or not reply.get("id"):
        raise ValueError(f"{app} didn't confirm the add; check {app.upper()}_URL")


def raise_request_error(app: str, method: str, status: int, text: str) -> NoReturn:
    """Raise for an HTTP error, spelling out why a write was rejected."""
    if status == 400 and method != "get":
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            body = None
        if isinstance(body, list) and body:
            reasons = "; ".join(
                str(f.get("errorMessage") or f) if isinstance(f, dict) else str(f)
                for f in body
            )
            raise ValueError(f"{app} rejected the request: {reasons}")
    raise Exception(status, text)
