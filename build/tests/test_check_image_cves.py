#!/usr/bin/env python3
"""check_image_cves.py decides which artifact in a Harbor repository is
"the image". Picking the wrong one reports on something nobody deploys.
"""
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import unquote

import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_gitlab import FakeGitLab  # noqa: E402


def load_module():
    spec = importlib.util.spec_from_file_location(
        "check_image_cves", os.path.join(REPO, "scripts", "check_image_cves.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResp:
    def __init__(self, payload, status=200):
        self._p, self.status_code = payload, status

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, **kw):
        return FakeResp(self.payload)


def art(tags, total=0, fixable=0, status="Success", digest=""):
    return {
        "digest": digest or "sha256:" + "-".join(tags),
        "tags": [{"name": t} for t in tags],
        "scan_overview": {"mime": {"scan_status": status,
                                   "summary": {"total": total, "fixable": fixable,
                                               "summary": {}}}},
    }


class LatestArtifactTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()

    def pick(self, artifacts):
        self.mod.SESSION = FakeSession(artifacts)
        return self.mod.latest_artifact("h", "p", None, "img")

    def test_buildcache_is_skipped_for_the_real_image(self):
        """buildx pushes its cache as a tag in the same repo, often
        newest. Checking it reports 'no completed scan' for an image
        that has one."""
        got = self.pick([art(["buildcache"]), art(["4c8104d"], total=155)])
        self.assertEqual([t["name"] for t in got["tags"]], ["4c8104d"])

    def test_a_normal_repo_still_takes_the_newest(self):
        got = self.pick([art(["7df2467"]), art(["94bdf0c"])])
        self.assertEqual([t["name"] for t in got["tags"]], ["7df2467"])

    def test_untagged_artifacts_are_skipped(self):
        got = self.pick([art([]), art(["1.2.3"])])
        self.assertEqual([t["name"] for t in got["tags"]], ["1.2.3"])

    def test_a_repo_with_only_cache_yields_nothing(self):
        self.assertIsNone(self.pick([art(["buildcache"])]))


def compose(*refs):
    return "services:\n" + "".join(
        f"  s{i}:\n    image: h/p/img:{ref}\n" for i, ref in enumerate(refs))


class Scan:
    """Harbor, this project's issues and the deploy repo behind one
    session. `artifacts` is newest first, as Harbor is asked to sort."""

    def __init__(self, artifacts, deploy_files, issues):
        self.artifacts, self.issues = artifacts, issues
        self.deploy = FakeGitLab(deploy_files)
        self.deploy_down = False
        self.broken = set()     # references Harbor answers with a 500
        self.writes = []

    def get(self, url, **kw):
        if "/api/v2.0/" in url:
            reference = unquote(url.split("/artifacts", 1)[1]).lstrip("/")
            if not reference:
                return FakeResp(self.artifacts)
            if reference in self.broken:
                raise requests.HTTPError("500")
            for a in self.artifacts:
                if reference == a["digest"] or reference in {t["name"] for t in (a["tags"] or [])}:
                    return FakeResp(a)
            return FakeResp({}, 404)
        if "services%2Fdeploy" in url:
            if self.deploy_down:
                raise requests.ConnectionError("unreachable")
            return self.deploy.get(url, **kw)
        return FakeResp(self.issues)

    def post(self, url, **kw):
        assert "services%2Fbuild" in url, f"wrote outside this project: {url}"
        self.writes.append(("POST", url, kw["data"]))
        return FakeResp({"iid": 9}, 201)

    def put(self, url, **kw):
        assert "services%2Fbuild" in url, f"wrote outside this project: {url}"
        self.writes.append(("PUT", url, kw["data"]))
        return FakeResp({})


class DeployedImageTest(unittest.TestCase):
    """The image that runs is the one the deploy repo pins, which after a
    rebuild is not the newest one in Harbor."""

    DIRTY = art(["old"], total=9, fixable=3)
    CLEAN = art(["new"])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        with open("image_names.txt", "w") as f:
            f.write("img\n")
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.clear()
        os.environ.update(CVE_BACKEND="harbor", HARBOR_URL="h", HARBOR_PROJECT="p",
                          HARBOR_ROBOT_USER="u", HARBOR_ROBOT_TOKEN="t", BUILD_API_TOKEN="b",
                          DEPLOY_READ_TOKEN="d", CI_API_V4_URL="https://g/api/v4")
        self.mod = load_module()

    def run_scan(self, artifacts, files=None, state="opened", down=False, broken=(),
                 code=0):
        files = {"compose/a/docker-compose.yml": compose("old")} if files is None else files
        issues = [{"iid": 4, "title": "CVEs in img", "state": state,
                   "description": "LAST KNOWN"}] if state else []
        self.scan = Scan(artifacts, files, issues)
        self.scan.deploy_down = down
        self.scan.broken = set(broken)
        self.mod.SESSION = self.scan
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            with self.assertRaises(SystemExit) as cm:
                self.mod.main()
        self.assertEqual(cm.exception.code, code)
        return out.getvalue()

    def body(self):
        bodies = [d["description"] for _, _, d in self.scan.writes if "description" in d]
        self.assertEqual(len(bodies), 1)
        return bodies[0]

    def closed(self):
        return any(d.get("state_event") == "close" for _, _, d in self.scan.writes)

    def test_dirty_pin_stays_open_although_the_newest_is_clean(self):
        self.run_scan([self.CLEAN, self.DIRTY])
        self.assertFalse(self.closed())
        self.assertIn("- tag: `old` (pinned in `compose/a/docker-compose.yml`)", self.body())
        self.assertIn("newer image `new` is clean", self.body())
        self.assertIn("merge the bump in the deploy repo", self.body())

    def test_clean_pin_closes(self):
        out = self.run_scan([art(["new"], fixable=3), art(["old"])])
        self.assertTrue(self.closed())
        self.assertIn("img: old (pinned): clean", out)

    def test_digest_pin_is_judged_by_its_digest(self):
        digest = "sha256:" + "a" * 64
        # A forced rebuild moved the tag: only the digest names what runs.
        self.run_scan(
            [art(["old"]), dict(art(["gone"], fixable=3, digest=digest), tags=None)],
            {"compose/a/docker-compose.yml": compose(f"old@{digest}")})
        self.assertFalse(self.closed())
        self.assertIn(f"- tag: `{digest}`", self.body())

    def test_no_pin_falls_back_to_the_newest_and_says_so(self):
        out = self.run_scan([art(["new"], fixable=1), self.DIRTY],
                            {"compose/a/docker-compose.yml": "services: {}\n"})
        self.assertIn("(newest in the registry, not a pin)", out)
        self.assertIn("not necessarily the deployed one", self.body())
        self.assertIn("No compose file in the deploy repo pins", self.body())

    def test_unreadable_deploy_project_never_closes(self):
        for case in ({"down": True}, {"files": {}}):
            with self.subTest(case):
                out = self.run_scan([self.CLEAN, self.DIRTY], code=1, **case)
                self.assertFalse(self.closed())
                self.assertIn("NOT confirmed", out)
                self.assertIn("not closed automatically", self.body())
                self.assertNotIn("state_event", self.scan.writes[0][2])

    def test_missing_token_is_said_and_never_closes(self):
        del os.environ["DEPLOY_READ_TOKEN"]
        out = self.run_scan([self.CLEAN])
        self.assertIn("DEPLOY_READ_TOKEN is empty", out)
        self.assertFalse(self.closed())

    def test_a_clean_fallback_does_not_reopen_a_closed_issue(self):
        self.run_scan([self.CLEAN], down=True, state="closed", code=1)
        self.assertEqual(self.scan.writes, [])

    def test_a_clean_fallback_keeps_the_last_known_figures(self):
        self.run_scan([self.CLEAN], down=True, code=1)
        self.assertTrue(self.body().startswith("LAST KNOWN"))
        self.assertNotIn("total findings", self.body())

    def test_pinned_tag_missing_in_harbor(self):
        out = self.run_scan([self.CLEAN])
        self.assertIn("Harbor no longer has", out)
        self.assertFalse(self.closed())
        self.assertTrue(self.body().startswith("LAST KNOWN"))
        self.assertIn("`old`", self.body())

    def test_a_harbor_error_on_a_pin_is_a_doubt_for_that_image(self):
        out = self.run_scan([self.CLEAN], broken={"old"})
        self.assertIn("could not be asked about", out)
        self.assertFalse(self.closed())

    def test_every_pinned_tag_is_judged(self):
        files = {"compose/a/docker-compose.yml": compose("new"),
                 "compose/b/docker-compose.yml": compose("old")}
        self.run_scan([self.CLEAN, self.DIRTY], files)
        self.assertFalse(self.closed())
        self.assertIn("`new` (pinned in `compose/a/docker-compose.yml`)", self.body())
        self.assertIn("`old` (pinned in `compose/b/docker-compose.yml`)", self.body())

    def test_a_quoted_or_digest_only_pin_is_read(self):
        digest = "sha256:" + "b" * 64
        dirty = dict(self.DIRTY, digest=digest)
        for line in ('"h/p/img:old"', "'h/p/img:old'", f"h/p/img@{digest}",
                     "h/p/img:old  # held back"):
            with self.subTest(line):
                self.run_scan([self.CLEAN, dirty],
                              {"compose/a/docker-compose.yml": f"    image: {line}\n"})
                self.assertFalse(self.closed())
                self.assertIn("(pinned in", self.body())

    def test_a_pin_which_cannot_be_read_never_closes(self):
        for line in ("image: ${REG:-h}/p/img:old", "image: &img h/p/img:old",
                     "image: h/p/img:${TAG:-old}", "- {image: h/p/img:old}",
                     "- image: h/p/img:old", "image: h/p/img@sha256:abc",
                     "image: other.example/p/img:old", "image: ${CI_REGISTRY_IMAGE}/img:old",
                     "image: $REG/img:old", "image: h/${P}/img:old", "image: '{{ reg }}/img:old'"):
            with self.subTest(line):
                out = self.run_scan([self.CLEAN, self.DIRTY], {
                    "compose/a/docker-compose.yml": compose("new"),
                    "compose/b/docker-compose.yml": f"services:\n    {line}\n"})
                self.assertFalse(self.closed())
                self.assertIn("`compose/b/docker-compose.yml` line 2", out)
                self.assertIn("`compose/b/docker-compose.yml` line 2", self.body())
                self.assertTrue(self.body().startswith("LAST KNOWN"))

    def test_a_variable_before_the_only_pin_never_closes(self):
        self.run_scan([self.CLEAN], {"compose/a/docker-compose.yml":
                                     "    image: ${CI_REGISTRY_IMAGE}/img:old\n"})
        self.assertFalse(self.closed())

    def assert_doubt(self, line):
        out = self.run_scan([self.CLEAN, self.DIRTY], {
            "compose/a/docker-compose.yml": compose("new"),
            "compose/b/docker-compose.yml": f"services:\n{line}\n"})
        self.assertFalse(self.closed())
        self.assertIn("compose/b/docker-compose.yml line 2", out)
        self.assertIn("`compose/b/docker-compose.yml` line 2", self.body())

    def test_an_alias_can_be_any_image(self):
        self.assert_doubt("    image: *ref")

    def test_a_value_on_the_next_line_can_be_any_image(self):
        self.assert_doubt("    image:\n      h/p/img:old")

    def test_a_block_scalar_can_be_any_image(self):
        for mark in (">-", "|", "&a >"):
            with self.subTest(mark):
                self.assert_doubt(f"    image: {mark}\n      h/p/img:old")

    def test_a_variable_name_under_the_registry_path_can_be_any_image(self):
        for value in ("h/p/${N}:old", '"h/p/$N"', "h/p/img${SUFFIX}:old"):
            with self.subTest(value):
                self.assert_doubt(f"    image: {value}")

    def test_a_value_which_is_a_variable_is_printed_and_no_doubt(self):
        for value in ("${IMG}", "${POSTGRES_IMAGE:-postgres:17}", "${H}/other/thing:1"):
            with self.subTest(value):
                out = self.run_scan([self.CLEAN], {
                    "compose/a/docker-compose.yml":
                        compose("new") + f"  db:\n    image: {value}\n"})
                self.assertTrue(self.closed())
                self.assertIn("compose/a/docker-compose.yml line 5: `image:` with a variable",
                              out)

    def test_a_failed_read_neither_reopens_nor_replaces_the_figures(self):
        newest = art(["new"], total=2, fixable=1)
        self.run_scan([newest], down=True, state="closed", code=1)
        self.assertEqual(self.scan.writes, [])
        self.run_scan([newest], down=True, code=1)
        self.assertTrue(self.body().startswith("LAST KNOWN"))
        self.assertNotIn("total findings", self.body())
        self.assertNotIn("state_event", self.scan.writes[0][2])

    def test_a_failed_read_still_opens_the_first_issue(self):
        self.run_scan([art(["new"], fixable=1)], down=True, state=None, code=1)
        self.assertEqual([w[0] for w in self.scan.writes], ["POST"])

    def test_without_a_token_the_newest_image_is_reported_as_before(self):
        del os.environ["DEPLOY_READ_TOKEN"]
        self.run_scan([art(["new"], fixable=1)], state="closed")
        self.assertEqual(self.scan.writes[0][2]["state_event"], "reopen")

    def test_an_image_which_harbor_does_not_have_closes_nothing(self):
        self.run_scan([], {"compose/a/docker-compose.yml": "services: {}\n"})
        self.assertEqual(self.scan.writes, [])

    def test_another_image_or_a_comment_is_no_doubt(self):
        self.run_scan([self.CLEAN], {"compose/a/docker-compose.yml": compose("new") + (
            "    # image: ${R}/p/img:old\n    image: h/p/img-extra:1\n"
            "    image: x/y:1 # was h/p/img:old\n")})
        self.assertTrue(self.closed())

    def test_an_unscanned_pin_keeps_the_issue_as_it_is(self):
        self.run_scan([self.CLEAN, art(["old"], status="Running")])
        self.assertEqual(self.scan.writes, [])

    def test_an_unscanned_pin_is_named_beside_one_with_findings(self):
        self.run_scan([art(["new"], status="Running"), self.DIRTY],
                      {"compose/a/docker-compose.yml": compose("old", "new")})
        self.assertIn("`new` (pinned in compose/a/docker-compose.yml) has no completed scan",
                      self.body())


if __name__ == "__main__":
    unittest.main()
