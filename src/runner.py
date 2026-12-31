"""Privileged VM lifecycle worker; only a private Unix socket, never published."""
import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel
from models import OPERATIONS, UserConfig, VMStart
from download_transport import open_download, open_upload, MIB

LOG = logging.getLogger("firebrowse.runner")
VMROOT = Path("/vmstate")
ARTIFACTS = Path("/artifacts")
CONTROL = Path("/control/runner.sock")
CAPACITY = int(os.getenv("FB_MAX_BROWSERS", "4"))
MEMORY = int(os.getenv("FB_VM_MEMORY_MIB", "1536"))
VCPU = int(os.getenv("FB_VM_VCPUS", "2"))
MAX_MEMORY = int(os.getenv("FB_MAX_VM_MEMORY_MIB") or max(4096, MEMORY))
MAX_VCPU = int(os.getenv("FB_MAX_VM_VCPUS") or max(4, VCPU))
TOTAL_MEMORY = int(os.getenv("FB_TOTAL_VM_MEMORY_MIB") or CAPACITY * MEMORY)
TOTAL_VCPU = int(os.getenv("FB_TOTAL_VM_VCPUS") or CAPACITY * VCPU)
DEFAULT_TABS = int(os.getenv("FB_DEFAULT_MAX_TABS", "12"))
IDLE = int(os.getenv("FB_IDLE_TIMEOUT_SECONDS", "1800"))
LIFETIME = int(os.getenv("FB_MAX_SESSION_SECONDS", "14400"))
BOOT_TIMEOUT = int(os.getenv("FB_VM_BOOT_TIMEOUT_SECONDS", "120"))
DNS = str(ipaddress.IPv4Address(os.getenv("FB_GUEST_DNS", "1.1.1.1")))
PORTS = [int(x) for x in os.getenv("FB_WEB_PORTS", "80,443").split(",")]
ALLOW = [str(ipaddress.IPv4Network(x.strip(), strict=True)) for x in os.getenv("FB_ALLOW_PRIVATE_CIDRS", "").split(",") if x.strip()]
DENY = [str(ipaddress.IPv4Network(x.strip(), strict=True)) for x in os.getenv("FB_DENY_CIDRS", "").split(",") if x.strip()]
# Never allow control/network infrastructure, cross-VM addresses, metadata or non-unicast.
HARD_DENY = ["0.0.0.0/8","127.0.0.0/8","169.254.0.0/16","100.64.0.0/10","224.0.0.0/4","240.0.0.0/4","198.18.0.0/15","192.0.0.0/24","192.0.2.0/24","198.51.100.0/24","203.0.113.0/24"]
PRIVATE = ["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"]
VM_CIDR = "100.64.0.0/10"
MAX_RESPONSE = 10 * 1024 * 1024
# Host-side upload limits. Files are staged in each microVM and cleared with the session.
UPLOADS_ON = os.getenv("FB_UPLOADS","1") == "1"
UP_FILE = int(os.getenv("FB_UPLOAD_MAX_FILE_MIB","32"))
UP_QUOTA = int(os.getenv("FB_UPLOAD_QUOTA_MIB","96"))
vms = {}
lifecycle = asyncio.Lock()

def default_config():
    return UserConfig.model_validate({
        "resources": {"memory_mib": MEMORY, "vcpus": VCPU, "max_tabs": DEFAULT_TABS},
        "network_policy": {
            "allow_internet": True, "allow_dns": True, "public_ports": PORTS,
            "allowed_destinations": [{"cidr": cidr, "ports": PORTS} for cidr in ALLOW],
        },
        "session_policy": {"idle_timeout_seconds": IDLE,"max_lifetime_seconds": LIFETIME}
    })

def validate_config(config: UserConfig | None):
    effective = config or default_config()
    resources = effective.resources
    if resources.memory_mib > min(MAX_MEMORY, TOTAL_MEMORY):
        raise HTTPException(422, "Memory exceeds the host's per-VM or aggregate ceiling")
    if resources.vcpus > min(MAX_VCPU, TOTAL_VCPU):
        raise HTTPException(422, "vCPU count exceeds the host's per-VM or aggregate ceiling")
    return effective


def cmd(*args):
    return subprocess.check_output(args, stderr=subprocess.STDOUT, text=True, timeout=180 if args[0]=="cp" else 30)

