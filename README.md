# hermes-reply-resume

Reply to an earlier message in a chat, and [Hermes Agent](https://github.com/NousResearch/hermes-agent)
continues **the conversation that message came from**, with its full history, instead of the
current one.

Made for chat apps where one long thread is the norm (WhatsApp, Telegram). Pair it with
[`hermes-session-reset-policy`](https://github.com/fastfinge/hermes-session-reset-policy):

- you go quiet for 2 hours → your next message starts a **fresh** session (cheap, no stale context);
- you swipe-reply to an older message → that **old** session comes back;
- `/new` still starts a fresh one any time.

## How it works

A `pre_gateway_dispatch` hook runs on every inbound message that is a platform reply:

1. Skips slash commands, unauthorised senders (asks the gateway's own authorisation helper), and
   messages that are not replies.
2. Lists the past sessions of the **same chat route** (same `session_key`): never another chat or
   another user's route. Only sessions active in the last `max_age_days`.
3. Finds the session holding the replied-to message, newest first:
   - your own message → exact `platform_message_id` match;
   - a bot message → the quoted text, normalised so `*bold*` vs `**bold**`, punctuation and spacing
     don't matter. Long quotes are probed at start, middle and end, so a chunk of a long reply matches.
4. No match (a cron report, a status ping) or a match in the current session → nothing happens;
   Hermes's normal `[Replying to: "…"]` context still applies.
5. A turn still running on the route → nothing happens.
6. Otherwise it switches the route through the gateway's own **`/resume` funnel** (access checks,
   cached-agent eviction, conversation-scope clear), stamps `hermes-session-reset-policy`'s
   activity clock so the idle reset doesn't rotate the resumed thread, and the message is dispatched
   into the resumed session.

Any error is logged and the message is handled normally. No timers, no network, no background
writes.

## Install

```bash
hermes plugins install <this repo's git URL>
hermes plugins enable hermes-reply-resume
```

## Config (optional)

```yaml
reply_resume:
  enabled: true
  max_age_days: 30     # ignore sessions inactive for longer
  max_sessions: 50     # newest route sessions scanned per reply
  min_quote_chars: 20  # shorter quotes are too ambiguous to match
```

Per profile: each profile's own `config.yaml` is read.

## Limits

- Bot replies are matched by text because Hermes stores no platform id for them. Two sessions
  holding the exact same bot text: the newest wins.
- Needs the platform to deliver the quoted text or id (WhatsApp via the Hermes bridge and Telegram do).

## Tests

```bash
pip install pytest
python -m pytest -q
```

The suite uses fake gateway/store objects and needs no Hermes install.

## License

MIT
