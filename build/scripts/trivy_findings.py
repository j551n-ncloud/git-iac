#!/usr/bin/env python3
"""Run Trivy against an image in a registry and map its JSON report to
the findings structure check_image_cves.py already uses for Harbor:

    {"scan_status": "Success", "total": n, "fixable": n,
     "severity": {"Critical": n, "High": n, ...}}

so the issue logic (one issue per image, update in place, close when
clean) is shared by both CVE backends and does not know which one ran.

`total` counts what Trivy reported at the configured severities, so with
the default HIGH,CRITICAL it is not comparable to Harbor's all-severity
total. `fixable` counts findings that have a FixedVersion.

Also a small CLI for the build-time check (trivy-check job):

    trivy_findings.py [--fail-on CRITICAL[,HIGH]] report.json [...]

prints a per-image summary and the findings, and exits 1 only if a
finding at a --fail-on severity exists. Without --fail-on it exits 0.

Stdlib only. Scans straight from the registry (--image-src remote), so
no local container daemon is involved.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

SEVERITY_ORDER = ["Critical", "High", "Medium", "Low", "Unknown"]
DEFAULT_SEVERITY = "HIGH,CRITICAL"


class TrivyError(Exception):
    pass


def summarize(report: dict) -> dict:
    """Trivy JSON -> the Harbor-shaped summary, plus the raw rows under
    "findings" for logs and issue text."""
    severity: dict[str, int] = {}
    findings = []
    total = fixable = 0
    for result in report.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            total += 1
            sev = (v.get("Severity") or "UNKNOWN").capitalize()
            severity[sev] = severity.get(sev, 0) + 1
            if v.get("FixedVersion"):
                fixable += 1
            findings.append({
                "id": v.get("VulnerabilityID", ""),
                "package": v.get("PkgName", ""),
                "installed": v.get("InstalledVersion", ""),
                "fixed": v.get("FixedVersion", ""),
                "severity": sev,
                "target": result.get("Target", ""),
            })
    return {"scan_status": "Success", "total": total, "fixable": fixable,
            "severity": severity, "findings": findings}


def merge_worst(summaries: list[dict]) -> dict:
    """One image pinned at several refs (two stacks, two tags): report
    the one with the most fixable, then most total, findings."""
    return max(summaries, key=lambda s: (s["fixable"], s["total"]))


def trivy_command(ref: str, out: str, severity: str, trivy: str = "trivy") -> list[str]:
    return [trivy, "image", "--quiet", "--no-progress", "--image-src", "remote",
            "--scanners", "vuln", "--severity", severity, "--format", "json",
            "--timeout", "10m", "--output", out, ref]


def run_trivy(ref: str, severity: str = DEFAULT_SEVERITY, trivy: str = "trivy",
              username: str = "", password: str = "") -> dict:
    """Scan `ref` and return the parsed JSON report. Credentials travel
    as TRIVY_USERNAME / TRIVY_PASSWORD, never on the command line.
    TRIVY_CACHE_DIR, TRIVY_INSECURE (plain-HTTP or self-signed registry)
    and TRIVY_DB_REPOSITORY are read by Trivy itself from the inherited
    environment."""
    env = dict(os.environ)
    if username:
        env["TRIVY_USERNAME"] = username
        env["TRIVY_PASSWORD"] = password
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "report.json")
        try:
            proc = subprocess.run(trivy_command(ref, out, severity, trivy), env=env,
                                  capture_output=True, text=True)
        except OSError as e:
            raise TrivyError(f"cannot run {trivy!r}: {e}") from e
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
            raise TrivyError(f"trivy exited {proc.returncode} for {ref}: " + " | ".join(detail))
        try:
            with open(out) as f:
                return json.load(f)
        except (OSError, ValueError) as e:
            raise TrivyError(f"no readable report for {ref}: {e}") from e


def format_summary(name: str, scan: dict, limit: int = 20) -> str:
    sev = scan["severity"]
    head = ", ".join(f"{k}: {sev[k]}" for k in SEVERITY_ORDER if sev.get(k)) or "none"
    lines = [f"{name}: {scan['total']} finding(s), {scan['fixable']} fixable ({head})"]
    rows = sorted(scan.get("findings", []),
                  key=lambda f: (SEVERITY_ORDER.index(f["severity"])
                                 if f["severity"] in SEVERITY_ORDER else 99,
                                 not f["fixed"], f["id"]))
    for f in rows[:limit]:
        fix = f"fixed in {f['fixed']}" if f["fixed"] else "no fix yet"
        lines.append(f"    {f['severity']:<8} {f['id']}  {f['package']} {f['installed']}  ({fix})")
    if len(rows) > limit:
        lines.append(f"    ... and {len(rows) - limit} more, see the JSON report")
    return "\n".join(lines)


def fails(scan: dict, fail_on: list[str]) -> bool:
    wanted = {s.strip().capitalize() for s in fail_on if s.strip()}
    return any(scan["severity"].get(s, 0) for s in wanted)


def main(argv: list[str]) -> int:
    fail_on: list[str] = []
    paths = []
    it = iter(argv)
    for a in it:
        if a == "--fail-on":
            fail_on = next(it, "").split(",")
        else:
            paths.append(a)
    if not paths:
        print("usage: trivy_findings.py [--fail-on SEV[,SEV]] report.json ...", file=sys.stderr)
        return 2
    failed = []
    for p in paths:
        with open(p) as f:
            report = json.load(f)
        scan = summarize(report)
        name = report.get("ArtifactName") or os.path.basename(p)
        print(format_summary(name, scan))
        if fail_on and fails(scan, fail_on):
            failed.append(name)
    if failed:
        print(f"\nTRIVY_FAIL_ON={','.join(fail_on)} matched: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
