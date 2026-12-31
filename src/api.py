"""Public API with independent admin and user tokens; no KVM access."""
import asyncio
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Body, Query, FastAPI, Depends, HTTPException, UploadFile, File, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import api_docs as docs
from version import __version__
from download_transport import open_download, open_upload
from models import NewUser, NewTab, Navigate, Click, Drag, Point, TypeText, Key, Scroll, SelectorClick, Fill, Viewport, BrowserStatus, TabsResponse, TabInfo, SnapshotResponse, UserCreated, UserUpdate, UserConfig, DownloadInfo, DownloadsResponse, Upload, UploadInfo, UploadsCleared

DB = Path(os.getenv("FB_DB_PATH", "/data/service.sqlite3"))
CONTROL = os.getenv("FB_RUNNER_SOCKET", "/control/runner.sock")
AUTH = HTTPBearer(auto_error=False, description="Bearer token for the selected API. Enter only the token value in Swagger UI.")
ADMIN = os.getenv("FB_SUPERADMIN_TOKEN", "")
lifecycle = asyncio.Lock()
# Edge upload size cap; the guest enforces its own per-file limit and total quota.
UPLOAD_MAX = int(os.getenv("FB_UPLOAD_MAX_FILE_MIB","32")) * 1024 * 1024

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def db():
    conn=sqlite3.connect(DB,timeout=10)
    conn.row_factory=sqlite3.Row
    return conn

