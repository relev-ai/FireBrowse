"""Ephemeral, session-scoped uploads for web forms. Guest-only and bounded by tmpfs."""
import json
import re
import secrets
import time
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import Response

ID = re.compile(r"[0-9a-f]{8,32}")

class Uploads:
    """Stores uploaded bytes under an opaque id and a small JSON index.

    The bytes live only in the microVM's RAM and are discarded when the browser
    stops. The per-file limit and total quota are enforced before any write so a
    form upload can never exhaust the guest filesystem."""

    def __init__(self, policy, root="/uploads"):
        self.policy = policy
        self.root = Path(root)
        self.index = self.root / "_index.json"

    @property
    def max_file_bytes(self):
        return self.policy.max_file_mib * 1024 * 1024

    @property
    def quota_bytes(self):
        return self.policy.quota_mib * 1024 * 1024

    def _safe(self, upload_id):
        if not ID.fullmatch(str(upload_id)):
            raise HTTPException(404, "Upload not found")
        return str(upload_id)

    def _load(self):
        try:
            data = json.loads(self.index.read_text())
        except (FileNotFoundError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, entries):
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / "_index.tmp"
        tmp.write_text(json.dumps(entries))
        tmp.replace(self.index)

    def _name(self, name):
        cleaned = "".join(ch for ch in (name or "") if ch.isprintable() and ch not in "/\\")
        cleaned = cleaned.strip(" .")[:180]
        return cleaned or "upload"

    def _entry(self, upload_id):
        return self._load().get(upload_id)

    def add(self, name, mime, data):
        if not self.policy.enabled:
            raise HTTPException(403, "Uploads disabled")
        size = len(data)
        if size > self.max_file_bytes:
            raise HTTPException(413, "Upload exceeds the per-file limit")
        entries = self._load()
        used = sum(int(entry["size"]) for entry in entries.values())
        if used + size > self.quota_bytes:
            raise HTTPException(507, "Upload quota exceeded")
        upload_id = secrets.token_hex(8)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / upload_id).write_bytes(data)
        entries[upload_id] = {
            "name": self._name(name),
            "mime": (mime or "application/octet-stream")[:128],
            "size": size,
            "created": time.time(),
        }
        self._save(entries)
        return {"id": upload_id, "name": entries[upload_id]["name"],
                "mime": entries[upload_id]["mime"], "size": size}

    def listing(self):
        entries = self._load()
        return [{"id": key, "name": value["name"], "mime": value["mime"],
                 "size": value["size"], "created": value["created"]}
                for key, value in entries.items()]

    def file(self, upload_id):
        if not self.policy.enabled:
            raise HTTPException(403, "Uploads disabled")
        upload_id = self._safe(upload_id)
        entry = self._entry(upload_id)
        path = self.root / upload_id
        if entry is None or not path.is_file():
            raise HTTPException(404, "Upload not found")
        return Response(path.read_bytes(),
                        media_type=entry.get("mime") or "application/octet-stream")

    async def file_input(self, upload_id):
        if not self.policy.enabled:
            raise HTTPException(403, "Uploads disabled")
        upload_id = self._safe(upload_id)
        entry = self._entry(upload_id)
        path = self.root / upload_id
        if entry is None or not path.is_file():
            raise HTTPException(404, "Upload not found")
        return {"name": entry["name"],
                "mimeType": entry.get("mime") or "application/octet-stream",
                "buffer": path.read_bytes()}

    def remove(self, upload_id):
        if not self.policy.enabled:
            raise HTTPException(403, "Uploads disabled")
        upload_id = self._safe(upload_id)
        entries = self._load()
        if upload_id not in entries:
            return False
        entries.pop(upload_id)
        (self.root / upload_id).unlink(missing_ok=True)
        self._save(entries)
        return True

    def clear(self):
        entries = self._load()
        for key in entries:
            if ID.fullmatch(str(key)):
                (self.root / str(key)).unlink(missing_ok=True)
        self._save({})
        return len(entries)
