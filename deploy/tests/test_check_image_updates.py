#!/usr/bin/env python3
"""scripts/check_image_updates.py opens merge requests that MERGE THEMSELVES
(patch and minor bumps) and then redeploy a stack. Nothing reviews those, so
what it considers "newer", "minor" and "nothing to do" is tested here.

The registries and GitLab are faked; no network.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module():
    spec = importlib.util.spec_from_file_location(
        "check_image_updates", os.path.join(REPO, "scripts", "check_image_updates.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod   # dataclasses look their module up by name
    spec.loader.exec_module(mod)
    return mod


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text
        self.ok = status < 400
        self.links = {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeGitLab:
    """Branches as {name: file content}, MRs and issues as lists. Refuses
    start_branch on a branch that exists, as the real Commits API does."""

    def __init__(self):
        self.branches = {"main": "old"}
        self.mrs, self.issues, self.log = [], [], []

    def _branch(self, url):
        return url.rsplit("/", 1)[1].replace("%2F", "/")

    def get(self, url, headers=None, params=None, timeout=None):
        params = params or {}
        if "/repository/branches/" in url:
            return Resp(200 if self._branch(url) in self.branches else 404, {})
        if url.endswith("/raw"):
            ref = params["ref"]
            return Resp(200, text=self.branches[ref]) if ref in self.branches else Resp(404)
        if url.endswith("/merge_requests"):
            return Resp(200, [m for m in self.mrs if m["state"] == "opened"])
        if "/merge_requests/" in url:
            iid = int(url.rsplit("/", 1)[1])
            return Resp(200, next(m for m in self.mrs if m["iid"] == iid))
        if url.endswith("/issues"):
            return Resp(200, [i for i in self.issues if i["state"] == "opened"])
        raise AssertionError(f"unrouted GET {url}")

    def delete(self, url, headers=None, timeout=None):
        self.branches.pop(self._branch(url), None)
        self.log.append("delete-branch")
        return Resp(204)

    def post(self, url, headers=None, json=None, data=None, timeout=None):
        if url.endswith("/repository/commits"):
            if "start_branch" in json and json["branch"] in self.branches:
                return Resp(400, {"message": "A branch called that already exists"})
            if "start_branch" not in json and json["branch"] not in self.branches:
                return Resp(400, {"message": "You can only create or edit files when you are on a branch"})
            self.branches[json["branch"]] = json["actions"][0]["content"]
            self.log.append("commit")
            return Resp(201, {})
        if url.endswith("/merge_requests"):
            mr = {"iid": len(self.mrs) + 1, "state": "opened", "sha": "abc",
                  "source_branch": data["source_branch"], "title": data["title"],
                  "head_pipeline": {"status": "running"},
                  "merge_when_pipeline_succeeds": False}
            self.mrs.append(mr)
            return Resp(201, mr)
        if url.endswith("/issues"):
            issue = {"iid": len(self.issues) + 1, "state": "opened", "title": data["title"]}
            self.issues.append(issue)
            return Resp(201, issue)
        raise AssertionError(f"unrouted POST {url}")

    def put(self, url, headers=None, json=None, data=None, timeout=None):
        data = data or {}
        if url.endswith("/merge"):
            iid = int(url.split("/")[-2])
            next(m for m in self.mrs if m["iid"] == iid)["merge_when_pipeline_succeeds"] = True
            self.log.append("auto-merge")
            return Resp(200, {"state": "opened"})
        kind = self.mrs if "/merge_requests/" in url else self.issues
        item = next(x for x in kind if x["iid"] == int(url.rsplit("/", 1)[1]))
        if data.get("state_event") == "close":
            item["state"] = "closed"
        if "title" in data:
            item["title"] = data["title"]
        return Resp(200, item)


class VersionTest(unittest.TestCase):
    def setUp(self):
        self.m = load_module()

    def test_prereleases_and_platform_variants_are_never_versions(self):
        for tag in ("2.0.0-rc1", "1.2.3-beta", "2.45.0-windowsltsc2025-amd64", "2.45.0-linux-arm64",
                    "latest", "sha-abc1234", "release-x"):
            self.assertIsNone(self.m.parse_version(tag), tag)

    def test_plain_and_suffixed_versions_parse(self):
        self.assertEqual(self.m.parse_version("v2.19.2"), ((2, 19, 2), ()))
        self.assertEqual(self.m.parse_version("6.75.0-alpine3.23"), ((6, 75, 0), (3, 23)))
        self.assertEqual(self.m.parse_version("19.5.3-ce.0"), ((19, 5, 3), (0,)))

    def test_bump_levels(self):
        lvl = self.m.bump_level
        self.assertEqual(lvl("1.2.3", "1.2.4"), "patch")
        self.assertEqual(lvl("1.2.3", "1.3.0"), "minor")
        self.assertEqual(lvl("1.2.3", "2.0.0"), "major")
        self.assertEqual(lvl("8", "9"), "major", "a single-component tag can only move its major")
        self.assertEqual(lvl("6.75.0-alpine3.23", "6.75.0-alpine3.24"), "patch")

    def test_only_patch_and_minor_may_merge_themselves(self):
        ref = self.m.ImageRef("s", Path("f"), 1, "docker.io", "x/y", "1.2.3", False, "x/y:1.2.3")
        minor = self.m.Outdated(ref, "1.3.0")
        major = self.m.Outdated(ref, "2.0.0")
        self.assertTrue(self.m.auto_mergeable([minor]))
        self.assertFalse(self.m.auto_mergeable([minor, major]), "one major holds the whole MR")


class LatestTagTest(unittest.TestCase):
    def setUp(self):
        self.m = load_module()

    def latest(self, current, tags, registry="docker.io"):
        ref = self.m.ImageRef("s", Path("f"), 1, registry, "x/y", current, False, f"x/y:{current}")
        self.m.fetch_dockerhub_tags = lambda repo: tags
        self.m.fetch_ghcr_tags = lambda repo: tags
        return self.m.latest_stable_tag(ref)

    def test_picks_the_newest_stable_tag(self):
        self.assertEqual(self.latest("1.2.3", ["1.2.3", "1.2.9", "1.10.0", "2.0.0-rc1", "latest"]),
                         ("1.10.0", None))

    def test_current_newest_means_nothing_to_do(self):
        self.assertEqual(self.latest("1.10.0", ["1.2.3", "1.10.0"]), (None, None))

    def test_never_proposes_an_older_tag(self):
        self.assertEqual(self.latest("3.0.0", ["2.9.9", "1.0.0"]), (None, None))

    def test_other_numbering_tracks_are_ignored(self):
        """mysql ships 8.4, 9.7 and 26.7.0 side by side: an X.Y pin only
        compares against X.Y tags."""
        self.assertEqual(self.latest("8.0", ["8.4", "26.7.0", "9"]), ("8.4", None))

    def test_a_platform_variant_never_wins(self):
        self.assertEqual(self.latest("2.45.0", ["2.45.3", "2.45.3-windowsltsc2025-amd64"]),
                         ("2.45.3", None))

    def test_no_tag_list_is_reported_as_unchecked_not_as_current(self):
        for tags in (None, []):
            latest, reason = self.latest("1.2.3", tags)
            self.assertIsNone(latest)
            self.assertEqual(reason, self.m.REASON_NO_TAGS)

    def test_private_registries_are_not_queried(self):
        latest, reason = self.latest("1.2.3", ["9.9.9"], registry="registry.example.com")
        self.assertIsNone(latest)
        self.assertIn("not queried", reason)


class FindImagesTest(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.m.COMPOSE_DIR = Path(self.tmp.name)

    def write(self, stack, text):
        d = Path(self.tmp.name) / stack
        d.mkdir()
        (d / "docker-compose.yml").write_text(text)

    def test_reads_tags_digests_ports_and_the_ignore_marker(self):
        self.write("app", (
            "services:\n"
            "  a:\n    image: ghcr.io/o/a:v1.2.3\n"
            "  b:\n    image: repo.example.com:5000/o/b:2.0\n"
            "  c:\n    image: influxdb:2.7.10@sha256:" + "a" * 64 + "\n"
            "  d:\n    # image-check: ignore - bump by hand\n    image: mysql:8.0\n"
            "  e:\n    image: o/e:latest\n"
            "  f:\n    image: o/f\n"))
        refs, skips = self.m.find_images()
        got = {(r.registry, r.repo, r.current_tag, r.pinned_by_digest) for r in refs}
        self.assertEqual(got, {
            ("ghcr.io", "o/a", "v1.2.3", False),
            ("repo.example.com:5000", "o/b", "2.0", False),
            ("docker.io", "library/influxdb", "2.7.10", True)})
        reasons = sorted(s.reason.split(" ")[0] for s in skips)
        self.assertEqual(reasons, ["floating", "image-check:", "no"])

    def test_a_digest_pin_is_never_given_a_one_click_bump(self):
        self.write("app", "services:\n  c:\n    image: influxdb:2.7.10@sha256:" + "a" * 64 + "\n")
        refs, _ = self.m.find_images()
        self.assertIsNone(refs[0].raw_image)


class BumpBranchTest(unittest.TestCase):
    """The branch a bump lands on. start_branch against an existing branch is
    a 400, which used to abort the run for every stack after this one."""

    def setUp(self):
        self.m = load_module()
        self.gl = FakeGitLab()
        self.m.SESSION = self.gl

    def push(self, reuse):
        return self.m.push_bump_commit("b", {}, "image-update/x", "f", "new", "msg", reuse_branch=reuse)

    def test_a_new_branch_is_cut_from_main(self):
        self.assertTrue(self.push(False))
        self.assertEqual(self.gl.branches["image-update/x"], "new")

    def test_a_branch_left_by_a_closed_mr_is_recreated(self):
        self.gl.branches["image-update/x"] = "stale"
        self.assertTrue(self.push(False))
        self.assertEqual(self.gl.log, ["delete-branch", "commit"])

    def test_an_open_mrs_branch_takes_the_newer_tag(self):
        self.gl.branches["image-update/x"] = "previous bump"
        self.assertTrue(self.push(True))
        self.assertEqual(self.gl.log, ["commit"])

    def test_an_unchanged_bump_makes_no_commit(self):
        self.gl.branches["image-update/x"] = "new"
        self.assertFalse(self.push(True))
        self.assertEqual(self.gl.log, [])


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.gl = FakeGitLab()
        self.m.SESSION = self.gl
        self.m.PIPELINE_WAIT_SECONDS = 0
        self.env = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.env)))
        os.environ.update({"CI_API_V4_URL": "https://gl/api/v4", "CI_PROJECT_ID": "1",
                           "GITLAB_API_TOKEN": "t"})
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.m.REPO_ROOT = Path(self.tmp.name)
        self.file = Path(self.tmp.name) / "compose" / "app" / "docker-compose.yml"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("services:\n  a:\n    image: o/a:1.2.3   # pinned\n")

    def outdated(self, latest):
        ref = self.m.ImageRef("app", self.file, 3, "docker.io", "o/a", "1.2.3", False, "o/a:1.2.3")
        return {"app": [self.m.Outdated(ref, latest)]}

    def test_a_minor_bump_edits_only_its_line_and_queues_auto_merge(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.assertEqual(self.gl.branches["image-update/app"],
                         "services:\n  a:\n    image: o/a:1.3.0   # pinned\n")
        self.assertEqual(len(self.gl.mrs), 1)
        self.assertIn("auto-merge", self.gl.log)

    def test_a_major_bump_waits_for_a_human(self):
        self.m.sync_mrs(self.outdated("2.0.0"))
        self.assertEqual(len(self.gl.mrs), 1)
        self.assertNotIn("auto-merge", self.gl.log)

    def test_a_second_run_with_a_newer_tag_updates_the_same_mr(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.m.sync_mrs(self.outdated("1.4.0"))
        self.assertEqual(len(self.gl.mrs), 1)
        self.assertIn("o/a:1.4.0", self.gl.branches["image-update/app"])

    def test_a_caught_up_stack_gets_its_mr_closed(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.m.sync_mrs({})
        self.assertEqual(self.gl.mrs[0]["state"], "closed")

    def test_a_registry_failure_does_not_close_the_open_mr(self):
        """No tag list this run means unknown, not up to date."""
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.m.sync_mrs({}, unverified={"app"})
        self.assertEqual(self.gl.mrs[0]["state"], "opened")

    def test_a_registry_failure_does_not_close_the_open_issue(self):
        self.gl.issues.append({"iid": 1, "state": "opened", "title": "app: 1 image update available"})
        self.m.sync_issues({}, unverified={"app"})
        self.assertEqual(self.gl.issues[0]["state"], "opened")
        self.m.sync_issues({})
        self.assertEqual(self.gl.issues[0]["state"], "closed")

    def test_a_line_that_moved_since_the_scan_is_left_alone(self):
        self.file.write_text("services:\n  a:\n    # moved\n    image: o/a:1.2.3\n")
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.assertEqual(self.gl.mrs, [])


if __name__ == "__main__":
    unittest.main()
