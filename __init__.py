"""hermes-reply-resume: reply to an earlier message and Hermes continues *that* conversation.

On every inbound gateway message that is a platform reply (WhatsApp swipe-reply, Telegram reply,
...), a ``pre_gateway_dispatch`` hook looks for the session the quoted message belongs to, among the
past sessions of the SAME chat route (same ``session_key``), and switches the route to it through the
gateway's own ``/resume`` funnel before the message is dispatched. The message then lands in the
resumed conversation with its full history.

Matching:
  1. ``reply_to_message_id`` equal to a stored row's ``platform_message_id`` (Hermes stores it for
     inbound user messages) -> exact.
  2. Otherwise the quoted text (``reply_to_text``) against stored message text, normalised so
     WhatsApp/Telegram formatting differences (``*bold*`` vs ``**bold**``, punctuation, spacing) do
     not matter. Hermes does not store platform ids for its own replies, hence the text match.
  The newest matching session wins. A match in the current session, or no match at all (cron
  reports, status pings), leaves the message alone.

Safety: never looks outside the route's own sessions, skips unauthorised senders and slash commands,
never switches while a turn is running, and fails open (log + normal dispatch) on any error.

Pairs with ``hermes-session-reset-policy``: after a switch it stamps that plugin's activity clock
(``srp_last_user_inbound``) on the route, so the idle reset does not immediately rotate the
conversation it just resumed, whichever plugin's hook runs first.

Config (``config.yaml``, all optional)::

    reply_resume:
      enabled: true
      max_age_days: 30     # ignore sessions inactive for longer
      max_sessions: 50     # newest route sessions scanned per reply
      min_quote_chars: 20  # shorter quotes are too ambiguous to match
"""
from __future__ import annotations

import dataclasses
import inspect
import logging
import time
from datetime import datetime
from typing import Any, Dict, Iterable, Optional

logger = logging.getLogger("hermes.plugins.reply_resume")

DEFAULTS: Dict[str, Any] = {"enabled": True, "max_age_days": 30, "max_sessions": 50, "min_quote_chars": 20}

_RESET_POLICY_CLOCK = "srp_last_user_inbound"  # hermes-session-reset-policy's route activity clock
_AUTH_HELPERS = ("_is_user_authorized_for_source", "_is_user_authorized")
_PROBE = 60  # chars per probe when a quote is long


# ----------------------------------------------------------------------------- config
def _read_config(profile: Optional[str]) -> Dict[str, Any]:
    """The ``reply_resume`` block for *profile* merged over DEFAULTS. Never raises.

    ``pre_gateway_dispatch`` runs before the per-profile scope is installed, so the profile's home is
    set as a context-local override (as hermes-session-reset-policy does) to read its own config.yaml.
    """
    cfg = dict(DEFAULTS)
    try:
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
        from hermes_cli.config import load_config_readonly
        from hermes_cli.profiles import get_profile_dir

        token = set_hermes_home_override(get_profile_dir(profile)) if profile else None
        try:
            config = load_config_readonly()
        finally:
            if token is not None:
                reset_hermes_home_override(token)
        block = (config or {}).get("reply_resume")
        if isinstance(block, dict):
            cfg.update({k: v for k, v in block.items() if k in DEFAULTS})
    except Exception:
        logger.debug("reply-resume: config read failed; using defaults", exc_info=True)
    return cfg


def _num(cfg: Dict[str, Any], key: str) -> float:
    value = cfg.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return float(DEFAULTS[key])
    return float(value)


# ----------------------------------------------------------------------------- text matching
def normalize(text: Any) -> str:
    """Lower-case, every non-alphanumeric char to a space, whitespace collapsed."""
    if not isinstance(text, str):
        return ""
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text.lower()).split())


def content_text(content: Any) -> str:
    """Plain text of a stored message's content (a string or a list of parts)."""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return " ".join(parts)
    return ""


