#!/usr/bin/env python3
"""Which container registry the build pushes to, resolved from the
environment in one place so the shell scripts, the CVE check and the
tests cannot disagree about it.

Neutral variables:

  REGISTRY_URL        host[:port], no scheme
  REGISTRY_PROJECT    namespace under the host (Harbor project, zot path).
                      Empty is allowed with REGISTRY_URL: images then sit
                      at the registry root, which zot permits.
  REGISTRY_USER
  REGISTRY_PASSWORD   or REGISTRY_TOKEN

The old Harbor names still work as fallbacks, so an existing Harbor setup
needs no change: HARBOR_URL, HARBOR_PROJECT, HARBOR_ROBOT_USER,
HARBOR_ROBOT_TOKEN. REGISTRY_* wins when both are set.

When no URL is set at all and the job runs in GitLab CI, the instance's
own container registry is used: CI_REGISTRY, CI_REGISTRY_IMAGE as the
image path, CI_REGISTRY_USER / CI_REGISTRY_PASSWORD (or CI_JOB_TOKEN).

Image naming differs by layout, and only the prefix differs:

  Harbor, zot:  <host>/<project>/<image>:<tag>
  GitLab:       <host>/<group>/<project>/<image>:<tag>   (CI_REGISTRY_IMAGE)

so everything else builds `<repo>/<image>:<tag>` from Registry.repo.

CLI: `registry.py --export [--no-creds]` prints shell assignments for
`eval`. Stdlib only.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from dataclasses import dataclass


class RegistryConfigError(Exception):
    pass


@dataclass(frozen=True)
class Registry:
    source: str       # "registry" (REGISTRY_*), "harbor" (HARBOR_*), "gitlab"
    url: str          # host[:port], what `login` takes
    project: str      # namespace under url, may be empty
    repo: str         # image path prefix, no trailing slash
    user: str
    password: str

    def ref(self, name: str, tag: str) -> str:
        return f"{self.repo}/{name}:{tag}"


def _first(env, *names: str) -> str:
    for n in names:
        v = (env.get(n) or "").strip()
        if v:
            return v
    return ""


def _host(url: str) -> str:
    return re.sub(r"^[a-z]+://", "", url.strip()).rstrip("/")


def resolve(env=None, need_creds: bool = True) -> Registry:
    env = os.environ if env is None else env
    url = _host(_first(env, "REGISTRY_URL", "HARBOR_URL"))
    project = _first(env, "REGISTRY_PROJECT", "HARBOR_PROJECT").strip("/")
    user = _first(env, "REGISTRY_USER", "HARBOR_ROBOT_USER")
    password = _first(env, "REGISTRY_PASSWORD", "REGISTRY_TOKEN", "HARBOR_ROBOT_TOKEN")

    if url:
        source = "registry" if _first(env, "REGISTRY_URL") else "harbor"
        # Harbor refuses a push without a project, so the old variable
        # keeps its old requirement.
        if source == "harbor" and not project:
            raise RegistryConfigError("HARBOR_PROJECT is empty (or set REGISTRY_PROJECT).")
        repo = f"{url}/{project}" if project else url
    elif _first(env, "CI_REGISTRY"):
        source = "gitlab"
        url = _host(env["CI_REGISTRY"])
        if project:
            repo = f"{url}/{project}"
        else:
            repo = _first(env, "CI_REGISTRY_IMAGE").rstrip("/")
            if not repo:
                raise RegistryConfigError(
                    "CI_REGISTRY is set but CI_REGISTRY_IMAGE is empty: "
                    "is the container registry enabled for this project?")
        user = user or _first(env, "CI_REGISTRY_USER") or (
            "gitlab-ci-token" if _first(env, "CI_JOB_TOKEN") else "")
        password = password or _first(env, "CI_REGISTRY_PASSWORD", "CI_JOB_TOKEN")
    else:
        raise RegistryConfigError(
            "REGISTRY_URL is empty (HARBOR_URL too, and no GitLab CI_REGISTRY): "
            "set REGISTRY_URL and REGISTRY_PROJECT, see README.md.")

    if need_creds:
        for label, value in (("REGISTRY_USER", user), ("REGISTRY_PASSWORD", password)):
            if not value:
                raise RegistryConfigError(f"{label} is empty (HARBOR_ROBOT_* are the old names).")
    return Registry(source, url, project, repo, user, password)


def export(reg: Registry, creds: bool = True) -> str:
    pairs = [("REGISTRY_SOURCE", reg.source), ("REGISTRY_URL", reg.url),
             ("REGISTRY_REPO", reg.repo)]
    if creds:
        pairs += [("REGISTRY_USER", reg.user), ("REGISTRY_PASSWORD", reg.password)]
    return "\n".join(f"{k}={shlex.quote(v)}" for k, v in pairs)


def main(argv: list[str]) -> int:
    if "--export" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    creds = "--no-creds" not in argv
    try:
        reg = resolve(need_creds=creds)
    except RegistryConfigError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(export(reg, creds))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
