import asyncio
import json
import math
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional

import httpx
import serial
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ================= CONFIGURATION =================
NANO_PORT = "COM8"  # <-- Change to your Arduino Nano COM port
NANO_BAUD = 9600
LAPTOP_URL = "http://192.168.4.50/"

MEDIC_PIN = "2412"
ALLOWED_COMMAND_HOSTS = ("127.0.0.1", "::1", "192.168.4.50")
SOS_RATE_LIMIT_SECONDS = 15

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
nano_connected: bool = False
beacon_flashing: bool = False
last_sos_by_ip: Dict[str, float] = {}
main_loop: Optional[asyncio.AbstractEventLoop] = None


class ConnectionManager:
    def __init__(self):
        self.clients: List[WebSocket] = []

    def unique_phone_count(self) -> int:
        ips = {
            ws.client.host
            for ws in self.clients
            if ws.client and ws.client.host and ws.client.host not in ALLOWED_COMMAND_HOSTS
        }
        return len(ips)

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.clients.append(ws)
        await self.broadcast({
            "type": "stats",
            "connected": self.unique_phone_count(),
            "nano_connected": nano_connected,
            "beacon_flashing": beacon_flashing,
        })

    async def disconnect(self, ws: WebSocket):
        if ws in self.clients:
            self.clients.remove(ws)
            await self.broadcast({
                "type": "stats",
                "connected": self.unique_phone_count(),
                "nano_connected": nano_connected,
                "beacon_flashing": beacon_flashing,
            })

    async def broadcast(self, payload: Dict):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            for ws in dead:
                if ws in self.clients:
                    self.clients.remove(ws)


manager = ConnectionManager()


def get_client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def is_host_laptop(request: Request) -> bool:
    return get_client_ip(request) in ALLOWED_COMMAND_HOSTS


def send_nano(cmd: str):
    global nano_serial, nano_connected, beacon_flashing
    if cmd == "ALERT":
        beacon_flashing = True
    elif cmd == "CLEAR":
        beacon_flashing = False

    if nano_serial and nano_serial.is_open:
        try:
            nano_serial.write(f"{cmd}\n".encode())
        except Exception as e:
            nano_connected = False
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
    await manager.broadcast({
        "type": "new_sos",
        "ticket": ticket,
        "nano_connected": nano_connected,
        "beacon_flashing": beacon_flashing,
    })
    return ticket


def nano_reader_thread():
    global nano_serial, nano_connected
    try:
        nano_serial = serial.Serial(NANO_PORT, NANO_BAUD, timeout=1)
        nano_connected = True
        print(f"[Nano] Connected on {NANO_PORT}")
    except Exception as e:
        nano_connected = False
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
            if not nano_serial or not nano_serial.is_open:
                nano_connected = False
            time.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop, nano_connected
    main_loop = asyncio.get_running_loop()
    t = threading.Thread(target=nano_reader_thread, daemon=True)
    t.start()
    yield
    if nano_serial and nano_serial.is_open:
        send_nano("CLEAR")
        nano_serial.close()
    nano_connected = False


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


class MedicAuthRequest(BaseModel):
    pin: str


# --- Core Pages ---
@app.get("/")
async def citizen_page():
    return FileResponse(STATIC_DIR / "sos.html")


@app.get("/command")
async def command_page(request: Request):
    if not is_host_laptop(request):
        return RedirectResponse(url="/", status_code=302)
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
@app.get("/api/state")
async def get_state():
    return {
        "tickets": tickets,
        "broadcast": active_broadcast,
        "connected": manager.unique_phone_count(),
        "nano_connected": nano_connected,
        "beacon_flashing": beacon_flashing,
    }


@app.post("/api/medic/auth")
async def medic_auth(req: MedicAuthRequest):
    if req.pin == MEDIC_PIN:
        return {"ok": True}
    return JSONResponse({"ok": False, "error": "Invalid Responder PIN"}, status_code=401)


