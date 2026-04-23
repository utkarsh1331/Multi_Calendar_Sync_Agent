from contextlib import asynccontextmanager
import asyncio
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import arrow
from typing import List, Dict, Any, Optional

from agents.coordinator import handle_user_chat
from agents.mcp_tools import tool_delete_event, tool_edit_event, tool_schedule_event
from database.db import get_all_events, init_db, get_event_by_id, get_unresolved_conflicts
from services.reconciler import run_reconciliation
from config import (
    AUTO_SYNC_ENABLED,
    AUTO_SYNC_INTERVAL_SECONDS,
    AUTO_SYNC_STARTUP_DELAY_SECONDS,
    FASTAPI_PORT,
)


logging.basicConfig(
    filename="agent_sync.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

sync_lock = asyncio.Lock()
calendar_operation_lock = asyncio.Lock()


def _busy_response(action: str) -> dict:
    return {
        "status": "busy",
        "message": (
            f"Cannot {action} right now because a calendar sync or another calendar "
            "operation is already running. Please wait for it to finish, then try again."
        ),
    }


async def run_sync_once(trigger: str) -> dict:
    if sync_lock.locked():
        logging.info("[AutoSync] Skipping %s sync because another sync is running.", trigger)
        return {"status": "skipped", "message": "Another sync is already running."}
    if calendar_operation_lock.locked():
        logging.info("[AutoSync] Skipping %s sync because a calendar operation is running.", trigger)
        return {"status": "skipped", "message": "Another calendar operation is already running."}

    async with sync_lock:
        async with calendar_operation_lock:
            logging.info("[AutoSync] Starting %s sync.", trigger)
            try:
                result = await asyncio.to_thread(lambda: asyncio.run(run_reconciliation()))
                logging.info("[AutoSync] Finished %s sync: %s", trigger, result)
                return {"status": "success", "result": result}
            except Exception as exc:
                logging.exception("[AutoSync] %s sync failed.", trigger)
                return {"status": "error", "message": str(exc)}


async def automatic_sync_loop():
    logging.info(
        "[AutoSync] Automatic sync loop started. First run in %s seconds. Interval: %s seconds.",
        AUTO_SYNC_STARTUP_DELAY_SECONDS,
        AUTO_SYNC_INTERVAL_SECONDS,
    )
    await asyncio.sleep(AUTO_SYNC_STARTUP_DELAY_SECONDS)
    while True:
        await run_sync_once("automatic")
        await asyncio.sleep(AUTO_SYNC_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    sync_task = asyncio.create_task(automatic_sync_loop()) if AUTO_SYNC_ENABLED else None
    if not AUTO_SYNC_ENABLED:
        logging.info("[AutoSync] Automatic sync loop disabled. Use /sync for manual reconciliation.")
    try:
        yield
    finally:
        if sync_task:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                logging.info("[AutoSync] Automatic sync loop stopped.")


app = FastAPI(title="Calendar Coordinator API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request/Response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    messages: List[Dict[str, Any]]


class ActionRequest(BaseModel):
    platform: str          # "fresha" | "schedulista" | "google"
    action: str            # "add" | "edit" | "delete"
    title: str
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    event_id: Optional[str] = None
    # For edit actions
    new_title: Optional[str] = None
    new_start_time: Optional[str] = None
    new_end_time: Optional[str] = None


class EventCreateRequest(BaseModel):
    title: str
    start_time: str
    end_time: str


class EventUpdateRequest(BaseModel):
    title: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/")
def read_root():
    return {"status": "Calendar Agent is running", "version": "3.0"}


@app.get("/events")
async def get_events():
    events = await get_all_events(include_deleted=False)
    return {"events": events}


@app.post("/events")
async def create_event(req: EventCreateRequest):
    if calendar_operation_lock.locked():
        return _busy_response("create the event")
    async with calendar_operation_lock:
        result = await tool_schedule_event(req.title, req.start_time, req.end_time)
        return {"result": result}


@app.put("/events/{event_id}")
async def update_event(event_id: int, req: EventUpdateRequest):
    if calendar_operation_lock.locked():
        return _busy_response("edit the event")

    event = await get_event_by_id(event_id)
    if not event or event.get("is_deleted"):
        return {"status": "error", "message": f"No active event found with id {event_id}."}

    async with calendar_operation_lock:
        result = await tool_edit_event(
            event_title=event["title"],
            new_title=req.title,
            new_start_time=req.start_time,
            new_end_time=req.end_time,
            event_id=event_id,
        )
        return {"result": result}


@app.delete("/events/{event_id}")
async def delete_event(event_id: int):
    if calendar_operation_lock.locked():
        return _busy_response("delete the event")

    event = await get_event_by_id(event_id)
    if not event or event.get("is_deleted"):
        return {"status": "error", "message": f"No active event found with id {event_id}."}

    async with calendar_operation_lock:
        result = await tool_delete_event(event_title=event["title"], event_id=event_id)
        return {"result": result}


@app.get("/conflicts")
async def get_conflicts():
    conflicts = await get_unresolved_conflicts()
    return {"conflicts": conflicts}


@app.post("/sync")
async def sync_calendars():
    sync_result = await run_sync_once("manual")
    if sync_result["status"] != "success":
        return {
            "status": sync_result["status"],
            "message": sync_result.get("message", "Sync did not run."),
            "summary": {
                "events_added": 0,
                "events_edited": 0,
                "events_deleted": 0,
                "conflicts": 0,
                "errors": [sync_result.get("message", "Sync did not run.")],
            },
            "platform_counts": {"google": 0, "fresha": 0, "schedulista": 0},
        }

    result = sync_result["result"]
    return {
        "status": "Sync Complete",
        "summary": {
            "events_added":   result.get("events_added", 0),
            "events_edited":  result.get("events_edited", 0),
            "events_deleted": result.get("events_deleted", 0),
            "conflicts":      result.get("conflicts", 0),
            "errors":         result.get("errors", []),
        },
        "platform_counts": {
            "google":       result.get("google", 0),
            "fresha":       result.get("fresha", 0),
            "schedulista":  result.get("schedulista", 0),
        },
    }


@app.post("/chat")
async def chat_endpoint(req: ChatRequest):
    if calendar_operation_lock.locked():
        return {
            "message": {
                "role": "assistant",
                "content": _busy_response("use the AI assistant")["message"],
            }
        }

    async with calendar_operation_lock:
        current_time_str = arrow.now().isoformat()
        response_msg = await asyncio.to_thread(
            lambda: asyncio.run(
                handle_user_chat(req.messages, current_time_context=current_time_str)
            )
        )
        return {"message": response_msg}


@app.post("/execute_action")
async def execute_action(req: ActionRequest):
    """
    Manual bot execution endpoint for direct overrides.
    Supported: add, edit, delete on fresha and schedulista.
    """
    import subprocess, os
    python_exec = os.path.join("venv", "Scripts", "python.exe") \
        if os.path.exists("venv/Scripts/python.exe") else "python"

    try:
        if req.platform in ("fresha", "schedulista"):
            if req.platform == "fresha":
                from services.fresha_api import (
                    create_blocked_time,
                    delete_blocked_time,
                    delete_blocked_time_by_match,
                    find_blocked_time,
                    update_blocked_time,
                )

                try:
                    if req.action == "add":
                        fresha_id = await asyncio.to_thread(
                            create_blocked_time,
                            req.title,
                            req.start_time,
                            req.end_time,
                            "",
                        )
                        return {
                            "status": "success",
                            "message": "add on fresha completed via API.",
                            "fresha_id": fresha_id,
                        }
                    if req.action == "edit":
                        target_id = req.event_id
                        if not target_id:
                            occurrence = await asyncio.to_thread(
                                find_blocked_time,
                                req.title,
                                req.start_time,
                            )
                            target_id = occurrence.get("seriesId") if occurrence else None
                        if not target_id:
                            return {"status": "error", "message": "Fresha event not found for edit."}
                        await asyncio.to_thread(
                            update_blocked_time,
                            target_id,
                            req.new_title or req.title,
                            req.new_start_time or req.start_time,
                            req.new_end_time or req.end_time,
                            "",
                        )
                        return {"status": "success", "message": "edit on fresha completed via API."}
                    if req.action == "delete":
                        if req.event_id:
                            await asyncio.to_thread(delete_blocked_time, req.event_id)
                        else:
                            await asyncio.to_thread(
                                delete_blocked_time_by_match,
                                req.title,
                                req.start_time,
                            )
                        return {"status": "success", "message": "delete on fresha completed via API."}
                    return {"status": "error", "message": f"Unknown action '{req.action}'"}
                except Exception as api_exc:
                    logging.warning("[Fresha API] execute_action failed; falling back to bot: %s", api_exc)

            mod = "bots.fresha_bot" if req.platform == "fresha" else "bots.lista_bot"

            if req.action == "add":
                cmd = [python_exec, "-m", mod, "add",
                       req.title, req.start_time, req.end_time]
            elif req.action == "edit":
                cmd = [python_exec, "-m", mod, "edit",
                       req.title, req.start_time,
                       req.new_title or req.title,
                       req.new_start_time or req.start_time,
                       req.new_end_time or req.end_time]
            elif req.action == "delete":
                cmd = [python_exec, "-m", mod, "delete", req.title]
                if req.start_time:
                    cmd.append(req.start_time)
            else:
                return {"status": "error", "message": f"Unknown action '{req.action}'"}

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            if res.returncode == 0:
                return {"status": "success", "message": f"{req.action} on {req.platform} completed."}
            else:
                return {"status": "error", "message": res.stderr[:300]}

        elif req.platform == "google":
            from services.google_cal import (
                create_google_event, delete_google_event, update_google_event
            )
            if req.action == "add":
                g_id = create_google_event(req.title, req.start_time, req.end_time)
                return {"status": "success", "google_id": g_id}
            elif req.action == "delete" and req.event_id:
                delete_google_event(req.event_id)
                return {"status": "success", "message": "Google event deleted."}
            elif req.action == "edit" and req.event_id:
                update_google_event(
                    req.event_id,
                    req.new_title or req.title,
                    req.new_start_time or req.start_time,
                    req.new_end_time or req.end_time,
                )
                return {"status": "success", "message": "Google event updated."}
            else:
                return {"status": "error", "message": "Missing event_id for Google action."}
        else:
            return {"status": "error", "message": f"Unknown platform '{req.platform}'"}

    except Exception as e:
        return {"status": "error", "message": str(e)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=FASTAPI_PORT, reload=False)
