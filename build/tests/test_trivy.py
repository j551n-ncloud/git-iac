#!/usr/bin/env python3
"""The Trivy side of the CVE checks: mapping Trivy's JSON onto the
findings structure the issue logic uses, picking the backend, finding
what is pinned in the deploy repo for GitLab-style and Harbor/zot-style
image paths, and the build-time trivy-check script.

No network and no Trivy: a stub binary copies a fixture report into
place and records how it was called.
"""
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tests", "fixtures")
SCRIPTS = os.path.join(REPO, "scripts")

STUB = textwrap.dedent("""\
    #!/bin/sh
    # args: image ... --output <file> <ref>
    echo "$*|user=${TRIVY_USERNAME:-}|pass=${TRIVY_PASSWORD:-}" >> "$TRIVY_LOG"
    for a in "$@"; do ref="$a"; done
    out=""
    while [ $# -gt 0 ]; do [ "$1" = "--output" ] && out="$2"; shift; done
    case "$ref" in
      *fail*) echo "boom" >&2; exit 1 ;;
      *clean*) cp "$TRIVY_FIXTURE_CLEAN" "$out" ;;
      *) cp "$TRIVY_FIXTURE" "$out" ;;
    esac
""")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.path.insert(0, SCRIPTS)
    spec.loader.exec_module(mod)
    return mod


def fixture(name="trivy_report.json"):
    with open(os.path.join(FIX, name)) as f:
        return json.load(f)


class TrivyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stub = os.path.join(self.tmp.name, "trivy")
        with open(self.stub, "w") as f:
            f.write(STUB)
        os.chmod(self.stub, 0o755)
        self.log = os.path.join(self.tmp.name, "trivy.log")
        open(self.log, "w").close()
        self.env = {"TRIVY_LOG": self.log,
                    "TRIVY_FIXTURE": os.path.join(FIX, "trivy_report.json"),
                    "TRIVY_FIXTURE_CLEAN": os.path.join(FIX, "trivy_clean.json")}
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        for k in list(os.environ):
            if k.startswith(("REGISTRY_", "HARBOR_", "CI_", "TRIVY", "CVE_", "DEPLOY_")):
                del os.environ[k]
        os.environ.update(self.env)

    def calls(self):
        with open(self.log) as f:
            return [l.rstrip("\n") for l in f]


class MappingTest(unittest.TestCase):
    def setUp(self):
        self.t = load("trivy_findings")

    def test_counts_map_onto_the_harbor_shape(self):
        scan = self.t.summarize(fixture())
        self.assertEqual(scan["scan_status"], "Success")
        self.assertEqual(scan["total"], 3)
        self.assertEqual(scan["fixable"], 2, "only findings with a FixedVersion")
        self.assertEqual(scan["severity"], {"High": 2, "Critical": 1})

    def test_severity_keys_match_what_the_issue_code_reads(self):
        """check_image_cves reads sev.get('Critical'), so the keys must be
        capitalised like Harbor's, not Trivy's CRITICAL."""
        scan = self.t.summarize(fixture())
        self.assertIn("Critical", scan["severity"])
        self.assertNotIn("CRITICAL", scan["severity"])

    def test_null_vulnerabilities_and_results_without_any_are_clean(self):
        self.assertEqual(self.t.summarize(fixture("trivy_clean.json"))["total"], 0)
        self.assertEqual(self.t.summarize({})["total"], 0)

    def test_findings_keep_the_rows_for_logs(self):
        rows = self.t.summarize(fixture())["findings"]
        self.assertEqual(rows[0]["id"], "CVE-2025-0001")
        self.assertEqual(rows[1]["fixed"], "")

    def test_fail_on(self):
        scan = self.t.summarize(fixture())
        self.assertTrue(self.t.fails(scan, ["CRITICAL"]))
        self.assertTrue(self.t.fails(scan, ["high"]))
        self.assertFalse(self.t.fails(scan, ["MEDIUM"]))
        self.assertFalse(self.t.fails(scan, []))

    def test_summary_text_lists_the_worst_first(self):
        text = self.t.format_summary("img", self.t.summarize(fixture()))
        lines = text.splitlines()
        self.assertIn("3 finding(s), 2 fixable", lines[0])
        self.assertIn("CRITICAL".capitalize(), lines[1])


