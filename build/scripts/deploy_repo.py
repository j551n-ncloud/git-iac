"""Reading the deploy repo over the GitLab API, shared by the script that
bumps its pins (open_deploy_mr.py) and the scan that judges them
(check_image_cves.py).

Its own module so that the scan job does not have to import the MR
script, which needs pyyaml. Every call takes the caller's session.

It only ever GETs, and it is the only code of the scan which reads the
deploy token. The scan runs on a timer, so its code and job definition do
not use the token which opens merge requests (tests/test_pipeline.py
holds them to that). GitLab still gives a project variable to every job
unless you scope it.
"""
from __future__ import annotations

import os
import re

import requests


def get_file_at_ref(session, base: str, headers: dict, path: str, ref: str) -> str | None:
    encoded = requests.utils.quote(path, safe="")
    resp = session.get(f"{base}/repository/files/{encoded}/raw", headers=headers, params={"ref": ref}, timeout=15)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.text


def list_tree(session, base: str, headers: dict, params: dict) -> list[dict]:
    """Every entry of a repository tree listing, following pages. One page
    is 100 entries, and a recursive listing of compose/ can pass that
    before anyone notices that a stack is missing."""
    entries: list[dict] = []
    page = 1
    while True:
        resp = session.get(f"{base}/repository/tree", headers=headers, timeout=15,
                           params={**params, "per_page": 100, "page": page})
        if resp.status_code == 404:
            return entries
        resp.raise_for_status()
        batch = resp.json()
        entries.extend(batch)
        if len(batch) < 100:
            return entries
        page += 1


def list_compose_files(session, base: str, headers: dict, ref: str = "main") -> list[str]:
    """Every compose/*/docker-compose.yml in the deploy repo at `ref`."""
    entries = list_tree(session, base, headers, {"path": "compose", "ref": ref, "recursive": "true"})
    return sorted(e["path"] for e in entries
                  if e["type"] == "blob" and e["path"].endswith("/docker-compose.yml"))


def configured() -> bool:
    """Whether there is a token to read the deploy repo with."""
    return bool(os.environ.get("DEPLOY_READ_TOKEN"))


def read_compose_files(session) -> tuple[dict[str, str], str]:
    """({path: content} of every compose file, problem). The scan's whole
    view of the deploy repo: it gets contents, never the token.

    `problem` says why nothing could be read."""
    token = os.environ.get("DEPLOY_READ_TOKEN")
    if not token:
        return {}, "DEPLOY_READ_TOKEN is empty"
    path = (os.environ.get("DEPLOY_READ_PROJECT_PATH")
            or os.environ.get("DEPLOY_PROJECT_PATH") or "services/deploy")
    ref = os.environ.get("CVE_DEPLOY_REF", "main")
    base = f"{os.environ['CI_API_V4_URL']}/projects/{requests.utils.quote(path, safe='')}"
    headers = {"PRIVATE-TOKEN": token}
    contents: dict[str, str] = {}
    try:
        files = list_compose_files(session, base, headers, ref)
        if not files:
            # A token without access gets a 404, which lists as empty.
            return {}, (f"no compose/*/docker-compose.yml could be read in {path} at {ref}: "
                        "check the path, the ref and the access of the token")
        for file in files:
            content = get_file_at_ref(session, base, headers, file, ref)
            if content is None:
                return {}, f"{file} in {path} is not readable"
            contents[file] = content
    except requests.RequestException as exc:
        return {}, f"{path} could not be read ({exc})"
    return contents, ""