def ipt(*args):
    cmd("iptables", "-w", *args)

def chain(name):
    try:
        ipt("-N", name)
    except subprocess.CalledProcessError:
        ipt("-F", name)

def hook(table, parent, *rule):
    args = ("-t", table)
    try:
        ipt(*args, "-C", parent, *rule)
    except subprocess.CalledProcessError:
        ipt(*args, "-I", parent, "1", *rule)

def firewall():
    # Entire namespace is dedicated to this service. No rules on host namespace.
    routes = json.loads(cmd("ip", "-j", "route", "show", "default"))
    if not routes or routes[0].get("dev") != "eth0":
        raise RuntimeError("Runner needs a single Docker bridge interface eth0")
    # Block the runner's connected subnet even if private egress is enabled.
    connected = json.loads(cmd("ip", "-j", "-4", "route", "show", "dev", "eth0", "scope", "link"))
    local = [str(ipaddress.IPv4Network(r["dst"], strict=False)) for r in connected if "/" in r.get("dst", "")]
    if not local:
        raise RuntimeError("Could not identify runner's Docker subnet")
    hard = HARD_DENY + local + DENY
    if any(ipaddress.IPv4Address(DNS) in ipaddress.IPv4Network(n) for n in hard):
        raise RuntimeError("FB_GUEST_DNS is in a denied network")
    if len(PORTS) > 15 or not PORTS or any(not 1 <= p <= 65535 for p in PORTS):
        raise RuntimeError("FB_WEB_PORTS must contain 1–15 valid TCP ports")
    chain("FB-OUT"); chain("FB-SOURCES"); chain("FB-IN"); chain("FB-RETURN"); chain("FB-POLICIES")
    # Anti-spoof per TAP installed before the VM starts; default drop.
    ipt("-A", "FB-SOURCES", "-j", "DROP")
    ipt("-A", "FB-OUT", "-j", "FB-SOURCES")
    ipt("-A", "FB-OUT", "-o", "fc+", "-j", "DROP")
    for subnet in hard:
        ipt("-A", "FB-OUT", "-d", subnet, "-j", "DROP")
    # No global allow rule: traffic must match a specific TAP's policy.
    ipt("-A", "FB-OUT", "-j", "FB-POLICIES")
    ipt("-A", "FB-OUT", "-j", "DROP")
    ipt("-A", "FB-POLICIES", "-j", "DROP")
    # Guest cannot initiate connections to runner, only reply to existing host->guest calls.
    ipt("-A", "FB-IN", "-j", "FB-SOURCES")
    for ch in ("FB-IN","FB-RETURN"):
        ipt("-A",ch,"-m","conntrack","--ctstate","ESTABLISHED,RELATED","-j","ACCEPT")
        ipt("-A",ch,"-j","DROP")
    hook("filter","INPUT","-i","fc+","-j","FB-IN")
    # Order matters: traffic originating from any TAP first meets FB-OUT.
    hook("filter","FORWARD","-o","fc+","-j","FB-RETURN")
    hook("filter","FORWARD","-i","fc+","-j","FB-OUT")
    hook("nat","POSTROUTING","-s",VM_CIDR,"-o","eth0","-j","MASQUERADE")

def policy_chain(slot):
    return f"FB-P{slot}"

def install_policy(vm):
    name = policy_chain(vm.slot)
    chain(name)
    policy = vm.config.network_policy
    if policy.allow_dns:
        for protocol in ("udp", "tcp"):
            ipt("-A", name, "-o", "eth0", "-p", protocol, "-d", DNS,
                "--dport", "53", "-j", "ACCEPT")
    # Explicit destinations can grant private or public IPs, but never override FB-OUT hard denies.
    for destination in policy.allowed_destinations:
        ipt("-A", name, "-o", "eth0", "-d", str(destination.cidr), "-p", "tcp",
            "-m", "multiport", "--dports", ",".join(map(str, destination.ports)), "-j", "ACCEPT")
    for subnet in PRIVATE:
        ipt("-A", name, "-d", subnet, "-j", "DROP")
    if policy.allow_internet:
        ipt("-A", name, "-o", "eth0", "-p", "tcp", "-m", "multiport",
            "--dports", ",".join(map(str, policy.public_ports)), "-j", "ACCEPT")
    ipt("-A", name, "-j", "DROP")
    ipt("-I", "FB-POLICIES", "1", "-i", vm.tap, "-j", name)
    # Enable source only after the policy exists. FB-SOURCES otherwise drops all traffic.
    ipt("-I", "FB-SOURCES", "1", "-i", vm.tap, "-s", vm.ip+"/32", "-j", "RETURN")