def init_db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with db() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
          created_at REAL NOT NULL, revoked_at REAL,
          requests INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
          starts INTEGER NOT NULL DEFAULT 0, last_activity_at REAL, config_json TEXT
        );
        """)
        # Non-destructive migration from v1.0. NULL means inheriting host defaults.
        columns={row["name"] for row in c.execute("PRAGMA table_info(users)")}
        if "config_json" not in columns:
            c.execute("ALTER TABLE users ADD COLUMN config_json TEXT")
    os.chmod(DB,0o600)

@asynccontextmanager
async def lifespan(app):
    if len(ADMIN)<32 or ADMIN.startswith("replace") or len(set(ADMIN))<12:
        raise RuntimeError("FB_SUPERADMIN_TOKEN must be a long random secret; generate openssl rand -hex 32")
    os.umask(0o077)
    init_db()
    yield

app=FastAPI(title="FireBrowse",version=__version__,
    description=docs.DESCRIPTION, openapi_tags=docs.TAGS,
    lifespan=lifespan, docs_url=None, redoc_url=None)

# Bounded request bodies, including chunked requests. Replays the small body to FastAPI.
class BodyLimit:
    def __init__(self, app, maximum=131072, upload=268435456): self.app=app; self.maximum=maximum; self.upload=upload
    async def __call__(self, scope, receive, send):
        if scope["type"]!="http": return await self.app(scope,receive,send)
        limit = self.upload if scope["path"].startswith("/v1/browser/uploads") else self.maximum
        chunks=[]; total=0
        while True:
            message=await receive()
            if message["type"]=="http.disconnect": return
            data=message.get("body",b""); total+=len(data)
            if total>limit:
                await send({"type":"http.response.start","status":413,"headers":[(b"content-type",b"application/json")]})
                await send({"type":"http.response.body","body":b'{"detail":"Request too large"}'})
                return
            chunks.append(data)
            if not message.get("more_body",False): break
        delivered=False
        async def replay():
            nonlocal delivered
            if delivered: return await receive()
            delivered=True
            return {"type":"http.request","body":b"".join(chunks),"more_body":False}
        async def secured(message):
            if message["type"]=="http.response.start" and scope["path"].startswith("/v1/"):
                headers=message.setdefault("headers",[])
                if not any(key.lower()==b"cache-control" for key,_ in headers):
                    headers.append((b"cache-control",b"no-store"))
            await send(message)
        await self.app(scope,replay,secured)
app.add_middleware(BodyLimit)

def credential(c):
    if not c or len(c.credentials)>512:
        raise HTTPException(401,"Bearer token required",headers={"WWW-Authenticate":"Bearer"})
    return c.credentials

def admin(c: HTTPAuthorizationCredentials | None=Depends(AUTH)):
    token=credential(c)
    if not ADMIN or not hmac.compare_digest(token.encode(),ADMIN.encode()):
        raise HTTPException(403,"Superadmin token required")
    return True

def user(c: HTTPAuthorizationCredentials | None=Depends(AUTH)):
    token=credential(c)
    with db() as conn:
        row=conn.execute("SELECT id FROM users WHERE token_hash=? AND revoked_at IS NULL",(digest(token),)).fetchone()
    if not row:
        raise HTTPException(401,"Invalid or revoked user token",headers={"WWW-Authenticate":"Bearer"})
    return row["id"]

def assert_active(uid):
    with db() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE id=? AND revoked_at IS NULL",(uid,)).fetchone():
            raise HTTPException(401,"User revoked")

def record(uid):
    with db() as conn:
        row=conn.execute("SELECT id,name,created_at,revoked_at,requests,errors,starts,last_activity_at,config_json FROM users WHERE id=?",(uid,)).fetchone()
    if not row:
        raise HTTPException(404,"User not found")
    return row

def stored_config(row):
    return UserConfig.model_validate_json(row["config_json"]).model_dump(mode="json") if row["config_json"] is not None else None

def serialize_config(config):
    return json.dumps(config.model_dump(mode="json"),sort_keys=True,separators=(",",":")) if config is not None else None

def public_user(row):
    data=dict(row)
    data["config"]=stored_config(row)
    data.pop("config_json",None)
    return data

async def validate_remote(config):
    payload={"config":config.model_dump(mode="json") if config else None}
    result=await rpc("POST","/validate-config",payload)
    if result.status_code!=200:
        detail=result.json().get("detail","Invalid host configuration")
        raise HTTPException(result.status_code,detail)
    return result.json()["config"]

async def stop_confirmed(uid):
    reply=await rpc("DELETE",f"/vm/{uid}")
    if reply.status_code!=200 or reply.json().get("status")!="stopped":
        raise HTTPException(503,"Browser could not be stopped; configuration was not changed")

def account(uid,status,start=False):
    with db() as conn:
        conn.execute("UPDATE users SET requests=requests+1, errors=errors+?, starts=starts+?, last_activity_at=? WHERE id=?",
                     (int(status>=400),int(start and status<300),time.time(),uid))

async def rpc(method,path,body=None):
    try:
        transport=httpx.AsyncHTTPTransport(uds=CONTROL)
        async with httpx.AsyncClient(transport=transport,trust_env=False,timeout=httpx.Timeout(330,connect=3)) as c:
            r=await c.request(method,"http://runner"+path,json=body)
    except httpx.HTTPError:
        raise HTTPException(503,"MicroVM runner unavailable; check service health")
    ct=r.headers.get("content-type","").split(";")[0]
    if len(r.content)>10*1024*1024 or ct not in ("application/json","image/png"):
        raise HTTPException(502,"Unexpected runner response")
    return r

def relay(r):
    # Only content-type; never relay cookies, headers or redirects from guest.
    return Response(r.content,status_code=r.status_code,media_type=r.headers.get("content-type","application/json").split(";")[0],
                    headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
async def runner_raw(method, path, *, content, headers=None):
    # Forward a raw binary body to the runner over the private socket and return its JSON reply.
    try:
        transport=httpx.AsyncHTTPTransport(uds=CONTROL)
        async with httpx.AsyncClient(transport=transport,trust_env=False,timeout=httpx.Timeout(45,connect=3)) as c:
            r=await c.request(method,"http://runner"+path,content=content,headers=headers or {})
    except httpx.HTTPError:
        raise HTTPException(503,"MicroVM runner unavailable; check service health")
    ct=r.headers.get("content-type","").split(";")[0]
    if len(r.content)>10*1024*1024 or ct!="application/json":
        raise HTTPException(502,"Unexpected runner response")
    return r


async def user_rpc(uid,method,suffix="",body=None,start=False):
    try:
        r=await rpc(method,f"/vm/{uid}"+suffix,body)
    except HTTPException as e:
        account(uid,e.status_code)
        raise
    account(uid,r.status_code,start)
    return relay(r)

@app.get("/health", tags=["Service"], response_model=docs.Health)
async def health():
    """Report the API version. Served by the API alone; no microVM boot, no runner required."""
    return {"ok": True, "version": __version__}

@app.post("/v1/admin/users",tags=["Admin"],dependencies=[Depends(admin)],status_code=201,response_model=UserCreated,
         responses=docs.admin_responses(503))
async def create_user(body: NewUser = Body(openapi_examples={
    "default": {"summary": "Use host defaults", "value": {"name": "reports"}},
    "restricted": {"summary": "Allow one intranet service", "value": {"name": "reports", "config": docs.INTRANET}},
})):
    """Creates an account and returns its token once. The browser starts on demand. An omitted or null config inherits the host defaults."""
    uid=str(uuid.uuid4()); token=secrets.token_urlsafe(48)
    if body.config is not None:
        await validate_remote(body.config)
    with db() as conn:
        conn.execute("INSERT INTO users (id,name,token_hash,created_at,config_json) VALUES (?,?,?,?,?)",
                     (uid,body.name,digest(token),time.time(),serialize_config(body.config)))
    return {"id":uid,"name":body.name,"token":token,"note":"Token shown only once"}

@app.get("/v1/admin/users",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.UserList, responses=docs.admin_responses())
async def list_users(
    limit: int = Query(100, json_schema_extra={"minimum": 1, "maximum": 500}),
    offset: int = Query(0, json_schema_extra={"minimum": 0}),
):
    """Lists users newest first, including revoked accounts. A null config means the user inherits the current host defaults. Tokens are never listed."""
    if not 1<=limit<=500 or offset<0: raise HTTPException(422,"Invalid pagination")
    with db() as conn:
        rows=conn.execute("SELECT id,name,created_at,revoked_at,requests,errors,starts,last_activity_at,config_json FROM users ORDER BY created_at DESC LIMIT ? OFFSET ?",(limit,offset)).fetchall()
    return {"users":[public_user(row) for row in rows]}

@app.get("/v1/admin/stats",tags=["Admin"],dependencies=[Depends(admin)],
         responses={**docs.admin_responses(503), 200: {"model": docs.Statistics}})
async def admin_stats():
    """Returns current capacity and running sessions alongside cumulative user API counters. The start_calls counter includes successful requests that reattach to an existing browser."""
    r=await rpc("GET","/stats")
    if r.status_code!=200: return relay(r)
    with db() as conn:
        totals=conn.execute("SELECT COUNT(*) AS users_total, COALESCE(SUM(revoked_at IS NULL),0) AS users_enabled, COALESCE(SUM(requests),0) AS requests, COALESCE(SUM(errors),0) AS errors, COALESCE(SUM(starts),0) AS start_calls FROM users").fetchone()
        names={row["id"]:row["name"] for row in conn.execute("SELECT id,name FROM users")}
    result=r.json()
    for browser in result.get("browsers",[]):
        browser["name"]=names.get(browser["user_id"],"Unknown user")
    return {**dict(totals),**result}

@app.get("/v1/admin/settings",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.Settings, responses=docs.admin_responses(503))
async def admin_settings():
    """Returns the effective defaults, resource ceilings and DNS resolver for this host.

    Compose reads host settings from `.env`. `FB_MAX_BROWSERS`, `FB_TOTAL_VM_MEMORY_MIB` and
    `FB_TOTAL_VM_VCPUS` limit concurrent allocations. `FB_MAX_VM_MEMORY_MIB` and `FB_MAX_VM_VCPUS`
    cap each browser. The runner also needs memory for the virtual machine processes.

    `FB_VM_MEMORY_MIB`, `FB_VM_VCPUS`, `FB_DEFAULT_MAX_TABS`, `FB_IDLE_TIMEOUT_SECONDS` and
    `FB_MAX_SESSION_SECONDS` define inherited resources and timeouts. `FB_WEB_PORTS` and
    `FB_ALLOW_PRIVATE_CIDRS` define inherited network access. `FB_GUEST_DNS` selects the resolver.
    `global_denied_cidrs` lists the operator's `FB_DENY_CIDRS` in addition to the built-in
    exclusions described in NetworkPolicy."""
    return relay(await rpc("GET","/settings"))

@app.get("/v1/admin/users/{user_id}",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.UserInfo, responses=docs.admin_responses(404))
async def admin_get_user(user_id:uuid.UUID):
    """Returns the saved policy, account state and usage counters. A null config inherits the host settings."""
    return public_user(record(str(user_id)))

@app.patch("/v1/admin/users/{user_id}",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.UserUpdated, responses=docs.admin_responses(404, 409, 503))
async def admin_update_user(user_id: uuid.UUID, body: UserUpdate = Body(openapi_examples={
    "rename": {"summary": "Rename only", "value": {"name": "reports"}},
    "replace": {"summary": "Replace the full policy", "value": {"config": docs.INTRANET}},
})):
    """Omitting `config` keeps the policy unchanged. Sending `{"config": null}` restores host defaults.
    A supplied object replaces the entire policy. Missing fields take their schema defaults.
    A policy change stops the browser before saving. Renaming a user leaves the session running.
    If the stop fails, the previous settings remain in effect."""
    uid=str(user_id)
    async with lifecycle:
        old=record(uid)
        if old["revoked_at"] is not None:
            raise HTTPException(409,"Restore the user before editing")
        name=body.name if body.name is not None else old["name"]
        config_json=old["config_json"]
        changed=False
        if "config" in body.model_fields_set:
            next_json=serialize_config(body.config)
            changed=next_json!=serialize_config(UserConfig.model_validate_json(config_json) if config_json is not None else None)
            if changed:
                await validate_remote(body.config)
                # If the runner is unavailable or stop fails, retain the previous settings.
                await stop_confirmed(uid)
                config_json=next_json
        with db() as conn:
            conn.execute("UPDATE users SET name=?,config_json=? WHERE id=?",(name,config_json,uid))
        return {**public_user(record(uid)),"browser_stopped_for_policy_change":changed}

@app.post("/v1/admin/users/{user_id}/browser",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=BrowserStatus, responses=docs.admin_responses(404, 409, 429, 503))
async def admin_start(user_id:uuid.UUID):
    """Starts the user's browser with its saved policy or returns the running session. A revoked user cannot start a browser."""
    uid=str(user_id)
    async with lifecycle:
        row=record(uid)
        if row["revoked_at"] is not None:
            raise HTTPException(409,"User revoked")
        return relay(await rpc("POST",f"/vm/{uid}",{"config":stored_config(row)}))