class RunTrivyTest(TrivyCase):
    def test_command_scans_the_registry_directly_and_never_puts_the_password_in_argv(self):
        t = load("trivy_findings")
        t.run_trivy("reg.example.com/p/img@sha256:" + "a" * 64, "HIGH,CRITICAL",
                    self.stub, "robot", "s3cret")
        call = self.calls()[0]
        argv, creds = call.split("|", 1)
        self.assertIn("--image-src remote", argv)
        self.assertIn("--format json", argv)
        self.assertIn("--severity HIGH,CRITICAL", argv)
        self.assertNotIn("s3cret", argv)
        self.assertEqual(creds, "user=robot|pass=s3cret")

    def test_failure_raises_with_the_tool_output(self):
        t = load("trivy_findings")
        with self.assertRaises(t.TrivyError) as cm:
            t.run_trivy("reg.example.com/p/fail:1", "HIGH", self.stub)
        self.assertIn("boom", str(cm.exception))


class PinnedImagesTest(unittest.TestCase):
    def setUp(self):
        self.m = load("check_image_cves")

    COMPOSE = textwrap.dedent("""\
        services:
          a:
            image: registry.example.com/library/dashboard-api:4f6d43c
          b:
            image: "registry.example.com/library/dashboard-worker@sha256:%s"
          c:
            image: registry.example.com/library/other:1.0  # not ours
          d:
            image: docker.io/library/redis:7
          e:
            image: registry.example.com/library/{{ templated }}:1
        """) % ("b" * 64)

    def test_harbor_layout_tag_and_digest(self):
        got = self.m.pinned_images(self.COMPOSE, "registry.example.com/library")
        self.assertEqual(got, [
            ("dashboard-api", "registry.example.com/library/dashboard-api:4f6d43c"),
            ("dashboard-worker", "registry.example.com/library/dashboard-worker@sha256:" + "b" * 64),
            ("other", "registry.example.com/library/other:1.0")])

    def test_gitlab_layout_group_project_image(self):
        compose = "    image: registry.gitlab.example.com/grp/build/docs-site:1a2b3c4\n"
        got = self.m.pinned_images(compose, "registry.gitlab.example.com/grp/build")
        self.assertEqual(got, [("docs-site", "registry.gitlab.example.com/grp/build/docs-site:1a2b3c4")])

    def test_zot_with_port(self):
        compose = "    image: zot.example.com:5000/build/api:abc1234\n"
        got = self.m.pinned_images(compose, "zot.example.com:5000/build")
        self.assertEqual(got, [("api", "zot.example.com:5000/build/api:abc1234")])

    def test_a_sibling_project_is_not_matched(self):
        """grp/build must not claim grp/build-other/..."""
        compose = "    image: registry.gitlab.example.com/grp/build-other/x:1\n"
        self.assertEqual(self.m.pinned_images(compose, "registry.gitlab.example.com/grp/build"), [])


class FakeResp:
    def __init__(self, payload=None, status=200, text=""):
        self._p, self.status_code, self.text = payload, status, text

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeGitLab:
    """The three things the trivy backend talks to: the deploy repo's tree
    and raw files, and this project's issues."""
    def __init__(self, compose):
        self.compose = compose           # path -> content
        self.issues = []
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        if url.endswith("/repository/tree"):
            return FakeResp([{"type": "blob", "path": p} for p in self.compose])
        if "/repository/files/" in url:
            from urllib.parse import unquote
            path = unquote(url.split("/repository/files/")[1].rsplit("/raw", 1)[0])
            return FakeResp(status=200, text=self.compose[path])
        if url.endswith("/issues"):
            return FakeResp([i for i in self.issues if i["title"] == kw["params"]["search"]])
        raise AssertionError(url)

    def post(self, url, **kw):
        self.calls.append(("POST", url))
        if url.endswith("/issues"):
            issue = {"iid": len(self.issues) + 1, "title": kw["data"]["title"],
                     "state": "opened", "description": kw["data"]["description"]}
            self.issues.append(issue)
            return FakeResp(issue)
        return FakeResp({})

    def put(self, url, **kw):
        self.calls.append(("PUT", url))
        iid = int(url.rsplit("/", 1)[1])
        issue = next(i for i in self.issues if i["iid"] == iid)
        if "state_event" in kw["data"]:
            issue["state"] = "closed" if kw["data"]["state_event"] == "close" else "opened"
        if "description" in kw["data"]:
            issue["description"] = kw["data"]["description"]
        return FakeResp(issue)


