import os
from dotenv import load_dotenv

load_dotenv()


def _clean_env(value: str | None) -> str | None:
    if value is None:
        return None
    return value.split("#", 1)[0].strip()

# === GROQ ===
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = "llama-3.3-70b-versatile"

# === GOOGLE CALENDAR ===
GOOGLE_CREDENTIALS_PATH = os.getenv("GOOGLE_CREDENTIALS_PATH", "credentials.json")
GOOGLE_TOKEN_PATH = os.getenv("GOOGLE_TOKEN_PATH", "token.json")
GOOGLE_CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
GOOGLE_SCOPES = ["https://www.googleapis.com/auth/calendar"]

# === FRESHA ===
FRESHA_EMAIL = _clean_env(os.getenv("FRESHA_EMAIL"))
FRESHA_PASS = _clean_env(os.getenv("FRESHA_PASS"))
FRESHA_SYNC_URL = _clean_env(os.getenv("FRESHA_SYNC_URL"))
FRESHA_LOCATION_ID = _clean_env(os.getenv("FRESHA_LOCATION_ID", "2949202"))
FRESHA_RESOURCE = _clean_env(os.getenv("FRESHA_RESOURCE", "e-working"))
FRESHA_PROVIDER_ID = _clean_env(os.getenv("FRESHA_PROVIDER_ID", "2852990"))
FRESHA_API_LOCATION_ID = _clean_env(os.getenv("FRESHA_API_LOCATION_ID", "2951287"))
FRESHA_EMPLOYEE_ID = _clean_env(os.getenv("FRESHA_EMPLOYEE_ID", "5215375"))
FRESHA_COOKIE_STATE_PATH = _clean_env(
    os.getenv("FRESHA_COOKIE_STATE_PATH", "browser_data_fresha_state.json")
)

# === SCHEDULISTA ===
SCHEDULISTA_EMAIL = _clean_env(os.getenv("LISTA_EMAIL"))
SCHEDULISTA_PASS = _clean_env(os.getenv("LISTA_PASS"))
SCHEDULISTA_SYNC_URL = _clean_env(os.getenv("SCHEDULISTA_SYNC_URL"))

# === BROWSER ===
# Path to your Chrome executable
CHROME_EXECUTABLE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
# Persistent profile folder (keeps login sessions)
BROWSER_DATA_DIR = os.path.join(os.path.dirname(__file__), "browser_data")
BROWSER_DATA_DIR_FRESHA = os.path.join(os.path.dirname(__file__), "browser_data_fresha")
BROWSER_DATA_DIR_SCHEDULISTA = os.path.join(os.path.dirname(__file__), "browser_data_schedulista")

# === DATABASE ===
DB_PATH = os.path.join(os.path.dirname(__file__), "calendar_agent.db")

# === APP ===
FASTAPI_PORT = int(os.getenv("FASTAPI_PORT", 8001))
FASTAPI_HOST = os.getenv("FASTAPI_HOST", "127.0.0.1")
FASTAPI_BASE_URL = f"http://{FASTAPI_HOST}:{FASTAPI_PORT}"
# Keep the agent responsive to manual/offline calendar changes by default.
AUTO_SYNC_ENABLED = _clean_env(os.getenv("AUTO_SYNC_ENABLED", "1")) not in ("0", "false", "False", "no", "No")
SYNC_PROPAGATE_DELETES = _clean_env(os.getenv("SYNC_PROPAGATE_DELETES", "1")) not in ("0", "false", "False", "no", "No")
SCHEDULISTA_GOOGLE_SYNC_ENABLED = _clean_env(
    os.getenv("SCHEDULISTA_GOOGLE_SYNC_ENABLED", "1")
) not in ("0", "false", "False", "no", "No")
AUTO_SYNC_INTERVAL_SECONDS = int(os.getenv("AUTO_SYNC_INTERVAL_SECONDS", 5))
AUTO_SYNC_STARTUP_DELAY_SECONDS = int(os.getenv("AUTO_SYNC_STARTUP_DELAY_SECONDS", 10))
ICAL_FETCH_TIMEOUT_SECONDS = int(os.getenv("ICAL_FETCH_TIMEOUT_SECONDS", 8))