@app.get("/v1/admin/users/{user_id}/preview",tags=["Admin"],dependencies=[Depends(admin)],
         response_class=Response,responses={**docs.admin_responses(404, 409, 503), 200:{"content":{"image/png":{"schema":{"type":"string","format":"binary"}}},"description":"Read-only active tab screenshot"}})
async def admin_preview(user_id:uuid.UUID):
    """Returns a PNG of the active tab. A preview is read-only and does not reset the idle timer."""
    row=record(str(user_id))
    if row["revoked_at"] is not None:
        raise HTTPException(409,"User revoked")
    return relay(await rpc("GET",f"/vm/{user_id}/preview"))

@app.post("/v1/admin/users/{user_id}/restore",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.TokenIssued, responses=docs.admin_responses(404, 409, 503))
async def admin_restore(user_id:uuid.UUID):
    """Restores a revoked account with its settings and counters. The response contains a fresh token shown once."""
    uid=str(user_id)
    async with lifecycle:
        row=record(uid)
        if row["revoked_at"] is None:
            raise HTTPException(409,"User is already enabled")
        await stop_confirmed(uid)
        token=secrets.token_urlsafe(48)
        with db() as conn:
            conn.execute("UPDATE users SET revoked_at=NULL, token_hash=? WHERE id=?",(digest(token),uid))
    return {"id":uid,"token":token,"note":"User restored. New token shown only once"}

