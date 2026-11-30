#!/usr/bin/env python3
"""Daily CVE check for the images this repo builds, opening a GitLab
issue per affected image. Deck card 24.

Two backends, picked by CVE_BACKEND:

  trivy (default)  Reads which images services/deploy has pinned right
                   now (compose `image:` lines under this build's
                   registry path), and runs `trivy image` on each one
                   straight from the registry, by digest or tag. Works
                   with any registry: GitLab's own, zot, Harbor.
  harbor           Reads Harbor's `scan_overview` over the API instead of
                   re-pulling hundreds of MB nightly to recompute what
                   Harbor already computed. Needs a Harbor registry with
                   scanning on. Scope is this repo's submodules (the
                   image_names.txt the CI job writes), not the whole
                   project, which also holds images nothing here builds.

Both end in the same findings structure and the same issue logic: one
issue per image, updated in place, closed once the image is clean.

CVE_ISSUE_ON picks the gate: `fixable` (default, a patched version
exists) or `critical`. The card said critical; fixable is the default
because it is the actionable one - dashboard-api sits at 0 Critical
and 0 fixable but 45 High, which a Critical gate calls green.

Registry settings: REGISTRY_URL REGISTRY_PROJECT REGISTRY_USER
REGISTRY_PASSWORD, the old HARBOR_* names, or inside GitLab CI the
instance's own registry (see registry.py).

Required env (both):    BUILD_API_TOKEN CI_API_V4_URL
Required env (trivy):   DEPLOY_READ_TOKEN, a read-only token on the deploy
                        project. Deliberately not the token that opens
                        merge requests there: a scheduled job must not
                        hold that one.
Optional env: CVE_ISSUE_ON (fixable|critical), CVE_PROJECT_PATH,
  CVE_BACKEND (trivy|harbor), TRIVY_SEVERITY (default HIGH,CRITICAL),
  TRIVY (binary), CVE_IMAGE_NAMES (space separated, restricts the trivy
  backend), DEPLOY_READ_PROJECT_PATH (default services/deploy),
  CVE_DEPLOY_REF (default main). Trivy itself reads TRIVY_CACHE_DIR,
  TRIVY_INSECURE, TRIVY_DB_REPOSITORY.
"""
from __future__ import annotations

import os
import re
import sys

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import registry  # noqa: E402
import trivy_findings  # noqa: E402

LABEL = "cve-scan"
SESSION = requests.Session()
SEVERITY_ORDER = ["Critical", "High", "Medium", "Low", "Unknown"]


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default if default is not None else "")
    if not value:
        print(f"{name} is empty - see .gitlab-ci.yml's header comment.", file=sys.stderr)
        sys.exit(1)
    return value


def load_image_names(path: str = "image_names.txt") -> list[str]:
    """One image name per line, written by the CI job from
    discover-images.sh - the same discovery build-and-push uses, so an
    image is scanned for exactly as long as it is built."""
    if not os.path.exists(path):
        return []
    seen = []
    for line in open(path):
        name = line.strip()
        if name and name not in seen:
            seen.append(name)
    return seen


# buildx pushes its layer cache as a tag in the same repository, at the
# same moment as the image. It is not an image, Harbor never scans it,
# and it is frequently the NEWEST artifact - so taking the newest
# blindly checked the cache and reported "no completed scan" for the two
# images with the most CVE history.
CACHE_TAGS = {"buildcache"}


def latest_artifact(harbor: str, project: str, auth, name: str) -> dict | None:
    """Newest pushed real image for one repository, with its scan
    results - skipping layer-cache tags."""
    repo = requests.utils.quote(name, safe="")
    url = f"https://{harbor}/api/v2.0/projects/{project}/repositories/{repo}/artifacts"
    resp = SESSION.get(url, auth=auth, timeout=30, params={
        "page_size": 20, "sort": "-push_time", "with_scan_overview": "true"})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    for artifact in resp.json():
        tags = {t["name"] for t in (artifact.get("tags") or [])}
        if tags and not tags <= CACHE_TAGS:
            return artifact
    return None


