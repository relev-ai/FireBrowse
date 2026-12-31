"""Private guest-only browser API. This code runs exclusively inside the microVM."""
import asyncio
import hmac
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends, Header, HTTPException, Request, Response
from playwright.async_api import async_playwright, Error as PlaywrightError
from models import Navigate, NewTab, Click, Drag, Point, TypeText, Key, Scroll, SelectorClick, Fill, Viewport, DownloadPolicy, Upload, UploadPolicy
from downloads import Downloads
from uploads import Uploads

token = os.environ.get("GUEST_TOKEN", "")
lock = asyncio.Lock()
context = browser = None
tabs = {}
active = None
viewport = {"width": 1280, "height": 800}
downloads=Downloads(DownloadPolicy(
    enabled=os.getenv("GUEST_DOWNLOADS","1")=="1",
    max_file_mib=int(os.getenv("GUEST_DL_FILE","32")),
    quota_mib=int(os.getenv("GUEST_DL_QUOTA","96")),
    retention_seconds=int(os.getenv("GUEST_DL_TTL","900"))))
uploads=Uploads(UploadPolicy(
    enabled=os.getenv("GUEST_UPLOADS","1")=="1",
    max_file_mib=int(os.getenv("GUEST_UP_FILE","32")),
    quota_mib=int(os.getenv("GUEST_UP_QUOTA","96"))))
MAX_TABS = int(os.getenv("GUEST_MAX_TABS", "12"))
if not 1 <= MAX_TABS <= 32:
    raise RuntimeError("Invalid guest tab limit")

def authorize(authorization: str = Header(default="")):
    if not token or not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid guest token")

def track(page):
    global active
    for tid, existing in tabs.items():
        if page is existing:
            return tid
    tid = str(uuid.uuid4())
    tabs[tid] = page
    if len(tabs) > MAX_TABS:
        tabs.pop(tid, None)
        asyncio.create_task(page.close())
        return tid
    active = tid
    def closed():
        global active
        tabs.pop(tid, None)
        if active == tid:
            active = next(iter(tabs), None)
    page.on("close", closed)
    page.on("download", downloads.track)
    return tid

@asynccontextmanager
async def lifespan(app):
    global context, browser
    if os.getuid() == 0:
        raise RuntimeError("Browser guest must not run as root")
    if len(token) < 40:
        raise RuntimeError("Missing VM token")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, chromium_sandbox=True,
                                           downloads_path="/downloads" if downloads.policy.enabled else None)
        context = await browser.new_context(viewport=viewport, accept_downloads=downloads.policy.enabled,
                                            service_workers="block", device_scale_factor=1)
        context.set_default_timeout(12000)
        context.set_default_navigation_timeout(25000)
        context.on("page", track)
        track(await context.new_page())
        downloads.start()
        try:
            yield
        finally:
            await downloads.close()
            await browser.close()

app = FastAPI(lifespan=lifespan, dependencies=[Depends(authorize)],
              docs_url=None, redoc_url=None, openapi_url=None)

@app.exception_handler(PlaywrightError)
async def playwright_error(request, exc):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": "Browser operation failed or timed out"}, status_code=422)

def get_tab(tab_id):
    p = tabs.get(str(tab_id))
    if not p or p.is_closed():
        raise HTTPException(404, "Tab not found")
    return p

async def info(tid, p):
    try:
        title = await asyncio.wait_for(p.title(), 3)
    except Exception:
        title = ""
    return {"id": tid, "url": p.url, "title": title[:500], "active": tid == active}

@app.get("/health")
async def health():
    return {"ok": bool(browser and browser.is_connected())}

@app.get("/tabs")
async def list_tabs():
    async with lock:
        result = []
        for tid, p in list(tabs.items()):
            if not p.is_closed():
                result.append(await info(tid, p))
        return {"tabs": result, "active_tab_id": active, "viewport": viewport}

@app.post("/tabs")
async def new_tab(body: NewTab):
    async with lock:
        if len(tabs) >= MAX_TABS:
            raise HTTPException(409, "Tab limit reached")
        p = await context.new_page()
        tid = track(p)
        if body.url:
            try:
                await p.goto(str(body.url), wait_until="domcontentloaded")
            except PlaywrightError as exc:
                # Direct attachment navigations can abort the navigation while starting a download.
                return {**await info(tid, p), "navigation_ok": False,
                        "download_started": "download is starting" in str(exc).lower()}
        return await info(tid, p)

@app.delete("/tabs/{tab_id}")
async def close_tab(tab_id: uuid.UUID):
    async with lock:
        await get_tab(tab_id).close()
        return {"closed": True}

@app.post("/tabs/{tab_id}/activate")
async def activate(tab_id: uuid.UUID):
    global active
    async with lock:
        await get_tab(tab_id).bring_to_front()
        active = str(tab_id)
        return {"active_tab_id": active}

@app.post("/viewport")
async def set_viewport(body: Viewport):
    global viewport
    async with lock:
        viewport = body.model_dump()
        for p in list(tabs.values()):
            if not p.is_closed():
                await p.set_viewport_size(viewport)
        return viewport

@app.post("/tabs/{tab_id}/navigate")
async def navigate(tab_id: uuid.UUID, body: Navigate):
    async with lock:
        p = get_tab(tab_id)
        try:
            response = await p.goto(str(body.url), wait_until="domcontentloaded")
        except PlaywrightError as exc:
            if "download is starting" in str(exc).lower():
                return {**await info(str(tab_id), p), "navigation_ok": False, "download_started": True}
            raise
        return {**await info(str(tab_id), p), "http_status": response.status if response else None}

