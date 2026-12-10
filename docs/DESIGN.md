# hermes-reply-resume — design (draft, 2026-12-11)

Swipe-reply to an old message in a chat → Hermes continues **the session that message came
from**, instead of the current one. Works alongside the 2-hour idle reset
(`hermes-session-reset-policy`): replying to an old message resumes that thread; any other message
after 2 h starts a new one. Built as a standalone Hermes plugin so it can be open-sourced.

## What Hermes gives us (checked on v0.23.4, mini PC)

| Need | Found |
|---|---|
| Which message was replied to | WhatsApp bridge → `MessageEvent.reply_to_message_id`, `reply_to_text`, `reply_to_is_own_message` |
| A hook before the message is handled | `pre_gateway_dispatch` (same hook the reset plugin uses) |
| A safe way to switch session | `gateway._handle_resume_command` — the `/resume` funnel (access checks, agent eviction, scope clear) |
| Map **your** old messages to a session | `messages.platform_message_id` is filled for user rows → exact match |
| Map **bot** messages to a session | not stored (`platform_message_id` empty for assistant rows) → match the quoted text against assistant messages |

## Flow (per inbound message)

1. Not a reply, or a slash command → do nothing.
2. Sender not authorised → do nothing (same check as the reset plugin).
3. Find the target session, only among sessions of **this same chat route** (`session_key`):
   - replied to your own message → `messages.platform_message_id = reply_to_message_id` (exact);
   - replied to a bot message → normalised quoted text (markdown/whitespace stripped) contained in an
     assistant message; newest match wins; only messages from the last `max_age_days`.
4. No match (e.g. a cron/status message that never belonged to a session), or it is already the
   current session → do nothing; Hermes's normal reply quoting still applies.
5. A turn is still running on this route → do nothing (never interrupt work).
6. Otherwise switch with the `/resume <session_id>` funnel, stamp the reset plugin's activity clock
   (`srp_last_user_inbound` = now) so the idle reset doesn't immediately rotate the resumed thread,
   and let the message dispatch into the resumed session.

## Config (`config.yaml`)

```yaml
reply_resume:
  enabled: true
  max_age_days: 30        # ignore replies to anything older
  notify: false           # true = short "↩ resumed: <title>" before the answer (later)
```

## Safety

- Never crosses chats or users: candidate sessions must share the route's `session_key`.
- Read-only on `state.db` for matching; the switch itself goes through Hermes's own funnel.
- Any error → log and fall through to normal handling (fail-open, never blocks a message).
- No timers, no background writes, no network.

## Tests

pytest with a fake gateway/store + a temp SQLite file: own-message match, bot-text match
(markdown differences, chunked replies), no match, other chat's session ignored, current session,
turn in flight, unauthorised sender, disabled config, error fall-through, clock stamp.

## Release (after Hams is happy with it live)

Own GitHub repo (MIT, like the reset plugin), README with the 2-hour-reset pairing, CI with pytest,
then a Hermes plugin catalog entry.
