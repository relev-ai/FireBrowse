from typing import Annotated, Literal
from ipaddress import IPv4Network
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

Port = Annotated[int, Field(ge=1, le=65535)]
Ports = Annotated[list[Port], Field(min_length=1, max_length=15)]

class Destination(Strict):
    """IPv4 network and permitted TCP ports. A /32 selects a single host."""
    cidr: IPv4Network
    ports: Ports

class NetworkPolicy(Strict):
    """Public access covers the configured TCP ports. Private networks require explicit destinations.
    The DNS switch permits the configured resolver on UDP and TCP port 53.
    Global deny rules take precedence, including loopback, link-local, peer VM ranges,
    the runner network, reserved ranges and FB_DENY_CIDRS. IPv6 is disabled."""
    allow_internet: bool = True
    allow_dns: bool = True
    public_ports: Ports = Field(default_factory=lambda: [80, 443], json_schema_extra={"default": [80, 443]})
    allowed_destinations: list[Destination] = Field(default_factory=list, max_length=64, json_schema_extra={"default": []})

class Resources(Strict):
    """Per-browser allocations are subject to host ceilings and the remaining VM, memory and CPU budgets."""
    memory_mib: int = Field(default=1536, ge=768, le=8192)
    vcpus: int = Field(default=2, ge=1, le=8)
    max_tabs: int = Field(default=12, ge=1, le=32)

class SessionPolicy(Strict):
    """Both timeouts are in seconds. Idle timeout cannot exceed maximum lifetime."""
    idle_timeout_seconds: int = Field(default=1800, ge=60, le=86400)
    max_lifetime_seconds: int = Field(default=14400, ge=60, le=86400)

    @model_validator(mode="after")
    def check_timeouts(self):
        if self.idle_timeout_seconds > self.max_lifetime_seconds:
            raise ValueError("Idle timeout cannot exceed maximum lifetime")
        return self

class DownloadPolicy(Strict):
    """Temporary storage uses guest RAM. The quota applies during transfer, including partial files.
    The per-file limit is checked at completion and cannot exceed the quota.
    Retention ends early if the browser stops."""
    enabled: bool = True
    max_file_mib: int = Field(default=32, ge=1, le=256)
    quota_mib: int = Field(default=96, ge=1, le=256)
    retention_seconds: int = Field(default=900, ge=60, le=86400)

    @model_validator(mode="after")
    def check_quota(self):
        if self.max_file_mib > self.quota_mib:
            raise ValueError("Maximum file size cannot exceed download quota")
        return self

class UploadPolicy(Strict):
    """Ephemeral upload storage uses guest RAM. The per-file limit is checked on
    upload and cannot exceed the quota. Files are cleared when the browser stops."""
    enabled: bool = True
    max_file_mib: int = Field(default=32, ge=1, le=256)
    quota_mib: int = Field(default=96, ge=1, le=256)

    @model_validator(mode="after")
    def check_upload_quota(self):
        if self.max_file_mib > self.quota_mib:
            raise ValueError("Maximum file size cannot exceed upload quota")
        return self

class UserConfig(Strict):
    """A complete per-user policy. Omitted fields use the schema defaults."""
    resources: Resources = Field(default_factory=Resources)
    network_policy: NetworkPolicy = Field(default_factory=NetworkPolicy)
    session_policy: SessionPolicy = Field(default_factory=SessionPolicy)
    download_policy: DownloadPolicy = Field(default_factory=DownloadPolicy)

class NewUser(Strict):
    """An omitted or null config inherits the current host defaults."""
    name: str = Field(min_length=1, max_length=100)
    config: UserConfig | None = None

class UserUpdate(Strict):
    """Omit config to keep the current policy. An explicit null restores host defaults."""
    name: str | None = Field(default=None, min_length=1, max_length=100)
    # Omitted: keep settings. Explicit null: inherit host defaults.
    config: UserConfig | None = None

class VMStart(Strict):
    config: UserConfig | None = None