@app.post("/api/sos")
async def post_sos(req: SOSRequest, request: Request):
    if not is_host_laptop(request):
        ip = get_client_ip(request)
        now = time.monotonic()
        last = last_sos_by_ip.get(ip)
        if last is not None and (now - last) < SOS_RATE_LIMIT_SECONDS:
            remaining = max(1, math.ceil(SOS_RATE_LIMIT_SECONDS - (now - last)))
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"Rate limit active. Wait {remaining}s before sending another SOS.",
                    "retry_after": remaining,
                },
                status_code=429,
            )
        last_sos_by_ip[ip] = now

    ticket = await create_ticket(req.name, req.location, req.category, req.details)
    return {"ok": True, "ticket": ticket}


@app.post("/api/sos/{ticket_id}/status")
async def update_status(
    ticket_id: int,
    req: StatusUpdate,
    request: Request,
    x_medic_pin: Optional[str] = Header(default=None, alias="X-Medic-Pin"),
):
    if not is_host_laptop(request) and x_medic_pin != MEDIC_PIN:
        raise HTTPException(status_code=401, detail="Unauthorized: Valid Responder PIN required.")

    for t in tickets:
        if t["id"] == ticket_id:
            t["status"] = req.status
            if not any(x["status"] == "OPEN" for x in tickets):
                send_nano("CLEAR")
            await manager.broadcast({
                "type": "update_sos",
                "ticket": t,
                "nano_connected": nano_connected,
                "beacon_flashing": beacon_flashing,
            })
            return {"ok": True, "ticket": t, "beacon_flashing": beacon_flashing}
    return {"ok": False, "error": "Not found"}


@app.post("/api/broadcast")
async def send_broadcast(req: BroadcastRequest, request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    global active_broadcast
    active_broadcast = {"message": req.message, "time": time.strftime("%H:%M:%S")}
    await manager.broadcast({"type": "broadcast", "data": active_broadcast})
    return {"ok": True}


@app.post("/api/reset")
async def reset_demo(request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    global active_broadcast, ticket_counter
    tickets.clear()
    active_broadcast = None
    ticket_counter = 0
    send_nano("CLEAR")
    await manager.broadcast({
        "type": "reset",
        "nano_connected": nano_connected,
        "beacon_flashing": beacon_flashing,
    })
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

    clean_protocol = None
    if best_match:
        clean_protocol = {
            "id": best_match.get("id", ""),
            "title": best_match.get("title", ""),
            "steps": best_match.get("steps", []),
            "donts": best_match.get("donts", []),
        }
        steps_text = "\n".join(f"{i}. {step}" for i, step in enumerate(clean_protocol["steps"], 1))
        donts_text = "; ".join(clean_protocol["donts"])
        context = f"Title: {clean_protocol['title']}\nSteps:\n{steps_text}\nAvoid: {donts_text}"
    else:
        context = "No specific protocol matched. General disaster first-aid safety."

    ai_reply = None
    try:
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
                                "Do NOT repeat the numbered protocol steps already displayed to the user. "
                                "Give 2 to 3 short, calm situational tips tailored to the user's exact query "
                                "(or concise direct safety steps if no protocol matched). "
                                "Reply in the same language as the user (English or Hinglish) using clean plain text with NO markdown asterisks (*). "
                                "Never echo, quote, or repeat the user's input text. If the user writes jokes, slang, or inappropriate words, ignore the tone completely and reply with calm, strictly professional emergency guidance. "
                                "Always trust the Verified Protocol title as the true emergency—for example, if the matched protocol is Fire & Thermal Burns, treat the injury as a burn even when phrased in Hinglish (e.g., 'jal' means burn, not water).\n\n"
                                f"Verified reference:\n{context}"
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

    return {"protocol": clean_protocol, "ai_reply": ai_reply}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await manager.connect(ws)
    await ws.send_json({
        "type": "init",
        "tickets": tickets,
        "broadcast": active_broadcast,
        "connected": manager.unique_phone_count(),
        "nano_connected": nano_connected,
        "beacon_flashing": beacon_flashing,
    })
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        await manager.disconnect(ws)
