"""Behaviour tests for hermes-reply-resume, with fake gateway / store objects (no Hermes install)."""
import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any, Optional

import pytest

NOW = time.time()
DAY = 86400.0
KEY = "agent:main:whatsapp:group:123@g.us:hams"


# ----------------------------------------------------------------------------- fakes
@dataclasses.dataclass
class Event:
    text: str = "what about pricing?"
    source: Any = dataclasses.field(default_factory=lambda: SimpleNamespace(
        platform=SimpleNamespace(value="whatsapp"), chat_id="123@g.us", user_id="hams", profile=None))
    reply_to_message_id: Optional[str] = None
    reply_to_text: Optional[str] = None
    reply_to_is_own_message: bool = False

    def get_command(self):
        t = self.text.lstrip()
        return t[1:].split()[0] if t.startswith("/") else None

    def get_command_args(self):
        t = self.text.lstrip()
        if t.startswith("/"):
            parts = t.split(maxsplit=1)
            return parts[1] if len(parts) > 1 else ""
        return t


class Row(SimpleNamespace):
    pass


def row(role, content, pmid=None, ts=NOW):
    return Row(role=role, content=content, platform_message_id=pmid, timestamp=ts)


class FakeAioSessions:
    def __init__(self, sessions):
        self.sessions = sessions  # list of (sid, session_key, last_active)
        self.calls = []

    async def search_sessions(self, *, sources=None, window=None, **_):
        self.calls.append(sources)
        out = []
        for sid, key, last in sorted(self.sessions, key=lambda s: -s[2]):
            out.append(SimpleNamespace(session=SimpleNamespace(session_id=sid, session_key=key), last_active=last))
        return tuple(out)


class FakeAioMessages:
    def __init__(self, transcripts):
        self.transcripts = transcripts

    async def read_transcript(self, sid, *_a, **_k):
        if sid == "boom":
            raise RuntimeError("db gone")
        return tuple(self.transcripts.get(sid, ()))


class FakeStore:
    def __init__(self, sessions, transcripts):
        self.aio = SimpleNamespace(sessions=FakeAioSessions(sessions), messages=FakeAioMessages(transcripts))


class FakeSessionStore:
    def __init__(self, sid="current", in_flight=False):
        self.entry = SimpleNamespace(session_id=sid, active_turn_token="tok" if in_flight else None, metadata={})
        self.meta = {}

    def lookup_by_session_key(self, key):
        return self.entry if key == KEY else None

    def set_session_metadata(self, key, name, value):
        self.meta[(key, name)] = value


class FakeGateway:
    def __init__(self, store, session_store, authorized=True):
        self.persistence = store
        self.session_store = session_store
        self.authorized = authorized
        self.resumed = []

    def _is_user_authorized_for_source(self, source):
        return self.authorized

    def _session_key_for_source(self, source):
        return KEY

    async def _handle_resume_command(self, event):
        target = event.get_command_args().strip()
        self.resumed.append(target)
        self.session_store.entry = SimpleNamespace(session_id=target, active_turn_token=None, metadata={})
        return f"Resumed {target}"


BOT_TEXT = ("**AWS Amplify pricing** — Amplify Hosting is *not* free: the free tier covers "
            "1,000 build minutes and 15 GB served per month for 12 months, then pay-as-you-go.")


def world(**kw):
    sessions = kw.get("sessions", [
        ("current", KEY, NOW),
        ("old", KEY, NOW - 3 * 3600),
        ("other-chat", "agent:main:whatsapp:dm:999", NOW - 3600),
    ])
    transcripts = kw.get("transcripts", {
        "current": [row("user", "hi"), row("assistant", "Hi Hams!")],
        "old": [row("user", "is amplify free now?", pmid="WA-USER-1"), row("assistant", BOT_TEXT)],
        "other-chat": [row("assistant", BOT_TEXT), row("user", "x", pmid="WA-OTHER")],
    })
    ss = FakeSessionStore(in_flight=kw.get("in_flight", False))
    gw = FakeGateway(FakeStore(sessions, transcripts), ss, authorized=kw.get("authorized", True))
    return gw, ss


@pytest.fixture(autouse=True)
def default_config(rr, monkeypatch):
    monkeypatch.setattr(rr, "_read_config", lambda profile: dict(rr.DEFAULTS))


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------------- text helpers
def test_normalize_strips_markdown_and_whitespace(rr):
    assert rr.normalize("**AWS  Amplify**\n_pricing_ ~x~ `y`") == "aws amplify pricing x y"


def test_content_text_handles_parts(rr):
    assert rr.content_text([{"type": "text", "text": "a"}, {"type": "image"}, "b"]) == "a b"
    assert rr.content_text(None) == ""


