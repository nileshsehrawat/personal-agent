# 🤖 Personal Agent

A powerful, AI-integrated personal assistant that lives in your Telegram. Designed to manage your tasks, track your habits, remember important details, and schedule your life—all through a clean, service-oriented architecture.

## 🚀 Current Features
- **Todos**: Capture by chatting ("pay rent Friday"). Areas (Work, Personal, ...) and projects are free text, priority is urgent/high/medium/low, and "today", "this week" and "overdue" are computed from due dates. Completed todos form a done log. "undo" reverts the last change within 10 minutes.
- **Reminders and scheduled messages**: Timed todos remind at their time, events 30 minutes before, each with a line written for that item. "Every day" chores arrive as todos with Done buttons. A morning brief and a weekly review, and an evening check at 21:00 if anything is still open. Reminders have Done / +1h / Tomorrow buttons; lists have one button per todo, so each is ticked off on its own. Every listed todo shows its priority colour, due time, project, tags and when it was added (`app/cards.py`). Times and contents are changed by asking in chat.
- **Habit Tracking**: Track daily/weekly habits with automatic streak calculation.
- **Events**: Meetings and appointments live in the same list as todos, marked as events. They get reminders and drop off once they are over.
- **Personal Memory**: Facts are saved from ordinary chat. A background call on a small model (`LLM_DIGEST_MODEL`) keeps a running summary, so the agent remembers past conversations.
- **Dual Interface**:
  - **Telegram Bot**: Natural chat. The agent decides when to call tools. Slash commands (`/today`, `/tasks`, etc.) still work as shortcuts.
  - **REST API**: Swagger UI for programmatic access, protected by `X-API-Key`.
- **AI-Powered**: Groq (`openai/gpt-oss-120b`) with tool calling for natural conversation.

## 🛠️ Tech Stack
- **Backend**: FastAPI (Python)
- **Database**: PostgreSQL (Neon.tech)
- **LLM**: Groq API (`openai/gpt-oss-120b`, set with `LLM_MODEL`)
- **Deployment**: Render.com
- **Interface**: Telegram Bot API

---

## ⚙️ Setup Instructions

If you want to host your own version of this agent, follow these steps:

### 1. Prerequisites
- Python 3.10+
- A Telegram account
- A Groq API account

### 2. Local Setup
1. **Clone the repo:**
   ```bash
   git clone <your-repo-url>
   cd personal-agent
   ```
2. **Create a virtual environment:**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```
3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
4. **Configure Environment Variables:**
   Create a `.env` file in the root directory:
   ```env
   TELEGRAM_TOKEN=your_telegram_bot_token
   GROQ_API_KEY=your_groq_api_key
   DATABASE_URL=postgresql://...
   TELEGRAM_WEBHOOK_SECRET=some_random_string
   ALLOWED_CHAT_IDS=your_chat_id
   API_KEY=some_random_string
   ```
   See `.env.example` for all options.

### 3. Telegram Bot Setup
1. Message [@BotFather](https://t.me/botfather) on Telegram.
2. Create a new bot and copy the **API Token**.
3. Set your bot's domain (once deployed) using the Webhook URL:
   `https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://<YOUR_APP_URL>/webhook&secret_token=<TELEGRAM_WEBHOOK_SECRET>`

### 4. Scheduler (reminders and briefs)
Render's free tier sleeps after 15 minutes without requests. Once awake, the server requests its own address every 10 minutes until midnight and checks reminders itself (`app/keepalive.py`). It still needs something outside to wake it in the morning: `.github/workflows/wake.yml` does that, and a cron service is the second route. `GET /` shows when the server started and when the cron last got through.
1. Set `CRON_SECRET` in Render.
2. On [cron-job.org](https://cron-job.org), create a job that sends `POST https://<YOUR_APP_URL>/cron/tick` with header `X-Cron-Secret: <CRON_SECRET>`.
3. Run it every 10 minutes between 08:00 and 23:59 in your timezone. Each call keeps the server awake, and the night hours stay free for other services in the workspace's 750 free instance hours.

### 5. Tests
Unit tests need an empty throwaway Postgres with SSL on. Without `TEST_DATABASE_URL` only the formatting tests run.
```bash
TEST_DATABASE_URL=postgresql://... python -m unittest discover -s tests -t .
```

### 6. Deployment
This project is pre-configured for **Render**.
1. Push your code to GitHub.
2. Create a "Web Service" on Render.
3. Add the variables from `.env.example` to the Environment tab.

---

## 📅 Roadmap & Future Plans

- [x] **Phase 4: AI Tool Calling**: Move beyond commands. The AI will understand natural language like *"Remind me to call the doctor tomorrow"* and automatically call the `create_task` function.
- [ ] **Phase 5: Daily Briefings**: Automated morning messages summarizing your day's tasks, events, and habit streaks.
- [ ] **Phase 6: Advanced Integrations (n8n)**: Connecting the agent to external tools like Google Calendar, Gmail, and Notion.
- [ ] **Phase 7: Vector Memory**: Using RAG (Retrieval-Augmented Generation) to handle thousands of personal memories efficiently.

---

## 🤝 Contributing
Feel free to fork this project, open issues, or submit pull requests. Let's build the ultimate personal assistant!