def detach_policy(vm):
    name = policy_chain(vm.slot)
    # Disable source before releasing the slot or touching its policy.
    for args in (
        ("-D", "FB-SOURCES", "-i", vm.tap, "-s", vm.ip+"/32", "-j", "RETURN"),
        ("-D", "FB-POLICIES", "-i", vm.tap, "-j", name),
        ("-F", name),
        ("-X", name),
    ):
        with contextlib.suppress(Exception):
            ipt(*args)

def network(slot):
    # slot 0 starts at 100.64.0.0/30: gateway +1, guest +2.
    subnet = int(ipaddress.IPv4Address("100.64.0.0")) + slot * 4
    return str(ipaddress.IPv4Address(subnet+1)), str(ipaddress.IPv4Address(subnet+2))

def check_environment():
    if not 1 <= CAPACITY <= 32 or not 768 <= MEMORY <= 8192 or not 1 <= VCPU <= 8:
        raise RuntimeError("Invalid resource limits")
    if not 60 <= IDLE <= LIFETIME or not 60 <= LIFETIME <= 86400 or not 30 <= BOOT_TIMEOUT <= 300:
        raise RuntimeError("Invalid time limits")
    if not (MEMORY <= MAX_MEMORY <= 8192 and VCPU <= MAX_VCPU <= 8 and
            TOTAL_MEMORY >= MEMORY and TOTAL_VCPU >= VCPU and 1 <= DEFAULT_TABS <= 32):
        raise RuntimeError("Invalid host capacity ceilings or aggregate budgets")
    validate_config(None)
    if not stat.S_ISCHR(os.stat("/dev/kvm").st_mode):
        raise RuntimeError("KVM missing")
    if Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() != "1":
        raise RuntimeError("IPv4 forwarding must be enabled in runner namespace")
    for path in ("vmlinux", "rootfs.ext4"):
        if not (ARTIFACTS/path).is_file():
            raise RuntimeError("Artifact missing: " + path)
    VMROOT.mkdir(mode=0o711, exist_ok=True)
    VMROOT.chmod(0o711)
    # Any old container processes are gone on restart. Do not recover old writable disks.
    for path in VMROOT.iterdir():
        if re.fullmatch(r"[a-f0-9-]{36}", path.name) and path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
    firewall()

@dataclass
class VM:
    user: str
    id: str
    slot: int
    gateway: str
    ip: str
    tap: str
    directory: Path
    token: str
    config: UserConfig
    proc: asyncio.subprocess.Process | None = None
    created: float = field(default_factory=time.time)
    touched: float = field(default_factory=time.time)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    download_streams: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    upload_streams: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    boot_tail: bytearray = field(default_factory=bytearray)
    ready: bool = False
    drain: asyncio.Task | None = None
    def live(self):
        return self.proc is not None and self.proc.returncode is None
    def status(self):
        rss = None
        if self.live():
            with contextlib.suppress(OSError, ValueError, StopIteration):
                line=next(l for l in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines() if l.startswith("VmRSS:"))
                rss=round(int(line.split()[1])/1024,1)
        return {"id": self.id, "uptime_seconds":max(0,int(time.time()-self.created)),
                "vmm_rss_mib":rss, "status": "running" if self.live() else "stopped",
                "created_at": self.created, "last_activity_at": self.touched,
                "memory_mib": self.config.resources.memory_mib, "vcpus": self.config.resources.vcpus,
                "max_tabs": self.config.resources.max_tabs}

def path_for(operation, tab_id):
    method, suffix, tab_required = OPERATIONS[operation]
    if tab_required:
        if not tab_id:
            raise HTTPException(422, "Missing tab id")
        return method, ("/downloads/" if operation.startswith("download-") else "/tabs/") + str(uuid.UUID(tab_id)) + suffix
    return method, suffix

class Call(BaseModel):
    operation: str
    tab_id: str | None = None
    data: dict | None = None