def test_quote_matches_whatsapp_formatting(rr):
    quote = ("*AWS Amplify pricing* — Amplify Hosting is _not_ free: the free tier covers "
             "1,000 build minutes and 15 GB served per month for 12 months, then pay-as-you-go.")
    assert rr.quote_matches(quote, BOT_TEXT)


def test_quote_matches_a_chunk_of_a_long_reply(rr):
    long = "intro paragraph. " * 40 + BOT_TEXT + " outro. " * 40
    assert rr.quote_matches(BOT_TEXT, long)


def test_quote_too_short_never_matches(rr):
    assert not rr.quote_matches("ok", "ok thanks")


def test_quote_does_not_match_different_text(rr):
    assert not rr.quote_matches(BOT_TEXT, "Something entirely different about Kubernetes and pricing.")


# ----------------------------------------------------------------------------- hook behaviour
def test_reply_to_old_bot_message_resumes_that_session(rr):
    gw, ss = world()
    ev = Event(reply_to_message_id="WA-BOT-9", reply_to_text=BOT_TEXT)
    assert run(rr._maybe_resume(ev, gw, ss)) is None
    assert gw.resumed == ["old"]


def test_reply_to_own_old_message_matches_by_platform_id(rr):
    gw, ss = world()
    ev = Event(reply_to_message_id="WA-USER-1", reply_to_text="is amplify free now?",
               reply_to_is_own_message=False)
    run(rr._maybe_resume(ev, gw, ss))
    assert gw.resumed == ["old"]


def test_not_a_reply_does_nothing(rr):
    gw, ss = world()
    run(rr._maybe_resume(Event(), gw, ss))
    assert gw.resumed == []


def test_slash_command_does_nothing(rr):
    gw, ss = world()
    run(rr._maybe_resume(Event(text="/new", reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_unauthorized_sender_does_nothing(rr):
    gw, ss = world(authorized=False)
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_reply_into_current_session_does_nothing(rr):
    gw, ss = world(transcripts={"current": [row("assistant", BOT_TEXT)], "old": [row("assistant", BOT_TEXT)]})
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_other_chats_sessions_are_never_candidates(rr):
    gw, ss = world(sessions=[("current", KEY, NOW), ("other-chat", "agent:main:whatsapp:dm:999", NOW)])
    run(rr._maybe_resume(Event(reply_to_message_id="WA-OTHER", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_no_match_falls_through(rr):
    gw, ss = world()
    run(rr._maybe_resume(Event(reply_to_message_id="cron-1",
                               reply_to_text="Cronjob Response: daily digest of nothing relevant here"), gw, ss))
    assert gw.resumed == []


def test_turn_in_flight_does_not_switch(rr):
    gw, ss = world(in_flight=True)
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_sessions_older_than_max_age_are_ignored(rr, monkeypatch):
    monkeypatch.setattr(rr, "_read_config", lambda p: {**rr.DEFAULTS, "max_age_days": 1})
    gw, ss = world(sessions=[("current", KEY, NOW), ("old", KEY, NOW - 3 * DAY)])
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_disabled_in_config(rr, monkeypatch):
    monkeypatch.setattr(rr, "_read_config", lambda p: {**rr.DEFAULTS, "enabled": False})
    gw, ss = world()
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == []


def test_newest_matching_session_wins(rr):
    gw, ss = world(
        sessions=[("current", KEY, NOW), ("older", KEY, NOW - 5 * 3600), ("newer", KEY, NOW - 3 * 3600)],
        transcripts={"current": [], "older": [row("assistant", BOT_TEXT)], "newer": [row("assistant", BOT_TEXT)]})
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == ["newer"]


def test_transcript_read_error_skips_that_session(rr):
    gw, ss = world(sessions=[("current", KEY, NOW), ("boom", KEY, NOW - 60), ("old", KEY, NOW - 3600)])
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert gw.resumed == ["old"]


def test_resume_stamps_reset_policy_clock(rr):
    gw, ss = world()
    run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss))
    assert (KEY, "srp_last_user_inbound") in ss.meta


def test_resume_funnel_error_never_raises(rr):
    gw, ss = world()

    async def broken(event):
        raise RuntimeError("funnel exploded")
    gw._handle_resume_command = broken
    assert run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss)) is None


def test_store_failure_never_raises(rr):
    gw, ss = world()
    gw.persistence = None
    assert run(rr._maybe_resume(Event(reply_to_message_id="x", reply_to_text=BOT_TEXT), gw, ss)) is None
    assert gw.resumed == []


def test_register_wires_the_hook(rr):
    hooks = []
    rr.register(SimpleNamespace(register_hook=lambda name, fn: hooks.append((name, fn))))
    assert hooks == [("pre_gateway_dispatch", rr._maybe_resume)]
