# Vital-ai

Upload your Apple Health export, then chat with your data. An AI agent looks up the numbers it needs, explains trends in plain English and draws charts.

**Stack:** FastAPI · Jinja templates · MySQL/MariaDB · Groq (Qwen3) and Gemini · Chart.js (bundled). One Python service, no build step.

## Features

- **Agent chat.** The model calls tools (metric series, period comparisons, charts, activity rings, workouts, and SQL stored functions for trends and correlations) instead of reading a pasted dump. Pick Groq or Gemini per chat.
- **Fast import.** A 154 MB export (355k records) imports in about 14 s, down from 9 minutes. See [BENCHMARKS.md](BENCHMARKS.md).
- **Dashboard.** Steps, heart rate, HRV, energy and more over any range.
- **Safe to host publicly.** Login required for everything, salted password hashes, per-user daily AI limits, login/sign-up/upload throttling.

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env            # fill in the DB, SESSION_SECRET and at least one AI key
mysql -u USER -p < queries.sql  # schema, stored functions (demo accounts in it cannot log in)
python main.py                  # http://localhost:8000
```

Quick local database: `docker run -d -p 3306:3306 -e MARIADB_ROOT_PASSWORD=dev mariadb:11`

On start the app creates its `ai_usage` table and refreshes the stored functions from `queries.sql`.

## Using it

1. Create an account, then export from the iPhone Health app: profile picture → **Export All Health Data**. Apple Watch data is included.
2. Upload the zip on the **Your data** page (the page also explains the export steps).
3. Ask things like "How has my HRV changed lately?" or "Compare my steps this month with last month".

Each account gets 2 prompts per day by default (`USER_PROMPTS_PER_DAY`). Charts, the dashboard and importing are not limited.

## Layout

| | |
|---|---|
| `main.py` | pages, auth, upload and JSON API |
| `agent.py` | LLM tool-calling loop and the health tools |
| `chat_service.py` | chats, history and usage limits |
| `metrics.py` | daily metric queries shared by the dashboard and the agent |
| `transfer.py` | streaming batch importer for `export.xml` |
| `queries.sql` | schema, triggers, procedures, stored functions |
| `templates/`, `static/` | pages, styles, small vanilla-JS files |

## Tests

```bash
python test_transfer.py   # importer parsing, no database needed
python test_core.py       # passwords, rate limits, agent loop with a scripted model
python bench.py export.zip  # import benchmark against a Docker MariaDB, see BENCHMARKS.md
```

Not medical advice.
