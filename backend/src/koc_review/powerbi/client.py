"""Read-only Power BI REST client.

Only GET requests and POST .../datasets/{id}/executeQueries (a read-only DAX query) are
allowed: any other call is refused before it is sent, so this code can never change
anything in the workspace.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

import requests

BASE_URL = "https://api.powerbi.com/v1.0/myorg"
_EXECUTE_QUERIES = re.compile(r"^(/groups/[^/]+)?/datasets/[^/]+/executeQueries$")


class PowerBIError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None,
                 detail: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail  # " [code] message" from the API, or ""


class PowerBIAuthError(PowerBIError):
    """401: the token was rejected (expired, wrong tenant, missing API permission)."""


class PowerBIPermissionError(PowerBIError):
    """403: logged in, but not allowed to see or query this item."""


class PowerBINotFoundError(PowerBIError):
    """404."""


class DaxQueryError(PowerBIError):
    """The DAX query ran but failed (bad syntax, unsupported function, ...)."""


def _api_error(resp: requests.Response) -> tuple[str | None, str]:
    """(code, message) from a Power BI error body, which has several shapes."""
    try:
        body = resp.json()
    except ValueError:
        return None, (resp.text or "").strip()[:300]
    err = body.get("error", body) if isinstance(body, dict) else {}
    if not isinstance(err, dict):
        return None, str(err)[:300]
    code = err.get("code")
    message = err.get("message") or ""
    # executeQueries puts the DAX engine's message under pbi.error.details
    for d in (err.get("pbi.error") or {}).get("details", []):
        detail = (d.get("detail") or {}).get("value")
        if detail:
            message = f"{message} {detail}".strip()
    return code, message[:500]


def clean_row(row: dict[str, Any]) -> dict[str, Any]:
    """'[Name]' / 'Table[Name]' keys from executeQueries -> 'Name'."""
    return {k.rsplit("[", 1)[-1].rstrip("]"): v for k, v in row.items()}


class PowerBIClient:
    def __init__(self, token_provider: Callable[[], str], session: requests.Session | None = None,
                 base_url: str = BASE_URL, max_retries: int = 4, backoff: float = 2.0,
                 timeout: float = 120, sleep: Callable[[float], None] = time.sleep):
        self._token = token_provider
        self._session = session or requests.Session()
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff = backoff
        self.timeout = timeout
        self._sleep = sleep

    # ---------- transport ----------
    @staticmethod
    def _check_read_only(method: str, path: str) -> None:
        if method == "GET":
            return
        if method == "POST" and _EXECUTE_QUERIES.match(path):
            return
        raise ValueError(f"Refusing {method} {path}: this client is read-only "
                         "(GET and POST datasets/{id}/executeQueries only).")

    def _wait_time(self, resp: requests.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After", "")
        if retry_after.isdigit():
            return min(float(retry_after), 300.0)
        return self.backoff * (2 ** attempt)

    def _request(self, method: str, path: str, what: str, json: dict | None = None) -> Any:
        self._check_read_only(method, path)
        for attempt in range(self.max_retries + 1):
            resp = self._session.request(
                method, self.base_url + path, json=json, timeout=self.timeout,
                headers={"Authorization": f"Bearer {self._token()}"})
            if resp.status_code == 429 and attempt < self.max_retries:
                self._sleep(self._wait_time(resp, attempt))
                continue
            break
        if resp.status_code < 400:
            return resp.json() if resp.content else None

        code, message = _api_error(resp)
        tail = f" [{code}] {message}".rstrip() if code or message else ""
        status = resp.status_code
        if status == 401:
            raise PowerBIAuthError(
                f"Power BI rejected the login (401) while {what}. Run: python -m koc_review login."
                f"{tail}", status, code, tail)
        if status == 403:
            raise PowerBIPermissionError(f"Access denied (403) while {what}.{tail}", status, code, tail)
        if status == 404:
            raise PowerBINotFoundError(f"Not found (404) while {what}.{tail}", status, code, tail)
        if status == 429:
            raise PowerBIError(f"Rate limited (429) while {what}; gave up after "
                               f"{self.max_retries} retries. Try again later.", status, code, tail)
        raise PowerBIError(f"Power BI error {status} while {what}.{tail}", status, code, tail)

    def _get_list(self, path: str, what: str) -> list[dict]:
        return (self._request("GET", path, what) or {}).get("value", [])

    # ---------- API ----------
    def list_reports(self, workspace_id: str) -> list[dict]:
        return self._get_list(f"/groups/{workspace_id}/reports", "listing reports in the workspace")

    def report_pages(self, workspace_id: str, report_id: str, report_name: str = "") -> list[dict]:
        label = f"report '{report_name}'" if report_name else f"report {report_id}"
        return self._get_list(f"/groups/{workspace_id}/reports/{report_id}/pages",
                              f"listing pages of {label}")

    def list_datasets(self, workspace_id: str) -> list[dict]:
        return self._get_list(f"/groups/{workspace_id}/datasets", "listing datasets in the workspace")

    def latest_refresh(self, workspace_id: str, dataset_id: str) -> str | None:
        """When the dataset's newest completed refresh ended (ISO, UTC), or None if it has none (GET only)."""
        rows = self._get_list(f"/groups/{workspace_id}/datasets/{dataset_id}/refreshes?$top=5",
                              f"reading the refresh history of dataset {dataset_id}")
        done = [r.get("endTime") for r in rows if r.get("status") == "Completed" and r.get("endTime")]
        return max(done) if done else None

    def execute_query(self, workspace_id: str, dataset_id: str, dax: str,
                      dataset_name: str = "") -> list[dict]:
        """Run one DAX query; returns its rows with clean column names."""
        label = f"'{dataset_name}'" if dataset_name else dataset_id
        body = {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}}
        try:
            data = self._request("POST", f"/groups/{workspace_id}/datasets/{dataset_id}/executeQueries",
                                 f"querying dataset {label}", json=body)
        except PowerBIPermissionError as e:
            raise PowerBIPermissionError(
                f"No Build permission on dataset {label} (403), or the tenant setting "
                f"'Dataset Execute Queries REST API' is off.{e.detail}",
                e.status, e.code, e.detail) from None
        except PowerBIError as e:
            if e.status == 400:
                raise DaxQueryError(f"DAX query failed on dataset {label}:{e.detail or ' (no details)'}",
                                    e.status, e.code, e.detail) from None
            raise
        result = (data or {}).get("results", [{}])[0]
        if result.get("error"):
            msg = result["error"].get("message") or str(result["error"])
            raise DaxQueryError(f"DAX query failed on dataset {label}: {msg}", 400)
        tables = result.get("tables") or [{}]
        return [clean_row(r) for r in tables[0].get("rows", [])]
