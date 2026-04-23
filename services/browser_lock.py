import contextlib
import os
import time


PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
LOCK_PATH = os.path.join(PROJECT_ROOT, "browser_bot.lock")


def _lock_path(name: str | None = None) -> str:
    safe_name = "".join(ch for ch in (name or "global") if ch.isalnum() or ch in ("_", "-"))
    return os.path.join(PROJECT_ROOT, f"browser_bot_{safe_name}.lock")


@contextlib.contextmanager
def browser_bot_lock(name: str | None = None, timeout_seconds: int = 600):
    """
    Cross-process lock for Playwright browser bots.
    Each platform has its own persistent Chrome profile, so Fresha and
    Schedulista can run in parallel while same-platform runs stay serialized.
    """
    start = time.monotonic()
    lock_path = _lock_path(name)
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)

    with open(lock_path, "a+b") as lock_file:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() - start > timeout_seconds:
                        raise TimeoutError("Timed out waiting for browser bot lock.")
                    time.sleep(0.5)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - start > timeout_seconds:
                        raise TimeoutError("Timed out waiting for browser bot lock.")
                    time.sleep(0.5)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
