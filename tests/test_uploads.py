import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"src"),str(ROOT/"guest")]
import api
from models import UploadPolicy
from uploads import Uploads

ADMIN_SECRET="random-admin-ABC_1234567890-long-secret-98"
ADMIN_HEADER={"Authorization":"Bearer "+ADMIN_SECRET}

class UploadApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.seen={}
        self.patches=[patch.object(api,"DB",Path(self.temp.name)/"test.sqlite"),
                      patch.object(api,"ADMIN",ADMIN_SECRET),
                      patch.object(api,"rpc",self._rpc),
                      patch.object(api,"runner_raw",self._raw),
                      patch.object(api,"lifecycle",__import__("asyncio").Lock())]
        for p in self.patches: p.start()
        self.client=TestClient(api.app); self.client.__enter__()
        self.addCleanup(self.client.__exit__,None,None,None)
        self.addCleanup(self.temp.cleanup)
        self.uid,self.headers=self.create("upload")
    def create(self,name):
        r=self.client.post("/v1/admin/users",headers=ADMIN_HEADER,json={"name":name})
        self.assertEqual(r.status_code,201,r.text)
        d=r.json(); return d["id"],{"Authorization":"Bearer "+d["token"]}
    async def _rpc(self,method,path,body=None):
        self.seen["method"]=method; self.seen["path"]=path; self.seen["body"]=body
        return httpx.Response(200,json={"id":str(uuid.uuid4()),"url":"about:blank","title":"","active":True})
    async def _raw(self,method,path,*,content,headers=None):
        self.seen["raw"]={"method":method,"path":path,"content":content,"headers":headers}
        return httpx.Response(200,json={"id":"0a1b2c3d4e5f6071","name":"note.txt","mime":"text/plain","size":len(content)})
    def test_post_upload_forwards_name_type_bytes_and_returns_descriptor(self):
        r=self.client.post("/v1/browser/uploads",headers=self.headers,
                           files={"file":("note.txt",b"hello","text/plain")})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json(),{"id":"0a1b2c3d4e5f6071","name":"note.txt","mime":"text/plain","size":5})
        raw=self.seen["raw"]
        self.assertEqual(raw["method"],"POST")
        self.assertEqual(raw["path"],f"/vm/{self.uid}/uploads")
        self.assertEqual(raw["content"],b"hello")
        self.assertEqual(raw["headers"]["x-upload-name"],"note.txt")
        self.assertEqual(raw["headers"]["x-upload-type"],"text/plain")
    def test_tab_upload_builds_action_envelope(self):
        tab=str(uuid.uuid4())
        r=self.client.post(f"/v1/browser/tabs/{tab}/upload",headers=self.headers,
                           json={"selector":"input[type=file]","uploads":["0a1b2c3d4e5f6071"]})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.seen["path"],f"/vm/{self.uid}/call")
        self.assertEqual(self.seen["body"],{"operation":"upload","tab_id":tab,
                           "data":{"selector":"input[type=file]","uploads":["0a1b2c3d4e5f6071"]}})
    def test_upload_over_size_cap_is_rejected(self):
        with patch.object(api,"UPLOAD_MAX",8):
            r=self.client.post("/v1/browser/uploads",headers=self.headers,
                               files={"file":("x.bin",b"0"*40,"application/octet-stream")})
        self.assertEqual(r.status_code,413,r.text)

class GuestUploadPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
    def test_add_list_and_read(self):
        up=Uploads(UploadPolicy(max_file_mib=1,quota_mib=2),self.root)
        d=up.add("note.txt","text/plain",b"hello")
        self.assertEqual(len(d["id"]),16)
        self.assertEqual(d["name"],"note.txt")
        self.assertEqual(d["mime"],"text/plain")
        self.assertEqual(d["size"],5)
        listing=up.listing()
        self.assertEqual(len(listing),1)
        self.assertIn("created",listing[0])
        resp=up.file(d["id"])
        self.assertEqual(resp.body,b"hello")
        self.assertEqual(resp.media_type,"text/plain")
    def test_oversize_rejected(self):
        up=Uploads(UploadPolicy(max_file_mib=1,quota_mib=2),self.root)
        with self.assertRaises(HTTPException) as ctx:
            up.add("big","application/octet-stream",b"x"*(1024*1024+1))
        self.assertEqual(ctx.exception.status_code,413)
    def test_quota_rejected(self):
        up=Uploads(UploadPolicy(max_file_mib=1,quota_mib=1),self.root)
        up.add("a","application/octet-stream",b"x"*1048576)
        with self.assertRaises(HTTPException) as ctx:
            up.add("b","text/plain",b"x")
        self.assertEqual(ctx.exception.status_code,507)
    def test_disabled_rejected(self):
        up=Uploads(UploadPolicy(enabled=False),self.root)
        with self.assertRaises(HTTPException) as ctx:
            up.add("a","text/plain",b"x")
        self.assertEqual(ctx.exception.status_code,403)
    def test_missing_upload_is_404(self):
        up=Uploads(UploadPolicy(),self.root)
        with self.assertRaises(HTTPException) as ctx:
            up.file("deadbeef")
        self.assertEqual(ctx.exception.status_code,404)

if __name__=="__main__": unittest.main()