@app.delete("/v1/admin/users/{user_id}/purge",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.Deletion, responses=docs.admin_responses(404, 409, 503))
async def admin_purge(user_id:uuid.UUID):
    """Permanently deletes a revoked user's settings and counters after confirming the browser has stopped."""
    uid=str(user_id)
    async with lifecycle:
        row=record(uid)
        if row["revoked_at"] is None:
            raise HTTPException(409,"Revoke the user before permanent deletion")
        await stop_confirmed(uid)
        with db() as conn:
            conn.execute("DELETE FROM users WHERE id=?",(uid,))
    return {"deleted":True}

@app.post("/v1/admin/users/{user_id}/rotate-token",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.TokenIssued, responses=docs.admin_responses(404))
async def rotate_token(user_id:uuid.UUID):
    """Invalidates the old token and returns a replacement once. The new token can access the running session."""
    uid=str(user_id); token=secrets.token_urlsafe(48)
    async with lifecycle:
        with db() as conn:
            cur=conn.execute("UPDATE users SET token_hash=? WHERE id=? AND revoked_at IS NULL",(digest(token),uid))
            if not cur.rowcount: raise HTTPException(404,"User not found or revoked")
    return {"id":uid,"token":token,"note":"Old token invalidated; existing browser remains running"}

@app.delete("/v1/admin/users/{user_id}",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=docs.Revocation, responses=docs.admin_responses(404, 503))
async def revoke_user(user_id:uuid.UUID):
    """Disables the token and requests a browser shutdown. If browser_stopped is false the credentials remain revoked and shutdown needs to be retried."""
    uid=str(user_id)
    async with lifecycle:
        with db() as conn:
            cur=conn.execute("UPDATE users SET revoked_at=COALESCE(revoked_at,?) WHERE id=?",(time.time(),uid))
            if not cur.rowcount: raise HTTPException(404,"User not found")
        # Revocation persists even if runner is offline. Runner expires leftover VM.
        try:
            r=await rpc("DELETE",f"/vm/{uid}")
            stopped=r.status_code<300
        except HTTPException:
            stopped=False
    return {"revoked":True,"browser_stopped":stopped}

