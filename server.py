import json, os, shutil, socket, sys, threading, time, uuid, uvicorn
from fastapi import Request, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

if sys.stdout is None:
    sys.stdout = open("server.log", "a", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = sys.stdout

app = FastAPI(title="Parrot Launcher Server")
UPLOAD_DIR = "./parrot_server_storage"
DB_FILE = "./parrot_server_db.json"
os.makedirs(UPLOAD_DIR, exist_ok=True)

users, messages, invites, user_presence = {}, [], {}, {}

def load_db():
    global users
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                for k, v in raw.items():
                    users[k] = {"token": v["token"], "friends": set(v.get("friends", []))}
        except Exception:
            pass

def save_db():
    try:
        serializable = {k: {"token": v["token"], "friends": list(v["friends"])} for k, v in users.items()}
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(serializable, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

load_db()

class RegisterReq(BaseModel):
    username: str

class FriendReq(BaseModel):
    username: str
    token: str
    friend_name: str

class ChatMsgReq(BaseModel):
    sender: str
    token: str
    recipient: str
    text: str = ""
    image_id: str = ""

class InviteReq(BaseModel):
    sender: str
    token: str
    recipient: str
    room_id: str = ""
    target_host: str = ""
    public_port: int
    mc_version: str
    loader: str
    mods_list: list

class HeartbeatReq(BaseModel):
    username: str
    token: str
    in_game: bool = False
    world: dict | None = None

def verify(username: str, token: str):
    if username not in users:
        users[username] = {"token": token, "friends": set()}
        save_db()
    elif users[username]["token"] != token:
        raise HTTPException(status_code=403, detail="Невірний токен")

def pipe_sockets(src: socket.socket, dst: socket.socket):
    try:
        while True:
            data = src.recv(8192)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    finally:
        for s in (src, dst):
            try: s.close()
            except Exception: pass

def start_tcp_tunnel_listener():
    ctrl = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ctrl.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ctrl.bind(("0.0.0.0", 9000))
    ctrl.listen(32)
    print("[PARROT TUNNEL] Tunnel server started on port 9000...")
    while True:
        host_conn, _ = ctrl.accept()
        try:
            _ = host_conn.recv(64)
            pub_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            pub_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            pub_sock.bind(("0.0.0.0", 0))
            pub_sock.listen(5)
            assigned_port = pub_sock.getsockname()[1]
            host_conn.sendall(f"{assigned_port}\n".encode("utf-8"))

            def accept_guest(p_sock, h_conn):
                try:
                    guest_conn, _ = p_sock.accept()
                    threading.Thread(target=pipe_sockets, args=(guest_conn, h_conn), daemon=True).start()
                    threading.Thread(target=pipe_sockets, args=(h_conn, guest_conn), daemon=True).start()
                except Exception:
                    pass

            threading.Thread(target=accept_guest, args=(pub_sock, host_conn), daemon=True).start()
        except Exception:
            try: host_conn.close()
            except Exception: pass

@app.on_event("startup")
def on_startup():
    threading.Thread(target=start_tcp_tunnel_listener, daemon=True).start()

@app.post("/register")
def register(req: RegisterReq):
    name = req.username.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Порожній нікнейм")
    if name in users:
        raise HTTPException(status_code=409, detail="Цей нікнейм вже зайнятий!")
    token = str(uuid.uuid4())
    users[name] = {"token": token, "friends": set()}
    save_db()
    return {"username": name, "token": token}

@app.post("/heartbeat")
def heartbeat(req: HeartbeatReq):
    verify(req.username, req.token)
    prev = user_presence.get(req.username, {})
    world_data = req.world if req.world is not None else (prev.get("world") if req.in_game else None)
    user_presence[req.username] = {
        "last_seen": time.time(),
        "in_game": req.in_game or bool(world_data),
        "world": world_data,
    }
    return {"ok": True}

@app.get("/friends_status/{username}")
def get_friends_status(username: str, token: str):
    verify(username, token)
    now = time.time()
    result = []
    for fname in sorted(list(users[username]["friends"])):
        p = user_presence.get(fname)
        if not p or (now - p["last_seen"] > 15):
            state, world = "offline", None
        elif p.get("world"):
            state, world = "world_open", p["world"]
        elif p.get("in_game"):
            state, world = "in_game", None
        else:
            state, world = "online", None
        result.append({"username": fname, "state": state, "world": world})
    return {"friends": result}

@app.post("/add_friend")
def add_friend(req: FriendReq):
    verify(req.username, req.token)
    if req.friend_name not in users:
        raise HTTPException(status_code=404, detail="Гравця не знайдено")
    if req.friend_name == req.username:
        raise HTTPException(status_code=400, detail="Не можна додати себе")
    users[req.username]["friends"].add(req.friend_name)
    users[req.friend_name]["friends"].add(req.username)
    save_db()
    return {"friends": sorted(list(users[req.username]["friends"]))}

@app.get("/friends/{username}")
def get_friends(username: str, token: str):
    verify(username, token)
    return {"friends": sorted(list(users[username]["friends"]))}

@app.post("/send_message")
def send_message(req: ChatMsgReq):
    verify(req.sender, req.token)
    messages.append(req.dict())
    return {"ok": True}

@app.get("/messages")
def get_messages(user1: str, user2: str, token: str):
    verify(user1, token)
    return {"messages": [m for m in messages if {m["sender"], m["recipient"]} == {user1, user2}][-50:]}

@app.post("/upload_file")
async def upload_file(username: str = Form(...), token: str = Form(...), file: UploadFile = File(...)):
    verify(username, token)
    file_id = f"{uuid.uuid4()}_{file.filename}"
    with open(os.path.join(UPLOAD_DIR, file_id), "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"file_id": file_id}

@app.get("/download_file/{file_id}")
def download_file(file_id: str):
    path = os.path.join(UPLOAD_DIR, os.path.basename(file_id))
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Файл не знайдено")
    return FileResponse(path)

@app.post("/invite")
def send_invite(req: InviteReq):
    verify(req.sender, req.token)
    if req.recipient not in users:
        raise HTTPException(status_code=404, detail="Друга не знайдено")
    invites.setdefault(req.recipient, []).append(req.dict())
    return {"ok": True}

@app.get("/invites/{username}")
def check_invites(username: str, token: str):
    verify(username, token)
    return {"invites": invites.pop(username, [])}


import base64, threading
from collections import defaultdict, deque

_TUNNEL_QUEUES = defaultdict(lambda: {"h2c": defaultdict(deque), "c2h": defaultdict(deque)})
_TUNNEL_LOCK = threading.Lock()

@app.post("/tunnel/send")
async def tunnel_send(request: Request):
    data = await request.json()
    rid = str(data.get("rid", ""))
    cid = str(data.get("cid", ""))
    direction = data.get("dir", "c2h")
    payload = data.get("data", "")
    if rid and cid and payload:
        with _TUNNEL_LOCK:
            q = _TUNNEL_QUEUES[rid][direction][cid]
            if len(q) < 400:
                q.append(payload)
    return {"ok": True}

@app.get("/tunnel/recv")
async def tunnel_recv(rid: str, direction: str, cid: str = ""):
    items = []
    with _TUNNEL_LOCK:
        if cid:
            q = _TUNNEL_QUEUES[rid][direction][cid]
            while q and len(items) < 64:
                items.append(q.popleft())
        else:
            for c_key, q in list(_TUNNEL_QUEUES[rid][direction].items()):
                while q and len(items) < 64:
                    items.append({"cid": c_key, "data": q.popleft()})
    return {"packets": items}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