async def guest(vm, method, path, body=None, timeout=45):
    # No proxy, redirects, client headers, or arbitrary target addresses.
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as c:
        async with c.stream(method, f"http://{vm.ip}:8081{path}", json=body,
                            headers={"Authorization": f"Bearer {vm.token}"}) as r:
            if 300 <= r.status_code < 400:
                raise HTTPException(502, "Guest redirect refused")
            data = bytearray()
            async for chunk in r.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_RESPONSE:
                    raise HTTPException(502, "Guest response too large")
            content_type = r.headers.get("content-type","").split(";")[0]
            if content_type not in ("application/json","image/png"):
                raise HTTPException(502, "Unexpected guest response")
            return Response(bytes(data), status_code=r.status_code, media_type=content_type)
async def guest_raw(vm, method, path, content=b"", headers=None, timeout=45):
    # Forward a raw request body to the guest and relay the response body back.
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as c:
        r = await c.request(method, f"http://{vm.ip}:8081{path}", content=content,
                            headers={"Authorization": f"Bearer {vm.token}", **(headers or {})})
        if 300 <= r.status_code < 400:
            raise HTTPException(502, "Guest redirect refused")
        if len(r.content) > MAX_RESPONSE:
            raise HTTPException(502, "Guest response too large")
        return Response(r.content, status_code=r.status_code,
                        media_type=r.headers.get("content-type", "application/json").split(";")[0])


async def cleanup(vm):
    # Cut network access before killing the VM; do not report stopped if it did not exit.
    detach_policy(vm)
    if vm.proc and vm.proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            vm.proc.kill()
        try:
            await asyncio.wait_for(vm.proc.wait(), 10)
        except asyncio.TimeoutError:
            raise RuntimeError("MicroVM process did not stop; slot remains allocated")
    if vm.drain:
        vm.drain.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await vm.drain
    with contextlib.suppress(Exception):
        cmd("ip","link","del",vm.tap)
    shutil.rmtree(vm.directory, ignore_errors=True)

async def drain_console(vm):
    while True:
        chunk=await vm.proc.stdout.read(4096)
        if not chunk: return
        if not vm.ready:
            vm.boot_tail.extend(chunk)
            if len(vm.boot_tail)>16000:
                del vm.boot_tail[:-16000]

async def launch(user, slot, policy):
    gateway, addr = network(slot)
    instance = str(uuid.uuid4())
    directory = VMROOT/instance
    uid = 20000+slot
    vm = VM(user, instance, slot, gateway, addr, f"fc{slot}", directory, secrets.token_hex(32), policy)
    directory.mkdir(mode=0o700)
    try:
        # Fixed-size, fresh writable disk; sparse/reflink copy where supported.
        await asyncio.to_thread(cmd, "cp","--reflink=auto","--sparse=always",str(ARTIFACTS/"rootfs.ext4"),str(directory/"rootfs.ext4"))
        rootfs = directory/"rootfs.ext4"
        os.chown(rootfs,uid,uid); rootfs.chmod(0o600)
        os.chown(directory,uid,uid)
        cmd("ip","tuntap","add","dev",vm.tap,"mode","tap","user",str(uid))
        cmd("ip","addr","add",gateway+"/30","dev",vm.tap)
        cmd("ip","link","set",vm.tap,"up")
        install_policy(vm)
        config = {
            "boot-source": {"kernel_image_path":str(ARTIFACTS/"vmlinux"),
                "boot_args":f"console=ttyS0 reboot=k panic=1 pci=off ipv6.disable=1 net.ifnames=0 root=/dev/vda rw rootfstype=ext4 init=/usr/local/sbin/guest-init fb_ip={addr} fb_gateway={gateway} fb_token={vm.token} fb_dns={DNS} fb_max_tabs={policy.resources.max_tabs} fb_downloads={int(policy.download_policy.enabled)} fb_dl_file={policy.download_policy.max_file_mib} fb_dl_quota={policy.download_policy.quota_mib} fb_dl_ttl={policy.download_policy.retention_seconds} fb_uploads={int(UPLOADS_ON)} fb_up_file={UP_FILE} fb_up_quota={UP_QUOTA}" },
            "drives":[{"drive_id":"rootfs","path_on_host":str(rootfs),"is_root_device":True,"is_read_only":False}],
            "machine-config":{"vcpu_count":policy.resources.vcpus,"mem_size_mib":policy.resources.memory_mib,"smt":False},
            "network-interfaces":[{"iface_id":"eth0","guest_mac":f"02:fc:00:00:00:{slot:02x}","host_dev_name":vm.tap}]
        }
        cfg=directory/"vm.json"; cfg.write_text(json.dumps(config)); os.chown(cfg,uid,uid); cfg.chmod(0o600)
        # Production Firecracker also recommends jailer. Here default native seccomp remains enabled,
        # unique non-root UIDs and Docker namespace instead of a privileged jailer.
        vm.proc=await asyncio.create_subprocess_exec(
             "/usr/local/bin/firecracker","--no-api","--config-file",str(cfg),
             stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT,
             user=uid,group=uid,extra_groups=list(set([os.stat("/dev/kvm").st_gid,os.stat("/dev/net/tun").st_gid])),
             cwd=str(directory),start_new_session=True)
        vm.drain=asyncio.create_task(drain_console(vm))
        end=time.monotonic()+BOOT_TIMEOUT
        while time.monotonic()<end:
            if not vm.live():
                break
            try:
                reply=await guest(vm,"GET","/health",timeout=1)
                if reply.status_code==200 and json.loads(reply.body).get("ok") is True:
                    vm.touched=time.time()
                    vm.ready=True; vm.boot_tail.clear()
                    return vm
            except (httpx.HTTPError, HTTPException, ValueError):
                pass
            await asyncio.sleep(.35)
        LOG.error("VM %s failed to become ready (exit=%s)",instance,vm.proc.returncode if vm.proc else None)
        # Console diagnostics may include the VM's temporary token. Redact and bound them.
        message=bytes(vm.boot_tail).decode(errors="replace").replace(vm.token,"[redacted]")
        LOG.error("MicroVM boot console: %s",message[-4000:])
        raise HTTPException(503,"MicroVM boot failed; check runner logs and KVM")
    except BaseException:
        await cleanup(vm)
        raise

