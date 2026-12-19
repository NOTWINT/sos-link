import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional

import httpx
import serial
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ================= CONFIGURATION =================
NANO_PORT = "COM8"  # <-- Change to your Arduino Nano COM port
NANO_BAUD = 9600
LAPTOP_URL = "http://192.168.4.50/"

# Works with LM Studio (port 1234) or Ollama (port 11434)
LLM_URL = "http://127.0.0.1:1234/v1/chat/completions"
LLM_MODEL = "local-model"  # LM Studio ignores this or uses loaded model; for Ollama set e.g. "qwen3:4b"
# =================================================

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
PROTOCOLS_PATH = BASE_DIR / "protocols.json"

tickets: List[Dict] = []
active_broadcast: Optional[Dict] = None
ticket_counter = 0
nano_serial: Optional[serial.Serial] = None
main_loop: Optional[asyncio.AbstractEventLoop] = None


class ConnectionManager:
    def __init__(self):
        self.clients: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.clients.append(ws)
        await self.broadcast({"type": "stats", "connected": len(self.clients)})

    def disconnect(self, ws: WebSocket):
        if ws in self.clients:
            self.clients.remove(ws)

    async def broadcast(self, payload: Dict):
        dead = []
        for ws in self.clients:
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


def send_nano(cmd: str):
    global nano_serial
    if nano_serial and nano_serial.is_open:
        try:
            nano_serial.write(f"{cmd}\n".encode())
        except Exception as e:
            print(f"[Nano write error] {e}")


def quick_triage(category: str, details: str) -> str:
    text = f"{category} {details}".lower()
    if any(k in text for k in ["bleed", "unconscious", "trapped", "fire", "breath", "cpr", "heart", "snake", "panic"]):
        return "P1 CRITICAL"
    if any(k in text for k in ["medical", "burn", "fracture", "injury", "injured", "shock"]):
        return "P2 URGENT"
    return "P3 STABLE"


async def create_ticket(name: str, location: str, category: str, details: str, source: str = "Web"):
    global ticket_counter
    ticket_counter += 1
    ticket = {
        "id": ticket_counter,
        "name": name or "Anonymous",
        "location": location or "Unknown Location",
        "category": category,
        "details": details,
        "priority": quick_triage(category, details),
        "status": "OPEN",
        "source": source,
        "time": time.strftime("%H:%M:%S"),
    }
    tickets.insert(0, ticket)
    send_nano("ALERT")
    await manager.broadcast({"type": "new_sos", "ticket": ticket})
    return ticket


def nano_reader_thread():
    global nano_serial
    try:
        nano_serial = serial.Serial(NANO_PORT, NANO_BAUD, timeout=1)
        print(f"[Nano] Connected on {NANO_PORT}")
    except Exception as e:
        print(f"[Nano] Not connected ({e}) — running in software-only mode.")
        return

    while True:
        try:
            line = nano_serial.readline().decode(errors="ignore").strip()
            if line == "PANIC" and main_loop:
                print("[Nano] Physical PANIC button triggered!")
                asyncio.run_coroutine_threadsafe(
                    create_ticket(
                        name="Field Beacon #1",
                        location="Physical Panic Station",
                        category="Trapped / Emergency",
                        details="Physical hardware panic switch triggered (no phone required).",
                        source="Hardware Beacon",
                    ),
                    main_loop,
                )
        except Exception:
            time.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop
    main_loop = asyncio.get_running_loop()
    t = threading.Thread(target=nano_reader_thread, daemon=True)
    t.start()
    yield
    if nano_serial and nano_serial.is_open:
        send_nano("CLEAR")
        nano_serial.close()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# --- Models ---
class SOSRequest(BaseModel):
    name: str = ""
    location: str
    category: str
    details: str = ""


class StatusUpdate(BaseModel):
    status: str  # OPEN | DISPATCHED | RESOLVED


class BroadcastRequest(BaseModel):
    message: str


class FirstAidRequest(BaseModel):
    query: str


# --- Core Pages ---
@app.get("/")
async def citizen_page():
    return FileResponse(STATIC_DIR / "sos.html")


@app.get("/command")
async def command_page():
    return FileResponse(STATIC_DIR / "command.html")


@app.get("/medic")
async def medic_page():
    return FileResponse(STATIC_DIR / "medic.html")


# --- Captive Portal Auto-Popup Traps (Android, iOS, Windows) ---
@app.get("/generate_204")
@app.get("/gen_204")
@app.get("/hotspot-detect.html")
@app.get("/library/test/success.html")
@app.get("/connecttest.txt")
@app.get("/ncsi.txt")
@app.get("/canonical.html")
async def captive_redirect():
    return RedirectResponse(url=LAPTOP_URL, status_code=302)


# --- API Endpoints ---
@app.post("/api/sos")
async def post_sos(req: SOSRequest):
    ticket = await create_ticket(req.name, req.location, req.category, req.details)
    return {"ok": True, "ticket": ticket}


@app.post("/api/sos/{ticket_id}/status")
async def update_status(ticket_id: int, req: StatusUpdate):
    for t in tickets:
        if t["id"] == ticket_id:
            t["status"] = req.status
            await manager.broadcast({"type": "update_sos", "ticket": t})
            if not any(x["status"] == "OPEN" for x in tickets):
                send_nano("CLEAR")
            return {"ok": True, "ticket": t}
    return {"ok": False, "error": "Not found"}


@app.post("/api/broadcast")
async def send_broadcast(req: BroadcastRequest):
    global active_broadcast
    active_broadcast = {"message": req.message, "time": time.strftime("%H:%M:%S")}
    await manager.broadcast({"type": "broadcast", "data": active_broadcast})
    return {"ok": True}


@app.post("/api/reset")
async def reset_demo():
    global active_broadcast, ticket_counter
    tickets.clear()
    active_broadcast = None
    ticket_counter = 0
    send_nano("CLEAR")
    await manager.broadcast({"type": "reset"})
    return {"ok": True}


@app.post("/api/firstaid")
async def first_aid(req: FirstAidRequest):
    protocols = json.loads(PROTOCOLS_PATH.read_text(encoding="utf-8")) if PROTOCOLS_PATH.exists() else []
    q = req.query.lower()

    best_match = None
    best_score = 0
    for p in protocols:
        score = sum(1 for kw in p.get("keywords", []) if kw in q)
        if score > best_score:
            best_score = score
            best_match = p

    ai_reply = None
    try:
        context = json.dumps(best_match, ensure_ascii=False) if best_match else "General disaster safety."
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                LLM_URL,
                json={
                    "model": LLM_MODEL,
                    "temperature": 0.2,
                    "max_tokens": 180,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are SOS-Link, an offline disaster first-aid assistant. "
                                "Give calm, short, numbered emergency steps in simple English or Hinglish matching the user's language. "
                                f"Strictly base your advice on this verified protocol: {context}"
                            ),
                        },
                        {"role": "user", "content": req.query},
                    ],
                },
            )
            if r.status_code == 200:
                ai_reply = r.json()["choices"][0]["message"]["content"]
    except Exception:
        ai_reply = None  # Offline fallback: verified protocol card still renders cleanly

    return {"protocol": best_match, "ai_reply": ai_reply}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await manager.connect(ws)
    await ws.send_json({
        "type": "init",
        "tickets": tickets,
        "broadcast": active_broadcast,
        "connected": len(manager.clients),
    })
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)
        await manager.broadcast({"type": "stats", "connected": len(manager.clients)})
