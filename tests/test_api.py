import sys
import tempfile
import uuid
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
import api
import runner

class MockRunner:
    def __init__(self): self.browsers={}; self.last_user=None; self.configs={}; self.fail_stop=False
    async def __call__(self,method,path,body=None):
        def resp(status, data):
            return httpx.Response(status,json=data)
        if path=="/health": return resp(200,{"ok":True})
        if path=="/settings": return resp(200,{"default_config":runner.default_config().model_dump(mode="json")})
        if path=="/validate-config": return resp(200,{"config":body["config"] or runner.default_config().model_dump(mode="json")})
        if path=="/stats": return resp(200,{"active":len(self.browsers),"browsers":[]})
        uid=path.split("/")[2]; self.last_user=uid
        if path.endswith("/preview"):
            return httpx.Response(200,content=b"PNG",headers={"content-type":"image/png"})
        if path.endswith("/call"):
            if uid not in self.browsers: return resp(409,{"detail":"missing"})
            if body["operation"]=="screenshot":
                return httpx.Response(200,content=b"\x89PNG\r\n\x1a\n",headers={"content-type":"image/png"})
            return resp(200,{"owner":uid,"operation":body["operation"]})
        if method=="POST":
            self.configs[uid]=body["config"]
            self.browsers[uid]={"id":str(uuid.uuid4()),"status":"running"}
            return resp(200,self.browsers[uid])
        if method=="DELETE":
            if self.fail_stop: return resp(503,{"detail":"unavailable"})
            self.browsers.pop(uid,None); return resp(200,{"status":"stopped"})
        return resp(200,self.browsers.get(uid,{"status":"stopped"}))

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.mock=MockRunner()
        self.secret="random-admin-ABC_1234567890-long-secret-98"
        self.admin={"Authorization":"Bearer "+self.secret}
        self.patches=[patch.object(api,"DB",Path(self.temp.name)/"test.sqlite"),patch.object(api,"ADMIN",self.secret),
                      patch.object(api,"rpc",self.mock),patch.object(api,"lifecycle",__import__("asyncio").Lock())]
        for p in self.patches: p.start()
        self.client=TestClient(api.app); self.client.__enter__()
    def tearDown(self):
        self.client.__exit__(None,None,None)
        for p in reversed(self.patches): p.stop()
        self.temp.cleanup()
    def create(self,name):
        r=self.client.post("/v1/admin/users",headers=self.admin,json={"name":name})
        self.assertEqual(r.status_code,201,r.text)
        data=r.json(); return data["id"],{"Authorization":"Bearer "+data["token"]}
    def test_auth_and_no_hash_leak(self):
        self.assertEqual(self.client.get("/v1/admin/users").status_code,401)
        a,h=self.create("agent")
        self.assertEqual(self.client.get("/v1/admin/users",headers=h).status_code,403)
        self.assertEqual(self.client.post("/v1/browser",headers=self.admin).status_code,401)
        listed=self.client.get("/v1/admin/users",headers=self.admin).json()
        self.assertNotIn("token",listed["users"][0]); self.assertNotIn("token_hash",listed["users"][0])
        self.assertEqual(listed["users"][0]["id"],a)
        with api.db() as c:
            self.assertNotEqual(c.execute("select token_hash from users").fetchone()[0],h["Authorization"].split()[1])
    def test_isolation_and_actions(self):
        a,ha=self.create("a"); b,hb=self.create("b")
        self.assertEqual(self.client.post("/v1/browser",headers=ha).status_code,200)
        self.assertEqual(self.client.get("/v1/browser",headers=hb).json()["status"],"stopped")
        self.client.post("/v1/browser",headers=hb)
        tab=str(uuid.uuid4())
        path=f"/v1/browser/tabs/{tab}/navigate"
        self.assertEqual(self.client.post(path,headers=hb,json={"url":"https://example.com","user_id":a}).status_code,422)
        self.assertEqual(self.client.post(path,headers=hb,json={"url":"https://example.com"}).json()["owner"],b)
        self.assertEqual(self.mock.last_user,b)
        self.assertEqual(self.client.post(path,headers=ha,json={"url":"file:///etc/passwd"}).status_code,422)
        self.client.delete("/v1/browser",headers=hb)
        self.assertIn(a,self.mock.browsers); self.assertNotIn(b,self.mock.browsers)
    def test_rotate_and_revoke(self):
        user,h=self.create("a"); self.client.post("/v1/browser",headers=h)
        new=self.client.post(f"/v1/admin/users/{user}/rotate-token",headers=self.admin).json()["token"]
        self.assertEqual(self.client.get("/v1/browser",headers=h).status_code,401)
        newh={"Authorization":"Bearer "+new}
        self.assertEqual(self.client.get("/v1/browser",headers=newh).status_code,200)
        r=self.client.delete(f"/v1/admin/users/{user}",headers=self.admin)
        self.assertTrue(r.json()["browser_stopped"])
        self.assertEqual(self.client.get("/v1/browser",headers=newh).status_code,401)
        self.assertNotIn(user,self.mock.browsers)
    def test_stats_and_screenshot(self):
        uid,h=self.create("a");self.client.post("/v1/browser",headers=h)
        r=self.client.get(f"/v1/browser/tabs/{uuid.uuid4()}/screenshot",headers=h)
        self.assertEqual(r.headers["content-type"],"image/png")
        self.assertEqual(r.headers["cache-control"],"no-store")
        self.assertEqual(r.content,b"\x89PNG\r\n\x1a\n")
        stats=self.client.get("/v1/admin/stats",headers=self.admin).json()
        self.assertEqual(stats["users_total"],1);self.assertEqual(stats["requests"],2)
    def test_validation_body_limit_and_openapi(self):
        uid,h=self.create("a")
        r=self.client.post(f"/v1/browser/tabs/{uuid.uuid4()}/type",headers=h,json={"text":"x"*150000})
        self.assertEqual(r.status_code,413)
        spec=self.client.get("/openapi.json").json()
        self.assertIn("HTTPBearer",spec["components"]["securitySchemes"])
        self.assertIn("image/png",spec["paths"]["/v1/browser/tabs/{tab_id}/screenshot"]["get"]["responses"]["200"]["content"])
        self.assertIn("security",spec["paths"]["/v1/admin/users"]["post"])
        self.assertIn("security",spec["paths"]["/v1/browser"]["post"])
        agent=self.client.get("/openapi-agent.json").json()
        self.assertTrue(all(k.startswith("/v1/browser") for k in agent["paths"]))
        self.assertEqual(len({op["operationId"] for item in agent["paths"].values() for op in item.values()}),sum(len(item) for item in agent["paths"].values()))
    def test_user_policy_persistence_and_stop(self):
        uid,h=self.create("agent")
        path=f"/v1/admin/users/{uid}"
        self.client.post("/v1/browser",headers=h)
        self.assertIsNone(self.mock.configs[uid])
        renamed=self.client.patch(path,headers=self.admin,json={"name":"renamed"})
        self.assertEqual(renamed.status_code,200)
        self.assertIn(uid,self.mock.browsers)
        config={"network_policy":{"allow_internet":False,"allow_dns":False,
                  "allowed_destinations":[{"cidr":"192.168.20.1/32","ports":[8443]}]}}
        self.assertEqual(self.client.patch(path,headers=h,json={"config":config}).status_code,403)
        self.mock.fail_stop=True
        self.assertGreaterEqual(self.client.patch(path,headers=self.admin,json={"config":config}).status_code,400)
        self.assertIsNone(self.client.get(path,headers=self.admin).json()["config"])
        self.mock.fail_stop=False
        response=self.client.patch(path,headers=self.admin,json={"config":config})
        self.assertEqual(response.status_code,200,response.text)
        self.assertNotIn(uid,self.mock.browsers)
        api.init_db()
        saved=self.client.get(path,headers=self.admin).json()["config"]
        self.assertEqual(saved["network_policy"]["allowed_destinations"],config["network_policy"]["allowed_destinations"])
        self.client.post("/v1/browser",headers=h)
        self.assertEqual(self.mock.configs[uid],saved)
        self.assertEqual(self.client.patch(path,headers=self.admin,json={"config":None}).status_code,200)
        self.assertNotIn(uid,self.mock.browsers)
        self.assertIsNone(self.client.get(path,headers=self.admin).json()["config"])
    def test_preview_and_restore_purge(self):
        uid,h=self.create("agent")
        path=f"/v1/admin/users/{uid}"
        self.client.post("/v1/browser",headers=h)
        before=self.client.get(path,headers=self.admin).json()
        self.assertEqual(self.client.get(path+"/preview",headers=h).status_code,403)
        self.assertEqual(self.client.get(path+"/preview",headers=self.admin).content,b"PNG")
        self.assertEqual(before,self.client.get(path,headers=self.admin).json())
        self.assertEqual(self.client.delete(path+"/purge",headers=self.admin).status_code,409)
        self.client.delete(path,headers=self.admin)
        fresh=self.client.post(path+"/restore",headers=self.admin).json()["token"]
        self.assertEqual(self.client.get("/v1/browser",headers=h).status_code,401)
        self.assertEqual(self.client.get("/v1/browser",headers={"Authorization":"Bearer "+fresh}).status_code,200)
        self.client.delete(path,headers=self.admin)
        self.assertEqual(self.client.delete(path+"/purge",headers=self.admin).status_code,200)
        self.assertEqual(self.client.get(path,headers=self.admin).status_code,404)
    def test_migration_preserves_existing_token(self):
        uid,h=self.create("legacy")
        with api.db() as c:
            c.execute("ALTER TABLE users DROP COLUMN config_json")
        api.init_db()
        self.assertEqual(self.client.get("/v1/browser",headers=h).status_code,200)
        self.assertIsNone(self.client.get(f"/v1/admin/users/{uid}",headers=self.admin).json()["config"])
    def test_download_routes_user_scope(self):
        a,ha=self.create("a"); b,hb=self.create("b")
        self.client.post("/v1/browser",headers=ha)
        self.client.post("/v1/browser",headers=hb)
        path="/v1/browser/downloads"
        did=str(uuid.uuid4())
        self.assertEqual(self.client.get(path,headers=self.admin).status_code,401)
        self.assertEqual(self.client.get(path,headers=ha).json()["operation"],"download-list")
        self.assertEqual(self.client.get(path+"/"+did,headers=hb).json()["owner"],b)
        self.assertEqual(self.client.delete(path+"/"+did,headers=ha).json()["operation"],"download-delete")
        self.assertEqual(self.client.get(path+"/not-a-uuid",headers=ha).status_code,422)
        from fastapi import Response
        async def fake_stream(client,url,**kwargs):
            await client.aclose()
            self.assertEqual(url,f"http://runner/vm/{a}/downloads/{did}/file")
            return Response(b"file",media_type="application/octet-stream")
        with patch.object(api,"open_download",fake_stream):
            self.assertEqual(self.client.get(path+"/"+did+"/file",headers=ha).content,b"file")
            self.assertEqual(self.client.get(path+"/"+did+"/file",headers=self.admin).status_code,401)
        schema=self.client.get("/openapi-agent.json").json()["paths"]
        self.assertIn(path+"/{download_id}/file",schema)
        self.assertIn("application/octet-stream",schema[path+"/{download_id}/file"]["get"]["responses"]["200"]["content"])
    def test_legacy_config_has_download_defaults(self):
        uid,h=self.create("legacy")
        old=runner.default_config().model_dump(mode="json")
        old.pop("download_policy")
        import json
        with api.db() as c:
            c.execute("UPDATE users SET config_json=? WHERE id=?",(json.dumps(old),uid))
        path=f"/v1/admin/users/{uid}"
        config=self.client.get(path,headers=self.admin).json()["config"]
        self.assertEqual(config["download_policy"]["quota_mib"],96)
        self.client.post("/v1/browser",headers=h)
        self.assertEqual(self.mock.configs[uid]["download_policy"]["max_file_mib"],32)
        r=self.client.patch(path,headers=self.admin,json={"config":config})
        self.assertEqual(r.status_code,200)
        self.assertFalse(r.json()["browser_stopped_for_policy_change"])
        self.assertIn(uid,self.mock.browsers)
    def test_runner_route_and_network(self):
        self.assertNotEqual(runner.network(0),runner.network(1))
        gateway,guest=runner.network(0)
        self.assertEqual((gateway,guest),("100.64.0.1","100.64.0.2"))
        self.assertRaises(ValueError,runner.path_for,"navigate","../admin")
        tid=str(uuid.uuid4())
        self.assertEqual(runner.path_for("navigate",tid),("POST",f"/tabs/{tid}/navigate"))

if __name__=="__main__": unittest.main()