async def remove(user):
    vm=vms.get(user)
    if vm:
        async with vm.lock:
            await cleanup(vm)
            vms.pop(user,None)

async def reaper():
    while True:
        await asyncio.sleep(10)
        async with lifecycle:
            now=time.time()
            for user,vm in list(vms.items()):
                if (not vm.live() or now-vm.touched>vm.config.session_policy.idle_timeout_seconds or
                        now-vm.created>vm.config.session_policy.max_lifetime_seconds):
                    try:
                        await remove(user)
                    except Exception:
                        LOG.error("Unable to reap VM %s; it remains allocated", vm.id)

@contextlib.asynccontextmanager
async def lifespan(app):
    check_environment()
    task=asyncio.create_task(reaper())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        async with lifecycle:
            for user in list(vms):
                await remove(user)

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

@app.get("/health")
async def health(): return {"ok":True}

@app.get("/stats")
async def stats():
    return {"capacity":CAPACITY,"active":sum(vm.live() for vm in vms.values()),
            "memory_per_vm_mib":MEMORY,"vcpus_per_vm":VCPU,
            "allocated_memory_mib":sum(vm.config.resources.memory_mib for vm in vms.values() if vm.live()),
            "allocated_vcpus":sum(vm.config.resources.vcpus for vm in vms.values() if vm.live()),
            "total_memory_mib":TOTAL_MEMORY,"total_vcpus":TOTAL_VCPU,
            "browsers":[{"user_id":u,**vm.status()} for u,vm in vms.items() if vm.live()]}

@app.get("/settings")
async def settings():
    return {"defaults":default_config().model_dump(mode="json"),
            "limits":{"memory_mib":min(MAX_MEMORY,TOTAL_MEMORY),"vcpus":min(MAX_VCPU,TOTAL_VCPU),
                      "max_tabs":32,"max_lifetime_seconds":86400,"capacity":CAPACITY,
                      "total_memory_mib":TOTAL_MEMORY,"total_vcpus":TOTAL_VCPU},
            "guest_dns":DNS,"global_denied_cidrs":DENY,
            "note":"Global hard denies and the runner's connected subnet always take precedence"}

@app.post("/validate-config")
async def validate_settings(body: VMStart):
    return {"config":validate_config(body.config).model_dump(mode="json")}

