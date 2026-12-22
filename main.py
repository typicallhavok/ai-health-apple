"""Vital-ai: FastAPI serves the pages (Jinja templates), the JSON API and the static files."""
import logging
import os
import secrets
import threading
import zipfile
from contextlib import asynccontextmanager
from typing import Optional

import uvicorn
from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

import agent
import chat_service
import db_init
import metrics
from database import DB_CONFIG, execute, fetch_one, get_connection
from security import Throttle, check_password, hash_password, is_legacy_hash
from transfer import delete_health_data, stream_import

log = logging.getLogger("vital")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "1024"))
MAX_XML_GB = 6
TRUST_PROXY = os.getenv("TRUST_PROXY") == "1"  # read the client IP from X-Forwarded-For (only behind a proxy)

login_failures = Throttle(10, 600)
signups = Throttle(5, 3600)
uploads = Throttle(3, 3600)
importing, importing_lock = set(), threading.Lock()


@asynccontextmanager
async def lifespan(app):
    try:
        db_init.init()
        name, password = ADMIN_USERNAME, os.getenv("ADMIN_PASSWORD")
        if name and password and not fetch_one("SELECT 1 AS x FROM user WHERE username = %s", (name,)):
            execute("INSERT INTO user (username, name, password) VALUES (%s, %s, %s)",
                    (name, "Admin", hash_password(password)))
    except Exception:
        log.exception("Startup database setup failed")
    yield


