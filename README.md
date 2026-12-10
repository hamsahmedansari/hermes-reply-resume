# hermes-reply-resume

<p align="center"><img src="docs/banner.jpg" alt="hermes-reply-resume: reply to an old message and your Hermes agent picks up where you left off. Works with WhatsApp and Telegram, open source, MIT." width="100%"></p>


[![tests](https://github.com/hamsahmedansari/hermes-reply-resume/actions/workflows/pytest.yml/badge.svg)](https://github.com/hamsahmedansari/hermes-reply-resume/actions/workflows/pytest.yml)
[![release](https://img.shields.io/github/v/release/hamsahmedansari/hermes-reply-resume)](https://github.com/hamsahmedansari/hermes-reply-resume/releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) extension that lets your agent
**resume where you left off**: reply to an earlier message in a chat, and Hermes continues the
conversation that message came from, with its full history.

Made for chat apps where one long thread is the norm (WhatsApp, Telegram). Pair it with
[`hermes-session-reset-policy`](https://github.com/fastfinge/hermes-session-reset-policy) and you get:

- you go quiet for 2 hours → your next message starts a **fresh** conversation (small context, lower cost);
- you swipe-reply to an older message → that **old** conversation comes back;
- `/new` still starts a fresh one any time.

## Install

```bash
hermes plugins install https://github.com/hamsahmedansari/hermes-reply-resume
hermes plugins enable hermes-reply-resume
```

Enabling reloads plugins in the running gateway; no restart needed. You should see this in the
gateway log:

```
reply-resume v0.1.0 armed (pre_gateway_dispatch)
```

No Python dependencies, no network calls, no background jobs.

## Try it

1. Ask your agent something.
2. Send `/new` and ask something unrelated.
3. Reply to the agent's answer from step 1 with a follow-up.

The agent answers with the step-1 conversation in mind, and the log shows
`reply-resume: <chat> resumed session <id> (was <id>)`.

## Config (optional)

```yaml
reply_resume:
  enabled: true
  max_age_days: 30     # ignore conversations inactive for longer
  max_sessions: 50     # newest conversations scanned per reply
  min_quote_chars: 20  # shorter quotes are too ambiguous to match
```

With Hermes profiles, each profile reads its own `config.yaml`.

## How it works

A `pre_gateway_dispatch` hook runs on every inbound message that is a platform reply:

1. Skips slash commands, unauthorised senders (it asks the gateway's own authorisation check),
   and messages that are not replies.
2. Lists past sessions of the **same chat route** only (same `session_key`), never another chat
   or another user's route, and only sessions active in the last `max_age_days`.
3. Finds the session holding the replied-to message, newest first:
   - your own message → exact `platform_message_id` match;
   - the agent's message → the quoted text, normalised so `*bold*` vs `**bold**`, punctuation and
     spacing don't matter. Long quotes are probed at start, middle and end, so a chunk of a long
     reply still matches.
4. No match (a scheduled report, a status ping) or a match in the current session → nothing
   happens; Hermes's normal `[Replying to: "…"]` context still applies.
5. The agent is still busy on that chat → nothing happens.
6. Otherwise it switches through the gateway's own **`/resume`** handler (access checks, cached
   agent eviction, scope clear), updates `hermes-session-reset-policy`'s activity clock so the idle
   reset doesn't immediately rotate the resumed conversation, and the message is handled there.

Any error is logged and the message is handled normally.

## Limits

- Hermes stores no platform message id for the agent's own replies, so those are matched by text.
  If two conversations contain the exact same reply, the newest wins.
  ([Upstream issue](https://github.com/NousResearch/hermes-agent/issues/167731) to store that id.)
- Built and used on WhatsApp. Telegram delivers the same reply fields to Hermes, so it should work
  the same, but hasn't been tested there yet. Reports welcome.

## Guides

- [How to Make Your Hermes Agent Resume Where You Left Off](https://medium.com/@hamsahmedansari/how-to-make-your-hermes-agent-resume-where-you-left-off-11ba6f4265d9) (setup guide)

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite uses fake gateway/store objects and needs no Hermes install.

## License

[MIT](LICENSE)