class Navigate(Strict):
    url: HttpUrl

class NewTab(Strict):
    url: HttpUrl | None = None

class Point(Strict):
    x: int = Field(ge=0, le=1919)
    y: int = Field(ge=0, le=1079)

class Click(Point):
    button: Literal["left", "right", "middle"] = "left"
    count: int = Field(default=1, ge=1, le=2)

class Drag(Strict):
    start: Point
    end: Point

class TypeText(Strict):
    text: str = Field(min_length=1, max_length=16000)

class Key(Strict):
    key: str = Field(min_length=1, max_length=60)

class Scroll(Strict):
    dx: int = Field(default=0, ge=-5000, le=5000)
    dy: int = Field(default=600, ge=-5000, le=5000)

class SelectorClick(Strict):
    selector: str = Field(min_length=1, max_length=512)

class Fill(SelectorClick):
    text: str = Field(max_length=16000)

class Upload(Strict):
    """Attach previously uploaded files to one file input, identified by selector."""
    selector: str = Field(min_length=1, max_length=512)
    uploads: list[str] = Field(min_length=1, max_length=32)

class Viewport(Strict):
    width: int = Field(default=1280, ge=320, le=1920)
    height: int = Field(default=800, ge=240, le=1080)

# Method, fixed guest route, whether this is tab-specific.
OPERATIONS = {
    "download-list": ("GET", "/downloads", False),
    "download-info": ("GET", "", True),
    "download-delete": ("DELETE", "", True),
    "list": ("GET", "/tabs", False),
    "new": ("POST", "/tabs", False),
    "viewport": ("POST", "/viewport", False),
    "close": ("DELETE", "", True),
    "activate": ("POST", "/activate", True),
    "navigate": ("POST", "/navigate", True),
    "snapshot": ("GET", "/snapshot", True),
    "screenshot": ("GET", "/screenshot", True),
    "click": ("POST", "/click", True),
    "hover": ("POST", "/hover", True),
    "drag": ("POST", "/drag", True),
    "type": ("POST", "/type", True),
    "key": ("POST", "/key", True),
    "scroll": ("POST", "/scroll", True),
    "selector-click": ("POST", "/selector-click", True),
    "fill": ("POST", "/fill", True),
    "back": ("POST", "/back", True),
    "forward": ("POST", "/forward", True),
    "reload": ("POST", "/reload", True),
    "upload": ("POST", "/upload", True),
}


class TabInfo(BaseModel):
    id: str
    url: str
    title: str
    active: bool
    http_status: int | None = None
    navigation_ok: bool | None = None
    download_started: bool | None = None

class TabsResponse(BaseModel):
    tabs: list[TabInfo]
    active_tab_id: str | None
    viewport: Viewport

class SnapshotResponse(TabInfo):
    aria: str
    truncated: bool

class BrowserStatus(BaseModel):
    status: Literal["running", "stopped"]
    id: str | None = None
    created_at: float | None = None
    last_activity_at: float | None = None
    memory_mib: int | None = None
    vcpus: int | None = None
    uptime_seconds: int | None = None
    vmm_rss_mib: float | None = None
    max_tabs: int | None = None

class UserCreated(BaseModel):
    id: str
    name: str
    token: str
    note: str


class DownloadInfo(BaseModel):
    """A session-scoped download. Timestamps are Unix seconds."""
    id: str
    filename: str
    status: Literal["pending", "ready", "failed"]
    created_at: float
    size_bytes: int | None = None
    expires_at: float | None = None
    error: str | None = None

class DownloadsResponse(BaseModel):
    policy: DownloadPolicy
    downloads: list[DownloadInfo]
    used_bytes: int
    quota_bytes: int

class UploadInfo(BaseModel):
    """A session-scoped upload descriptor. created is a Unix timestamp."""
    id: str
    name: str
    mime: str
    size: int

class UploadsCleared(BaseModel):
    cleared: int
