# Personal Agent

A personal assistant that lives in Telegram. You text it like a person; it keeps your todos, events, reminders,
habits, weekly plans and memories, and it knows when you are at work and when you are free. It runs on free tiers.

## What it does

- **Todos and events**: capture by chatting. Areas, projects and tags are free text. Lists arrive as cards with a priority colour and one button per todo. "undo" reverts everything the last message or tap changed, for 10 minutes.
- **Reminders**: sent on the minute with Done / +1h / Tomorrow buttons. Events remind 30 minutes early.
- **Your week**: tell it your office or sleep hours once, and "I'm off today" or "working till 9 on Monday" when a day differs. Free time is worked out in code (`app/planner.py`), never guessed by the model.
- **iPhone calendar**: `/calendar` gives a private address the iPhone subscribes to, so todos show in its Calendar app (read only there). Optionally it also iCloud calendars every 15 minutes, plans around their appointments, and offers a new time if one lands on a planned session. Read only.
- **Important email**: once in the morning and whenever asked, reads new mail from any number of Gmail accounts, drops promotions, and lists what matters with the reason. Buttons turn a mail into a todo, ignore it, or always show its sender, and the sorting learns from them. It can't send, answer or delete mail.
- **Weekly goals**: "gym 4 times this week" offers the lightest days with free slots, and saves them when you tap. If a day changes and a session no longer fits, it offers a new time.
- **Scheduled messages**: a morning question (what do you need to get done today?), an evening check, and a Sunday question about the week ahead. Answers become todos, spread over the free days. Times and contents change by asking in chat.
- **Habits and memory**: streaks and progress; lasting facts are saved from ordinary chat, and a running summary keeps past conversations.
- **Shortcuts that need no AI**: `/today`, `/week`, `/mail`, `/calendar`, `/todos`, `/add`, `/done`, `/undo` and more, see `/start`.

## How it is built

| Part | Job |
|---|---|
| `main.py` | The web server. Checks the caller, stores the update, answers |
| `inbox.py` | Stored Telegram updates, handled once each and in order by two workers |
| `handlers.py`, `commands.py`, `cards.py` | Messages, button taps, slash commands, how things look |
| `agent/` | Prompt, tools, the model loop, `intent.py` (checks tool calls against the user's words), `digest.py` (memory) |
| `services/` | All reads and writes of the user's data |
| `planner.py` | Free time and best days. Pure functions |
| `delivery.py`, `keepalive.py` | Reminders and scheduled messages, keeping the free server awake |
| `calendar_feed.py`, `calendar_out.py` | Reads the iCloud calendars; serves todos as a calendar |
| `mail.py`, `google/mail.gs` | Reads and sorts new mail; the script that runs inside each Gmail account |
| `llm_service.py`, `telegram_service.py`, `db_service.py` | Groq with fallback models, Telegram, Postgres and migrations |

Two rules hold throughout. Anything that must be right is computed in code, and the model only picks tools and words.
Anything sent is claimed on a short lease, sent, and only then marked as sent.

## Setup

1. Python 3.11+, a Telegram bot from [@BotFather](https://t.me/botfather), a Groq API key and a Postgres database (Neon).
2. `python -m venv venv && source venv/bin/activate && pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill it in. On Render, put the same variables in the Environment tab.
   If `TELEGRAM_TOKEN`, `GROQ_API_KEY`, `DATABASE_URL`, `TELEGRAM_WEBHOOK_SECRET` or `ALLOWED_CHAT_IDS` is missing, the server
   logs its name and exits, so Render keeps the previous version live. A missing `CRON_SECRET` only logs a warning.
4. Register the webhook:
   `https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://<APP_URL>/webhook&secret_token=<TELEGRAM_WEBHOOK_SECRET>`

Dependencies are listed in `requirements.in` and pinned with hashes in `requirements.txt`.

### iPhone calendar

Todos to the iPhone need no setup on the server: `/calendar` shows the button, `/calendar reset` replaces the address.
The other direction, reading appointments:

Turn on Public Calendar for an iCloud calendar and put its `webcal://` link in `CALENDAR_ICS_URLS` (several with commas).
Anyone who has the link can read that calendar, so keep it out of chats and commits. Only `*.icloud.com` is ever contacted, the
link is never stored or logged, and removing it deletes the copied events. It needs exactly one ID in `ALLOWED_CHAT_IDS`.
`GET /` shows `calendar` as `off`, `ok` with the time, or `failing` with the reason.

### Email

Once per Gmail account, signed in to that account:

1. Make one key for all of them: `openssl rand -hex 32`.
2. [script.google.com](https://script.google.com), New project. Paste `google/mail.gs` and put the key in `KEY`. In Project Settings turn on
   "Show appsscript.json", and paste `google/appsscript.json` into that file.
3. Run `test` once and allow access. Google warns that the app is unverified, because it is your own.
4. Deploy, New deployment, Web app. Execute as: Me. Who has access: Anyone. Copy the address that ends in `/exec`.
5. Set `MAIL_KEY` to the key and `MAIL_SCRIPTS` to `main=https://script.google.com/.../exec,college=https://...`.

The script only has permission to read. It returns sender, subject and first words, keeps one-time codes in Gmail, and shortens long numbers.
An address without the key returns nothing, but keep both out of chats and commits. iCloud mail works by forwarding it to one of these accounts.
What mails say never reaches the chat model. A separate AI call without tools sorts them, so a mail can't make the bot do anything.
`GET /` shows `mail` as `off`, `ok` with the time, or `failing` with the reason. It needs exactly one ID in `ALLOWED_CHAT_IDS`.

### Staying awake

Render's free tier sleeps after 15 minutes without requests. Once awake, the server requests its own address every 10 minutes
from 08:00 to midnight, and overnight only when something is due before morning. Something outside still has to wake it in the morning:

- `.github/workflows/wake.yml` tries from 08:00 IST on. GitHub can start it hours late.
- [cron-job.org](https://cron-job.org) is the second route: `POST https://<APP_URL>/cron/tick` with header `X-Cron-Secret: <CRON_SECRET>`, every 10 minutes from 08:00 to 23:59.

`GET /` shows the running commit, when it started and when the cron last got through.

### Done log in Obsidian

`obsidian/done-log` is a small plugin that writes finished todos into one note per week. Copy the folder to `.obsidian/plugins/` in the vault, and add
`data.json` with `{"url": "https://<APP_URL>", "key": "...", "folder": "Done Log"}`. The key comes from
`python -c "from app import done_log; print(done_log.key())"` with the server's `TELEGRAM_WEBHOOK_SECRET`. It opens nothing but this log.

### Tests

They need an empty throwaway Postgres with SSL on, and never call Telegram or Groq. Without `TEST_DATABASE_URL` only the pure tests run.

```bash
TEST_DATABASE_URL=postgresql://... python -m unittest discover -s tests -t .
```

`API_KEY` turns on a small REST API and `/docs`; every request needs it in `X-API-Key`. Leave it unset if you don't use it.
