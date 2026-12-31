#!/usr/bin/env python3
"""Guards on .gitlab-ci.yml itself. Nothing here runs a job - these are
assertions about properties that are easy to drop in an edit and whose
loss is invisible until something ships wrong.
"""
import ast
import os
import re
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Reference(list):
    """GitLab's `!reference [job, key]` tag, which safe_load rejects."""


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor(
    "!reference", lambda loader, node: Reference(loader.construct_sequence(node)))


def dereference(node, doc):
    """Resolves references the way GitLab does, after the includes are
    merged. A referenced list is spliced into the list that names it."""
    if isinstance(node, Reference):
        target = doc
        for key in node:
            target = target[key]
        return dereference(target, doc)
    if isinstance(node, dict):
        return {k: dereference(v, doc) for k, v in node.items()}
    if isinstance(node, list):
        out = []
        for item in node:
            value = dereference(item, doc)
            out.extend(value if isinstance(item, Reference) and isinstance(value, list)
                       else [value])
        return out
    return node


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # GitLab merges `include: local:` files into one document before
        # anything else is resolved, so the tests have to as well -
        # otherwise a job moved into an included file silently stops
        # being covered by every assertion here, which is worse than
        # having no assertion at all.
        with open(os.path.join(REPO, ".gitlab-ci.yml")) as f:
            cls.doc = yaml.load(f, Loader)
        for inc in cls.doc.pop("include", []) or []:
            path = inc["local"] if isinstance(inc, dict) else inc
            with open(os.path.join(REPO, path.lstrip("/"))) as f:
                included = yaml.load(f, Loader) or {}
            overlap = set(included) & set(cls.doc)
            assert not overlap, f"{path} redefines {overlap}"
            cls.doc.update(included)
        cls.doc = dereference(cls.doc, cls.doc)
        cls.jobs = {k: v for k, v in cls.doc.items()
                    if isinstance(v, dict) and not k.startswith(".")
                    and k not in ("workflow", "default", "variables", "stages")}

    def resolved(self, name):
        """GitLab merges `extends` parents left to right, child last.
        Without resolving it here, every assertion below would only see
        whichever half of a job happens to be written inline."""
        job = self.doc[name]
        parents = job.get("extends") or []
        if isinstance(parents, str):
            parents = [parents]
        merged = {}
        for p in parents:
            merged.update(self.resolved(p))
        merged.update({k: v for k, v in job.items() if k != "extends"})
        return merged

    def shell(self, name, key="script"):
        """Shell only. These jobs carry long comments that deliberately
        name the commands they avoid (`system prune`, `-a`), so matching
        raw text would flag the explanation as the thing it warns about."""
        lines = "\n".join(self.resolved(name).get(key, [])).splitlines()
        return "\n".join(l for l in lines if not l.lstrip().startswith("#"))

    # --- pipeline shape ----------------------------------------------------

    def test_yaml_parses_and_has_the_expected_jobs(self):
        self.assertEqual(
            sorted(self.jobs),
            ["build-and-push", "cve-scan", "cve-scan-harbor", "detect-changes",
             "gitleaks", "open-deploy-mr", "rebuild", "submodule-check", "test",
             "trivy-check"])

    def test_only_the_cve_scan_schedule_can_create_a_pipeline(self):
        """This replaced an assertion that NO schedule could create a
        pipeline. The reason that rule existed is unchanged - a timer
        must never push images or open merge requests on services/deploy
        - so the allowance is narrowed to one named task, and every
        other schedule is still refused."""
        rules = self.doc["workflow"]["rules"]
        allow = rules[0]
        self.assertIn("schedule", allow["if"])
        for task in ("cve-scan", "submodule-check"):
            self.assertIn(task, allow["if"])
        self.assertNotIn("when", allow, "this rule must permit, not defer")

        deny = rules[1]
        self.assertIn("schedule", deny["if"])
        self.assertEqual(deny["when"], "never",
                         "every other schedule must still be refused")
        self.assertEqual(rules[-1], {"when": "never"})

    def test_no_publishing_job_runs_on_a_schedule(self):
        """The workflow allowance above is not enough on its own: a
        scheduled pipeline still has CI_COMMIT_BRANCH == main, so a job
        whose only rule is `branch == main` would run on the timer. Every
        job that pushes to a registry or writes to services/deploy has to
        refuse a schedule itself."""
        for name in ("build-and-push", "rebuild", "open-deploy-mr", "detect-changes"):
            rules = self.resolved(name).get("rules") or []
            guard = [r for r in rules
                     if "schedule" in str(r.get("if", "")) and r.get("when") == "never"]
            self.assertTrue(guard, f"{name} has no 'schedule -> never' guard")
            self.assertIs(rules[0], guard[0],
                          f"{name}'s schedule guard must come first, "
                          "or an earlier matching rule wins")

    def test_scheduled_jobs_only_run_on_their_own_schedule(self):
        """The inverse: they must not fire on a push or a merge request,
        where they would open issues off whatever is on the branch."""
        for name, task in (("cve-scan", "cve-scan"), ("cve-scan-harbor", "cve-scan"),
                           ("submodule-check", "submodule-check")):
            rules = self.resolved(name)["rules"]
            self.assertEqual(len(rules), 1, name)
            self.assertIn("schedule", rules[0]["if"], name)
            self.assertIn(task, rules[0]["if"], name)

    def test_scheduled_jobs_publish_nothing(self):
        """They read and write GitLab issues. If one ever grows a docker
        push or an MR call, the schedule allowance stops being safe."""
        for name in ("cve-scan", "cve-scan-harbor", "submodule-check"):
            script = self.shell(name) + self.shell(name, "before_script")
            for forbidden in ("docker push", "docker build", "buildx", "open_deploy_mr"):
                self.assertNotIn(forbidden, script, f"{name}: {forbidden}")

    def test_every_job_runs_a_script_that_exists(self):
        """A script renamed without its caller leaves a job that is green
        in the editor and ImportError-shaped at 03:00 on a schedule
        nobody is watching."""
        for name in self.jobs:
            body = "\n".join(self.shell(name, k)
                              for k in ("before_script", "script", "after_script"))
            for ref in sorted(set(re.findall(r"scripts/[\w.-]+", body))):
                self.assertTrue(os.path.exists(os.path.join(REPO, ref)),
                                f"{name} runs {ref}, which does not exist")

    def test_scheduled_scripts_never_touch_services_deploy(self):
        """The schedule allowance rests on these two reaching neither
        the registry nor services/deploy. submodule-check opens a merge request
        now, which is only safe while the project it opens it against is
        this one - an MR on services/deploy is a redeploy waiting for one
        click, and a timer must not queue those up.

        The CVE jobs do read services/deploy, to judge the image that runs.
        They do so through deploy_repo.py, which gets the read token itself
        and only GETs. So neither a job definition nor a script of these
        jobs, nor a local module one imports, may name the write token, and
        only deploy_repo.py names the read token.

        This is a check of the source. It cannot catch a name which the code
        builds at run time, or a module loaded in a way it does not see. It
        guards against mistakes, not against intent. GitLab also gives a
        project variable to every job unless it is scoped."""
        for name in ("cve-scan", "cve-scan-harbor", "submodule-check"):
            definition = yaml.safe_dump([self.resolved(name), self.doc.get("variables"),
                                         self.doc.get("default")], width=10**6)
            self.assertNotIn("DEPLOY_API_TOKEN", definition, name)
            body = "\n".join(self.shell(name, k)
                              for k in ("before_script", "script", "after_script"))
            listed = set(re.findall(r"scripts/[\w.-]+", body))
            for ref in sorted(self.with_local_imports(listed)):
                full = os.path.join(REPO, ref)
                if not os.path.exists(full):
                    continue      # the test above is the one that reports this
                with open(full) as f:
                    source = f.read()
                forbidden = ["DEPLOY_API_TOKEN", "__import__", "exec(", "eval("]
                if ref != "scripts/deploy_repo.py":
                    forbidden += ["DEPLOY_PROJECT_PATH", "DEPLOY_READ_TOKEN"]
                if ref in listed:
                    forbidden.append("docker ")
                for word in forbidden:
                    self.assertNotIn(word, source, f"{name} runs {ref}: {word}")
                if ref.endswith(".py"):
                    # submodule-check runs git and trivy_findings.py runs
                    # trivy, everything else of the CVE jobs is kept off those.
                    banned = {"open_deploy_mr"}
                    if name.startswith("cve-scan"):
                        banned.add("importlib")
                        if ref != "scripts/trivy_findings.py":
                            banned.add("subprocess")
                    self.assertFalse(banned & self.imports(source), f"{ref} imports {banned}")

    def with_local_imports(self, refs):
        """The scripts, and every module under scripts/ they import."""
        found, todo = set(), list(refs)
        while todo:
            ref = todo.pop()
            full = os.path.join(REPO, ref)
            if ref in found or not os.path.exists(full):
                continue
            found.add(ref)
            if ref.endswith(".py"):
                with open(full) as f:
                    todo += [f"scripts/{m}.py" for m in self.imports(f.read())]
        return found

    @staticmethod
    def imports(source):
        found = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                found.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                found.add((node.module or "").split(".")[0])
        return found

    def test_the_deploy_reader_can_only_read(self):
        """The one thing deploy_repo.py may do with a session is `get`, and
        it may hand it on only to its own functions."""
        with open(os.path.join(REPO, "scripts", "deploy_repo.py")) as f:
            source = f.read()
        self.assertLessEqual(self.imports(source), {"__future__", "os", "re", "requests"})
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, ("post", "put", "patch", "delete", "request"),
                                 f"line {node.lineno}: deploy_repo.py writes")
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual((node.module or "").split(".")[0], "requests",
                                    f"line {node.lineno}: import requests as a whole")
        own = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        allowed = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, ("getattr", "vars", "eval", "exec", "__import__"))
                    if node.func.id in own:
                        allowed.update(map(id, node.args))
                elif (isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                      and isinstance(node.func.value, ast.Name)):
                    allowed.add(id(node.func.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "session":
                self.assertIn(id(node), allowed, f"line {node.lineno}: session used for more than get")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id == "requests":
                self.assertIn(node.attr, ("utils", "RequestException"),
                              f"line {node.lineno}: requests.{node.attr}")

    def test_the_scheduled_bump_never_merges_its_own_mr(self):
        """main is Maintainer+ to push but Developer+ to merge, and the
        token this job runs as is a Developer - so GitLab would let it
        merge what it opens. Nothing in the script does, and this is what
        keeps it that way: a human clicking merge is the only thing left
        between a timer and a registry push."""
        with open(os.path.join(REPO, "scripts", "bump_submodules.py")) as f:
            lines = f.read().splitlines()
        # Line at a time: matching the whole file means a failure prints
        # the whole file, and the one line that did it is the thing you
        # need to see.
        for n, line in enumerate(lines, 1):
            for forbidden in ('/merge"', "/merge'", "merge_when_pipeline_succeeds",
                              "auto_merge", "merge_immediately"):
                self.assertNotIn(forbidden, line,
                                 f"bump_submodules.py:{n} would merge its own MR")

    def test_every_job_runs_on_the_build_runner(self):
        """This pipeline needs network access to the registry and a privileged
        host for dind. Landing on services/deploy's k3s-runner instead
        fails in ways that look like anything but a missing tag."""
        self.assertEqual(self.doc["default"]["tags"], ["build"])
        for name in self.jobs:
            self.assertEqual(self.resolved(name).get("tags", ["build"]), ["build"], name)

    def test_only_the_checks_run_on_merge_requests(self):
        """An MR must not publish an image. `test` and `gitleaks` touch no
        registry and no API, which is what makes them safe there - they are
        the only jobs whose rules do not require the default branch."""
        for name in self.jobs:
            rules = self.resolved(name)["rules"]
            if name in ("test", "gitleaks"):
                # Has rules only to sit out the CVE schedule; nothing in
                # them may restrict it to main, or MRs stop being tested.
                self.assertFalse(any("CI_DEFAULT_BRANCH" in str(r.get("if", ""))
                                     for r in rules))
                continue
            gating = [r for r in rules if r.get("when") != "never"]
            self.assertTrue(gating, name)
            self.assertTrue(
                all("CI_DEFAULT_BRANCH" in r["if"] or "SCHEDULE_TASK" in r["if"]
                    for r in gating), name)

    # --- serialisation -----------------------------------------------------

    def test_jobs_that_write_somewhere_are_serialised(self):
        """Two pipelines racing the same registry, or the same
        build/<name> branch on services/deploy."""
        for name in ("build-and-push", "rebuild", "open-deploy-mr"):
            self.assertIn("resource_group", self.resolved(name), name)

    def test_nothing_is_interruptible(self):
        """The reflex fix for a queue, and wrong here: detect-changes
        only diffs its own push range, so cancelling a superseded
        pipeline means the submodule bump it carried is never built by
        anything, and the next pipeline's range starts after it."""
        for name in self.jobs:
            self.assertNotIn("interruptible", self.resolved(name), name)

    # --- the build itself ---------------------------------------------------

    def test_both_build_jobs_run_the_same_script(self):
        """The manual job exists to rebuild exactly what the automatic
        one would have. Two inline copies of the loop would drift."""
        for name in ("build-and-push", "rebuild"):
            self.assertIn("scripts/build-images.sh", self.shell(name), name)

    def test_a_manual_rebuild_exists_and_is_opt_in(self):
        """Without it the only way to rebuild anything is an empty
        submodule bump, which lies in the history of the repo you push
        it to."""
        rules = self.resolved("rebuild")["rules"]
        self.assertTrue(any(r.get("when") == "manual" for r in rules))
        self.assertEqual(self.resolved("rebuild")["variables"]["FORCE_REBUILD"], "false")

    def test_prune_runs_even_when_the_build_failed(self):
        """A failed build is exactly when a pile of half-finished
        layers gets left on the runner."""
        after = self.shell("build-and-push", "after_script")
        self.assertIn("docker image prune -f", after)
        for bad in ("prune -a", "system prune"):
            self.assertNotIn(bad, after)

    def test_built_images_is_a_plain_artifact_not_dotenv(self):
        """dotenv key validation rejects hyphens, and every image name
        here has one (dashboard-api)."""
        for name in ("build-and-push", "rebuild"):
            artifacts = self.resolved(name)["artifacts"]
            self.assertIn("built_images.env", artifacts["paths"], name)
            self.assertNotIn("reports", artifacts, name)

    def test_the_git_stack_handover_file_is_published_too(self):
        """open_deploy_mr.py bumps a `version:` pin from this, so a job
        that publishes only built_images.env silently stops bumping
        every git stack while still looking green."""
        for name in ("build-and-push", "rebuild"):
            self.assertIn("built_submodules.tsv", self.resolved(name)["artifacts"]["paths"], name)

    def test_no_floating_tags_on_anything_this_pipeline_builds(self):
        """Same discipline services/deploy applies to every compose pin.
        Job images are pinned by policy elsewhere; this is about what
        gets pushed to the registry."""
        with open(os.path.join(REPO, "scripts", "build-images.sh")) as f:
            body = "\n".join(l for l in f if not l.lstrip().startswith("#"))
        self.assertNotIn(":latest", body)

    # --- CVE backends and the build-time trivy check ------------------------

    def test_the_two_cve_jobs_are_mutually_exclusive_on_the_backend(self):
        """Exactly one of them runs for a given CVE_BACKEND: trivy is the
        default (unset), harbor is opt-in."""
        trivy = self.resolved("cve-scan")["rules"][0]["if"]
        harbor = self.resolved("cve-scan-harbor")["rules"][0]["if"]
        self.assertIn('$CVE_BACKEND != "harbor"', trivy)
        self.assertIn('$CVE_BACKEND == "harbor"', harbor)

    def test_trivy_images_are_pinned_to_a_version_and_digest(self):
        # Digest too: the Trivy ecosystem had a supply-chain compromise in
        # March 2026 (GHSA, fixed in 0.69.3), so a tag alone is not enough.
        for name in ("cve-scan", "trivy-check"):
            image = self.resolved(name)["image"]
            self.assertEqual(image["entrypoint"], [""], name)
            self.assertRegex(image["name"], r"^aquasec/trivy:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$", name)

    def test_trivy_db_is_cached(self):
        for name in ("cve-scan", "trivy-check"):
            job = self.resolved(name)
            self.assertIn(".trivycache/", job["cache"]["paths"], name)
            self.assertTrue(job["variables"]["TRIVY_CACHE_DIR"].endswith("/.trivycache"), name)

    def test_the_trivy_cve_job_reads_deploy_with_a_read_only_token(self):
        with open(os.path.join(REPO, "scripts", "deploy_repo.py")) as f:
            source = f.read()
        self.assertIn("DEPLOY_READ_TOKEN", source)
        self.assertNotIn("DEPLOY_API_TOKEN", source)

    def test_trivy_check_runs_between_build_and_the_merge_request(self):
        stages = self.doc["stages"]
        self.assertEqual(self.resolved("trivy-check")["stage"], "check")
        self.assertLess(stages.index("build"), stages.index("check"))
        self.assertLess(stages.index("check"), stages.index("open-mr"))

    def test_trivy_check_is_report_only_unless_fail_on_is_set(self):
        rules = self.resolved("trivy-check")["rules"]
        gating = [r for r in rules if r.get("when") != "never"]
        with_fail_on = [r for r in gating if "TRIVY_FAIL_ON" in r["if"]]
        without = [r for r in gating if "TRIVY_FAIL_ON" not in r["if"]]
        self.assertEqual([r["allow_failure"] for r in with_fail_on], [False])
        self.assertEqual([r["allow_failure"] for r in without], [True])
        # the strict rule must come first, or the lenient one always wins
        self.assertIs(gating[0], with_fail_on[0])

    def test_trivy_check_can_be_switched_off_and_never_runs_on_a_schedule(self):
        rules = self.resolved("trivy-check")["rules"]
        self.assertEqual(rules[0]["when"], "never")
        self.assertIn("schedule", rules[0]["if"])
        self.assertTrue(any('TRIVY_CHECK == "false"' in r["if"] and r["when"] == "never"
                            for r in rules))

    def test_trivy_check_reads_the_handover_of_whichever_builder_ran(self):
        job = self.resolved("trivy-check")
        self.assertEqual(sorted(job["dependencies"]), ["build-and-push", "rebuild"])
        self.assertIn("trivy-reports/", job["artifacts"]["paths"])
        self.assertEqual(job["artifacts"]["when"], "always")

    def test_the_build_login_goes_through_the_registry_resolver(self):
        """No HARBOR_* check left inline: that is what made the pipeline
        Harbor-only."""
        before = self.shell("build-and-push", "before_script")
        self.assertIn("scripts/registry.py --export", before)
        self.assertNotIn("HARBOR_", before)


if __name__ == "__main__":
    unittest.main()
