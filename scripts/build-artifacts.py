"""Downloads upstream binary and a release CI kernel at image build time.
Optional SHA256 pins are strongly recommended for a production build."""
import hashlib
import json
import os
import re
import shutil
import tarfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

OUT=Path("/artifacts")
S3="https://s3.amazonaws.com/spec.ccfc.min"
VERSION=os.environ.get("FC_VERSION","v1.19.0")
if not re.fullmatch(r"v\d+\.\d+\.\d+",VERSION):
    raise SystemExit("Invalid FC_VERSION")
UA={"User-Agent":"FireBrowse-build"}
def get(url):
    if not url.startswith("https://"): raise RuntimeError("HTTPS required")
    with urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=120) as r:
        return r.read()
def download(url,pin=""):
    data=get(url); digest=hashlib.sha256(data).hexdigest()
    pin=pin.removeprefix("sha256:")
    if pin and digest.lower()!=pin.lower(): raise RuntimeError("SHA256 mismatch for "+url)
    print("Downloaded",url,"sha256="+digest,flush=True)
    return data,digest

archive=f"firecracker-{VERSION}-x86_64.tgz"
url=f"https://github.com/firecracker-microvm/firecracker/releases/download/{VERSION}/{archive}"
expected=os.environ.get("FC_RELEASE_SHA256","")
if not expected:
    try:
        release=json.loads(get(f"https://api.github.com/repos/firecracker-microvm/firecracker/releases/tags/{VERSION}"))
        expected=next((x.get("digest") or "" for x in release["assets"] if x["name"]==archive),"")
    except Exception:
        print("Release digest unavailable; HTTPS only; set FC_RELEASE_SHA256 for verified build",flush=True)
data,fc_digest=download(url,expected)
import io
with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as tar:
    name=f"release-{VERSION}-x86_64/firecracker-{VERSION}-x86_64"
    member=tar.getmember(name)
    if not member.isfile(): raise RuntimeError("Unexpected release archive contents")
    dst=Path("/usr/local/bin/firecracker")
    with tar.extractfile(member) as f, dst.open("wb") as target:
        shutil.copyfileobj(f,target)
    dst.chmod(0o755)
def s3list(prefix,delimiter=None):
    rows=[]; continuation=None
    while True:
        params={"list-type":"2","prefix":prefix}
        if delimiter: params["delimiter"]=delimiter
        if continuation: params["continuation-token"]=continuation
        root=ET.fromstring(get(S3+"?"+urllib.parse.urlencode(params)))
        rows.extend(n.text for n in root.findall(".//{*}Key") if n.text)
        rows.extend(n.text for n in root.findall(".//{*}CommonPrefixes/{*}Prefix") if n.text)
        continuation=root.findtext("{*}NextContinuationToken")
        if not continuation: return rows
kernel_url=os.environ.get("FC_KERNEL_URL","").strip()
if not kernel_url:
    minor=VERSION.rsplit(".",1)[0]
    prefixes=[f"firecracker-ci/{minor}/x86_64/"]
    def kernels(prefix):
        return [k for k in s3list(prefix+"vmlinux-6.1.") if re.search(r"/vmlinux-6\.1\.\d+$",k)]
    candidates=kernels(prefixes[0])
    if not candidates:
        dated=sorted((p for p in s3list("firecracker-ci/","/") if re.fullmatch(r"firecracker-ci/\d{8}-[^/]+/",p)),reverse=True)
        for prefix in dated[:8]:
            candidates=kernels(prefix+"x86_64/")
            if candidates: break
    if not candidates: raise RuntimeError("No compatible official CI kernel found; set FC_KERNEL_URL")
    k=max(candidates,key=lambda x:int(x.rsplit(".",1)[1]))
    kernel_url=S3+"/"+k
kernel,kernel_digest=download(kernel_url,os.environ.get("FC_KERNEL_SHA256",""))
if kernel[:4]!=b"\x7fELF": raise RuntimeError("Expected uncompressed x86_64 ELF kernel")
(OUT/"vmlinux").write_bytes(kernel)
(OUT/"manifest.json").write_text(json.dumps({"firecracker":VERSION,"binary_archive_sha256":fc_digest,"kernel_url":kernel_url,"kernel_sha256":kernel_digest},indent=2))
