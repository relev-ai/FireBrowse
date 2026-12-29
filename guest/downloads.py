"""Ephemeral download registry in the guest. The /downloads tmpfs is the hard disk quota."""
import asyncio
import contextlib
import os
import re
import stat
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse


MIB = 1024 * 1024
MAX_RECORDS = 100
PENDING_TIMEOUT = 300

def safe_name(name):
    # Suggested names are untrusted metadata, never used as storage paths.
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]', '_', str(name))
    name = name.encode("utf-8","replace").decode("utf-8").strip(" .")[:180]
    return name or "download"

class FileStream(StreamingResponse):
    def __init__(self,*args,file,**kwargs):
        self.file=file
        super().__init__(*args,**kwargs)
    async def __call__(self,scope,receive,send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            self.file.close()

class Downloads:
    def __init__(self, policy, directory=Path("/downloads")):
        self.policy = policy
        self.directory = Path(directory)
        self.records = {}
        self.tasks = {}
        self.disposals = set()
        self.sweeper = None
        self.overload_task = None

    def track(self, download):
        if len(self.disposals)>=MAX_RECORDS:
            # Bound outstanding cancellation tasks during a malicious download flood.
            # Closing the browser context is a fail-closed last resort.
            if self.overload_task is None:
                self.overload_task=asyncio.create_task(download.page.context.close())
            return
        if not self.policy.enabled:
            self.discard_untracked(download)
            return
        if len(self.records) >= MAX_RECORDS:
            self.discard_untracked(download)
            return
        did = str(uuid.uuid4())
        self.records[did] = {
            "id": did, "filename": safe_name(download.suggested_filename),
            "status": "pending", "created_at": time.time(),
            "size_bytes": None, "expires_at": None, "error": None,
            "_download": download, "_path": None,
        }
        task = asyncio.create_task(self.finish(did))
        self.tasks[did] = task
        task.add_done_callback(lambda _t: self.tasks.pop(did, None))

    def discard_untracked(self, download):
        # The tmpfs quota stays enforced even under an event flood.
        async def dispose():
            await self.remove_artifact(download)
        task = asyncio.create_task(dispose())
        self.disposals.add(task)
        task.add_done_callback(self.disposals.discard)

    async def remove_artifact(self, download):
        with contextlib.suppress(Exception):
            await asyncio.wait_for(download.cancel(), 10)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(download.delete(), 10)

    async def finish(self, did):
        item = self.records.get(did)
        if not item:
            return
        download = item["_download"]
        try:
            path = Path(await asyncio.wait_for(download.path(), PENDING_TIMEOUT))
            # Only Playwright's own artifact under the dedicated filesystem is eligible.
            if path.parent.resolve() != self.directory.resolve():
                raise ValueError("Unexpected download location")
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("Unexpected download type")
            if st.st_size > self.policy.max_file_mib * MIB:
                raise ValueError("File exceeds the configured size limit")
            item.update(status="ready", size_bytes=st.st_size, _path=path,
                        expires_at=time.time()+self.policy.retention_seconds)
            return
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            error = "Download timed out"
        except ValueError as exc:
            error = str(exc)
        except Exception:
            error = "Download failed or storage quota was reached"
        item.update(status="failed", error=error, expires_at=time.time()+self.policy.retention_seconds)
        await self.remove_artifact(download)

    async def remove(self, did):
        item = self.records.pop(did, None)
        if not item:
            return False
        task = self.tasks.get(did)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if item["_path"]:
            with contextlib.suppress(OSError):
                item["_path"].unlink()
        await self.remove_artifact(item["_download"])
        return True

    async def sweep(self):
        while True:
            await asyncio.sleep(3)
            now=time.time()
            for did, item in list(self.records.items()):
                if item["expires_at"] and item["expires_at"] <= now:
                    await self.remove(did)

    def start(self):
        self.sweeper = asyncio.create_task(self.sweep())

    async def close(self):
        if self.sweeper:
            self.sweeper.cancel()
        if self.overload_task:
            self.overload_task.cancel()
        for task in list(self.tasks.values())+list(self.disposals):
            task.cancel()
        await asyncio.gather(*([self.sweeper] if self.sweeper else []),
                             *list(self.tasks.values()), *list(self.disposals),
                             *([self.overload_task] if self.overload_task else []), return_exceptions=True)
        self.records.clear()

    def public(self, item):
        return {k:v for k,v in item.items() if not k.startswith("_")}

    def get(self, did):
        if not self.policy.enabled:
            raise HTTPException(403, "Downloads disabled by user policy")
        item=self.records.get(str(did))
        if not item or (item["expires_at"] and time.time() >= item["expires_at"]):
            raise HTTPException(404, "Download not found or expired")
        return item

    def listing(self):
        used=0
        if self.policy.enabled:
            fs=os.statvfs(self.directory)
            used=(fs.f_blocks-fs.f_bfree)*fs.f_frsize
        now=time.time()
        return {"policy": self.policy.model_dump(mode="json"), "used_bytes": used,
                "quota_bytes": self.policy.quota_mib*MIB if self.policy.enabled else 0,
                "downloads":[self.public(i) for i in reversed(list(self.records.values()))
                             if not i["expires_at"] or i["expires_at"]>now]}

    def file(self, did):
        item=self.get(did)
        if item["status"] != "ready":
            raise HTTPException(409, "Download is not ready")
        try:
            fd=os.open(item["_path"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            f=os.fdopen(fd,"rb")
        except OSError:
            raise HTTPException(404, "Download file unavailable")
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size!=item["size_bytes"] or st.st_size>self.policy.max_file_mib*MIB:
            f.close()
            raise HTTPException(409, "Download file changed")
        def chunks():
            try:
                remaining=st.st_size
                while remaining:
                    data=f.read(min(65536,remaining))
                    if not data:
                        raise IOError("Download file truncated")
                    remaining-=len(data)
                    yield data
            finally:
                f.close()
        return FileStream(chunks(), file=f, media_type="application/octet-stream",
            headers={"Content-Length":str(st.st_size),"X-Download-Name":quote(item["filename"],safe=""),
                     "Cache-Control":"no-store"})