@app.delete("/v1/admin/users/{user_id}/browser",tags=["Admin"],dependencies=[Depends(admin)],
         response_model=BrowserStatus, responses=docs.admin_responses(503))
async def admin_stop(user_id:uuid.UUID):
    """Stops the user's browser and discards all tabs, cookies and downloads. The account and its policy persist."""
    async with lifecycle:
        return relay(await rpc("DELETE",f"/vm/{user_id}"))

@app.post("/v1/browser",tags=["Browser"],response_model=BrowserStatus,
         responses=docs.browser_responses("start_browser"))
async def start_browser(uid:str=Depends(user)):
    """Starts the user's microVM or returns the existing browser. The browser ID identifies the session. Tab operations use IDs from GET /v1/browser/tabs."""
    async with lifecycle:
        assert_active(uid)
        return await user_rpc(uid,"POST",body={"config":stored_config(record(uid))},start=True)

@app.get("/v1/browser",tags=["Browser"],response_model=BrowserStatus,
         responses=docs.browser_responses("browser_status"))
async def browser_status(uid:str=Depends(user)):
    """Returns the current session state without starting a browser."""
    return await user_rpc(uid,"GET")

@app.delete("/v1/browser",tags=["Browser"],response_model=BrowserStatus,
         responses=docs.browser_responses("stop_browser"))
async def stop_browser(uid:str=Depends(user)):
    """Destroys the microVM and its tabs, cookies and downloads. The user token remains valid."""
    async with lifecycle:
        assert_active(uid)
        return await user_rpc(uid,"DELETE")

async def action(uid,op,tab=None,body=None):
    assert_active(uid)
    return await user_rpc(uid,"POST","/call",{"operation":op,"tab_id":str(tab) if tab else None,
                            "data":body.model_dump(mode="json") if body is not None else None})

@app.get("/v1/browser/downloads", tags=["Downloads"], response_model=DownloadsResponse,
         responses=docs.browser_responses("list_downloads"))
async def list_downloads(uid:str=Depends(user)):
    """Returns the current session's temporary files, download policy and storage usage. Pending files count towards the quota."""
    return await action(uid,"download-list")

@app.get("/v1/browser/downloads/{download_id}",tags=["Downloads"],response_model=DownloadInfo,
         responses=docs.browser_responses("get_download"))
async def get_download(download_id:uuid.UUID,uid:str=Depends(user)):
    """Returns the file's status, size and expiry. A failed transfer includes an error description."""
    return await action(uid,"download-info",download_id)

@app.delete("/v1/browser/downloads/{download_id}",tags=["Downloads"],
         response_model=docs.Deletion, responses=docs.browser_responses("delete_download"))
async def delete_download(download_id:uuid.UUID,uid:str=Depends(user)):
    """Cancels a pending download or removes a completed file and its record."""
    return await action(uid,"download-delete",download_id)

@app.get("/v1/browser/downloads/{download_id}/file",tags=["Downloads"],
         response_class=Response,responses={**docs.browser_responses("download_file"), 200:{"content":{"application/octet-stream":{
             "schema":{"type":"string","format":"binary"}}},"description":"File bytes as an attachment"}})
async def download_file(download_id:uuid.UUID,uid:str=Depends(user)):
    """Streams a ready file as a binary attachment. The filename comes from the website. An active transfer may finish after expiry or deletion."""
    assert_active(uid)
    try:
        client=httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=CONTROL),
                                 trust_env=False,follow_redirects=False,timeout=httpx.Timeout(45,connect=3))
        result=await open_download(client,f"http://runner/vm/{uid}/downloads/{download_id}/file",public=True)
    except HTTPException as e:
        account(uid,e.status_code)
        raise
    account(uid,200)
    return result

