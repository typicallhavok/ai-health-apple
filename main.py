"""Vital-ai: FastAPI serves the pages (Jinja templates), the JSON API and the static files."""
import hashlib
import itertools
import logging
import os
import secrets
import shutil
import tempfile
import threading
import zipfile
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlencode

import httpx
import mysql.connector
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
MAX_XML_GB = 2  # unpacked size; a bigger cap lets a few uploads fill the disk
TRUST_PROXY = os.getenv("TRUST_PROXY") == "1"  # read the client IP from X-Forwarded-For (only behind a proxy)

GOOGLE_ID, GOOGLE_SECRET = os.getenv("GOOGLE_CLIENT_ID", ""), os.getenv("GOOGLE_CLIENT_SECRET", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")  # e.g. https://vital-ai.amogh.xyz (needed behind a tunnel)

login_failures = Throttle(10, 600)
oauth_hits = Throttle(30, 600)
signups = Throttle(5, 3600)
uploads = Throttle(3, 3600)
importing, importing_lock = set(), threading.Lock()
MAX_IMPORTS, MAX_QUEUED = 2, 3  # run 2 imports at once, let 3 more wait in line
import_slots = threading.Semaphore(MAX_IMPORTS)
jobs, job_seq = {}, itertools.count(1)  # user id -> import state (in memory: one process)
BUSY = "Many people are uploading right now, try again in a minute."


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
    if request.headers.get("x-forwarded-proto") == "http":  # set by the tunnel for plain-HTTP visitors
        return RedirectResponse(str(request.url.replace(scheme="https")), status_code=308)
    response = await call_next(request)
    response.headers.update({"Strict-Transport-Security": "max-age=31536000",
                             "Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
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
    consent: bool = False


@app.post("/api/register")
def register(body: Register, request: Request):
    if not body.consent:
        raise HTTPException(400, "Please agree to the Terms and Privacy Policy to create an account")
    if not signups.hit(client_ip(request)):
        raise HTTPException(429, "Too many sign-ups from your network. Try again later.")
    if body.username.lower() == ADMIN_USERNAME.lower() or fetch_one(
            "SELECT 1 AS x FROM user WHERE username = %s", (body.username,)):
        raise HTTPException(400, "That username is taken")
    user_id, _ = execute("INSERT INTO user (username, name, password, consented_at) VALUES (%s, %s, %s, NOW())",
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


def google_redirect_uri(request: Request) -> str:
    return (PUBLIC_URL or str(request.base_url).rstrip("/")) + "/auth/google/callback"


@app.get("/auth/google")
def google_start(request: Request, consent: int = 0):
    if not GOOGLE_ID or not oauth_hits.hit(client_ip(request)):
        raise HTTPException(404, "Not available")
    state = secrets.token_urlsafe(24)
    request.session.update(oauth_state=state, oauth_consent=bool(consent))
    query = urlencode({"client_id": GOOGLE_ID, "redirect_uri": google_redirect_uri(request), "response_type": "code",
                       "scope": "openid email profile", "state": state, "prompt": "select_account"})
    return RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + query, status_code=303)


@app.get("/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    expected = request.session.pop("oauth_state", None)
    consent = request.session.pop("oauth_consent", False)
    if error or not code or not expected or not secrets.compare_digest(state, expected):
        return RedirectResponse("/login?error=google", status_code=303)
    try:
        with httpx.Client(timeout=10) as http:
            token = http.post("https://oauth2.googleapis.com/token", data={
                "code": code, "client_id": GOOGLE_ID, "client_secret": GOOGLE_SECRET,
                "redirect_uri": google_redirect_uri(request), "grant_type": "authorization_code"})
            token.raise_for_status()
            info = http.get("https://openidconnect.googleapis.com/v1/userinfo",
                            headers={"Authorization": "Bearer " + token.json()["access_token"]})
            info.raise_for_status()
            info = info.json()
    except (httpx.HTTPError, KeyError, ValueError):
        log.exception("Google sign-in failed")
        return RedirectResponse("/login?error=google", status_code=303)
    sub, email = info.get("sub"), (info.get("email") or "").lower()
    if not sub or not email or not info.get("email_verified"):
        return RedirectResponse("/login?error=google", status_code=303)
    row = fetch_one("SELECT user_id, username FROM user WHERE google_id = %s", (sub,))
    if not row:
        if not consent:
            return RedirectResponse("/login?error=consent", status_code=303)
        # usernames from the password form can't contain "@", so an email never collides with one
        user_id, _ = execute("INSERT INTO user (username, name, password, email, google_id, consented_at) "
                             "VALUES (%s, %s, 'disabled', %s, %s, NOW())",
                             (email, (info.get("name") or email.split("@")[0])[:100], email, sub))
        row = {"user_id": user_id, "username": email}
    log_in(request, row["user_id"], row["username"])
    return RedirectResponse(landing_for(row["user_id"]), status_code=303)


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


@app.delete("/api/data")
def delete_data(user: dict = Depends(current_user)):
    """Remove only the health data (and free its export file for upload elsewhere)."""
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        delete_health_data(cur, user["id"])
        cur.execute("DELETE FROM export_hash WHERE user_id = %s", (user["id"],))
        cnx.commit()
    finally:
        cnx.close()
    metrics.forget(user["id"])
    return {"ok": True}


@app.delete("/api/user/delete")
def delete_account(request: Request, user: dict = Depends(current_user)):
    if user["admin"]:
        raise HTTPException(400, "The admin account can't be deleted here")
    cnx = get_connection()
    try:
        cur = cnx.cursor()
        delete_health_data(cur, user["id"])
        cur.execute("DELETE FROM export_hash WHERE user_id = %s", (user["id"],))
        cur.execute("DELETE FROM chats WHERE user_id = %s", (user["id"],))  # messages cascade
        cur.execute("DELETE FROM user WHERE user_id = %s", (user["id"],))
        cnx.commit()
    finally:
        cnx.close()
    metrics.forget(user["id"])
    request.session.clear()
    return {"ok": True}


# ---------------------------------------------------------------- upload

def claim_export(uid: int, digest: str):
    """Reserve this exact export for one account, so the same file can't be on two accounts."""
    try:
        execute("INSERT INTO export_hash (sha256, user_id) VALUES (%s, %s)", (digest, uid))
    except mysql.connector.IntegrityError:
        owner = fetch_one("SELECT user_id FROM export_hash WHERE sha256 = %s", (digest,))
        if owner and owner["user_id"] == uid:
            raise HTTPException(409, "You've already imported this exact export. Export again from your iPhone for newer data.")
        raise HTTPException(409, "This export has already been uploaded to another account. If that account is yours, "
                                 "sign in to it, choose \u201cDelete health data\u201d, then upload it here.")


def import_zip(path: str, uid: int) -> dict:
    """Import export.xml from the zip, streaming it straight out of the archive."""
    claimed = False
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            name = next((n for n in ("apple_health_export/export.xml", "export.xml") if n in names), None)
            if name is None:
                raise HTTPException(400, "This zip doesn't contain export.xml. Use Export All Health Data in the Health app.")
            if archive.getinfo(name).file_size > MAX_XML_GB * 2**30:
                raise HTTPException(400, "export.xml is too large")
            with archive.open(name) as xml:
                digest = hashlib.file_digest(xml, "sha256").hexdigest()
            claim_export(uid, digest)
            claimed = True
            with archive.open(name) as xml:
                count = stream_import(xml, DB_CONFIG, uid)
            # a newer export replaces the old one, so the old file's hash is free again
            execute("DELETE FROM export_hash WHERE user_id = %s AND sha256 <> %s", (uid, digest))
            claimed = False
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
        if claimed:  # import failed: release the file so the user can retry
            execute("DELETE FROM export_hash WHERE sha256 = %s AND user_id = %s", (digest, uid))
    metrics.forget(uid)
    return {"entries": count, "coverage": metrics.coverage(uid)}


def run_import_job(path: str, uid: int):
    job = jobs[uid]
    try:
        with import_slots:  # waits here while 2 other imports are running
            job["state"] = "running"
            result = import_zip(path, uid)
        job.update(result, state="done")
    except HTTPException as err:
        job.update(state="error", detail=err.detail)
    except Exception:
        log.exception("Import job crashed for user %s", uid)
        job.update(state="error", detail="Import failed. Your previous data is unchanged.")
    finally:
        os.unlink(path)
        with importing_lock:
            importing.discard(uid)


@app.post("/api/upload", status_code=202)
def upload(file: UploadFile = File(...), user: dict = Depends(current_user)):
    """Accept the zip and import it in the background; the page polls /api/upload/status."""
    uid = user["id"]
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Please upload the .zip file Apple Health gave you")
    if not uploads.hit(uid):
        raise HTTPException(429, "You've uploaded a few times already. Try again in an hour.")
    with importing_lock:
        if uid in importing:
            raise HTTPException(409, "An import is already running for your account")
        if sum(j["state"] in ("queued", "running") for j in jobs.values()) >= MAX_IMPORTS + MAX_QUEUED:
            raise HTTPException(503, BUSY)
        importing.add(uid)
        jobs[uid] = {"state": "queued", "seq": next(job_seq)}
    try:
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            shutil.copyfileobj(file.file, tmp)
    except Exception:
        with importing_lock:
            importing.discard(uid)
            jobs.pop(uid, None)
        raise
    threading.Thread(target=run_import_job, args=(tmp.name, uid), daemon=True).start()
    return {"state": "queued"}


@app.get("/api/upload/status")
def upload_status(user: dict = Depends(current_user)):
    job = jobs.get(user["id"])
    if not job:
        return {"state": "idle"}
    out = dict(job)
    if job["state"] == "queued":
        out["position"] = 1 + sum(j["state"] == "queued" and j["seq"] < job["seq"] for j in jobs.values())
    return out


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
    return templates.TemplateResponse(request, name, {"user": user, "active": name.split(".")[0],
                                                      "google": bool(GOOGLE_ID), "contact": os.getenv("CONTACT_EMAIL", "")})


@app.get("/")
def landing(request: Request):
    return page(request, "landing.html", protected=False)


@app.get("/login")
def login_page(request: Request):
    user = session_user(request)
    if user:
        return RedirectResponse(landing_for(user["id"]), status_code=303)
    return page(request, "auth.html", protected=False)


@app.get("/terms")
def terms_page(request: Request):
    return page(request, "terms.html", protected=False)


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