app = FastAPI(title="Vital-ai", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
secret = os.getenv("SESSION_SECRET")
if not secret:
    secret = secrets.token_hex(32)
    log.warning("SESSION_SECRET is not set: everyone is logged out whenever the server restarts")
app.add_middleware(SessionMiddleware, secret_key=secret, max_age=7 * 86400, same_site="lax",
                   https_only=os.getenv("COOKIE_SECURE") == "1")
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path == "/api/upload" and int(request.headers.get("content-length") or 0) > MAX_UPLOAD_MB * 2**20:
        return JSONResponse({"detail": f"File is larger than {MAX_UPLOAD_MB} MB"}, status_code=413)
    response = await call_next(request)
    response.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"})
    return response


# ---------------------------------------------------------------- auth helpers

def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def session_user(request: Request) -> Optional[dict]:
    uid, username = request.session.get("uid"), request.session.get("username")
    if not uid:
        return None
    return {"id": uid, "username": username, "admin": bool(ADMIN_USERNAME) and username == ADMIN_USERNAME}


def current_user(request: Request) -> dict:
    user = session_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Please log in")
    return user


def log_in(request: Request, user_id: int, username: str):
    request.session.clear()
    request.session.update(uid=user_id, username=username)


def landing_for(user_id: int) -> str:
    return "/chat" if metrics.coverage(user_id)["has_data"] else "/upload"


class Login(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class Register(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)


@app.post("/api/register")
def register(body: Register, request: Request):
    if not signups.hit(client_ip(request)):
        raise HTTPException(429, "Too many sign-ups from your network. Try again later.")
    if body.username.lower() == ADMIN_USERNAME.lower() or fetch_one(
            "SELECT 1 AS x FROM user WHERE username = %s", (body.username,)):
        raise HTTPException(400, "That username is taken")
    user_id, _ = execute("INSERT INTO user (username, name, password) VALUES (%s, %s, %s)",
                         (body.username, body.name, hash_password(body.password)))
    log_in(request, user_id, body.username)
    return {"next": "/upload"}


@app.post("/api/login")
def login(body: Login, request: Request):
    key = f"{client_ip(request)}|{body.username.lower()}"
    if not login_failures.allowed(key):
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
    row = fetch_one("SELECT user_id, username, password FROM user WHERE username = %s", (body.username,))
    if not row or not check_password(body.password, row["password"]):
        login_failures.record(key)
        raise HTTPException(401, "Wrong username or password")
    if is_legacy_hash(row["password"]):
        execute("UPDATE user SET password = %s WHERE user_id = %s", (hash_password(body.password), row["user_id"]))
    log_in(request, row["user_id"], row["username"])
    return {"next": landing_for(row["user_id"])}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    row = fetch_one("SELECT name FROM user WHERE user_id = %s", (user["id"],))
    if not row:  # the account was deleted in another tab
        raise HTTPException(status_code=401, detail="Please log in")
    return {"username": user["username"], "name": row["name"], "is_admin": user["admin"],
            "coverage": metrics.coverage(user["id"]), "providers": agent.available(user["admin"]),
            "quota": chat_service.quota(user["id"], user["admin"])}


@app.delete("/api/user/delete")
def delete_account(request: Request, user: dict = Depends(current_user)):
    if user["admin"]:
        raise HTTPException(400, "The admin account can't be deleted here")
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        delete_health_data(cur, user["id"])
        cur.execute("DELETE FROM chats WHERE user_id = %s", (user["id"],))  # messages cascade
        cur.execute("DELETE FROM user WHERE user_id = %s", (user["id"],))
        cnx.commit()
    finally:
        cnx.close()
    metrics.forget(user["id"])
    request.session.clear()
    return {"ok": True}


# ---------------------------------------------------------------- upload

@app.post("/api/upload")
def upload(file: UploadFile = File(...), user: dict = Depends(current_user)):
    """Import an Apple Health export zip, streaming export.xml straight out of the archive."""
    uid = user["id"]
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Please upload the .zip file Apple Health gave you")
    if not uploads.hit(uid):
        raise HTTPException(429, "You've uploaded a few times already. Try again in an hour.")
    with importing_lock:
        if uid in importing:
            raise HTTPException(409, "An import is already running for your account")
        importing.add(uid)
    try:
        with zipfile.ZipFile(file.file) as archive:
            names = set(archive.namelist())
            name = next((n for n in ("apple_health_export/export.xml", "export.xml") if n in names), None)
            if name is None:
                raise HTTPException(400, "This zip doesn't contain export.xml. Use Export All Health Data in the Health app.")
            if archive.getinfo(name).file_size > MAX_XML_GB * 2**30:
                raise HTTPException(400, "export.xml is too large")
            with archive.open(name) as xml:
                count = stream_import(xml, DB_CONFIG, uid)
    except zipfile.BadZipFile:
        raise HTTPException(400, "That file isn't a valid zip")
    except ValueError as err:
        raise HTTPException(400, str(err))
    except HTTPException:
        raise
    except Exception:
        log.exception("Import failed for user %s", uid)
        raise HTTPException(500, "Import failed. Your previous data is unchanged.")
    finally:
        with importing_lock:
            importing.discard(uid)
    metrics.forget(uid)
    return {"entries": count, "coverage": metrics.coverage(uid)}


# ---------------------------------------------------------------- data

def date_range(start: str, end: str):
    try:
        s, e = metrics.parse_date(start), metrics.parse_date(end)
    except ValueError:
        raise HTTPException(400, "Dates must look like 2025-08-31")
    if e < s or (e - s).days > 3700:
        raise HTTPException(400, "Invalid date range")
    return s, e


@app.get("/api/series")
def get_series(metric: str, start: str, end: str, max_points: int = Query(120, ge=10, le=400),
               user: dict = Depends(current_user)):
    if metric not in metrics.METRICS:
        raise HTTPException(400, "Unknown metric")
    s, e = date_range(start, end)
    return metrics.series(user["id"], metric, s, e, max_points)


@app.get("/api/activity")
def get_activity(start: str, end: str, user: dict = Depends(current_user)):
    return metrics.activity(user["id"], *date_range(start, end))


@app.get("/api/workouts")
def get_workouts(start: str, end: str, user: dict = Depends(current_user)):
    return metrics.workouts(user["id"], *date_range(start, end))


# ---------------------------------------------------------------- chat

class ChatMessage(BaseModel):
    message: str = Field(max_length=5000)
    provider: str = "groq"


class ChatRename(BaseModel):
    new_name: str = Field(max_length=100)


@app.post("/api/chat/new")
def chat_new(user: dict = Depends(current_user)):
    try:
        return {"chat_id": chat_service.create_chat(user["id"])}
    except chat_service.QuotaError as err:
        raise HTTPException(429, str(err))


@app.get("/api/chat/list")
def chat_list(user: dict = Depends(current_user)):
    return {"chats": chat_service.list_chats(user["id"])}


@app.get("/api/chat/{chat_id}/messages")
def chat_messages(chat_id: str, user: dict = Depends(current_user)):
    try:
        return {"messages": chat_service.get_messages(chat_id, user["id"])}
    except LookupError as err:
        raise HTTPException(404, str(err))


@app.post("/api/chat/{chat_id}/message")
def chat_send(chat_id: str, body: ChatMessage, user: dict = Depends(current_user)):
    try:
        return chat_service.send_message(chat_id, user, body.message, body.provider)
    except LookupError as err:
        raise HTTPException(404, str(err))
    except ValueError as err:
        raise HTTPException(400, str(err))
    except chat_service.QuotaError as err:
        raise HTTPException(429, str(err))
    except chat_service.ProviderUnavailable as err:
        raise HTTPException(503, str(err))
    except agent.LLMBusy:
        raise HTTPException(503, "The AI provider is busy right now (the demo shares a free quota). "
                                 "That attempt wasn't counted: try again in a few seconds, or switch provider.")
    except agent.LLMError:
        raise HTTPException(502, "The AI provider didn't respond. That attempt wasn't counted, so try again.")
    except Exception:
        log.exception("Chat failed")
        raise HTTPException(500, "Something went wrong while answering. Please try again.")


@app.delete("/api/chat/{chat_id}")
def chat_delete(chat_id: str, user: dict = Depends(current_user)):
    if not chat_service.delete_chat(chat_id, user["id"]):
        raise HTTPException(404, "Chat not found")
    return {"ok": True}


@app.put("/api/chat/{chat_id}/rename")
def chat_rename(chat_id: str, body: ChatRename, user: dict = Depends(current_user)):
    if not chat_service.rename_chat(chat_id, user["id"], body.new_name):
        raise HTTPException(404, "Chat not found")
    return {"ok": True}


# ---------------------------------------------------------------- pages

def page(request: Request, name: str, protected: bool = True):
    user = session_user(request)
    if protected and not user:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(request, name, {"user": user, "active": name.split(".")[0]})


@app.get("/")
def landing(request: Request):
    return page(request, "landing.html", protected=False)


@app.get("/login")
def login_page(request: Request):
    user = session_user(request)
    if user:
        return RedirectResponse(landing_for(user["id"]), status_code=303)
    return page(request, "auth.html", protected=False)


@app.get("/upload")
def upload_page(request: Request):
    return page(request, "upload.html")


@app.get("/dashboard")
def dashboard_page(request: Request):
    return page(request, "dashboard.html")


@app.get("/chat")
def chat_page(request: Request):
    return page(request, "chat.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse("static/favicon.ico", media_type="image/x-icon")


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