@app.post("/v1/browser/uploads",tags=["Uploads"],response_model=UploadInfo,
         responses={**docs.browser_responses("upload_file"),403:{"description":"Uploads are disabled by the host."},413:{"description":"The file exceeds the configured upload size limit."},507:{"description":"The session upload quota is full."}})
async def upload_file(file: UploadFile = File(...), uid: str=Depends(user)):
    """Stores a file in the session's ephemeral upload area so it can later be attached to a file input. Uploads are discarded when the session stops."""
    assert_active(uid)
    data=await file.read()
    if len(data)>UPLOAD_MAX:
        account(uid,413)
        raise HTTPException(413,"The file exceeds the configured upload size limit")
    try:
        r=await runner_raw("POST",f"/vm/{uid}/uploads",content=data,headers={
            "x-upload-name":file.filename or "upload",
            "x-upload-type":file.content_type or "application/octet-stream"})
    except HTTPException as e:
        account(uid,e.status_code)
        raise
    account(uid,r.status_code)
    return relay(r)

@app.get("/v1/browser/uploads",tags=["Uploads"],response_model=list[UploadInfo],
         responses=docs.browser_responses("list_uploads"))
async def list_uploads(uid: str=Depends(user)):
    """Lists the session's ephemeral uploads. Files are removed when the session stops."""
    return await user_rpc(uid,"GET","/uploads")

@app.get("/v1/browser/uploads/{upload_id}",tags=["Uploads"],
         response_class=Response,responses={**docs.browser_responses("upload_bytes"),200:{"content":{"application/octet-stream":{"schema":{"type":"string","format":"binary"}}},"description":"Stored bytes as a forced attachment"}})
async def upload_bytes(upload_id: str, uid: str=Depends(user)):
    """Streams a previously uploaded file back. The content type matches the value supplied on upload and it is always served as an attachment."""
    assert_active(uid)
    try:
        client=httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=CONTROL),
                                 trust_env=False,follow_redirects=False,timeout=httpx.Timeout(45,connect=3))
        result=await open_upload(client,f"http://runner/vm/{uid}/uploads/{upload_id}",public=True)
    except HTTPException as e:
        account(uid,e.status_code)
        raise
    account(uid,200)
    return result

@app.delete("/v1/browser/uploads/{upload_id}",tags=["Uploads"],response_model=docs.Deletion,
         responses=docs.browser_responses("delete_upload"))
async def delete_upload(upload_id: str, uid: str=Depends(user)):
    """Removes a single upload and frees its quota."""
    return await user_rpc(uid,"DELETE",f"/uploads/{upload_id}")

@app.delete("/v1/browser/uploads",tags=["Uploads"],response_model=UploadsCleared,
         responses=docs.browser_responses("clear_uploads"))
async def clear_uploads(uid: str=Depends(user)):
    """Removes every upload in the session and returns how many files were cleared."""
    return await user_rpc(uid,"DELETE","/uploads")

@app.post("/v1/browser/tabs/{tab_id}/upload",tags=["Uploads"],response_model=TabInfo,
         responses=docs.browser_responses("upload_to_tab"))
async def upload_to_tab(tab_id: uuid.UUID, body: Upload = Body(openapi_examples={"request": {"value": {"selector": "input[type=file]", "uploads": ["0a1b2c3d4e5f6071"]}}}), uid: str=Depends(user)):
    """Attaches previously uploaded files to one file input matched by a Playwright selector using set_input_files."""
    return await action(uid,"upload",tab_id,body)

@app.get("/v1/browser/tabs",tags=["Tabs"],response_model=TabsResponse,
         responses=docs.browser_responses("list_tabs"))
async def list_tabs(uid:str=Depends(user)):
    """Lists tabs, their IDs, the active tab and the viewport size in CSS pixels."""
    return await action(uid,"list")

@app.post("/v1/browser/tabs",tags=["Tabs"],response_model=TabInfo,
         responses=docs.browser_responses("new_tab"))
async def new_tab(body: NewTab = Body(openapi_examples={"request": {"value": {}}}),uid:str=Depends(user)):
    """Opens a blank tab with an empty JSON object or loads the supplied HTTP(S) URL. The tab may remain open if navigation fails."""
    return await action(uid,"new",body=body)

@app.post("/v1/browser/viewport",tags=["Browser"],
         response_model=Viewport, responses=docs.browser_responses("set_viewport"))
async def set_viewport(body: Viewport = Body(openapi_examples={"request": {"value": {"width": 1280, "height": 800}}}),uid:str=Depends(user)):
    """Resizes every tab in the current session. Previously captured coordinates may change."""
    return await action(uid,"viewport",body=body)