@app.post("/vm/{user_id}")
async def create(user_id: uuid.UUID, body: VMStart | None=None):
    user=str(user_id)
    policy=validate_config(body.config if body else None)
    # The API serializes starts, so refuse competing provisioning rather than queueing unboundedly.
    if lifecycle.locked():
        raise HTTPException(503,"VM lifecycle is busy; retry shortly")
    async with lifecycle:
        vm=vms.get(user)
        if vm and vm.live():
            if vm.config != policy:
                raise HTTPException(409,"Stop the browser before applying a different policy")
            vm.touched=time.time()
            return vm.status()
        if vm:
            await remove(user)
        # Prune dead processes before allocating a slot.
        for other, old in list(vms.items()):
            if not old.live():
                await remove(other)
        used={vm.slot for vm in vms.values()}
        slot=next((x for x in range(CAPACITY) if x not in used),None)
        if slot is None:
            raise HTTPException(429,"Browser capacity reached")
        reserved_mem=sum(vm.config.resources.memory_mib for vm in vms.values())
        reserved_cpu=sum(vm.config.resources.vcpus for vm in vms.values())
        if reserved_mem+policy.resources.memory_mib>TOTAL_MEMORY or reserved_cpu+policy.resources.vcpus>TOTAL_VCPU:
            raise HTTPException(429,"Host resource budget reached")
        try:
            vm=await launch(user,slot,policy)
        except HTTPException:
            raise
        except Exception:
            LOG.error("MicroVM provisioning error")
            raise HTTPException(503,"MicroVM provisioning failed")
        vms[user]=vm
        return vm.status()

@app.get("/vm/{user_id}")
async def status(user_id: uuid.UUID):
    vm=vms.get(str(user_id))
    return vm.status() if vm and vm.live() else {"status":"stopped"}

@app.delete("/vm/{user_id}")
async def delete(user_id: uuid.UUID):
    async with lifecycle:
        try:
            await remove(str(user_id))
        except Exception:
            raise HTTPException(503,"MicroVM could not be stopped")
    return {"status":"stopped"}

@app.get("/vm/{user_id}/preview")
async def preview(user_id: uuid.UUID):
    """Admin-only via the private socket. Preview does not extend idle lifetime."""
    vm=vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(404,"No running browser")
    if vm.lock.locked():
        raise HTTPException(409,"Browser busy; try again")
    async with vm.lock:
        if vms.get(str(user_id)) is not vm or not vm.live():
            raise HTTPException(404,"Browser stopped")
        try:
            result=await guest(vm,"GET","/tabs",timeout=8)
            if result.status_code!=200:
                raise HTTPException(502,"Unable to list guest tabs")
            data=json.loads(result.body)
            tid=data.get("active_tab_id") or next((t["id"] for t in data.get("tabs",[])),None)
            if not tid:
                raise HTTPException(404,"No open tabs")
            return await guest(vm,"GET",f"/tabs/{uuid.UUID(tid)}/screenshot",timeout=12)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502,"Preview unavailable")

@app.get("/vm/{user_id}/downloads/{download_id}/file")
async def transfer_download(user_id: uuid.UUID, download_id: uuid.UUID):
    vm=vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409,"Create browser first")
    if not vm.config.download_policy.enabled:
        raise HTTPException(403,"Downloads disabled by user policy")
    if vm.download_streams.locked():
        raise HTTPException(429,"Too many concurrent download transfers")
    await vm.download_streams.acquire()
    if vms.get(str(user_id)) is not vm or not vm.live():
        vm.download_streams.release()
        raise HTTPException(409,"Browser stopped")
    vm.touched=time.time()
    client=httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=httpx.Timeout(30,connect=3))
    return await open_download(client,f"http://{vm.ip}:8081/downloads/{download_id}/file",
          headers={"Authorization":f"Bearer {vm.token}"},
          max_bytes=vm.config.download_policy.max_file_mib*MIB,
          on_close=vm.download_streams.release)

@app.post("/vm/{user_id}/uploads")
async def upload_add(user_id: uuid.UUID, request: Request):
    vm = vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409, "Create browser first")
    if not UPLOADS_ON:
        raise HTTPException(403, "Uploads disabled by host policy")
    body = await request.body()
    if len(body) > UP_FILE * MIB:
        raise HTTPException(413, "Upload exceeds the per-file limit")
    async with vm.lock:
        if vms.get(str(user_id)) is not vm or not vm.live():
            raise HTTPException(409, "Browser stopped")
        vm.touched = time.time()
        try:
            return await guest_raw(vm, "POST", "/uploads", content=body, headers={
                "x-upload-name": request.headers.get("x-upload-name", "upload"),
                "x-upload-type": request.headers.get("x-upload-type", "application/octet-stream")})
        except httpx.HTTPError:
            raise HTTPException(502, "Guest unavailable")