@app.get("/tabs/{tab_id}/snapshot")
async def snapshot(tab_id: uuid.UUID):
    async with lock:
        p = get_tab(tab_id)
        aria = await p.locator("body").aria_snapshot(timeout=10000)
        return {**await info(str(tab_id), p), "aria": aria[:100000], "truncated": len(aria)>100000}

@app.get("/tabs/{tab_id}/screenshot")
async def screenshot(tab_id: uuid.UUID):
    async with lock:
        png = await get_tab(tab_id).screenshot(type="png", timeout=12000)
        return Response(png, media_type="image/png")

def coords(p, x, y):
    size = p.viewport_size or viewport
    if x >= size["width"] or y >= size["height"]:
        raise HTTPException(422, "Coordinates outside viewport")

@app.post("/tabs/{tab_id}/click")
async def click(tab_id: uuid.UUID, body: Click):
    async with lock:
        p = get_tab(tab_id); coords(p, body.x, body.y)
        await p.mouse.click(body.x, body.y, button=body.button, click_count=body.count)
        return {"ok": True}

@app.post("/tabs/{tab_id}/hover")
async def hover(tab_id: uuid.UUID, body: Point):
    async with lock:
        p = get_tab(tab_id); coords(p, body.x, body.y)
        await p.mouse.move(body.x, body.y)
        return {"ok": True}

@app.post("/tabs/{tab_id}/drag")
async def drag(tab_id: uuid.UUID, body: Drag):
    async with lock:
        p = get_tab(tab_id)
        for point in (body.start, body.end):
            coords(p, point.x, point.y)
        await p.mouse.move(body.start.x, body.start.y)
        await p.mouse.down()
        try:
            await p.mouse.move(body.end.x, body.end.y, steps=12)
        finally:
            await p.mouse.up()
        return {"ok": True}

@app.post("/tabs/{tab_id}/type")
async def type_text(tab_id: uuid.UUID, body: TypeText):
    async with lock:
        await get_tab(tab_id).keyboard.insert_text(body.text)
        return {"ok": True}

@app.post("/tabs/{tab_id}/key")
async def key(tab_id: uuid.UUID, body: Key):
    async with lock:
        await get_tab(tab_id).keyboard.press(body.key)
        return {"ok": True}

@app.post("/tabs/{tab_id}/scroll")
async def scroll(tab_id: uuid.UUID, body: Scroll):
    async with lock:
        await get_tab(tab_id).mouse.wheel(body.dx, body.dy)
        return {"ok": True}

@app.post("/tabs/{tab_id}/selector-click")
async def selector_click(tab_id: uuid.UUID, body: SelectorClick):
    async with lock:
        await get_tab(tab_id).locator(body.selector).click()
        return {"ok": True}

@app.post("/tabs/{tab_id}/fill")
async def fill(tab_id: uuid.UUID, body: Fill):
    async with lock:
        await get_tab(tab_id).locator(body.selector).fill(body.text)
        return {"ok": True}

@app.post("/tabs/{tab_id}/upload")
async def upload(tab_id: uuid.UUID, body: Upload):
    async with lock:
        files = []
        for upload_id in body.uploads:
            files.append(await uploads.file_input(upload_id))
        p = get_tab(tab_id)
        await p.locator(body.selector).set_input_files(files)
        return await info(str(tab_id), p)

async def history(tab_id, method):
    async with lock:
        p = get_tab(tab_id)
        await getattr(p, method)(wait_until="domcontentloaded")
        return await info(str(tab_id), p)

@app.post("/tabs/{tab_id}/back")
async def back(tab_id: uuid.UUID): return await history(tab_id, "go_back")
@app.post("/tabs/{tab_id}/forward")
async def forward(tab_id: uuid.UUID): return await history(tab_id, "go_forward")
@app.post("/tabs/{tab_id}/reload")
async def reload(tab_id: uuid.UUID): return await history(tab_id, "reload")


@app.get("/downloads")
async def list_downloads():
    return downloads.listing()

@app.get("/downloads/{download_id}")
async def download_info(download_id: uuid.UUID):
    return downloads.public(downloads.get(download_id))

@app.get("/downloads/{download_id}/file")
async def download_file(download_id: uuid.UUID):
    return downloads.file(download_id)

@app.delete("/downloads/{download_id}")
async def delete_download(download_id: uuid.UUID):
    downloads.get(download_id)
    if not await downloads.remove(str(download_id)):
        raise HTTPException(404,"Download not found")
    return {"deleted":True}

@app.post("/uploads")
async def upload_add(request: Request):
    data = await request.body()
    name = request.headers.get("x-upload-name", "upload")
    mime = request.headers.get("x-upload-type", "application/octet-stream")
    return uploads.add(name, mime, data)

@app.get("/uploads")
async def uploads_list():
    return uploads.listing()

@app.get("/uploads/{upload_id}")
async def upload_file(upload_id: str):
    return uploads.file(upload_id)

@app.delete("/uploads/{upload_id}")
async def upload_delete(upload_id: str):
    if not uploads.remove(upload_id):
        raise HTTPException(404, "Upload not found")
    return Response(status_code=204)

@app.delete("/uploads")
async def uploads_clear():
    return {"cleared": uploads.clear()}
