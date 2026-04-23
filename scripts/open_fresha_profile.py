import os
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import BROWSER_DATA_DIR_FRESHA, CHROME_EXECUTABLE, FRESHA_LOCATION_ID


def main():
    os.makedirs(BROWSER_DATA_DIR_FRESHA, exist_ok=True)
    url = f"https://partners.fresha.com/calendar?location_id={FRESHA_LOCATION_ID}"

    print("[FreshaManualLogin] Opening normal Chrome with the Fresha bot profile.")
    print("[FreshaManualLogin] If any old 'debugger paused' Chrome window is open, close it first.")
    print("[FreshaManualLogin] Log in completely until the Fresha calendar loads.")
    print("[FreshaManualLogin] Then close Chrome and retry your bot/Streamlit action.")

    subprocess.Popen(
        [
            CHROME_EXECUTABLE,
            f"--user-data-dir={BROWSER_DATA_DIR_FRESHA}",
            "--profile-directory=Default",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            url,
        ],
        close_fds=True,
    )


if __name__ == "__main__":
    main()