@app.get("/vm/{user_id}/uploads")
async def uploads_list(user_id: uuid.UUID):
    vm = vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409, "Create browser first")
    if not UPLOADS_ON:
        raise HTTPException(403, "Uploads disabled by host policy")
    vm.touched = time.time()
    try:
        return await guest_raw(vm, "GET", "/uploads")
    except httpx.HTTPError:
        raise HTTPException(502, "Guest unavailable")

@app.get("/vm/{user_id}/uploads/{upload_id}")
async def upload_stream(user_id: uuid.UUID, upload_id: str):
    if not re.fullmatch(r"[0-9a-f]{1,64}", upload_id):
        raise HTTPException(404, "Upload not found")
    vm = vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409, "Create browser first")
    if not UPLOADS_ON:
        raise HTTPException(403, "Uploads disabled by host policy")
    if vm.upload_streams.locked():
        raise HTTPException(429, "Too many concurrent upload transfers")
    await vm.upload_streams.acquire()
    if vms.get(str(user_id)) is not vm or not vm.live():
        vm.upload_streams.release()
        raise HTTPException(409, "Browser stopped")
    vm.touched = time.time()
    client = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(30, connect=3))
    return await open_upload(client, f"http://{vm.ip}:8081/uploads/{upload_id}",
        headers={"Authorization": f"Bearer {vm.token}"},
        max_bytes=UP_FILE * MIB, on_close=vm.upload_streams.release)

@app.delete("/vm/{user_id}/uploads/{upload_id}")
async def upload_delete(user_id: uuid.UUID, upload_id: str):
    if not re.fullmatch(r"[0-9a-f]{1,64}", upload_id):
        raise HTTPException(404, "Upload not found")
    vm = vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409, "Create browser first")
    if not UPLOADS_ON:
        raise HTTPException(403, "Uploads disabled by host policy")
    vm.touched = time.time()
    try:
        return await guest_raw(vm, "DELETE", f"/uploads/{upload_id}")
    except httpx.HTTPError:
        raise HTTPException(502, "Guest unavailable")

@app.delete("/vm/{user_id}/uploads")
async def uploads_clear(user_id: uuid.UUID):
    vm = vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409, "Create browser first")
    if not UPLOADS_ON:
        raise HTTPException(403, "Uploads disabled by host policy")
    vm.touched = time.time()
    try:
        return await guest_raw(vm, "DELETE", "/uploads")
    except httpx.HTTPError:
        raise HTTPException(502, "Guest unavailable")

@app.post("/vm/{user_id}/call")
async def call(user_id: uuid.UUID, body: Call):
    vm=vms.get(str(user_id))
    if not vm or not vm.live():
        raise HTTPException(409,"Create browser first")
    if body.operation.startswith("download-") and body.operation!="download-list" and not vm.config.download_policy.enabled:
        raise HTTPException(403,"Downloads disabled by user policy")
    if body.operation not in OPERATIONS:
        raise HTTPException(422,"Unknown operation")
    try:
        method,path=path_for(body.operation,body.tab_id)
    except ValueError:
        raise HTTPException(422,"Invalid tab ID")
    async with vm.lock:
        if vms.get(str(user_id)) is not vm or not vm.live():
            raise HTTPException(409,"Browser stopped")
        vm.touched=time.time()
        try:
            return await guest(vm,method,path,body.data)
        except httpx.HTTPError:
            raise HTTPException(502,"Guest unavailable")
        finally:
            vm.touched=time.time()

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    CONTROL.parent.mkdir(exist_ok=True)
    os.chown(CONTROL.parent,10000,10000); CONTROL.parent.chmod(0o700)
    CONTROL.unlink(missing_ok=True)
    s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    s.bind(str(CONTROL)); os.chown(CONTROL,10000,10000); CONTROL.chmod(0o600); s.listen(128)
    uvicorn.Server(uvicorn.Config(app,access_log=False,workers=1,limit_concurrency=64)).run(sockets=[s])