class TrivyBackendTest(TrivyCase):
    def setUp(self):
        super().setUp()
        os.environ.update({
            "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
            "BUILD_API_TOKEN": "t", "DEPLOY_READ_TOKEN": "r",
            "TRIVY": self.stub,
            "CI_REGISTRY": "registry.gitlab.example.com",
            "CI_REGISTRY_IMAGE": "registry.gitlab.example.com/grp/build",
            "CI_REGISTRY_USER": "gitlab-ci-token", "CI_REGISTRY_PASSWORD": "jobtoken",
        })
        self.m = load("check_image_cves")
        self.gl = FakeGitLab({"compose/docs/docker-compose.yml":
                              "    image: registry.gitlab.example.com/grp/build/docs-site:1a2b3c4\n"
                              "    image: registry.gitlab.example.com/grp/build/clean-one:9\n"})
        self.m.SESSION = self.gl

    def run_main(self):
        with self.assertRaises(SystemExit) as cm:
            self.m.main()
        return cm.exception.code

    def test_default_backend_is_trivy_and_unknown_is_refused(self):
        self.assertEqual(self.m.backend(), "trivy")
        os.environ["CVE_BACKEND"] = "HARBOR"
        self.assertEqual(self.m.backend(), "harbor")
        os.environ["CVE_BACKEND"] = "grype"
        with self.assertRaises(SystemExit):
            self.m.backend()

    def test_scans_what_is_pinned_and_opens_one_issue_for_the_dirty_image(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual([i["title"] for i in self.gl.issues], ["CVEs in docs-site"])
        self.assertIn("Trivy scan", self.gl.issues[0]["description"])
        self.assertIn("registry.gitlab.example.com/grp/build/docs-site:1a2b3c4",
                      self.gl.issues[0]["description"])
        # registry credentials reached trivy by env, for both images
        self.assertTrue(all("user=gitlab-ci-token|pass=jobtoken" in c for c in self.calls()))
        self.assertEqual(len(self.calls()), 2)

    def test_default_severities_are_high_and_critical_and_are_configurable(self):
        self.run_main()
        self.assertIn("--severity HIGH,CRITICAL", self.calls()[0])
        open(self.log, "w").close()
        os.environ["TRIVY_SEVERITY"] = "CRITICAL"
        self.run_main()
        self.assertIn("--severity CRITICAL", self.calls()[0])

    def test_issue_is_closed_again_when_the_image_is_clean(self):
        self.run_main()
        os.environ["TRIVY_FIXTURE"] = os.environ["TRIVY_FIXTURE_CLEAN"]
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.gl.issues[0]["state"], "closed")

    REPO_PATH = "registry.gitlab.example.com/grp/build"
    SITE = "compose/docs/docker-compose.yml"

    def open_issue(self):
        self.gl.issues = [{"iid": 1, "title": "CVEs in docs-site", "state": "opened",
                           "description": "LAST KNOWN"}]

    def clean(self):
        os.environ["TRIVY_FIXTURE"] = os.environ["TRIVY_FIXTURE_CLEAN"]

    def test_an_unreadable_pin_beside_a_clean_one_keeps_the_issue_open(self):
        self.open_issue()
        self.clean()
        for line in ("image: ${REG}/grp/build/docs-site:old",
                     f"image: {self.REPO_PATH}/docs-site:${{TAG}}"):
            with self.subTest(line):
                self.gl.compose = {
                    self.SITE: f"    image: {self.REPO_PATH}/docs-site:new\n",
                    "compose/b/docker-compose.yml": f"    {line}\n"}
                self.assertEqual(self.run_main(), 0)
                issue = self.gl.issues[0]
                self.assertEqual(issue["state"], "opened")
                self.assertTrue(issue["description"].startswith("LAST KNOWN"))
                self.assertEqual(issue["description"].count("could not be read"), 1)
                self.assertIn("`compose/b/docker-compose.yml` line 1", issue["description"])

    def test_an_image_with_only_an_unreadable_pin_gets_a_note(self):
        self.open_issue()
        self.gl.compose = {self.SITE: f"    image: {self.REPO_PATH}/docs-site:${{TAG}}\n"}
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.calls(), [])
        self.assertIn("line 1", self.gl.issues[0]["description"])

    def test_a_failed_scan_beside_a_clean_pin_keeps_the_issue_open(self):
        self.open_issue()
        self.clean()
        self.gl.compose = {self.SITE: f"    image: {self.REPO_PATH}/docs-site:new\n"
                                      f"    image: {self.REPO_PATH}/docs-site:will-fail\n"}
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.gl.issues[0]["state"], "opened")
        self.assertEqual(self.gl.issues[0]["description"], "LAST KNOWN")

    def test_a_critical_pin_counts_although_another_has_more_fixable(self):
        def fake(ref, *a):
            sev, fix = ("CRITICAL", "") if ref.endswith(":a") else ("HIGH", "2.0")
            return {"Results": [{"Vulnerabilities": [{"Severity": sev, "FixedVersion": fix}]}]}
        real = self.m.trivy_findings.run_trivy
        self.addCleanup(setattr, self.m.trivy_findings, "run_trivy", real)
        self.m.trivy_findings.run_trivy = fake
        os.environ["CVE_ISSUE_ON"] = "critical"
        self.gl.compose = {self.SITE: f"    image: {self.REPO_PATH}/docs-site:a\n"
                                      f"    image: {self.REPO_PATH}/docs-site:b\n"}
        self.assertEqual(self.run_main(), 0)
        body = self.gl.issues[0]["description"]
        self.assertIn(f"`{self.REPO_PATH}/docs-site:a` (pinned in `{self.SITE}`)", body)
        self.assertIn(f"`{self.REPO_PATH}/docs-site:b` (pinned in `{self.SITE}`)", body)

    def test_an_unreadable_deploy_repo_fails_the_job_and_leaves_issues_alone(self):
        self.open_issue()
        self.gl.compose = {}
        self.assertEqual(self.run_main(), 1)
        del os.environ["DEPLOY_READ_TOKEN"]
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.gl.issues[0]["description"], "LAST KNOWN")
        self.assertEqual(self.calls(), [])

    def test_a_pin_past_the_first_tree_page_is_scanned(self):
        class Paged(type(self.gl)):
            def get(gl, url, headers=None, timeout=None, params=None):
                if not url.endswith("/repository/tree"):
                    return super().get(url, headers=headers, timeout=timeout, params=params)
                entries = [{"path": p, "type": "blob"} for p in gl.compose]
                entries = [{"path": f"compose/x/f{i}", "type": "blob"} for i in range(100)] + entries
                page = params.get("page", 1)
                return FakeResp(entries[(page - 1) * 100:page * 100])
        self.m.SESSION = self.gl = Paged(self.gl.compose)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_a_lone_unreadable_pin_is_not_nothing(self):
        """As the job runs it: no image_names.txt, so the name comes from
        the line itself."""
        for k in ("CI_REGISTRY", "CI_REGISTRY_IMAGE"):
            del os.environ[k]
        os.environ.update({"REGISTRY_URL": "reg.example.com:5000",
                           "REGISTRY_PROJECT": "library",
                           "REGISTRY_USER": "u", "REGISTRY_PASSWORD": "p"})
        self.open_issue()
        self.gl.compose = {self.SITE: "    image: ${REG}/library/docs-site:old\n"}
        code, out = self.run_logged()
        self.assertEqual(code, 0)
        self.assertNotIn("nothing to scan", out)
        self.assertIn("line 1", self.gl.issues[0]["description"])

    def run_logged(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = self.run_main()
        return code, out.getvalue()

    def test_every_unread_line_with_a_variable_is_printed(self):
        self.gl.compose = {self.SITE: "    image: ${IMG}\n    image: $OTHER/thing:1\n"}
        code, out = self.run_logged()
        self.assertEqual(code, 0)
        self.assertIn(f"{self.SITE} line 1: `image:` with a variable", out)
        self.assertIn(f"{self.SITE} line 2: `image:` with a variable", out)

    def test_a_literal_foreign_image_in_the_same_namespace_is_no_doubt(self):
        for k in ("CI_REGISTRY", "CI_REGISTRY_IMAGE"):
            del os.environ[k]
        os.environ.update({"REGISTRY_URL": "registry.example.com", "REGISTRY_PROJECT": "library",
                           "REGISTRY_USER": "u", "REGISTRY_PASSWORD": "p"})
        self.gl.compose = {self.SITE: "    image: docker.io/library/redis:7\n"}
        code, out = self.run_logged()
        self.assertEqual((code, "redis" in out), (0, False))

    def test_an_unreadable_compose_file_counts_as_nothing_read(self):
        reader = self.m.deploy_repo
        self.gl.compose = {self.SITE: "a", "compose/z/docker-compose.yml": "b"}
        real = self.gl.get

        def gone(url, **kw):
            if "compose%2Fz" in url:
                return FakeResp(status=404)
            return real(url, **kw)

        def broken(url, **kw):
            if "compose%2Fz" in url:
                raise requests.ConnectionError("reset")
            return real(url, **kw)

        for get in (gone, broken):
            with self.subTest(get.__name__):
                self.gl.get = get
                contents, problem = reader.read_compose_files(self.gl)
                self.assertEqual(contents, {})
                self.assertTrue(problem)

    def test_the_ref_and_the_project_of_the_read_are_configurable(self):
        seen = []
        real = self.gl.get

        def get(url, **kw):
            if "/repository/" in url:
                seen.append((url.split("/projects/")[1].split("/")[0], kw["params"]["ref"]))
            return real(url, **kw)

        self.gl.get = get
        for env, expected in (
                ({}, ("services%2Fdeploy", "main")),
                ({"DEPLOY_PROJECT_PATH": "g/d", "CVE_DEPLOY_REF": "live"}, ("g%2Fd", "live")),
                ({"DEPLOY_READ_PROJECT_PATH": "g/r"}, ("g%2Fr", "live"))):
            with self.subTest(env):
                os.environ.update(env)
                seen.clear()
                self.m.deploy_repo.read_compose_files(self.gl)
                self.assertEqual(set(seen), {expected})
                self.assertGreater(len(seen), 1)

    def test_names_restrict_the_scan(self):
        os.environ["CVE_IMAGE_NAMES"] = "clean-one"
        self.run_main()
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("clean-one", self.calls()[0])
        self.assertEqual(self.gl.issues, [])

    def test_a_failed_scan_fails_the_job_and_leaves_issues_alone(self):
        self.gl.compose["compose/docs/docker-compose.yml"] = \
            "    image: registry.gitlab.example.com/grp/build/will-fail:1\n"
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.gl.issues, [])

    def test_nothing_pinned_is_not_an_error(self):
        self.gl.compose["compose/docs/docker-compose.yml"] = "image: docker.io/library/redis:7\n"
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.calls(), [])

    def test_harbor_variables_still_select_the_harbor_layout(self):
        for k in ("CI_REGISTRY", "CI_REGISTRY_IMAGE"):
            del os.environ[k]
        os.environ.update({"HARBOR_URL": "registry.example.com", "HARBOR_PROJECT": "library",
                           "HARBOR_ROBOT_USER": "robot", "HARBOR_ROBOT_TOKEN": "tok"})
        self.gl.compose["compose/docs/docker-compose.yml"] = \
            "    image: registry.example.com/library/docs-site:1a2b3c4\n"
        self.assertEqual(self.run_main(), 0)
        self.assertIn("registry.example.com/library/docs-site:1a2b3c4", self.calls()[0])
        self.assertIn("user=robot|pass=tok", self.calls()[0])

    def test_harbor_backend_refuses_the_gitlab_registry(self):
        os.environ["CVE_BACKEND"] = "harbor"
        with open("image_names.txt", "w") as f:
            f.write("docs-site\n")
        self.addCleanup(os.remove, "image_names.txt")
        self.assertEqual(self.run_main(), 1)
        self.assertEqual(self.calls(), [])


