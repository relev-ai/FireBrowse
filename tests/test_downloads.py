import asyncio
import tempfile
import time
import unittest
import uuid
from pathlib import Path
import sys

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"guest")]
from models import UserConfig, DownloadPolicy
from downloads import Downloads, safe_name
from download_transport import open_download

class FakeDownload:
    def __init__(self,path,name="report.xlsx",hold=None):
        self.p=path; self.suggested_filename=name; self.hold=hold
        self.cancelled=False; self.deleted=False
    async def path(self):
        if self.hold:
            await self.hold.wait()
        return self.p
    async def cancel(self):
        self.cancelled=True
    async def delete(self):
        self.deleted=True
        self.p.unlink(missing_ok=True)

class RegistryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.registry=Downloads(DownloadPolicy(max_file_mib=1,quota_mib=2,retention_seconds=60),self.root)
    async def asyncTearDown(self):
        await self.registry.close()
        self.temp.cleanup()
    async def register(self,name="report.xlsx",size=5,hold=None):
        p=self.root/str(uuid.uuid4());p.write_bytes(b"a"*size)
        d=FakeDownload(p,name,hold)
        self.registry.track(d)
        did=next(reversed(self.registry.records))
        await asyncio.sleep(0)
        if not hold:
            await self.registry.tasks[did]
        return did,d
    async def test_ready_file_expiry_and_delete(self):
        did,d=await self.register("../../report.xlsx\r\n")
        item=self.registry.public(self.registry.get(did))
        self.assertEqual(item["status"],"ready")
        self.assertEqual(item["size_bytes"],5)
        self.assertNotIn("/",item["filename"])
        self.assertNotIn("\r",item["filename"])
        self.assertNotIn("_path",item)
        response=self.registry.file(did)
        body=b"".join([part async for part in response.body_iterator])
        self.assertEqual(body,b"aaaaa")
        self.assertEqual(response.headers["content-length"],"5")
        self.registry.records[did]["expires_at"]=time.time()-1
        self.assertEqual(self.registry.listing()["downloads"],[])
        with self.assertRaises(HTTPException) as ctx: self.registry.file(did)
        self.assertEqual(ctx.exception.status_code,404)
        await self.registry.remove(did)
        self.assertFalse(d.p.exists())
    async def test_oversize_never_served(self):
        did,d=await self.register(size=1048577)
        self.assertEqual(self.registry.get(did)["status"],"failed")
        self.assertTrue(d.deleted)
        with self.assertRaises(HTTPException) as ctx: self.registry.file(did)
        self.assertEqual(ctx.exception.status_code,409)
    async def test_pending_cancel(self):
        did,d=await self.register(hold=asyncio.Event())
        self.assertEqual(self.registry.get(did)["status"],"pending")
        await self.registry.remove(did)
        self.assertTrue(d.cancelled and d.deleted)
        self.assertNotIn(did,self.registry.records)
    async def test_disabled(self):
        reg=Downloads(DownloadPolicy(enabled=False),self.root)
        d=FakeDownload(self.root/"x")
        d.p.write_bytes(b"hello")
        reg.track(d)
        await asyncio.gather(*reg.disposals)
        self.assertFalse(d.p.exists())
        self.assertEqual(reg.listing()["quota_bytes"],0)
        with self.assertRaises(HTTPException) as ctx: reg.get(uuid.uuid4())
        self.assertEqual(ctx.exception.status_code,403)
        await reg.close()
    async def test_symlink_rejected(self):
        p=self.root/"real";p.write_bytes(b"secret")
        link=self.root/"link";link.symlink_to(p)
        d=FakeDownload(link);self.registry.track(d)
        did=next(reversed(self.registry.records))
        await self.registry.tasks[did]
        self.assertEqual(self.registry.get(did)["status"],"failed")
        self.assertTrue(p.exists())
    def test_policy_defaults_and_validation(self):
        self.assertTrue(UserConfig.model_validate({}).download_policy.enabled)
        with self.assertRaises(ValueError): DownloadPolicy(max_file_mib=3,quota_mib=2)
        with self.assertRaises(ValueError): DownloadPolicy(quota_mib=257)
        self.assertEqual(safe_name("..."),"download")

class ChunkStream(httpx.AsyncByteStream):
    def __init__(self,body):self.body=body;self.closed=False
    async def __aiter__(self):
        for i in range(0,len(self.body),2): yield self.body[i:i+2]
    async def aclose(self): self.closed=True

class StreamTests(unittest.TestCase):
    def run_relay(self,headers,body=b"abcdefgh",status=200,max_bytes=100):
        stream=ChunkStream(body)
        app=FastAPI(); closed=[]
        def upstream(request):
            self.assertEqual(request.headers["accept-encoding"],"identity")
            return httpx.Response(status,headers=headers,stream=stream)
        @app.get("/file")
        async def file():
            client=httpx.AsyncClient(transport=httpx.MockTransport(upstream),follow_redirects=False)
            return await open_download(client,"http://internal/file",public=True,
                max_bytes=max_bytes,on_close=lambda:closed.append(True))
        with TestClient(app) as c:
            response=c.get("/file")
        self.assertEqual(closed,[True])
        self.assertTrue(stream.closed)
        return response
    def test_binary_and_attachment(self):
        r=self.run_relay({"content-type":"application/octet-stream","content-length":"8",
                          "x-download-name":"..%2Fplan%0D%0A.csv","set-cookie":"bad=1"})
        self.assertEqual(r.content,b"abcdefgh")
        self.assertEqual(r.headers["content-type"],"application/octet-stream")
        self.assertTrue(r.headers["content-disposition"].startswith("attachment;"))
        self.assertNotIn("%0D",r.headers["content-disposition"])
        self.assertNotIn("set-cookie",r.headers)
    def test_zero_byte(self):
        r=self.run_relay({"content-type":"application/octet-stream","content-length":"0"},body=b"")
        self.assertEqual(r.content,b"")
    def test_invalid_length_and_encoding(self):
        for headers in (
            {"content-type":"application/octet-stream","content-length":"101"},
            {"content-type":"application/octet-stream"},
            {"content-type":"application/octet-stream","content-length":"8","content-encoding":"gzip"},
            {"content-type":"text/html","content-length":"8"}):
            self.assertEqual(self.run_relay(headers).status_code,502)
    def test_upstream_errors_no_redirect(self):
        self.assertEqual(self.run_relay({},status=404).status_code,404)
        self.assertEqual(self.run_relay({"location":"http://other/file"},status=302).status_code,502)

if __name__=="__main__": unittest.main()
