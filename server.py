import os
import time
import uuid
import json
from typing import Dict, List, Optional
from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI(title="Parrot Launcher Cloud Server", version="2.1.0")

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server_data")
MODS_CACHE_DIR = os.path.join(DATA_DIR, "mods_cache")
STATE_FILE = os.path.join(DATA_DIR, "state.json")

os.makedirs(MODS_CACHE_DIR, exist_ok=True)

users: Dict[str, dict] = {}
messages_db: List[dict] = []
tunnel_queues: Dict[str, Dict[str, List[dict]]] = {}

def load_state():
    global users, messages_db
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            users = raw.get("users", {})
            messages_db = raw.get("messages", [])[-1000:]
        except Exception:
            pass

def save_state():
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"users": users, "messages": messages_db[-1000:]}, f, ensure_ascii=False)
    except Exception:
        pass

load_state()

def verify_user(username: str, token: str) -> str:
    uname = (username or "").strip()
    if not uname or not token:
        raise HTTPException(status_code=401, detail="Порожній нік або токен")
    matched = next((u for u in users if u.lower() == uname.lower()), None)
    if not matched:
        users[uname] = {"token": token, "friends": [], "last_seen": time.time(), "status": "В мережі"}
        save_state()
        return uname
    if users[matched].get("token") != token:
        users[matched]["token"] = token
        save_state()
    users[matched]["last_seen"] = time.time()
    return matched

class RegisterReq(BaseModel):
    username: str
    token: Optional[str] = ""

class FriendReq(BaseModel):
    username: str
    token: str
    friend_name: str

class MsgReq(BaseModel):
    sender: str
    token: str
    recipient: str
    text: str
    image_id: Optional[str] = ""

@app.get("/")
def root():
    return {
        "status": "online",
        "service": "Parrot Cloud Server v2.1.0",
        "users_count": len(users),
        "active_vpn_rooms": len(tunnel_queues)
    }

@app.post("/register")
def register(req: RegisterReq):
    uname = (req.username or "").strip()
    if not uname:
        raise HTTPException(status_code=400, detail="Порожній нікнейм")

    matched = next((u for u in users if u.lower() == uname.lower()), None)
    if matched:
        if req.token and users[matched].get("token") == req.token:
            users[matched]["last_seen"] = time.time()
            return {"username": matched, "token": req.token}
        new_tok = uuid.uuid4().hex
        users[matched]["token"] = new_tok
        users[matched]["last_seen"] = time.time()
        save_state()
        return {"username": matched, "token": new_tok}

    new_tok = uuid.uuid4().hex
    users[uname] = {
        "token": new_tok,
        "friends": [],
        "last_seen": time.time(),
        "status": "В мережі"
    }
    save_state()
    return {"username": uname, "token": new_tok}

@app.post("/add_friend")
def add_friend(req: FriendReq):
    me = verify_user(req.username, req.token)
    target_raw = (req.friend_name or "").strip()
    target = next((u for u in users if u.lower() == target_raw.lower()), None)
    if not target or users.get(target, {}).get("last_seen", 0) == 0:
        raise HTTPException(status_code=404, detail=f"Гравця «{target_raw}» не існує! Друг має спочатку відкрити лаунчер і ввести свій нік.")
    if target == me:
        raise HTTPException(status_code=400, detail="Не можна додати самого себе")

    if target not in users[me]["friends"]:
        users[me]["friends"].append(target)
    if me not in users[target]["friends"]:
        users[target]["friends"].append(me)
    save_state()
    return {"ok": True, "friend": target}



@app.get("/user_exists")
def user_exists(username: str = ""):
    q = (username or "").strip().lower()
    if not q:
        return {"exists": False}
    found = next((u for u, d in users.items() if u.lower() == q and d.get("last_seen", 0) > 0), None)
    return {"exists": bool(found), "username": found}

@app.post("/remove_friend")
@app.post("/delete_friend")
def remove_friend(req: FriendReq):
    me = verify_user(req.username, req.token)
    target_raw = (req.friend_name or "").strip()
    target = next((u for u in users if u.lower() == target_raw.lower()), None)
    if target:
        if target in users.get(me, {}).get("friends", []):
            users[me]["friends"].remove(target)
        if me in users.get(target, {}).get("friends", []):
            users[target]["friends"].remove(me)
        if users.get(target, {}).get("last_seen", 0) == 0:
            users.pop(target, None)
        save_state()
    return {"ok": True, "removed": target or target_raw}

