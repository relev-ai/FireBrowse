"""Real end-to-end check for the user's own deployment; no external dependencies."""
import argparse
import hashlib
import time
import json
import os
import sys
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from pathlib import Path
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base",default="http://127.0.0.1:8080")
    parser.add_argument("--url",default="https://example.com")
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--download-url",help="Optional HTTP(S) URL returning an attachment, accessible from the guest")
    parser.add_argument("--download-selector",help="Optional Playwright selector to click on the download URL")
    parser.add_argument("--download-sha256",help="Optional expected SHA-256 digest of the downloaded file")
    args=parser.parse_args()
    base=args.base.rstrip("/")
    u=urlsplit(base)
    if not u.hostname or (u.scheme!="https" and not (u.scheme=="http" and u.hostname in ("localhost","127.0.0.1","::1"))):
        parser.error("Use HTTPS, or HTTP on loopback only")
    token=os.environ.get("FB_SUPERADMIN_TOKEN")
    if not token:
        try:
            token=next(l.partition("=")[2].strip() for l in Path(".env").read_text().splitlines() if l.startswith("FB_SUPERADMIN_TOKEN="))
        except (OSError,StopIteration):
            parser.error("Set FB_SUPERADMIN_TOKEN env variable or .env")
    if not token: parser.error("Empty token")
    opener=urllib.request.build_opener(NoRedirect)
    def call(method,path,secret=token,data=None,expected=200,binary=False):
        expected=(expected,) if isinstance(expected,int) else tuple(expected)
        headers={"Authorization":"Bearer "+secret}
        if data is not None: headers["Content-Type"]="application/json"
        request=urllib.request.Request(base+path,data=None if data is None else json.dumps(data).encode(),method=method,headers=headers)
        try:
            with opener.open(request,timeout=340) as r:
                if r.status not in expected: raise RuntimeError(f"{path}: HTTP {r.status} (expected {expected})")
                content=r.read(12*1024*1024)
                return content if binary else json.loads(content)
        except urllib.error.HTTPError as e:
            if e.code in expected: return None
            raise RuntimeError(f"{method} {path}: HTTP {e.code} (expected {expected})") from None
    ids=[]
    try:
        call("GET","/health")
        for name in ("smoke-a","smoke-b"):
            item=call("POST","/v1/admin/users",data={"name":name},expected=201)
            ids.append(item)
        a,b=ids
        call("GET","/v1/admin/users",a["token"],expected=403)
        v1=call("POST","/v1/browser",a["token"])
        v2=call("POST","/v1/browser",b["token"])
        if v1["id"]==v2["id"]: raise RuntimeError("VM ID collision")
        print("OK: two distinct browser VM IDs")
        tabs=call("GET","/v1/browser/tabs",a["token"])
        tab=tabs["tabs"][0]["id"]
        root="/v1/browser/tabs/"+tab
        call("GET",root+"/snapshot",b["token"],expected=404)
        print("OK: user B cannot access user A's tab")
        _=call("POST",root+"/navigate",a["token"],{"url":args.url})
        snap=call("GET",root+"/snapshot",a["token"])
        if "aria" not in snap: raise RuntimeError("No accessibility snapshot")
        png=call("GET",root+"/screenshot",a["token"],binary=True)
        if not png.startswith(b"\x89PNG\r\n\x1a\n"): raise RuntimeError("No PNG response")
        print("OK: navigation, accessibility snapshot and PNG screenshot")
        if args.screenshot: args.screenshot.write_bytes(png)
        new=call("POST","/v1/browser/tabs",a["token"],{})
        call("DELETE","/v1/browser/tabs/"+new["id"],a["token"])
        print("OK: create and close tab")
        if args.download_url:
            # The direct navigation may return 422 when an attachment interrupts page navigation.
            call("POST",root+"/navigate",a["token"],{"url":args.download_url},expected=(200,422))
            if args.download_selector:
                call("POST",root+"/selector-click",a["token"],{"selector":args.download_selector},expected=(200,422))
            deadline=time.monotonic()+90
            item=None
            while time.monotonic()<deadline:
                downloads=call("GET","/v1/browser/downloads",a["token"])["downloads"]
                item=next((x for x in downloads if x["status"]=="ready"),None)
                if item: break
                if downloads and all(x["status"]=="failed" for x in downloads):
                    raise RuntimeError("Browser download failed: "+str(downloads[0]["error"]))
                time.sleep(1)
            if not item: raise RuntimeError("No completed browser download")
            route="/v1/browser/downloads/"+item["id"]
            call("GET",route,b["token"],expected=404)
            call("GET",route+"/file",b["token"],expected=404)
            req=urllib.request.Request(base+route+"/file",headers={"Authorization":"Bearer "+a["token"]})
            size=0;digest=hashlib.sha256()
            with opener.open(req,timeout=60) as response:
                if response.headers.get_content_type()!="application/octet-stream":
                    raise RuntimeError("Unexpected file media type")
                if not response.headers.get("Content-Disposition","").startswith("attachment;"):
                    raise RuntimeError("Missing attachment header")
                while chunk:=response.read(65536):
                    size+=len(chunk);digest.update(chunk)
                    if size>item["size_bytes"]:raise RuntimeError("File exceeds declared size")
            if size!=item["size_bytes"]:raise RuntimeError("Incomplete file")
            if args.download_sha256 and digest.hexdigest()!=args.download_sha256.lower():
                raise RuntimeError("Download SHA-256 mismatch")
            call("DELETE",route,a["token"])
            call("GET",route,a["token"],expected=404)
            print("OK: download, binary transfer, cross-user denial and deletion; bytes:",size,"SHA-256:",digest.hexdigest())
        stats=call("GET","/v1/admin/stats")
        print("OK: admin statistics; active:",stats.get("active"))
    finally:
        for item in ids:
            try: call("DELETE","/v1/admin/users/"+item["id"])
            except Exception:
                print("Warning: cleanup failed for test user "+item["id"],file=sys.stderr)
    print("End-to-end check completed")
if __name__=="__main__":
    try: main()
    except Exception as e: print("ERROR:",e,file=sys.stderr);sys.exit(1)
