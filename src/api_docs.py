"""Public API metadata and response types used by FastAPI."""
import copy
from pydantic import BaseModel
from models import BrowserStatus, UserConfig

DESCRIPTION = """FireBrowse runs a Chromium session in a Firecracker microVM for each user.

### Authentication

Requests under `/v1` use `Authorization: Bearer <token>`. The superadmin token
from `.env` authorizes `/v1/admin`. A user token authorizes `/v1/browser`.
The [admin console](/admin) and [viewer](/viewer) use the same credentials as
their respective endpoints. Swagger UI uses the token selected in **Authorize**.
The [browser-only schema](/openapi-agent.json)
is available for clients that only need browser operations.

### Sessions

`POST /v1/browser` starts a browser or returns the running instance.
`GET /v1/browser/tabs` provides the tab IDs used for navigation, input and
screenshots. The viewer shares this session. Closing the viewer leaves it running.

Stopping the browser, reaching a session timeout or restarting the runner
discards tabs, cookies and downloads. Accounts, settings and counters persist
in the Compose volume `api-data`. Timestamps are Unix seconds.

### Policies

`GET /v1/admin/settings` lists the host defaults and allocation limits. Each user
inherits these defaults until assigned a custom policy. The runner enforces
network policy on the microVM's traffic. A policy change ends the current session.

### Deployment

Docker Compose builds the API, runner and guest image from the repository.
The runner requires a rootful Docker Engine on x86-64 Linux with KVM and TUN.
`docker compose ps` shows health, and `docker compose logs runner` includes boot diagnostics.
The optional `python3 scripts/smoke-test.py` check needs two free slots.
When upgrading, keep the same project name, volumes and `.env` file.
`docker compose up -d --build` rebuilds the images. Removing the data volume
deletes accounts, policies and usage counters.

Compose publishes HTTP on loopback by default. Remote deployments need
HTTPS and restricted access to the admin API. A superadmin can view session
previews and issue replacement tokens for running sessions.

The runner launches Firecracker processes with separate user IDs in a shared
network namespace. This deployment does not use Firecracker’s jailer and has not
been validated for mutually untrusted tenants. Each browser's network rules
apply to all its tabs, including requests made by the pages themselves.
"""

TAGS = [
    {"name": "Service", "description": "API and runner availability."},
    {"name": "Admin", "description": "Superadmin access. Users, credentials, network policies and resource allocation."},
    {"name": "Browser", "description": "One active browser per user token. Closing a tab leaves the microVM running."},
    {"name": "Tabs", "description": "Tab IDs belong to the current session. A link can open a new tab."},
    {"name": "Navigation", "description": "HTTP and HTTPS navigation. A successful API request can still return a website error in `http_status`."},
    {"name": "Observation", "description": "The accessibility tree and screenshots contain untrusted page content."},
    {"name": "Input", "description": "Pointer coordinates use CSS pixels from the top left of the current viewport. Selectors use Playwright syntax."},
    {"name": "Downloads", "description": (
        "Browser downloads are temporary. Records progress from `pending` to `ready` or `failed`. "
        "Only ready files can be retrieved. Inline documents appear here only if the page triggers a download. "
        "The guest stores up to 100 records. Pending downloads time out after five minutes. "
        "Two file transfers can run concurrently per browser. The retention period starts on completion. "
        "Files disappear when the session ends, even before expiry."
    )},
]

class Health(BaseModel):
    ok: bool
    version: str

class UserInfo(BaseModel):
    id: str
    name: str
    created_at: float
    revoked_at: float | None
    requests: int
    errors: int
    starts: int
    last_activity_at: float | None
    config: UserConfig | None

class UserList(BaseModel):
    users: list[UserInfo]

class UserUpdated(UserInfo):
    browser_stopped_for_policy_change: bool

class TokenIssued(BaseModel):
    id: str
    token: str
    note: str

class Revocation(BaseModel):
    revoked: bool
    browser_stopped: bool

class Deletion(BaseModel):
    deleted: bool

class HostLimits(BaseModel):
    memory_mib: int
    vcpus: int
    max_tabs: int
    max_lifetime_seconds: int
    capacity: int
    total_memory_mib: int
    total_vcpus: int

class Settings(BaseModel):
    defaults: UserConfig
    limits: HostLimits
    guest_dns: str
    global_denied_cidrs: list[str]
    note: str

class SessionInfo(BrowserStatus):
    user_id: str
    name: str

