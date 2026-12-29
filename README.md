# Personal Assistant (text-message based)

A personal assistant you talk to only by SMS. Three kinds of messages:

| # | Direction | What it is |
|---|-----------|------------|
| 1 | assistant → you | **Daily reminder**, sent at a set time, built from *sections* you choose |
| 2 | you → assistant | **Requests**: confirm actions, change/add sections, add/remove data |
| 3 | assistant → you | **Responses**: what changed, or answers to your questions |

Two sections come built in:
- **Networking**: tracks professional connections and how often you want to talk to each one, nudges you when someone is due, and logs it when you reply `DONE 1`.
- **Quote of the Day**: a quote from great literature or a leading thinker at the bottom of each message, cycling through the whole collection before repeating.

## Quick start (no phone needed)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env          # then edit .env
.venv\Scripts\python -m pa init
.venv\Scripts\python -m pa chat # text the assistant from your terminal
```

In `chat`, first text `JOIN` (the opt-in; see below), then try: `ADD Jane Smith, jane@x.com, every 30 days, high priority`, then `/send`
(sends today's reminder), then `DONE 1`, then `CONNECTIONS`.

With `ANTHROPIC_API_KEY` set in `.env`, you can text in plain English, e.g.
*"add a section with a word of the day"*, *"move the quote to the top and drop the quotation marks"*,
*"who haven't I talked to in 3 months?"*.

## Going live with Twilio

1. In `.env`, set `PA_CHANNEL=twilio` plus `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`,
   `TWILIO_FROM_NUMBER` and `PA_OWNER_PHONE`. On a trial account, your phone must be a verified caller ID.
2. Start a tunnel: `ngrok http 127.0.0.1:5000` (the explicit address avoids an IPv6 mismatch on Windows). Put the `https://…` URL in `.env` as `PA_PUBLIC_URL`.
3. In the Twilio console, under Phone Numbers → your number → Messaging → "A message comes in",
   choose Webhook, `POST`, `https://<your-ngrok-url>/sms`.
4. Run `.venv\Scripts\python -m pa serve`. It receives texts and sends the daily reminder at the set time.

Notes: trial accounts add a "Sent from your Twilio trial account" prefix and can only text verified numbers.
To send to US numbers after the trial, Twilio requires A2P 10DLC registration (or toll-free verification).

## Commands that work without AI

`HELP` · `PREVIEW` · `DONE 1` / `DONE 1 2` / `DONE Jane` · `CONNECTIONS` · `SECTIONS` · `PAUSE` / `RESUME` ·
`ADD Name, contact, every N days|weeks|months, high|normal|low priority` · `REMOVE Name`.
When AI is on, `ADD`/`REMOVE` and anything else go to the AI.

## How it's built

```
pa/
  config.py      settings from environment / .env (secrets live only here)
  db.py          SQLite + versioned, append-only schema migrations
  store.py       validated reads/writes; every change is logged
  sections/      section framework + registry; builtin.py has the built-in types
  reminder.py    assembles the daily message                       (type 1)
  commands.py    instant rule-based replies (DONE 1, PREVIEW, ...)  (types 2→3)
  agent.py       Claude tool-use loop for free-form requests        (types 2→3)
  tools.py       the ONLY actions the AI can take
  llm.py         Anthropic API wrapper (default model: Haiku 5.5, low cost)
  channels.py    console + Twilio delivery
  security.py    owner allowlist, Twilio signatures, rate limits, input cleanup
  server.py      Flask webhook (POST /sms), replies sent asynchronously
  scheduler.py   daily send, restart-safe (never double-sends)
  feedback.py    anonymised instance reports + master-side aggregation
  app.py         wires it all together
tests/           pytest suite: no network, no real API calls
examples/plugins example instance plugin (countdown section)
```

**Section types**: `networking`, `quote`, `text` (a fixed note), `list` (goals, books…, shown in full or rotating),
`generated` (written fresh daily by AI from your prompt). Every section also has common formatting settings:
`header_style`, `emoji`, `bullet`.

## Master codebase and instances ("forks")

- **Code vs. data.** This repo is the master codebase. Each user's customizations (sections, settings, contacts,
  quotes) live in their instance's database under `instance/`, not in the code. Pulling an upgrade never
  overwrites them, and `db.py` migrations upgrade old databases automatically.
- **Plugins.** An instance can add new section types by dropping a `.py` file in `instance/plugins/`
  (see `examples/plugins/countdown.py`). No change to the master code is needed.
- **Feedback loop.** `python -m pa feedback export` writes an anonymised report: section types used, settings
  changed, and feature requests the AI couldn't fulfil. It contains no names, contacts, quotes or message text.
  The owner reviews it and submits it (for example, attached to a GitHub issue). On the master side,
  `python -m pa feedback summarize <folder>` ranks popular custom section types (candidates to make built-in),
  the most-changed settings (candidates for better defaults), and the top feature requests.

### Extending the master codebase
- New section type: subclass `Section` in `pa/sections/builtin.py`, declare `config_options`,
  implement `render_body`, and decorate with `@register_section`. Commands, the AI tools and the feedback reports pick it up automatically.
- New AI capability: add a handler and a `Tool` entry in `pa/tools.py`.
- Schema change: **append** a migration to `MIGRATIONS` in `pa/db.py`. Never edit an existing one.

## SMS consent and opt-out

This is a personal project with exactly **one** SMS recipient: the person running it.

- **Opt-in by text:** nothing is sent until the owner texts **JOIN** (or **SUBSCRIBE**) to the assistant's number.
  The assistant confirms with: *"Personal Assistant: You're subscribed to 1 daily reminder text plus replies to your
  messages. Msg & data rates may apply. Reply HELP for help, STOP to opt out."* Before opting in, any other text
  gets only a prompt to text JOIN. (Code: `pa/consent.py`.)
- **One recipient only:** the app sends only to the owner's number (`PA_OWNER_PHONE` in their private `.env`)
  and ignores texts from any other number. It has no way to add other recipients.
- **Volume:** one scheduled daily message, plus replies to the owner's own texts (about 1–10 per day).
- **Opt-out:** reply **STOP** (or UNSUBSCRIBE, CANCEL, END, QUIT) at any time. All messages stop immediately.
  START re-subscribes. Each daily message ends with "Reply HELP for help, STOP to opt out."
- **Content:** personal reminders only. No marketing, no links, no third-party recipients, no data sharing.

See the [SMS Terms and Conditions](docs/TERMS.md) and [Privacy Policy](docs/PRIVACY.md).

![SMS opt-in workflow](docs/opt-in-flow.png)

## Security summary
- Only `PA_OWNER_PHONE` is served; other senders get no reply.
- Twilio webhook signatures are verified (HMAC-SHA1, checked against Twilio's official library).
- All SQL is parameterised; the AI can act only through validated tools (no code, files or network).
- Inbound texts are rate-limited, length-capped and stripped of control characters.
- Secrets live only in `.env` (git-ignored) and are never logged.

## Tests

```powershell
.venv\Scripts\python -m pytest
```
