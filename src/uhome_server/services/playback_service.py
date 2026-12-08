"""Playback service for media status and handoff coordination."""

from __future__ import annotations

import json
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from uhome_server.config import JSONConfigStore, get_logger, get_repo_root
from uhome_server.workspace import get_template_workspace_service

_log = get_logger("uhome.playback")
_config = JSONConfigStore()

_DEFAULT_TARGET_CLIENT = "default"
_DEFAULT_PRESENTATION_MODE = "auto"
_PRESENTATION_MODES = {"auto", "kiosk", "desktop"}

#: A queued handoff that no provider session reports within this window is
#: resolved as ``timeout`` rather than sitting at ``queued`` for ever.
_HANDOFF_TIMEOUT_SECONDS = 30.0
#: Statuses that reconcile() never revisits.
_HANDOFF_TERMINAL_STATUSES = {"playing", "timeout", "failed", "cancelled"}


def _playback_queue_path() -> Path:
    from uhome_server.config import get_homenook_state_dir

    primary = get_homenook_state_dir() / "playback" / "playback_queue.json"
    legacy = get_repo_root() / "memory" / "bank" / "uhome" / "playback_queue.json"
    if primary.exists():
        return primary
    return legacy if legacy.exists() else primary


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass
    return []


def _save_json_list(path: Path, payload: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _jellyfin_base_url() -> str:
    return str(_config.get("JELLYFIN_URL", "") or "").strip()


def _jellyfin_api_key() -> str:
    return str(_config.get("JELLYFIN_API_KEY", "") or "").strip()


def _uhome_workspace_fields() -> dict[str, str]:
    workspace = get_template_workspace_service()
    return workspace.read_fields("settings", "uhome")


def probe_sessions() -> tuple[Optional[list[dict[str, Any]]], Optional[str]]:
    """Read the provider's current sessions.

    Returns ``(sessions, issue)``. ``issue`` is set when playback cannot be
    observed at all (not configured, unreachable, or an unusable payload), so a
    caller never mistakes "no answer" for "nothing playing". This is the single
    probe shared by ``get_status()`` and ``reconcile()`` — no second client.
    """
    base_url = _jellyfin_base_url()
    api_key = _jellyfin_api_key()
    if not base_url or not api_key:
        return None, "Jellyfin URL and API key are required to observe playback sessions."
    try:
        url = f"{base_url.rstrip('/')}/Sessions?api_key={api_key}"
        with urllib.request.urlopen(url, timeout=3) as resp:
            payload = json.loads(resp.read())
    except Exception as exc:  # noqa: BLE001 - provider errors are data, not crashes
        return None, str(exc)
    if not isinstance(payload, list):
        return None, "Unexpected Jellyfin sessions payload (expected a JSON array)."
    return payload, None


def _item_id_from_session(session: dict[str, Any]) -> str:
    item = session.get("NowPlayingItem") or {}
    return str(item.get("Id") or "")


def _session_matches(sessions: list[dict[str, Any]], item_id: str) -> Optional[dict[str, Any]]:
    """Return the first session whose now-playing item is ``item_id``."""
    if not item_id:
        return None
    for session in sessions:
        if _item_id_from_session(session) == item_id:
            return session
    return None


def _seconds_since(iso_timestamp: str, moment: datetime) -> Optional[float]:
    try:
        started = datetime.fromisoformat(str(iso_timestamp))
    except (TypeError, ValueError):
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (moment - started).total_seconds()


def _handoff_expired(entry: dict[str, Any], moment: datetime, window: float) -> bool:
    """True when a handoff has waited up to (or past) the acknowledgement window.

    An unparseable timestamp cannot be proven to be inside the window, so it
    expires rather than waiting indefinitely.
    """
    elapsed = _seconds_since(str(entry.get("queued_at") or ""), moment)
    if elapsed is None:
        return True
    return elapsed >= window


def _workspace_choice(
    workspace_fields: dict[str, str],
    field_name: str,
    default: str,
    valid_values: Optional[set[str]] = None,
) -> tuple[str, str]:
    raw_value = str(workspace_fields.get(field_name, "") or "").strip()
    if not raw_value:
        return default, "default"
    value = raw_value.lower() if valid_values is not None else raw_value
    if valid_values is not None and value not in valid_values:
        return default, "template_workspace_invalid"
    return value, "template_workspace"


class PlaybackService:
    """Service for tracking media playback status and coordinating handoff."""

    def __init__(self, repo_root: Optional[Path] = None):
        self._repo_root = repo_root or get_repo_root()

    def get_status(self) -> dict[str, Any]:
        """Get current playback status including active Jellyfin sessions."""
        workspace_fields = _uhome_workspace_fields()
        presentation_mode, presentation_mode_source = _workspace_choice(
            workspace_fields,
            "presentation_mode",
            _DEFAULT_PRESENTATION_MODE,
            valid_values=_PRESENTATION_MODES,
        )
        preferred_target_client, preferred_target_client_source = _workspace_choice(
            workspace_fields, "preferred_target_client", _DEFAULT_TARGET_CLIENT
        )
        base_url = _jellyfin_base_url()
        api_key = _jellyfin_api_key()
        jellyfin_url_configured = bool(base_url)
        jellyfin_api_key_configured = bool(api_key)
        jellyfin_configured = jellyfin_url_configured and jellyfin_api_key_configured
        result: dict[str, Any] = {
            "jellyfin_configured": jellyfin_configured,
            "jellyfin_url_configured": jellyfin_url_configured,
            "jellyfin_api_key_configured": jellyfin_api_key_configured,
            "active_sessions": [],
            "presentation_mode": presentation_mode,
            "presentation_mode_source": presentation_mode_source,
            "preferred_target_client": preferred_target_client,
            "preferred_target_client_source": preferred_target_client_source,
        }
        if not jellyfin_configured:
            if not jellyfin_url_configured and not jellyfin_api_key_configured:
                result["note"] = (
                    "Set JELLYFIN_URL and JELLYFIN_API_KEY to enable live playback status."
                )
            elif not jellyfin_url_configured:
                result["note"] = "Set JELLYFIN_URL to enable live playback status."
            else:
                result["note"] = "Set JELLYFIN_API_KEY to enable live playback status."
            return result

        sessions, issue = probe_sessions()
        if issue is not None:
            result["jellyfin_reachable"] = False
            result["issue"] = issue
            return result
        active = [session for session in sessions or [] if session.get("NowPlayingItem")]
        result["active_sessions"] = [
            {
                "user": session.get("UserName"),
                "title": session.get("NowPlayingItem", {}).get("Name"),
                "media_type": session.get("NowPlayingItem", {}).get("Type"),
                "client": session.get("Client"),
                "item_id": _item_id_from_session(session),
            }
            for session in active
        ]
        result["jellyfin_reachable"] = True
        return result

    def handoff(
        self,
        item_id: str,
        target_client: Optional[str] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Queue a playback handoff to a target client."""
        if not item_id or not item_id.strip():
            return {"success": False, "error": "item_id is required"}

        workspace_fields = _uhome_workspace_fields()
        default_target, default_target_source = _workspace_choice(
            workspace_fields, "preferred_target_client", _DEFAULT_TARGET_CLIENT
        )
        requested_target = (target_client or "").strip()
        use_default_target = not requested_target or requested_target.lower() == "default"
        resolved_target = default_target if use_default_target else requested_target

        try:
            queue = _load_json_list(_playback_queue_path())
            entry = {
                "id": str(uuid.uuid4())[:8],
                "item_id": item_id.strip(),
                "target_client": resolved_target,
                "queued_at": datetime.now(timezone.utc).isoformat(),
                "params": params or {},
                # Queue acceptance is not playback. Only reconcile() may set
                # acknowledged=True, and only from an observed provider session.
                "status": "queued",
                "acknowledged": False,
                "attempts": 0,
            }
            queue.append(entry)
            _save_json_list(_playback_queue_path(), queue)
            return {
                "success": True,
                "handoff_id": entry["id"],
                "status": "queued",
                "acknowledged": False,
                "item_id": item_id.strip(),
                "target_client": resolved_target,
                "source": default_target_source if use_default_target else "request",
            }
        except Exception as exc:
            _log.error(f"Playback handoff failed: {exc}")
            return {"success": False, "error": str(exc)}

    def reconcile(
        self,
        timeout_seconds: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Advance queued handoffs against observed provider sessions.

        Walks ``queued`` → ``starting`` and then resolves each entry to exactly
        one of:

        * ``playing`` — a provider session reports this item (``acknowledged``);
        * ``timeout`` — no session reported it within the window;
        * ``failed`` — the provider could not be consulted at all (with ``issue``).

        No provider is contacted by this module beyond the existing
        ``/Sessions`` probe, and nothing here claims playback without an observed
        session.
        """
        path = _playback_queue_path()
        queue = _load_json_list(path)
        window = _HANDOFF_TIMEOUT_SECONDS if timeout_seconds is None else float(timeout_seconds)
        moment = now or datetime.now(timezone.utc)
        pending = [
            entry
            for entry in queue
            if str(entry.get("status") or "queued") not in _HANDOFF_TERMINAL_STATUSES
        ]
        if not pending:
            return {"success": True, "reconciled": 0, "results": [], "queue": queue}

        sessions, issue = probe_sessions()
        results: list[dict[str, Any]] = []
        for entry in pending:
            if str(entry.get("status") or "queued") == "queued":
                entry["status"] = "starting"
                entry["started_at"] = moment.isoformat()
            entry["attempts"] = int(entry.get("attempts") or 0) + 1
            entry["last_checked_at"] = moment.isoformat()

            if issue is not None:
                entry["status"] = "failed"
                entry["acknowledged"] = False
                entry["issue"] = issue
            else:
                match = _session_matches(sessions or [], str(entry.get("item_id") or ""))
                if match is not None:
                    entry["status"] = "playing"
                    entry["acknowledged"] = True
                    entry["acknowledged_at"] = moment.isoformat()
                    entry["session"] = {
                        "user": match.get("UserName"),
                        "client": match.get("Client"),
                        "title": (match.get("NowPlayingItem") or {}).get("Name"),
                    }
                    entry.pop("issue", None)
                elif _handoff_expired(entry, moment, window):
                    entry["status"] = "timeout"
                    entry["acknowledged"] = False
                    entry["issue"] = (
                        f"No Jellyfin session reported item {entry.get('item_id')} "
                        f"within {window:g}s."
                    )
                else:
                    entry["status"] = "starting"
                    entry["acknowledged"] = False

            results.append(
                {
                    "handoff_id": entry.get("id"),
                    "item_id": entry.get("item_id"),
                    "target_client": entry.get("target_client"),
                    "status": entry["status"],
                    "acknowledged": bool(entry.get("acknowledged")),
                    "attempts": entry["attempts"],
                    "issue": entry.get("issue"),
                }
            )

        _save_json_list(path, queue)
        return {
            "success": True,
            "reconciled": len(results),
            "results": results,
            "queue": queue,
        }

    def get_queue(self) -> list[dict[str, Any]]:
        """Get the current playback queue."""
        return _load_json_list(_playback_queue_path())

    def clear_queue(self) -> dict[str, Any]:
        """Clear the playback queue."""
        try:
            _save_json_list(_playback_queue_path(), [])
            return {"success": True, "cleared": True}
        except Exception as exc:
            _log.error(f"Failed to clear queue: {exc}")
            return {"success": False, "error": str(exc)}


_service: Optional[PlaybackService] = None


def get_playback_service(repo_root: Optional[Path] = None) -> PlaybackService:
    """Get or create the singleton PlaybackService instance."""
    global _service
    if _service is None:
        _service = PlaybackService(repo_root)
    return _service
