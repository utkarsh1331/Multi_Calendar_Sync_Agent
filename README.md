# CalendarAgent

CalendarAgent is a local calendar coordination app that keeps Google Calendar, Fresha, and Schedulista aligned. It has a FastAPI backend for sync and automation, a Streamlit dashboard for manual control, and an AI chat endpoint that can create, edit, delete, and check conflicts across the connected calendars.

## What It Does

- Reads events from Google Calendar, Fresha iCal, and Schedulista iCal.
- Stores a unified local view in SQLite.
- Creates, edits, and deletes events across supported platforms.
- Uses browser automation for Fresha and Schedulista actions that are not available through simple calendar feeds.
- Uses Fresha API/session state where available for more reliable blocked-time operations.
- Detects conflicts and can suggest available slots before scheduling.
- Runs an automatic reconciliation loop in the backend, plus a manual `/sync` endpoint.
- Provides a Streamlit UI for calendar view, event actions, sync status, conflicts, and chat.

## Project Structure

```text
CalendarAgent/
  agents/          AI coordinator and tool execution layer
  bots/            Browser automation for Fresha and Schedulista
  database/        SQLite schema and async database helpers
  services/        Google Calendar, Fresha, Schedulista, lock, and sync services
  scripts/         Operational helper scripts for login/session setup
  app.py           Streamlit frontend
  main.py          FastAPI backend
  config.py        Environment-driven settings
  requirements.txt Python dependencies
```

## Runtime Flow

1. `main.py` starts the FastAPI app and initializes the local SQLite database.
2. The backend starts an automatic sync loop if `AUTO_SYNC_ENABLED=1`.
3. `services/reconciler.py` fetches calendar data from Google, Fresha, and Schedulista, compares it with the local database, and pushes missing changes to the other platforms when configured.
4. `agents/coordinator.py` receives chat requests and decides which calendar tool to call.
5. `agents/mcp_tools.py` executes scheduling, editing, deletion, conflict checks, and free-slot searches.
6. `bots/fresha_bot.py` and `bots/lista_bot.py` use Playwright browser automation for platform operations.
7. `app.py` runs the Streamlit dashboard and talks to the FastAPI API at `FASTAPI_BASE_URL`.

## Files Kept Out Of Git

The repository is prepared with a `.gitignore` that excludes local secrets and generated data, including:

- `.env`
- Google OAuth files such as `credentials.json` and `token.json`
- Browser profiles such as `browser_data/`, `browser_data_fresha/`, and `browser_data_schedulista/`
- Exported session state such as `browser_data_fresha_state.json`
- Local SQLite databases such as `calendar_agent.db`
- Logs, lock files, screenshots, test artifacts, and virtual environments

Use `.env.example` as the safe template for new setups.

## Prerequisites

- Python 3.11 or newer
- Google Chrome installed
- Google Cloud OAuth client JSON for Calendar API access
- Fresha and Schedulista account credentials
- iCal feed URLs for Fresha and Schedulista
- Groq API key

The Chrome executable path is currently configured in `config.py` as:

```python
CHROME_EXECUTABLE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
```

Update that path if Chrome is installed somewhere else.

## Setup

From the project root:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m playwright install chromium
```

Create local configuration:

```powershell
Copy-Item .env.example .env
```

Then edit `.env` with real credentials and feed URLs.

Place your Google OAuth client file at the path configured by `GOOGLE_CREDENTIALS_PATH`, usually:

```text
credentials.json
```

On first Google Calendar access, the app opens a browser for OAuth and creates `token.json`. Both files are intentionally ignored by Git.

## Fresha Session Setup

Fresha API operations need exported browser session state. After installing dependencies and filling `.env`, run:

```powershell
.\venv\Scripts\python.exe scripts\open_fresha_profile.py
```

Log in to Fresha in the opened browser if needed, then export the session:

```powershell
.\venv\Scripts\python.exe scripts\export_fresha_state.py
```

You can verify the login state with:

```powershell
.\venv\Scripts\python.exe scripts\check_fresha_login.py
```

The exported state file is local and must not be committed.

## Start The Backend

```powershell
.\venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001
```

Or use:

```powershell
.\start_backend.ps1
```

The API will be available at:

```text
http://127.0.0.1:8001
```

Useful endpoints:

- `GET /events` - list active unified events
- `POST /events` - create an event
- `PUT /events/{event_id}` - edit an event
- `DELETE /events/{event_id}` - delete an event
- `GET /conflicts` - list unresolved conflicts
- `POST /sync` - run manual reconciliation
- `POST /chat` - use the AI calendar coordinator

## Start The Streamlit UI

Open a second terminal with the virtual environment active:

```powershell
streamlit run app.py
```

The dashboard reads from the FastAPI backend configured by `FASTAPI_HOST` and `FASTAPI_PORT`.

## GitHub Upload Checklist

Before pushing:

```powershell
git init
git status --short
git add .
git status --short
```

Confirm that local-only files such as `.env`, `credentials.json`, `token.json`, `venv/`, browser profile folders, logs, screenshots, and `calendar_agent.db` are not staged.

Then commit and push:

```powershell
git commit -m "Prepare CalendarAgent for GitHub"
git branch -M main
git remote add origin <your-repo-url>
git push -u origin main
```
