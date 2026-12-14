"""Public cover URL helper, optional Repliz Storage upload, and link-in-bio updater."""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)


def build_public_cover_url(base_url: str, plan_date: str, slot: int) -> str:
    """Build deterministic public HTTPS URL (e.g. GitHub Pages gh-pages branch)."""
    clean_base = (base_url or "").strip().rstrip("/")
    if not clean_base:
        return ""
    return f"{clean_base}/covers/{plan_date}/slot-{slot}.jpg"


def upload_to_repliz_storage(
    file_path: Path,
    *,
    api_base: str,
    access_key: str,
    secret_key: str,
) -> str:
    """Upload a local JPEG via Repliz 3-step Storage API and return its public URL."""
    token = base64.b64encode(f"{access_key}:{secret_key}".encode("utf-8")).decode("ascii")
    auth_headers = {"Authorization": f"Basic {token}"}
    data = file_path.read_bytes()

    with httpx.Client(timeout=30.0) as client:
        # Step 1: init
        init_resp = client.post(
            f"{api_base.rstrip('/')}/storage/file/init",
            headers={**auth_headers, "Content-Type": "application/json"},
            json={
                "filename": file_path.name,
                "size": len(data),
                "mimetype": "image/jpeg",
            },
        )
        init_resp.raise_for_status()
        init_data = init_resp.json()
        file_id = init_data["id"]
        presigned_url = init_data["upload"]
        public_url = init_data["url"]

        # Step 2: PUT binary without Authorization header
        put_resp = client.put(
            presigned_url,
            headers={"Content-Type": "image/jpeg"},
            content=data,
        )
        put_resp.raise_for_status()

        # Step 3: complete
        comp_resp = client.post(
            f"{api_base.rstrip('/')}/storage/file/{file_id}/complete",
            headers=auth_headers,
        )
        comp_resp.raise_for_status()

    return str(public_url)


def update_linkinbio(
    linkinbio_path: Path,
    *,
    plan_date: str,
    slot: int,
    title: str,
    company: str,
    url: str,
    max_entries: int = 30,
) -> None:
    """Prepend latest article URL to data/linkinbio.json for Instagram Link-in-Bio."""
    linkinbio_path.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    if linkinbio_path.exists():
        try:
            loaded = json.loads(linkinbio_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                entries = loaded
        except json.JSONDecodeError:
            entries = []

    entries = [e for e in entries if e.get("url") != url]
    entries.insert(
        0,
        {
            "date": plan_date,
            "slot": slot,
            "title": title,
            "company": company,
            "url": url,
        },
    )
    linkinbio_path.write_text(
        json.dumps(entries[:max_entries], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
