#!/usr/bin/env python3
"""registry.py decides where images go and what they are called. The
cases that matter: the old HARBOR_* names keep working, REGISTRY_* wins,
and GitLab's own registry (host/group/project/image) is only the default
when nothing else is set.
"""
import importlib.util
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "scripts", "registry.py")


def load():
    spec = importlib.util.spec_from_file_location("registry", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["registry"] = mod      # dataclasses looks the module up here
    spec.loader.exec_module(mod)
    return mod


GITLAB = {"CI_REGISTRY": "registry.gitlab.example.com",
          "CI_REGISTRY_IMAGE": "registry.gitlab.example.com/grp/build",
          "CI_REGISTRY_USER": "gitlab-ci-token", "CI_REGISTRY_PASSWORD": "jobtoken"}


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.r = load()

    def test_registry_variables(self):
        reg = self.r.resolve({"REGISTRY_URL": "zot.example.com:5000", "REGISTRY_PROJECT": "build",
                              "REGISTRY_USER": "ci", "REGISTRY_PASSWORD": "pw"})
        self.assertEqual((reg.source, reg.repo), ("registry", "zot.example.com:5000/build"))
        self.assertEqual(reg.ref("api", "abc1234"), "zot.example.com:5000/build/api:abc1234")
        self.assertEqual((reg.user, reg.password), ("ci", "pw"))

    def test_registry_token_is_accepted_as_the_password(self):
        reg = self.r.resolve({"REGISTRY_URL": "r.example.com", "REGISTRY_PROJECT": "p",
                              "REGISTRY_USER": "u", "REGISTRY_TOKEN": "tok"})
        self.assertEqual(reg.password, "tok")

    def test_harbor_names_are_the_fallback(self):
        reg = self.r.resolve({"HARBOR_URL": "registry.example.com", "HARBOR_PROJECT": "library",
                              "HARBOR_ROBOT_USER": "robot$ci", "HARBOR_ROBOT_TOKEN": "tok"})
        self.assertEqual((reg.source, reg.repo), ("harbor", "registry.example.com/library"))
        self.assertEqual((reg.user, reg.password), ("robot$ci", "tok"))

    def test_registry_names_win_over_harbor_names(self):
        reg = self.r.resolve({"REGISTRY_URL": "new.example.com", "REGISTRY_PROJECT": "n",
                              "REGISTRY_USER": "nu", "REGISTRY_PASSWORD": "np",
                              "HARBOR_URL": "old.example.com", "HARBOR_PROJECT": "o",
                              "HARBOR_ROBOT_USER": "ou", "HARBOR_ROBOT_TOKEN": "op"})
        self.assertEqual((reg.repo, reg.user, reg.password), ("new.example.com/n", "nu", "np"))

    def test_fallback_is_per_variable(self):
        """REGISTRY_URL with the project and login still on HARBOR_*:
        a half-migrated setup resolves, it does not mix up."""
        reg = self.r.resolve({"REGISTRY_URL": "r.example.com", "HARBOR_PROJECT": "library",
                              "HARBOR_ROBOT_USER": "u", "HARBOR_ROBOT_TOKEN": "t"})
        self.assertEqual(reg.repo, "r.example.com/library")

    def test_scheme_and_trailing_slash_are_dropped(self):
        reg = self.r.resolve({"REGISTRY_URL": "https://r.example.com/", "REGISTRY_PROJECT": "/p/",
                              "REGISTRY_USER": "u", "REGISTRY_PASSWORD": "x"})
        self.assertEqual((reg.url, reg.repo), ("r.example.com", "r.example.com/p"))

    def test_gitlab_layout_has_the_project_in_the_path(self):
        reg = self.r.resolve(dict(GITLAB))
        self.assertEqual(reg.source, "gitlab")
        self.assertEqual(reg.repo, "registry.gitlab.example.com/grp/build")
        self.assertEqual(reg.ref("dashboard-api", "abc1234"),
                         "registry.gitlab.example.com/grp/build/dashboard-api:abc1234")
        self.assertEqual((reg.user, reg.password), ("gitlab-ci-token", "jobtoken"))

    def test_gitlab_falls_back_to_the_job_token(self):
        reg = self.r.resolve({"CI_REGISTRY": "r.example.com", "CI_REGISTRY_IMAGE": "r.example.com/g/p",
                              "CI_JOB_TOKEN": "jt"})
        self.assertEqual((reg.user, reg.password), ("gitlab-ci-token", "jt"))

    def test_explicit_registry_beats_the_gitlab_default(self):
        env = dict(GITLAB, REGISTRY_URL="zot.example.com", REGISTRY_PROJECT="build",
                   REGISTRY_USER="u", REGISTRY_PASSWORD="p")
        self.assertEqual(self.r.resolve(env).repo, "zot.example.com/build")

    def test_harbor_project_is_still_required(self):
        with self.assertRaises(self.r.RegistryConfigError):
            self.r.resolve({"HARBOR_URL": "h.example.com", "HARBOR_ROBOT_USER": "u",
                            "HARBOR_ROBOT_TOKEN": "t"})

    def test_project_may_be_empty_with_registry_url(self):
        reg = self.r.resolve({"REGISTRY_URL": "zot.example.com", "REGISTRY_USER": "u",
                              "REGISTRY_PASSWORD": "p"})
        self.assertEqual(reg.ref("api", "t"), "zot.example.com/api:t")

    def test_nothing_set_is_an_error_naming_the_variable(self):
        with self.assertRaises(self.r.RegistryConfigError) as cm:
            self.r.resolve({})
        self.assertIn("REGISTRY_URL is empty", str(cm.exception))

    def test_missing_credentials_are_an_error_unless_not_needed(self):
        env = {"REGISTRY_URL": "r.example.com", "REGISTRY_PROJECT": "p"}
        with self.assertRaises(self.r.RegistryConfigError):
            self.r.resolve(env)
        self.assertEqual(self.r.resolve(env, need_creds=False).repo, "r.example.com/p")


class CliTest(unittest.TestCase):
    def run_cli(self, env, *args):
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("REGISTRY_", "HARBOR_", "CI_"))}
        e.update(env)
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, env=e)

    def test_export_is_evaluable_shell_and_quotes_values(self):
        proc = self.run_cli({"REGISTRY_URL": "r.example.com", "REGISTRY_PROJECT": "p",
                             "REGISTRY_USER": "robot$ci", "REGISTRY_PASSWORD": "a b'c"},
                            "--export")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = subprocess.run(["sh", "-c", proc.stdout + '\nprintf "%s|%s" "$REGISTRY_USER" "$REGISTRY_PASSWORD"'],
                             capture_output=True, text=True).stdout
        self.assertEqual(out, "robot$ci|a b'c")

    def test_no_creds_leaves_them_out(self):
        proc = self.run_cli({"REGISTRY_URL": "r.example.com", "REGISTRY_PROJECT": "p"},
                            "--export", "--no-creds")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("PASSWORD", proc.stdout)
        self.assertIn("REGISTRY_REPO=r.example.com/p", proc.stdout)

    def test_error_goes_to_stderr_with_status_1(self):
        proc = self.run_cli({}, "--export")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("REGISTRY_URL is empty", proc.stderr)


if __name__ == "__main__":
    unittest.main()