class HarborBackendTest(TrivyCase):
    """CVE_BACKEND=harbor keeps its behaviour, now fed by either the new
    REGISTRY_* names or the old HARBOR_* ones."""

    def setUp(self):
        super().setUp()
        os.environ.update({"CI_API_V4_URL": "https://gitlab.example.com/api/v4",
                           "BUILD_API_TOKEN": "t", "CVE_BACKEND": "harbor",
                           "HARBOR_URL": "registry.example.com", "HARBOR_PROJECT": "library",
                           "HARBOR_ROBOT_USER": "robot", "HARBOR_ROBOT_TOKEN": "tok"})
        self.m = load("check_image_cves")
        self.gl = FakeGitLab({})
        self.m.SESSION = self.gl
        self.seen = []

        def latest(harbor, project, auth, name):
            self.seen.append((harbor, project, auth, name))
            return {"tags": [{"name": "1a2b3c4"}],
                    "scan_overview": {"m": {"scan_status": "Success",
                                            "summary": {"total": 5, "fixable": 2,
                                                        "summary": {"Critical": 1, "High": 4}}}}}
        self.m.latest_artifact = latest
        with open("image_names.txt", "w") as f:
            f.write("docs-site\n")
        self.addCleanup(os.remove, "image_names.txt")

    def run_main(self):
        with self.assertRaises(SystemExit) as cm:
            self.m.main()
        return cm.exception.code

    def test_old_harbor_variables_reach_the_api_calls(self):
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.seen, [("registry.example.com", "library", ("robot", "tok"), "docs-site")])
        self.assertEqual([i["title"] for i in self.gl.issues], ["CVEs in docs-site"])
        self.assertIn("Harbor's Trivy scan", self.gl.issues[0]["description"])

    def test_new_registry_variables_take_over(self):
        os.environ.update({"REGISTRY_URL": "harbor2.example.com", "REGISTRY_PROJECT": "p2",
                           "REGISTRY_USER": "u2", "REGISTRY_PASSWORD": "pw2"})
        self.run_main()
        self.assertEqual(self.seen[0][:3], ("harbor2.example.com", "p2", ("u2", "pw2")))


