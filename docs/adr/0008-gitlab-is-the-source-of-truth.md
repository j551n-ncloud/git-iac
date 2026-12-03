# ADR 0008: GitLab is the source of truth, GitHub is a mirror

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Guide | [Design decisions](../wiki/design-decisions.md), "Delivery" and "CI runners" |

## Context

- The build pipeline changes versions through one repo URL that matches the build submodule.
- The registry is internal. Cloud runners cannot reach it.
- Issues, merge requests and CI settings must be in one place.

## Decision

1. GitLab (gitlab.com or self-hosted) holds the repos. GitHub is only a mirror.
2. The pipelines are GitLab CI (`.gitlab-ci.yml`).
3. One GitLab group holds all repos. They inherit CI variables, runners and roles.
4. The runner is on the LAN, on a host that the pipeline does not deploy to.

## Rejected options

| Option | Reason |
|---|---|
| GitHub Actions | Cloud runners cannot reach the internal registry. A public registry for one push is not worth the effort |
| GitHub as the source | Two sources of truth for the same repo URL |
| The runner on a deploy target | A deploy would restart the runner that runs it |

## Consequences

Advantages:

- One board shows update merge requests, CVE issues and the host updates issue.
- It works on gitlab.com and on a self-hosted GitLab.

Disadvantages:

- Deploys need GitLab.
- The GitLab host must be patched locally, because a patch from CI restarts the GitLab that runs the job.