@app.delete("/v1/browser/tabs/{tab_id}",tags=["Tabs"],
         response_model=docs.TabClosed, responses=docs.browser_responses("close_tab"))
async def close_tab(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Closes a single tab. The browser stays running even if the last tab closes."""
    return await action(uid,"close",tab_id)

@app.post("/v1/browser/tabs/{tab_id}/activate",tags=["Tabs"],
         response_model=docs.TabActivated, responses=docs.browser_responses("activate_tab"))
async def activate_tab(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Brings a tab to the foreground. Subsequent tab operations still require a tab ID."""
    return await action(uid,"activate",tab_id)

@app.post("/v1/browser/tabs/{tab_id}/navigate",tags=["Navigation"],response_model=TabInfo,
         responses=docs.browser_responses("navigate"))
async def navigate(tab_id:uuid.UUID,body: Navigate = Body(openapi_examples={"request": {"value": {"url": "https://example.com/"}}}),uid:str=Depends(user)):
    """Loads an absolute HTTP(S) URL until DOMContentLoaded. A direct download can interrupt navigation. The downloads list records the attachment."""
    return await action(uid,"navigate",tab_id,body)

@app.get("/v1/browser/tabs/{tab_id}/snapshot",tags=["Observation"],response_model=SnapshotResponse,
         responses=docs.browser_responses("snapshot"))
async def snapshot(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Returns the URL, page title and accessibility tree. The truncated flag indicates that the tree exceeded the response limit."""
    return await action(uid,"snapshot",tab_id)

@app.get("/v1/browser/tabs/{tab_id}/screenshot",tags=["Observation"],
         response_class=Response,responses={**docs.browser_responses("screenshot"), 200:{"content":{"image/png":{"schema":{"type":"string","format":"binary"}}},"description":"PNG viewport"}})
async def screenshot(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Returns the visible viewport as a PNG. One image pixel corresponds to one CSS pixel."""
    return await action(uid,"screenshot",tab_id)

@app.post("/v1/browser/tabs/{tab_id}/click",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("click"))
async def click(tab_id:uuid.UUID,body: Click = Body(openapi_examples={"request": {"value": {"x": 180, "y": 120, "button": "left", "count": 1}}}),uid:str=Depends(user)):
    """Clicks a viewport position with the specified mouse button. A count of 2 sends a double click."""
    return await action(uid,"click",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/hover",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("hover"))
async def hover(tab_id:uuid.UUID,body: Point = Body(openapi_examples={"request": {"value": {"x": 160, "y": 92}}}),uid:str=Depends(user)):
    """Moves the pointer to a viewport position without clicking."""
    return await action(uid,"hover",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/drag",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("drag"))
async def drag(tab_id:uuid.UUID,body: Drag = Body(openapi_examples={"request": {"value": {"start": {"x": 120, "y": 144}, "end": {"x": 240, "y": 144}}}}),uid:str=Depends(user)):
    """Drags with the left mouse button between two positions in the current viewport."""
    return await action(uid,"drag",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/type",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("type_text"))
async def type_text(tab_id:uuid.UUID,body: TypeText = Body(openapi_examples={"request": {"value": {"text": "quarterly reports"}}}),uid:str=Depends(user)):
    """Inserts literal text at the current selection in the focused field."""
    return await action(uid,"type",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/key",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("key"))
async def key(tab_id:uuid.UUID,body: Key = Body(openapi_examples={"request": {"value": {"key": "Enter"}}}),uid:str=Depends(user)):
    """Sends a Playwright key or chord to the focused element, for example Enter, Tab or Control+a."""
    return await action(uid,"key",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/scroll",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("scroll"))
async def scroll(tab_id:uuid.UUID,body: Scroll = Body(openapi_examples={"request": {"value": {"dx": 0, "dy": 500}}}),uid:str=Depends(user)):
    """Scrolls by the requested pixel deltas. Positive dy scrolls down and positive dx scrolls right."""
    return await action(uid,"scroll",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/selector-click",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("selector_click"))
async def selector_click(tab_id:uuid.UUID,body: SelectorClick = Body(openapi_examples={"request": {"value": {"selector": "button#export"}}}),uid:str=Depends(user)):
    """Clicks the single element matched by a Playwright selector."""
    return await action(uid,"selector-click",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/fill",tags=["Input"],
         response_model=docs.ActionResult, responses=docs.browser_responses("fill"))
async def fill(tab_id:uuid.UUID,body: Fill = Body(openapi_examples={"request": {"value": {"selector": "input[name=q]", "text": "quarterly reports"}}}),uid:str=Depends(user)):
    """Replaces the contents of the matched field. An empty string clears it."""
    return await action(uid,"fill",tab_id,body)

@app.post("/v1/browser/tabs/{tab_id}/back",tags=["Navigation"],
         response_model=TabInfo, responses=docs.browser_responses("back"))
async def back(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Goes back one entry in this tab's navigation history."""
    return await action(uid,"back",tab_id)

@app.post("/v1/browser/tabs/{tab_id}/forward",tags=["Navigation"],
         response_model=TabInfo, responses=docs.browser_responses("forward"))
async def forward(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Goes forward one entry in this tab's navigation history."""
    return await action(uid,"forward",tab_id)

@app.post("/v1/browser/tabs/{tab_id}/reload",tags=["Navigation"],
         response_model=TabInfo, responses=docs.browser_responses("reload"))
async def reload(tab_id:uuid.UUID,uid:str=Depends(user)):
    """Reloads the current page. Unsaved changes may be lost."""
    return await action(uid,"reload",tab_id)

def ui_page(name):
    return FileResponse(Path(__file__).with_name("ui") / name, headers={
        "Cache-Control":"no-store","X-Frame-Options":"DENY","Referrer-Policy":"no-referrer",
        "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})

@app.get("/",include_in_schema=False)
async def home():
    return RedirectResponse("/admin")

@app.get("/viewer",include_in_schema=False)
async def viewer():
    return ui_page("viewer.html")

@app.get("/admin",include_in_schema=False)
async def admin_ui():
    return ui_page("admin.html")

@app.get("/ui/{name}",include_in_schema=False)
async def ui_asset(name:str):
    if name not in ("style.css","common.js","admin.js","viewer.js","firebrowse-logo.png",
                    "firebrowse-mark.svg","firebrowse-wordmark.svg","firebrowse-wordmark-light.svg","firebrowse-wordmark-dark.svg"):
        raise HTTPException(404,"Not found")
    return FileResponse(Path(__file__).with_name("ui") / name,headers={
        "Cache-Control":"no-cache","X-Content-Type-Options":"nosniff"})

# A separate schema for agents avoids offering administrative tools to their runtime.
for route in app.routes:
    if isinstance(route, APIRoute) and route.path.startswith("/v1/"):
        prefix = "admin" if route.path.startswith("/v1/admin/") else "browser"
        route.operation_id = f"{prefix}_{route.name}".replace("admin_admin_", "admin_").replace("browser_browser_", "browser_")

@app.get("/openapi-agent.json",include_in_schema=False)
async def agent_schema():
    schema=docs.agent_only(app.openapi())
    return JSONResponse(schema,headers={"Cache-Control":"no-store"})

@app.get("/docs",include_in_schema=False)
async def local_docs():
    response=get_swagger_ui_html(openapi_url="/openapi.json",title="FireBrowse API",
        swagger_js_url="/assets/swagger-ui-bundle.js",
        swagger_css_url="/assets/swagger-ui.css",
        swagger_favicon_url="/ui/firebrowse-mark.svg",
        swagger_ui_parameters={"persistAuthorization":False,"validatorUrl":None})
    response.headers["Cache-Control"]="no-store"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["Content-Security-Policy"]="default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
    return response

@app.get("/assets/{name}",include_in_schema=False)
async def docs_asset(name:str):
    if name not in ("swagger-ui-bundle.js","swagger-ui.css","favicon-32x32.png"):
        raise HTTPException(404,"Not found")
    asset=Path(__file__).with_name("assets")/name
    if not asset.is_file():
        raise HTTPException(503,"Swagger UI assets not installed; use /openapi.json")
    return FileResponse(asset,headers={"X-Content-Type-Options":"nosniff","Cache-Control":"public,max-age=3600"})


def main(argv=None):
    """Command-line entry point: --version prints the version, otherwise run the API."""
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(prog="firebrowse", description="FireBrowse browser API.")
    parser.add_argument("-v", "--version", action="version", version="firebrowse " + __version__)
    parser.add_argument("--host", default=os.getenv("FB_BIND_ADDRESS", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("FB_API_PORT", "8000")))
    args = parser.parse_args(argv)
    uvicorn.run("api:app", host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