class TrivyCheckScriptTest(TrivyCase):
    SCRIPT = os.path.join(SCRIPTS, "trivy-check.sh")

    def run_check(self, built, **env):
        work = os.path.join(self.tmp.name, "work")
        os.makedirs(work, exist_ok=True)
        with open(os.path.join(work, "built_images.env"), "w") as f:
            f.write(built)
        e = dict(os.environ)
        e.update({"TRIVY": self.stub, "REGISTRY_URL": "registry.example.com",
                  "REGISTRY_PROJECT": "library", "REGISTRY_USER": "robot",
                  "REGISTRY_PASSWORD": "pw"})
        e.update(env)
        proc = subprocess.run(["sh", self.SCRIPT, "built_images.env"], cwd=work,
                              capture_output=True, text=True, env=e)
        return proc, work

    BUILT = ("docs-site_IMAGE=registry.example.com/library/docs-site:1a2b3c4\n"
             "dashboard-api_IMAGE=registry.example.com/library/dashboard-api:4f6d43c\n")

    def test_report_only_by_default_even_with_critical_findings(self):
        proc, work = self.run_check(self.BUILT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(os.path.exists(os.path.join(work, "trivy-reports", "docs-site.json")))
        self.assertIn("3 finding(s)", proc.stdout)
        self.assertEqual(len(self.calls()), 2)

    def test_fail_on_critical_fails_when_one_is_present(self):
        proc, _ = self.run_check(self.BUILT, TRIVY_FAIL_ON="CRITICAL")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("TRIVY_FAIL_ON=CRITICAL matched", proc.stderr)

    def test_fail_on_a_severity_that_is_absent_passes(self):
        proc, _ = self.run_check(self.BUILT, TRIVY_FAIL_ON="MEDIUM")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_clean_image_passes_even_with_fail_on(self):
        proc, _ = self.run_check("a_IMAGE=registry.example.com/library/clean:1\n",
                                 TRIVY_FAIL_ON="CRITICAL,HIGH")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_credentials_come_from_the_resolved_registry(self):
        self.run_check(self.BUILT)
        self.assertIn("user=robot|pass=pw", self.calls()[0])

    def test_nothing_built_is_a_clean_noop(self):
        proc, _ = self.run_check("")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("nothing to scan", proc.stdout)
        self.assertEqual(self.calls(), [])

    def test_an_image_that_cannot_be_scanned_is_not_a_pass(self):
        proc, _ = self.run_check("x_IMAGE=registry.example.com/library/fail:1\n")
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