def scan_summary(artifact: dict) -> dict | None:
    """Harbor nests this under a mime type that has changed between
    versions, so take whichever key is present rather than hardcoding
    one and silently reporting zero findings when it changes."""
    overview = artifact.get("scan_overview") or {}
    for value in overview.values():
        summary = value.get("summary") or {}
        return {
            "scan_status": value.get("scan_status"),
            "total": summary.get("total", 0),
            "fixable": summary.get("fixable", 0),
            "severity": summary.get("summary", {}),
        }
    return None


def issue_body(name: str, tag: str, scan: dict, gate: str, source: str = "harbor",
               refs: list[str] | None = None) -> str:
    sev = scan["severity"]
    rows = [f"- {k}: {sev[k]}" for k in SEVERITY_ORDER if sev.get(k)]
    if source == "trivy":
        intro = [f"Trivy scan of the `{name}` image pinned in the deploy repo "
                 f"(severities {os.environ.get('TRIVY_SEVERITY', trivy_findings.DEFAULT_SEVERITY)} "
                 "only, so the total is not an all-severity count):",
                 "",
                 *(f"- scanned: `{r}`" for r in (refs or [tag]))]
    else:
        intro = [f"Harbor's Trivy scan of the newest `{name}` image:",
                 "",
                 f"- tag: `{tag}`"]
    top = []
    if scan.get("findings"):
        top = ["", "Worst findings:", "", "```",
               trivy_findings.format_summary(name, scan, limit=10).split("\n", 1)[1],
               "```"]
    return "\n".join([
        *intro,
        f"- total findings: {scan['total']}",
        f"- **fixable: {scan['fixable']}**",
        "",
        "Severity breakdown:",
        *(rows or ["- (none)"]),
        *top,
        "",
        f"Opened because `CVE_ISSUE_ON={gate}` matched. A fixable finding means a "
        "patched version exists upstream, so the fix is a dependency or base-image "
        "bump in the submodule, then a rebuild.",
        "",
        "This issue is updated in place by each daily run and closed automatically "
        "once the image is clean, so it always reflects the current image "
        "rather than the day it was opened.",
        "",
        f"_Opened automatically by services/build "
        f"({os.environ.get('CI_PIPELINE_URL', 'local run')})._",
    ])


def find_issue(base: str, headers: dict, title: str) -> dict | None:
    resp = SESSION.get(f"{base}/issues", headers=headers, timeout=15,
                       params={"labels": LABEL, "search": title, "in": "title",
                               "state": "all", "per_page": 20})
    resp.raise_for_status()
    for issue in resp.json():
        if issue["title"] == title:
            return issue
    return None


def upsert_issue(base: str, headers: dict, title: str, body: str) -> None:
    existing = find_issue(base, headers, title)
    if existing is None:
        resp = SESSION.post(f"{base}/issues", headers=headers, timeout=15,
                            data={"title": title, "description": body, "labels": LABEL})
        resp.raise_for_status()
        print(f"  opened issue #{resp.json()['iid']}: {title}")
        return
    resp = SESSION.put(f"{base}/issues/{existing['iid']}", headers=headers, timeout=15,
                       data={"description": body, "state_event": "reopen"})
    resp.raise_for_status()
    state = "reopened" if existing["state"] == "closed" else "updated"
    print(f"  {state} issue #{existing['iid']}: {title}")


def close_issue_if_open(base: str, headers: dict, title: str) -> None:
    """Only ever closes an issue carrying this automation's own label -
    a human's issue about the same image is not this job's to tidy."""
    existing = find_issue(base, headers, title)
    if existing is None or existing["state"] == "closed":
        return
    SESSION.post(f"{base}/issues/{existing['iid']}/notes", headers=headers, timeout=15,
                 data={"body": "Newest image is clean - closing automatically."}).raise_for_status()
    resp = SESSION.put(f"{base}/issues/{existing['iid']}", headers=headers, timeout=15,
                       data={"state_event": "close"})
    resp.raise_for_status()
    print(f"  closed issue #{existing['iid']}: {title}")