@app.get("/friends_status/{username}")
def get_friends_status(username: str, token: str = ""):
    me = verify_user(username, token) if token else next((u for u in users if u.lower() == username.strip().lower()), None)
    if not me:
        return {"friends": []}
    now = time.time()
    out = []
    for f_name in users[me].get("friends", []):
        if f_name in users:
            is_online = (now - users[f_name].get("last_seen", 0)) < 90
            out.append({
                "username": f_name,
                "state": "online" if is_online else "offline",
                "online": is_online,
                "status": "Активний у лаунчері" if is_online else "Офлайн",
                "world": None
            })
    return {"friends": out}

@app.get("/friends")
def get_friends(username: str, token: str):
    me = verify_user(username, token)
    now = time.time()
    out = []
    for f_name in users[me].get("friends", []):
        if f_name in users:
            is_online = (now - users[f_name].get("last_seen", 0)) < 90
            out.append({
                "username": f_name,
                "online": is_online,
                "status": "Онлайн" if is_online else "Офлайн"
            })
    return {"friends": out}

@app.post("/send_message")
def send_message(req: MsgReq):
    me = verify_user(req.sender, req.token)
    rec_raw = (req.recipient or "").strip()
    rec = next((u for u in users if u.lower() == rec_raw.lower()), rec_raw)

    msg = {
        "id": uuid.uuid4().hex[:12],
        "sender": me,
        "recipient": rec,
        "text": req.text,
        "image_id": req.image_id or "",
        "ts": time.time()
    }
    messages_db.append(msg)
    save_state()
    return {"ok": True, "id": msg["id"]}

@app.get("/messages")
def get_messages(user1: str, user2: str, token: str):
    me = verify_user(user1, token)
    other_low = (user2 or "").strip().lower()
    me_low = me.lower()

    conv = [
        m for m in messages_db
        if (m["sender"].lower() == me_low and m["recipient"].lower() == other_low)
        or (m["sender"].lower() == other_low and m["recipient"].lower() == me_low)
    ]
    return {"messages": conv[-100:]}

# --- Вбудований тунель Parrot VPN (100% сумісність з rid/direction у BuiltinVpnHostBridge & BuiltinVpnClientBridge) ---
@app.post("/tunnel/send")
async def tunnel_send(request: Request):
    body = await request.json()
    rid = body.get("rid") or body.get("room") or ""
    direction = body.get("direction") or ("c2h" if body.get("role") == "client" else "h2c")
    if not rid:
        raise HTTPException(status_code=400, detail="Missing rid")
    if len(tunnel_queues) > 50:
        tunnel_queues.pop(next(iter(tunnel_queues)), None)
    room = tunnel_queues.setdefault(rid, {"c2h": [], "h2c": []})
    q = room.setdefault(direction, [])
    q.append(body)
    if len(q) > 600:
        room[direction] = q[-600:]
    return {"ok": True}

@app.get("/tunnel/recv")
def tunnel_recv(rid: str = "", direction: str = "", room: str = "", role: str = ""):
    r_key = rid or room
    d_key = direction or ("c2h" if role == "host" else "h2c")
    r_data = tunnel_queues.get(r_key)
    if not r_data or d_key not in r_data:
        return {"packets": []}
    pkts = r_data[d_key][:]
    r_data[d_key].clear()
    return {"packets": pkts}

# --- Обмін кастомними модами для Co-op ---
@app.post("/upload_mod")
async def upload_mod(file: UploadFile = File(...)):
    mod_id = uuid.uuid4().hex[:16]
    safe_name = os.path.basename(file.filename or "mod.jar")
    dst = os.path.join(MODS_CACHE_DIR, f"{mod_id}_{safe_name}")
    content = await file.read()
    with open(dst, "wb") as f:
        f.write(content)
    return {"ok": True, "mod_id": mod_id, "filename": safe_name}

@app.get("/download_mod/{mod_id}")
def download_mod(mod_id: str):
    for fn in os.listdir(MODS_CACHE_DIR):
        if fn.startswith(f"{mod_id}_"):
            real_name = fn.split("_", 1)[1]
            return FileResponse(os.path.join(MODS_CACHE_DIR, fn), filename=real_name)
    raise HTTPException(status_code=404, detail="Мод не знайдено")
