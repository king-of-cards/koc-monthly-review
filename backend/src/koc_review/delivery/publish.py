"""Publish backend/output/site/ to Cloudflare Pages with the Direct Upload API (requests; no wrangler).

  PUBLISH=off | cloudflare          off (default): the site is built locally, nothing is uploaded
  CLOUDFLARE_ACCOUNT_ID             the account that owns the Pages project
  CLOUDFLARE_API_TOKEN              an API token with "Cloudflare Pages: Edit" (never logged)
  CLOUDFLARE_PAGES_PROJECT          default koc-monthly-review
  PUBLIC_BASE_URL                   e.g. https://reports.kingofcards.in (default https://<project>.pages.dev)

The upload is the one wrangler makes: an upload token for the project, the assets Cloudflare doesn't
have yet (content-addressed by hash), then a deployment whose manifest maps every path to its hash.
`_headers` goes with the deployment, not as an asset. Login is Cloudflare Access's job.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API = "https://api.cloudflare.com/client/v4"
SPECIAL = {"_headers", "_redirects", "_routes.json"}            # sent with the deployment, not as assets
BUCKET_BYTES = 40 * 1024 * 1024
BUCKET_FILES = 2000
mimetypes.add_type("application/pdf", ".pdf")
mimetypes.add_type("text/plain", ".txt")


class PublishError(Exception):
    pass


@dataclass(frozen=True)
class PublishSettings:
    mode: str = "off"
    account_id: str = ""
    api_token: str = ""
    project: str = "koc-monthly-review"
    base_url: str = ""

    def __repr__(self) -> str:                                  # never print the token
        return (f"PublishSettings(mode={self.mode!r}, account_id={self.account_id!r}, "
                f"api_token={'***' if self.api_token else ''!r}, project={self.project!r}, base_url={self.base_url!r})")

    __str__ = __repr__

    @property
    def on(self) -> bool:
        return self.mode == "cloudflare"

    @property
    def public_url(self) -> str:
        return (self.base_url or f"https://{self.project}.pages.dev").rstrip("/")

    def missing(self) -> list[str]:
        return [k for k, v in (("CLOUDFLARE_ACCOUNT_ID", self.account_id), ("CLOUDFLARE_API_TOKEN", self.api_token),
                               ("CLOUDFLARE_PAGES_PROJECT", self.project)) if not v]

    def urls(self, month: str) -> tuple[str, str]:
        return f"{self.public_url}/{month}/", f"{self.public_url}/{month}/report.pdf"


def publish_settings(env: dict) -> PublishSettings:
    mode = (env.get("PUBLISH") or "off").strip().lower()
    if mode not in ("off", "cloudflare"):
        raise PublishError(f"PUBLISH={mode!r} in .env: use off or cloudflare")
    return PublishSettings(mode=mode, account_id=env.get("CLOUDFLARE_ACCOUNT_ID", ""),
                           api_token=env.get("CLOUDFLARE_API_TOKEN", ""),
                           project=env.get("CLOUDFLARE_PAGES_PROJECT") or "koc-monthly-review",
                           base_url=env.get("PUBLIC_BASE_URL", ""))


def asset_hash(data: bytes, path: Path) -> str:
    """The content address of a file: 32 hex characters of a hash of its base64 text and extension
    (wrangler uses BLAKE3; the blake3 package is used when it is installed, else SHA-256: Cloudflare
    stores the asset under whatever key is sent)."""
    payload = base64.b64encode(data) + path.suffix.lstrip(".").encode()
    try:
        import blake3  # type: ignore[import-not-found]
        return blake3.blake3(payload).hexdigest()[:32]
    except ImportError:
        return hashlib.sha256(payload).hexdigest()[:32]


def site_files(site_dir: Path) -> list[tuple[str, Path]]:
    """('/2026-11/index.html', path), sorted; dot files left out."""
    out = []
    for p in sorted(site_dir.rglob("*")):
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(site_dir).parts):
            out.append(("/" + p.relative_to(site_dir).as_posix(), p))
    return out


def _check(r: Any, what: str) -> Any:
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code >= 400 or not isinstance(body, dict) or not body.get("success", False):
        errs = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in (body or {}).get("errors") or []) \
            if isinstance(body, dict) else ""
        hint = " (check CLOUDFLARE_API_TOKEN has 'Cloudflare Pages: Edit' and CLOUDFLARE_ACCOUNT_ID)" \
            if r.status_code in (401, 403) else ""
        raise PublishError(f"{what} failed: HTTP {r.status_code}{': ' + errs if errs else ''}{hint}")
    return body.get("result")


def publish_site(site_dir: Path, s: PublishSettings, session: Any = None, timeout: float = 120) -> dict:
    """Upload the site as a new production deployment. Returns {id, url (the deployment's own URL),
    public_url, files, uploaded}. Raises PublishError (never with the token in it)."""
    missing = s.missing()
    if missing:
        raise PublishError(f"PUBLISH=cloudflare but these are empty in .env: {', '.join(missing)}")
    if not (site_dir / "index.html").exists():
        raise PublishError(f"{site_dir} has no index.html: build the site first")
    import requests
    http = session or requests.Session()
    project = f"{API}/accounts/{s.account_id}/pages/projects/{s.project}"
    auth = {"Authorization": f"Bearer {s.api_token}"}
    try:
        jwt = (_check(http.get(f"{project}/upload-token", headers=auth, timeout=timeout), "Getting an upload token")
               or {}).get("jwt")
        if not jwt:
            raise PublishError("Getting an upload token failed: no token in Cloudflare's answer")
        up = {"Authorization": f"Bearer {jwt}"}
        files, manifest, specials = {}, {}, {}
        for url_path, p in site_files(site_dir):
            data = p.read_bytes()
            if p.name in SPECIAL and p.parent == site_dir:
                specials[p.name] = data
                continue
            h = asset_hash(data, p)
            manifest[url_path] = h
            files[h] = (data, mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        need = _check(http.post(f"{API}/pages/assets/check-missing", headers=up,
                                json={"hashes": sorted(files)}, timeout=timeout), "Checking which files are new")
        need = list(need or [])
        bucket, size = [], 0
        for h in need + [None]:                                  # None flushes the last bucket
            if h is not None:
                data, ctype = files[h]
                item = {"key": h, "value": base64.b64encode(data).decode(), "metadata": {"contentType": ctype},
                        "base64": True}
            if bucket and (h is None or size + len(item["value"]) > BUCKET_BYTES or len(bucket) >= BUCKET_FILES):
                _check(http.post(f"{API}/pages/assets/upload", headers=up, json=bucket, timeout=timeout),
                       "Uploading files")
                bucket, size = [], 0
            if h is not None:
                bucket.append(item)
                size += len(item["value"])
        _check(http.post(f"{API}/pages/assets/upsert-hashes", headers=up, json={"hashes": sorted(files)},
                         timeout=timeout), "Registering the files")
        form = {"manifest": (None, json.dumps(manifest), "application/json")}
        for name, data in specials.items():
            form[name] = (name, data, "text/plain")
        dep = _check(http.post(f"{project}/deployments", headers=auth, files=form, timeout=timeout),
                     "Creating the deployment") or {}
    except PublishError:
        raise
    except Exception as e:  # noqa: BLE001 - network errors: one message, no headers
        raise PublishError(f"upload to Cloudflare Pages failed: {type(e).__name__}: "
                           f"{str(e).replace(s.api_token, '***') if s.api_token else e}") from None
    return {"id": dep.get("id"), "url": dep.get("url"), "public_url": s.public_url, "files": len(manifest),
            "uploaded": len(need)}


def file_facts(path: Path) -> tuple[int, str]:
    """(size in bytes, SHA-256) of a published file, for the reports table."""
    data = path.read_bytes()
    return len(data), hashlib.sha256(data).hexdigest()
