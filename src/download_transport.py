"""Bounded streaming relay for download bodies. No guest-controlled active content."""
import re
from urllib.parse import unquote, quote

import anyio
import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

MIB=1024*1024
MAX_DOWNLOAD_BYTES=256*MIB

class ClosingStream(StreamingResponse):
    """Ensure upstream resources close even if the downstream disconnects pre-body."""
    def __init__(self,*args,close,**kwargs):
        self.close_stream=close
        super().__init__(*args,**kwargs)
    async def __call__(self,scope,receive,send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            await self.close_stream()

async def open_download(client, url, *, headers=None, max_bytes=MAX_DOWNLOAD_BYTES,
                        public=False, on_close=None):
    """Own and close the HTTP client, including on disconnect or invalid headers."""
    response=None
    closed=False
    async def close():
        nonlocal closed
        if closed:
            return
        closed=True
        with anyio.CancelScope(shield=True):
            try:
                if response is not None:
                    await response.aclose()
            finally:
                try:
                    await client.aclose()
                finally:
                    if on_close:
                        on_close()
    try:
        # Never decompress upstream bytes or follow redirects.
        response=await client.send(client.build_request("GET",url,headers={
            **(headers or {}),"Accept-Encoding":"identity"}),stream=True)
        if response.status_code!=200:
            status=response.status_code if response.status_code in (403,404,409,429,503) else 502
            await close()
            raise HTTPException(status, {
                403:"Downloads disabled", 404:"Download not found or expired",
                409:"Download is not ready",429:"Too many concurrent download transfers",
                503:"Download service unavailable",502:"Download unavailable"
            }[status])
        ct=response.headers.get("content-type","").split(";")[0].strip().lower()
        length=response.headers.get("content-length","")
        if (ct!="application/octet-stream" or response.headers.get("content-encoding","identity").lower()!="identity"
                or not re.fullmatch(r"[0-9]{1,10}",length) or int(length)>max_bytes):
            raise HTTPException(502,"Unexpected download response")
        size=int(length)
        # Reconstruct an ASCII-safe attachment header instead of relaying any upstream header.
        raw=response.headers.get("x-download-name","download")
        if len(raw)>3000:
            raw="download"
        name=unquote(raw,errors="replace")
        name=re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]',"_",name).strip(" .")[:180] or "download"
        encoded=quote(name,safe="")
        output={"Content-Length":str(size),"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"}
        if public:
            output["Content-Disposition"]="attachment; filename=\"download\"; filename*=UTF-8''"+encoded
            output["Content-Security-Policy"]="default-src 'none'; sandbox"
        else:
            output["X-Download-Name"]=encoded
        async def chunks():
            remaining=size
            try:
                async for raw_chunk in response.aiter_raw(chunk_size=65536):
                    if len(raw_chunk)>remaining:
                        raise IOError("Download exceeded declared length")
                    remaining-=len(raw_chunk)
                    yield raw_chunk
                if remaining:
                    raise IOError("Download truncated")
            finally:
                await close()
        return ClosingStream(chunks(),media_type="application/octet-stream",
                             headers=output,close=close)
    except httpx.HTTPError as exc:
        await close()
        raise HTTPException(502,"Download transport unavailable") from exc
    except BaseException:
        await close()
        raise


async def open_upload(client, url, *, headers=None, max_bytes=MAX_DOWNLOAD_BYTES,
                      public=False, on_close=None):
    """Bounded streaming relay for upload bodies. The stored content-type is preserved
    but always served as a forced download so guest bytes never render on this origin."""
    response=None
    closed=False
    async def close():
        nonlocal closed
        if closed:
            return
        closed=True
        with anyio.CancelScope(shield=True):
            try:
                if response is not None:
                    await response.aclose()
            finally:
                try:
                    await client.aclose()
                finally:
                    if on_close:
                        on_close()
    try:
        # Never decompress upstream bytes or follow redirects.
        response=await client.send(client.build_request("GET",url,headers={
            **(headers or {}),"Accept-Encoding":"identity"}),stream=True)
        if response.status_code!=200:
            status=response.status_code if response.status_code in (403,404,503) else 502
            await close()
            raise HTTPException(status,{
                403:"Uploads disabled",404:"Upload not found",
                503:"Upload service unavailable",502:"Upload unavailable"}[status])
        ct=response.headers.get("content-type","").split(";")[0].strip().lower() or "application/octet-stream"
        length=response.headers.get("content-length","")
        if (response.headers.get("content-encoding","identity").lower()!="identity"
                or not re.fullmatch(r"[0-9]{1,10}",length) or int(length)>max_bytes):
            raise HTTPException(502,"Unexpected upload response")
        size=int(length)
        # Reconstruct an ASCII-safe attachment header instead of relaying any upstream header.
        raw=response.headers.get("x-upload-name","upload")
        if len(raw)>3000:
            raw="upload"
        name=unquote(raw,errors="replace")
        name=re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]',"_",name).strip(" .")[:180] or "upload"
        encoded=quote(name,safe="")
        output={"Content-Length":str(size),"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"}
        if public:
            output["Content-Disposition"]="attachment; filename=\"upload\"; filename*=UTF-8''"+encoded
            output["Content-Security-Policy"]="default-src 'none'; sandbox"
        else:
            output["X-Upload-Name"]=encoded
        async def chunks():
            remaining=size
            try:
                async for raw_chunk in response.aiter_raw(chunk_size=65536):
                    if len(raw_chunk)>remaining:
                        raise IOError("Upload exceeded declared length")
                    remaining-=len(raw_chunk)
                    yield raw_chunk
                if remaining:
                    raise IOError("Upload truncated")
            finally:
                await close()
        return ClosingStream(chunks(),media_type=ct,headers=output,close=close)
    except httpx.HTTPError as exc:
        await close()
        raise HTTPException(502,"Upload transport unavailable") from exc
    except BaseException:
        await close()
        raise
