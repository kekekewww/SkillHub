"""Loopback service. No external URLs, ambient credentials or forwarded hosts."""

from pathlib import Path
from contextlib import asynccontextmanager
import sys, socket, struct, hmac, json, os, sqlite3, time, re, secrets, threading
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from . import core, govern, access, jobs, ingest, discovery
from .core import Strict, Name, require, check, sha


def no_egress(event, args):
    if event in (
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.sendto",
    ):
        raise PermissionError("Hub does not initiate network connections")


@asynccontextmanager
async def lifespan(app):
    app.state.keys = json.loads(Path(os.environ["HUB_TOKEN_FILE"]).read_text())
    if (
        not app.state.keys
        or not all(re.fullmatch("[a-f0-9]{64}", x) for x in app.state.keys.values())
        or len(set(app.state.keys.values())) != len(app.state.keys)
    ):
        raise RuntimeError("invalid credentials")
    with lock:
        sessions.clear()
        pending.clear()
        tickets.clear()
    app.state.peers = None
    if os.getenv("HUB_CONFINED") == "1":
        gateway = next(
            line.split()[2]
            for line in Path("/proc/net/route").read_text().splitlines()[1:]
            if line.split()[1] == "00000000"
        )
        app.state.peers = {
            "127.0.0.1",
            socket.inet_ntoa(struct.pack("<I", int(gateway, 16))),
        }
        sys.addaudithook(no_egress)
    core.init()
    yield


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)
for module in (ingest, govern, jobs, access, discovery):
    app.include_router(module.router)
static = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static), name="static")


@app.get("/")
def root():
    return FileResponse(static / "index.html")


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/readyz")
def ready():
    with core.db() as c:
        core.gen(c)
    return {"ok": True}


def err(status, code):
    return JSONResponse(
        dict(code=code, message=code, retryable=status in [429, 503]), status
    )


@app.exception_handler(RequestValidationError)
async def validation(r, e):
    return err(422, "invalid")


@app.exception_handler(HTTPException)
async def failure(r, e):
    return err(e.status_code, e.detail)


@app.exception_handler(sqlite3.Error)
async def database(r, e):
    return err(503, "database")


pending = {}
sessions = {}
tickets = {}
WEB_ROLES = ("reader", "manager", "reviewer", "publisher", "importer", "auditor")
lock = threading.Lock()


def prune():
    for d in (sessions, pending, tickets):
        for k in list(d):
            if d[k]["until"] < time.monotonic():
                del d[k]


@app.middleware("http")
async def protect(r, call_next):
    if app.state.peers and (not r.client or r.client.host not in app.state.peers):
        return err(403, "peer")
    host = r.headers.get("host", "")
    if len(r.headers.getlist("host")) != 1 or host not in (
        "127.0.0.1:18770",
        "localhost:18770",
    ):
        return err(403, "host")
    if (
        len(r.headers.getlist("origin")) > 1
        or r.headers.get("origin", "http://" + host) != "http://" + host
        or r.headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
    ):
        return err(403, "origin")
    if r.method == "POST":
        n = r.headers.get("content-length", "")
        if (
            not n.isdigit()
            or len(n) > 10
            or "transfer-encoding" in r.headers
            or int(n)
            > (36 * 1024 * 1024 if r.url.path == "/v1/imports" else 2 * 1024 * 1024)
        ):
            return err(413, "size")
    role = None
    if "authorization" in r.headers:
        auth = r.headers["authorization"]
        if len(r.headers.getlist("authorization")) != 1 or not auth.startswith(
            "Bearer "
        ):
            return err(401, "identity")
        h = sha(auth[7:].encode())
        for k, v in app.state.keys.items():
            if hmac.compare_digest(v, h):
                role = k
        if not role:
            return err(401, "identity")
    else:
        with lock:
            prune()
            role = sessions.get(r.cookies.get("hub_session"), {}).get("role")
    if (
        r.url.path.startswith("/v1/")
        and r.url.path
        not in ["/v1/pair/start", "/v1/pair/poll", "/v1/pair/logout", "/v1/pair/redeem"]
        and not role
    ):
        return err(401, "identity")
    r.state.actor = role
    res = await call_next(r)
    res.headers.update(
        {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
        }
    )
    return res


class Pair(Strict):
    role: Name


class Code(Strict):
    code: Name


@app.post("/v1/pair/start")
def start(p: Pair, response: Response):
    check(p.role in WEB_ROLES and p.role in app.state.keys)
    with lock:
        prune()
        check(len(pending) < 24, 429, "pair_limit")
        nonce = secrets.token_urlsafe(32)
        code = secrets.token_hex(6)
        pending[code] = dict(
            nonce=nonce, role=p.role, until=time.monotonic() + 120, ok=False
        )
        response.set_cookie(
            "hub_pair", nonce, max_age=120, httponly=True, samesite="strict"
        )
        return dict(code=code, expires_in_seconds=120)


@app.post("/v1/pair/approve")
def approve(p: Code, r: Request):
    with lock:
        prune()
        check("authorization" in r.headers and p.code in pending, 403, "pair")
        require(r, pending[p.code]["role"])
        pending[p.code]["ok"] = True
        return dict(approved=True)


def new_session(r, response, role):
    # Caller holds lock. Replacing a browser identity invalidates the old
    # cookie and cancels any outstanding pairing request for this browser.
    sessions.pop(r.cookies.get("hub_session"), None)
    for code in list(pending):
        if pending[code]["nonce"] == r.cookies.get("hub_pair"):
            del pending[code]
    session = secrets.token_urlsafe(32)
    sessions[session] = dict(role=role, until=time.monotonic() + 900)
    response.delete_cookie("hub_pair")
    response.set_cookie(
        "hub_session", session, max_age=900, httponly=True, samesite="strict"
    )
    return dict(actor=role)


class Ticket(Strict):
    ticket: str


@app.get("/v1/session")
def session(r: Request):
    return dict(actor=require(r, *WEB_ROLES))


@app.post("/v1/pair/ticket")
def issue_ticket(r: Request):
    role = require(r, *WEB_ROLES)
    check("authorization" in r.headers, 403, "bearer_required")
    with lock:
        prune()
        check(len(tickets) < 24, 429, "pair_limit")
        ticket = secrets.token_urlsafe(32)
        tickets[sha(ticket.encode())] = dict(role=role, until=time.monotonic() + 60)
        return dict(ticket=ticket, actor=role, expires_in_seconds=60)


@app.post("/v1/pair/redeem")
def redeem(p: Ticket, r: Request, response: Response):
    check(re.fullmatch(r"[A-Za-z0-9_-]{43}", p.ticket))
    with lock:
        prune()
        issued = tickets.pop(sha(p.ticket.encode()), None)
        check(issued, 409, "expired")
        return new_session(r, response, issued["role"])


@app.post("/v1/pair/poll")
def poll(r: Request, response: Response):
    with lock:
        prune()
        for k, p in pending.items():
            if p["nonce"] == r.cookies.get("hub_pair"):
                if not p["ok"]:
                    return Response(status_code=204)
                return new_session(r, response, p["role"])
        return err(409, "expired")


@app.post("/v1/pair/logout")
def logout(r: Request, response: Response):
    with lock:
        sessions.pop(r.cookies.get("hub_session"), None)
        for k in list(pending):
            if pending[k]["nonce"] == r.cookies.get("hub_pair"):
                del pending[k]
    response.delete_cookie("hub_session")
    response.delete_cookie("hub_pair")
    return dict(logged_out=True)