def pinned_images(content: str, repo: str) -> list[tuple[str, str]]:
    """(image name, scannable ref) for every compose `image:` line under
    `repo` (the registry path prefix, see registry.py). A digest pin wins
    over the tag, because it is what actually runs. Lines with Jinja in
    them are skipped, they are not references yet."""
    pattern = re.compile(
        r"^\s*image:\s*['\"]?" + re.escape(repo) + r"/([^\s:@'\"{}]+)"
        r"(?::([^\s@'\"{}]+))?(?:@(sha256:[0-9a-f]{64}))?['\"]?\s*(?:#.*)?$",
        re.MULTILINE)
    out = []
    for name, tag, digest in pattern.findall(content):
        if digest:
            out.append((name, f"{repo}/{name}@{digest}"))
        else:
            out.append((name, f"{repo}/{name}:{tag or 'latest'}"))
    return out


def deployed_refs(repo: str, wanted: list[str] | None) -> dict[str, list[str]]:
    """name -> distinct refs pinned in the deploy repo's compose files on
    its main branch. Read-only: a token that can list the tree and read
    raw files, nothing more."""
    api = env("CI_API_V4_URL")
    token = env("DEPLOY_READ_TOKEN")
    project = requests.utils.quote(
        os.environ.get("DEPLOY_READ_PROJECT_PATH", "services/deploy"), safe="")
    ref = os.environ.get("CVE_DEPLOY_REF", "main")
    base, headers = f"{api}/projects/{project}", {"PRIVATE-TOKEN": token}
    resp = SESSION.get(f"{base}/repository/tree", headers=headers, timeout=15,
                       params={"path": "compose", "ref": ref, "recursive": "true",
                               "per_page": 100})
    if resp.status_code == 404:
        return {}
    resp.raise_for_status()
    paths = sorted(e["path"] for e in resp.json()
                   if e["type"] == "blob" and e["path"].endswith("/docker-compose.yml"))
    found: dict[str, list[str]] = {}
    for path in paths:
        raw = SESSION.get(f"{base}/repository/files/{requests.utils.quote(path, safe='')}/raw",
                          headers=headers, params={"ref": ref}, timeout=15)
        if raw.status_code == 404:
            continue
        raw.raise_for_status()
        for name, image_ref in pinned_images(raw.text, repo):
            if wanted and name not in wanted:
                continue
            refs = found.setdefault(name, [])
            if image_ref not in refs:
                refs.append(image_ref)
    return found


def settle(base: str, headers: dict, name: str, tag: str, scan: dict, gate: str,
           source: str, refs: list[str] | None = None) -> bool:
    """The part both backends share: apply the gate, then open, update
    or close the image's issue. True if the image has findings."""
    critical = scan["severity"].get("Critical", 0)
    hit = scan["fixable"] > 0 if gate == "fixable" else critical > 0
    title = f"CVEs in {name}"
    summary = f"{scan['total']} total, {scan['fixable']} fixable, {critical} critical"
    if hit:
        print(f"  {name}:{tag}: {summary}")
        upsert_issue(base, headers, title, issue_body(name, tag, scan, gate, source, refs))
    else:
        print(f"  {name}:{tag}: clean by {gate} ({summary})")
        close_issue_if_open(base, headers, title)
    return hit


