"""Install Swagger UI assets locally; pinned npm package, integrity verified."""
import urllib.request
import json
import base64
import hashlib
import hmac
import io
import tarfile
from pathlib import Path
VERSION="5.36.0"
def fetch(url):
    if not url.startswith("https://registry.npmjs.org/"):
        raise RuntimeError("Unexpected package source")
    with urllib.request.urlopen(url,timeout=90) as r: return r.read()
meta=json.loads(fetch(f"https://registry.npmjs.org/swagger-ui-dist/{VERSION}"))
dist=meta["dist"]
data=fetch(dist["tarball"])
actual="sha512-"+base64.b64encode(hashlib.sha512(data).digest()).decode()
if not hmac.compare_digest(actual,dist["integrity"]):
    raise RuntimeError("Swagger UI package integrity mismatch")
out=Path("/app/assets");out.mkdir(exist_ok=True)
with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as archive:
    for name in ("swagger-ui-bundle.js","swagger-ui.css","favicon-32x32.png","LICENSE"):
        member=archive.getmember("package/"+name)
        if not member.isfile(): raise RuntimeError("Invalid archive")
        (out/name).write_bytes(archive.extractfile(member).read())