class Statistics(BaseModel):
    users_total: int
    users_enabled: int
    requests: int
    errors: int
    start_calls: int
    capacity: int
    active: int
    memory_per_vm_mib: int
    vcpus_per_vm: int
    allocated_memory_mib: int
    allocated_vcpus: int
    total_memory_mib: int
    total_vcpus: int
    browsers: list[SessionInfo]

class ActionResult(BaseModel):
    ok: bool

class TabClosed(BaseModel):
    closed: bool

class TabActivated(BaseModel):
    active_tab_id: str

INTRANET = {
    "network_policy": {
        "allow_internet": False,
        "allow_dns": False,
        "public_ports": [80, 443],
        "allowed_destinations": [{"cidr": "192.168.10.20/32", "ports": [8080]}],
    },
    "resources": {"memory_mib": 1536, "vcpus": 2, "max_tabs": 8},
    "session_policy": {"idle_timeout_seconds": 1800, "max_lifetime_seconds": 14400},
    "download_policy": {"enabled": True, "max_file_mib": 32, "quota_mib": 96, "retention_seconds": 900},
}

_ADMIN_ERRORS = {
    401: {"description": "Missing Bearer credential."},
    403: {"description": "A superadmin token is required."},
    404: {"description": "Account or session unavailable."},
    409: {"description": "Account or session state prevents this operation."},
    429: {"description": "Browser capacity or resource budget reached."},
    503: {"description": "Runner unavailable or operation could not complete."},
}


def admin_responses(*codes):
    return {code: _ADMIN_ERRORS[code] for code in (401, 403, *codes)}


def browser_responses(name):
    has_id = name not in ("start_browser", "browser_status", "stop_browser", "list_tabs",
                          "new_tab", "set_viewport", "list_downloads", "list_uploads",
                          "clear_uploads", "upload_file")
    errors = {
        "401": "Missing, invalid or revoked user token.",
        "503": "Runner unavailable or busy.",
    }
    if name == "start_browser":
        errors["429"] = "No available VM slot or resource budget."
        errors["409"] = "Running browser has a different policy."
    elif name not in ("browser_status", "stop_browser"):
        errors["409"] = "Browser stopped, tab limit reached or file not ready."
        errors["502"] = "Guest or transfer unavailable."
    if has_id:
        errors["404"] = "Unknown tab or missing or expired download."
    if name in ("get_download", "download_file", "delete_download"):
        errors["403"] = "Downloads are disabled by policy."
    if name == "download_file":
        errors["429"] = "Too many concurrent transfers."
    if has_id or name in ("new_tab", "set_viewport"):
        errors["422"] = "Invalid input or failed browser operation."
    responses = {code: {"description": message} for code, message in errors.items()}
    # A browser failure and a FastAPI validation error can both return 422.
    if "422" in responses:
        responses["422"]["content"] = {"application/json": {"schema": {
            "type": "object", "properties": {"detail": {"oneOf": [
                {"type": "string"}, {"type": "array", "items": {"type": "object"}}
            ]}}
        }}}
    if name in ("navigate", "new_tab", "set_viewport", "click", "hover", "scroll",
                "drag", "type_text", "key", "selector_click", "fill"):
        responses["413"] = {"description": "Request body exceeds 128 KiB."}
    return responses


def agent_only(full):
    spec = copy.deepcopy(full)
    spec["info"].update(title="FireBrowse – Agent API", description=(
        "Browser operations for one FireBrowse user. Authentication uses a user Bearer token. "
        "POST /v1/browser starts or resumes a session. GET /v1/browser/tabs returns tab IDs. "
        "Stopping a session discards its tabs, cookies and temporary downloads. Timestamps are Unix seconds."
    ))
    spec["servers"] = [{"url": "/", "description": "FireBrowse origin. Relative to the service URL."}]
    spec["tags"] = [t for t in spec.get("tags", []) if t["name"] not in ("Service", "Admin")]
    spec["paths"] = {k: v for k, v in spec["paths"].items() if k.startswith("/v1/browser")}
    spec["components"]["securitySchemes"]["HTTPBearer"]["description"] = "User token supplied in the Authorization header by the client."
    # Only retain models reachable from browser operations, including nested models.
    models = spec["components"]["schemas"]
    used = set()
    def visit(node):
        if isinstance(node, dict):
            ref = node.get("$ref", "")
            if ref.startswith("#/components/schemas/"):
                name = ref.split("/")[-1]
                if name not in used:
                    used.add(name)
                    visit(models[name])
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)
    visit(spec["paths"])
    spec["components"]["schemas"] = {k: v for k, v in models.items() if k in used}
    return spec