def scan_with_trivy(base: str, headers: dict, gate: str) -> int:
    """Returns the process exit status: 1 if any scan could not run, so
    an expired registry password shows up as a red job instead of a
    quiet 'clean'."""
    reg = registry.resolve()
    severity = os.environ.get("TRIVY_SEVERITY", trivy_findings.DEFAULT_SEVERITY)
    binary = os.environ.get("TRIVY", "trivy")
    wanted = os.environ.get("CVE_IMAGE_NAMES", "").split() or load_image_names()
    pinned = deployed_refs(reg.repo, wanted)
    if not pinned:
        print(f"no image under {reg.repo}/ is pinned in the deploy repo - nothing to scan.")
        return 0

    findings = errors = 0
    for name in sorted(pinned):
        refs = pinned[name]
        summaries = []
        for ref in refs:
            try:
                report = trivy_findings.run_trivy(ref, severity, binary, reg.user, reg.password)
            except trivy_findings.TrivyError as e:
                # An unscanned image is unknown, not safe: leave its
                # issue as it is and fail the job.
                print(f"  ! {name}: {e}", file=sys.stderr)
                errors += 1
                continue
            summaries.append(trivy_findings.summarize(report))
        if not summaries:
            continue
        scan = trivy_findings.merge_worst(summaries)
        tag = refs[0][len(reg.repo) + 1 + len(name):].lstrip(":@")
        if settle(base, headers, name, tag, scan, gate, "trivy", refs):
            findings += 1
    print(f"\n{findings} of {len(pinned)} image(s) have findings"
          + (f", {errors} scan(s) failed." if errors else "."))
    return 1 if errors else 0


def scan_with_harbor(base: str, headers: dict, gate: str, names: list[str]) -> int:
    reg = registry.resolve()
    if reg.source == "gitlab":
        print("CVE_BACKEND=harbor needs a Harbor registry: set REGISTRY_URL and "
              "REGISTRY_PROJECT (or HARBOR_URL and HARBOR_PROJECT). "
              "Use CVE_BACKEND=trivy for the GitLab registry.", file=sys.stderr)
        return 1
    harbor, project = reg.url, reg.project
    auth = (reg.user, reg.password)

    findings = 0
    for name in names:
        artifact = latest_artifact(harbor, project, auth, name)
        if artifact is None:
            print(f"  {name}: not in Harbor yet - skipping.")
            continue
        tags = [t["name"] for t in (artifact.get("tags") or [])]
        tag = tags[0] if tags else "<untagged>"
        scan = scan_summary(artifact)
        if scan is None or scan["scan_status"] != "Success":
            # Not a clean bill of health: an unscanned image is unknown,
            # not safe, and saying nothing would read as the latter.
            print(f"  ! {name}:{tag}: no completed scan in Harbor "
                  f"(status={scan['scan_status'] if scan else 'none'}).", file=sys.stderr)
            continue
        if settle(base, headers, name, tag, scan, gate, "harbor"):
            findings += 1

    print(f"\n{findings} of {len(names)} image(s) have findings.")
    return 0


def backend() -> str:
    value = os.environ.get("CVE_BACKEND", "").strip().lower() or "trivy"
    if value not in ("trivy", "harbor"):
        print(f"CVE_BACKEND must be 'trivy' or 'harbor', got {value!r}", file=sys.stderr)
        sys.exit(1)
    return value


def main() -> None:
    chosen = backend()
    names = load_image_names()
    # Harbor needs the list (it has no other idea which images are this
    # repo's). Trivy takes it from what is deployed, the list only narrows.
    if chosen == "harbor" and not names:
        print("no images discovered - nothing to scan.")
        return

    gate = os.environ.get("CVE_ISSUE_ON", "fixable")
    if gate not in ("fixable", "critical"):
        print(f"CVE_ISSUE_ON must be 'fixable' or 'critical', got {gate!r}", file=sys.stderr)
        sys.exit(1)

    api = env("CI_API_V4_URL")
    token = env("BUILD_API_TOKEN")
    path = requests.utils.quote(os.environ.get("CVE_PROJECT_PATH", "services/build"), safe="")
    base, headers = f"{api}/projects/{path}", {"PRIVATE-TOKEN": token}

    print(f"backend: {chosen}")
    try:
        if chosen == "harbor":
            code = scan_with_harbor(base, headers, gate, names)
        else:
            code = scan_with_trivy(base, headers, gate)
    except registry.RegistryConfigError as e:
        print(str(e), file=sys.stderr)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
