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
import types
import unittest
from pathlib import Path

import requests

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
    start_branch on a branch that exists, as the real Commits API does.
    User 1 is the script: it opens the MRs and closes the caught-up ones."""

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
            mrs = [m for m in self.mrs if params.get("state") in (None, m["state"])]
            if "source_branch" in params:
                mrs = [m for m in mrs if m["source_branch"] == params["source_branch"]]
            # ordered and cut as asked, GitLab's defaults are created_at, desc, 20
            mrs = sorted(mrs, key=lambda m: m[params.get("order_by", "created_at")],
                         reverse=params.get("sort", "desc") == "desc")
            return Resp(200, mrs[:params.get("per_page", 20)])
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
                  "created_at": len(self.mrs) + 1,
                  "source_branch": data["source_branch"], "title": data["title"],
                  "description": data["description"], "author": {"id": 1},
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
            item.update(state="closed", closed_by={"id": 1})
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

    def test_the_short_python_prereleases_are_never_versions(self):
        for tag in ("3.16.0a3-alpine3.25", "3.16.0b1", "3.16.0A3"):
            self.assertIsNone(self.m.parse_version(tag), tag)
        # openssl's letter releases and a build behind a separator stay versions
        for tag in ("1.1.1a", "2.4.1-b12", "3.15.3-alpine3.25"):
            self.assertIsNotNone(self.m.parse_version(tag), tag)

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
        self.m.fetch_v2_tags = lambda registry, repo, pinned: tags
        return self.m.latest_stable_tag(ref)

    def test_picks_the_newest_stable_tag(self):
        self.assertEqual(self.latest("1.2.3", ["1.2.3", "1.2.9", "1.10.0", "2.0.0-rc1", "latest"]),
                         ("1.10.0", None))

    def test_a_python_alpha_is_no_upgrade(self):
        """python:3.13.18-alpine went to 3.16.0a2 by itself on 2026-11-30."""
        tags = ["3.16.0a3-alpine3.25", "3.15.3-alpine3.25", "3.15.2-alpine3.25"]
        self.assertEqual(self.latest("3.15.2-alpine3.25", tags), ("3.15.3-alpine3.25", None))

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


class V2TagsTest(unittest.TestCase):
    def setUp(self):
        self.m = load_module()
        self.asked = []
        self.urls = []

    def fetch(self, repo, tags, registry="ghcr.io"):
        test = self

        class Resp:
            status_code, links = 200, {}

            def raise_for_status(self):
                pass

            def json(self):
                return {"token": "t", "tags": tags}

        class Session:
            def get(self, url, params=None, **kw):
                test.urls.append(url)
                if url.endswith("/tags/list"):
                    test.asked.append(params)
                return Resp()

        self.m.SESSION = Session()
        return self.m.fetch_v2_tags(registry, repo, "v3.4.3")

    def test_immich_is_read_from_the_pinned_tag(self):
        self.assertEqual(self.fetch("immich-app/immich-server", ["v4.0.0"]), ["v4.0.0"])
        self.assertEqual(self.asked, [{"n": 1000, "last": "v3.4.3"}])

    def test_everything_else_is_read_from_the_start(self):
        self.fetch("o/app", ["v1.0.0"])
        self.assertEqual(self.asked, [{"n": 1000}])

    def test_gitlab_is_asked_at_its_own_addresses(self):
        self.assertEqual(self.fetch("o/app", ["1.0.0"], "registry.gitlab.com"), ["1.0.0"])
        self.assertEqual(self.urls, ["https://gitlab.com/jwt/auth",
                                     "https://registry.gitlab.com/v2/o/app/tags/list"])

    def test_nothing_after_the_pin_is_an_empty_list(self):
        """ghcr.io answers `"tags": null` then."""
        self.assertEqual(self.fetch("immich-app/immich-server", None), [])


class RateLimitTest(unittest.TestCase):
    """A 429 is about this moment, not about the image."""

    def setUp(self):
        self.m = load_module()
        self.waits = []
        self.m.time = types.SimpleNamespace(sleep=self.waits.append)

    def answer(self, *statuses):
        left = list(statuses)
        body = {"token": "t", "tags": ["v2.0.0"], "results": [{"name": "2.0.0"}]}

        class Response(Resp):
            def raise_for_status(self):
                if self.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {self.status_code}")

        class Session:
            def get(self, url, **kw):
                return Response(left.pop(0) if left else 200, body)

        self.m.SESSION = Session()

    def test_a_429_on_the_token_or_the_tag_list_is_tried_again(self):
        self.answer(429, 200, 429, 429, 200)
        self.assertEqual(self.m.fetch_v2_tags("ghcr.io", "o/a", "v1.0.0"), ["v2.0.0"])
        self.assertEqual(self.waits, [2, 2, 5])

    def test_docker_hub_is_tried_again_too(self):
        self.answer(429, 200)
        self.assertEqual(self.m.fetch_dockerhub_tags("o/a"), ["2.0.0"])

    def test_it_gives_up_after_the_last_wait(self):
        self.answer(*[429] * 50)
        self.assertIsNone(self.m.fetch_v2_tags("ghcr.io", "o/a", "v1.0.0"))
        self.assertEqual(self.waits, list(self.m.RATE_LIMIT_WAITS))

    def test_other_errors_are_not_retried(self):
        self.answer(500)
        self.assertIsNone(self.m.fetch_v2_tags("ghcr.io", "o/a", "v1.0.0"))
        self.assertEqual(self.waits, [])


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

    def two_outdated(self, **latest):
        """Images o/a and o/b, only the ones named are behind."""
        self.file.write_text("services:\n  a:\n    image: o/a:1.2.3\n  b:\n    image: o/b:2.0.0\n")
        pins = {"a": (3, "1.2.3"), "b": (5, "2.0.0")}
        items = []
        for name, tag in latest.items():
            line, pin = pins[name]
            ref = self.m.ImageRef("app", self.file, line, "docker.io", f"o/{name}", pin, False, f"o/{name}:{pin}")
            items.append(self.m.Outdated(ref, tag))
        return {"app": items}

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

    def test_a_bump_a_person_closed_is_not_offered_again(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.gl.mrs[0].update(state="closed", closed_by={"id": 2})
        self.gl.log.clear()
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.assertEqual(len(self.gl.mrs), 1)
        self.assertEqual(self.gl.log, [])   # its branch stays, so it can be reopened
        self.m.sync_mrs(self.outdated("1.3.1"))   # a newer tag is a new offer
        self.assertEqual([m["state"] for m in self.gl.mrs], ["closed", "opened"])
        self.assertIn("auto-merge", self.gl.log)

    def test_a_bump_which_was_merged_and_taken_back_is_not_offered_again(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.gl.mrs[0]["state"] = "merged"
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.assertEqual(len(self.gl.mrs), 1)

    def test_a_bump_this_script_closed_itself_is_offered_again(self):
        """A tag list which lacks the tag for a day closes the MR as caught up."""
        self.m.sync_mrs(self.outdated("2.0.0"))
        self.m.sync_mrs({})
        self.assertEqual(self.gl.mrs[0]["state"], "closed")
        self.m.sync_mrs(self.outdated("2.0.0"))
        self.assertEqual([m["state"] for m in self.gl.mrs], ["closed", "opened"])

    def test_a_merged_bump_stays_held_when_one_image_is_taken_back(self):
        self.m.sync_mrs(self.two_outdated(a="1.3.0", b="2.1.0"))
        self.gl.mrs[0]["state"] = "merged"
        self.m.sync_mrs(self.two_outdated(a="1.3.0"))
        self.assertEqual(len(self.gl.mrs), 1)

    def test_a_closed_bump_stays_held_when_one_image_is_bumped_by_hand(self):
        self.m.sync_mrs(self.two_outdated(a="1.3.0", b="2.1.0"))
        self.gl.mrs[0].update(state="closed", closed_by={"id": 2})
        self.m.sync_mrs(self.two_outdated(a="1.3.0"))
        self.assertEqual(len(self.gl.mrs), 1)

    def test_a_tag_offered_for_another_image_is_a_new_offer(self):
        self.m.sync_mrs(self.two_outdated(a="1.3.0", b="2.1.0"))
        self.gl.mrs[0].update(state="closed", closed_by={"id": 2})
        self.m.sync_mrs(self.two_outdated(a="2.1.0"))
        self.assertEqual(len(self.gl.mrs), 2)

    def test_a_newer_tag_for_one_image_is_a_new_offer(self):
        self.m.sync_mrs(self.two_outdated(a="1.3.0", b="2.1.0"))
        self.gl.mrs[0].update(state="closed", closed_by={"id": 2})
        self.m.sync_mrs(self.two_outdated(a="1.3.0", b="2.2.0"))
        self.assertEqual(len(self.gl.mrs), 2)

    def test_the_newest_earlier_mr_decides(self):
        for tag in ("1.3.0", "1.3.1"):
            self.m.sync_mrs(self.outdated(tag))
            self.gl.mrs[-1].update(state="closed", closed_by={"id": 2})
        self.m.sync_mrs(self.outdated("1.3.1"))
        self.assertEqual(len(self.gl.mrs), 2)

    def test_a_closed_bump_without_a_closer_is_offered_again(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.gl.mrs[0].update(state="closed", closed_by=None)
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.assertEqual(len(self.gl.mrs), 2)

    def test_a_registry_failure_does_not_close_the_open_mr(self):
        """No tag list this run means unknown, not up to date."""
        self.m.sync_mrs(self.outdated("1.3.0"))
        self.m.sync_mrs({}, unverified={"app"})
        self.assertEqual(self.gl.mrs[0]["state"], "opened")

    def test_a_half_checked_stack_gets_no_mr(self):
        self.m.sync_mrs(self.outdated("2.0.0"), unverified={"app"})
        self.assertEqual(self.gl.mrs, [])
        self.assertNotIn("image-update/app", self.gl.branches)

    def test_a_half_checked_stack_keeps_its_open_mr_as_it_is(self):
        self.m.sync_mrs(self.outdated("1.3.0"))
        before = self.gl.branches["image-update/app"]
        self.m.sync_mrs(self.outdated("1.4.0"), unverified={"app"})
        self.assertEqual(self.gl.branches["image-update/app"], before)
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