def quote_matches(quote: Any, content: Any, min_chars: int = DEFAULTS["min_quote_chars"]) -> bool:
    """True when the quoted text is (a chunk of) *content*, formatting aside.

    Short quotes must appear whole. Long ones are probed at start, middle and end, and two of three
    probes must appear: a long reply split into chunks, or a quote the platform trimmed, still matches.
    """
    q = normalize(quote)
    if len(q) < min_chars:
        return False
    c = normalize(content_text(content))
    if not c:
        return False
    if len(q) <= 2 * _PROBE:
        return q in c
    mid = len(q) // 2
    probes = (q[:_PROBE], q[mid - _PROBE // 2: mid + _PROBE // 2], q[-_PROBE:])
    return sum(p in c for p in probes) >= 2


# ----------------------------------------------------------------------------- gateway helpers
def _is_slash_command(event: Any) -> bool:
    get_command = getattr(event, "get_command", None)
    if callable(get_command):
        try:
            return bool(get_command())
        except Exception:
            pass
    text = getattr(event, "text", None)
    return isinstance(text, str) and text.lstrip().startswith("/")


def _authorized(gateway: Any, source: Any) -> bool:
    """The gateway's own sender verdict; unknown or failing -> False (fail closed)."""
    for name in _AUTH_HELPERS:
        helper = getattr(gateway, name, None)
        if not callable(helper):
            continue
        try:
            verdict = helper(source)
        except Exception:
            logger.debug("reply-resume: %s failed", name, exc_info=True)
            return False
        if inspect.isawaitable(verdict):
            close = getattr(verdict, "close", None)
            if callable(close):
                close()
            return False
        return bool(verdict)
    return False


def _session_key(gateway: Any, source: Any, from_payload: Optional[str]) -> Optional[str]:
    if from_payload:
        return str(from_payload)
    helper = getattr(gateway, "_session_key_for_source", None)
    if not callable(helper):
        return None
    try:
        key = helper(source)
        return str(key) if key else None
    except Exception:
        return None


def _lookup_entry(session_store: Any, key: Optional[str]) -> Any:
    if not key or session_store is None:
        return None
    try:
        return session_store.lookup_by_session_key(key)
    except Exception:
        return None


def _platform(source: Any) -> str:
    platform = getattr(source, "platform", None)
    return str(getattr(platform, "value", platform) or "")


def _window(limit: int) -> Any:
    try:
        from persistence.conversation.sessions import SessionWindow
        return SessionWindow(limit=limit)
    except Exception:
        return None


def _transcript_request() -> Any:
    """DISPLAY view: live rows plus compaction-archived ones, so a compacted old reply still matches."""
    try:
        from persistence.conversation.messages import TranscriptRead, TranscriptView
        return TranscriptRead(view=TranscriptView.DISPLAY)
    except Exception:
        return None


# ----------------------------------------------------------------------------- target lookup
async def _route_sessions(store: Any, platform: str, key: str, cfg: Dict[str, Any], now: float) -> list:
    """Session ids of this route, newest activity first, within max_age_days."""
    window = _window(int(_num(cfg, "max_sessions")) * 4)  # other chats share the platform listing
    kwargs: Dict[str, Any] = {"sources": [platform]} if platform else {}
    if window is not None:
        kwargs["window"] = window
    entries = await store.aio.sessions.search_sessions(**kwargs)
    oldest = now - _num(cfg, "max_age_days") * 86400.0
    out = []
    for entry in entries or ():
        session = getattr(entry, "session", None)
        if session is None or str(getattr(session, "session_key", "") or "") != key:
            continue
        last = getattr(entry, "last_active", None)
        if isinstance(last, (int, float)) and last < oldest:
            continue
        out.append(str(session.session_id))
        if len(out) >= _num(cfg, "max_sessions"):
            break
    return out


def _row_matches(row: Any, reply_id: Optional[str], quote: Optional[str], roles: Iterable[str],
                 min_chars: int) -> bool:
    pmid = getattr(row, "platform_message_id", None)
    if reply_id and pmid and str(pmid) == str(reply_id):
        return True
    return bool(quote) and getattr(row, "role", None) in roles and quote_matches(
        quote, getattr(row, "content", None), min_chars)


async def find_target(store: Any, *, platform: str, key: str, reply_id: Optional[str],
                      quote: Optional[str], to_bot: bool, cfg: Dict[str, Any],
                      now: Optional[float] = None) -> Optional[str]:
    """The newest route session containing the replied-to message, or None."""
    now = time.time() if now is None else now
    roles = ("assistant",) if to_bot else ("assistant", "user")
    min_chars = int(_num(cfg, "min_quote_chars"))
    request = _transcript_request()
    for sid in await _route_sessions(store, platform, key, cfg, now):
        try:
            rows = await (store.aio.messages.read_transcript(sid, request) if request is not None
                          else store.aio.messages.read_transcript(sid))
        except Exception:
            logger.debug("reply-resume: transcript read failed for %s; skipping it", sid, exc_info=True)
            continue
        if any(_row_matches(r, reply_id, quote, roles, min_chars) for r in rows or ()):
            return sid
    return None


# ----------------------------------------------------------------------------- the hook
async def _maybe_resume(event: Any, gateway: Any, session_store: Any = None,
                        session_key: Optional[str] = None, **_extra: Any) -> None:
    """pre_gateway_dispatch: switch the route to the replied-to message's session. Always returns
    None (normal dispatch continues) and never raises."""
    try:
        reply_id = getattr(event, "reply_to_message_id", None)
        quote = getattr(event, "reply_to_text", None)
        source = getattr(event, "source", None)
        if source is None or not (reply_id or quote) or _is_slash_command(event):
            return None
        if not _authorized(gateway, source):
            return None
        cfg = _read_config(getattr(source, "profile", None))
        if not cfg.get("enabled", True):
            return None
        session_store = session_store if session_store is not None else getattr(gateway, "session_store", None)
        key = _session_key(gateway, source, session_key)
        entry = _lookup_entry(session_store, key)
        store = getattr(gateway, "persistence", None)
        funnel = getattr(gateway, "_handle_resume_command", None)
        if key is None or entry is None or store is None or not callable(funnel):
            return None
        current = str(getattr(entry, "session_id", "") or "")
        target = await find_target(store, platform=_platform(source), key=key, reply_id=reply_id, quote=quote,
                                   to_bot=bool(getattr(event, "reply_to_is_own_message", False)), cfg=cfg)
        if target is None or target == current:
            return None
        if getattr(entry, "active_turn_token", None):
            logger.info("reply-resume: reply targets %s but a turn is running on %s; not switching", target, key)
            return None
        try:
            resume_event = dataclasses.replace(event, text=f"/resume {target}")
        except Exception:
            logger.debug("reply-resume: cannot build the /resume event", exc_info=True)
            return None
        outcome = funnel(resume_event)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        switched = getattr(_lookup_entry(session_store, key), "session_id", None)
        if str(switched or "") != target:
            logger.warning("reply-resume: /resume %s did not switch %s (%s)", target, key, outcome)
            return None
        try:
            session_store.set_session_metadata(key, _RESET_POLICY_CLOCK, datetime.now().isoformat())
        except Exception:
            logger.debug("reply-resume: reset-policy clock stamp failed", exc_info=True)
        logger.info("reply-resume: %s resumed session %s (was %s)", key, target, current)
    except Exception:
        logger.warning("reply-resume: failed; message dispatched normally", exc_info=True)
    return None


def register(ctx: Any) -> None:
    ctx.register_hook("pre_gateway_dispatch", _maybe_resume)
    logger.info("reply-resume v0.1.0 armed (pre_gateway_dispatch)")
