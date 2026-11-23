# build

Builds a fleet's own container images, pushes them to a container
registry of your choice (GitLab's own by default, or zot, or Harbor),
and opens a merge request against the companion `deploy` repo to bump
the compose pins. Merging there deploys, same as
any other change.

Kept separate from `deploy` on purpose: `deploy` only ever consumes a
pinned image reference. This repo is where one comes from.

> **Public fork.** This is a sanitized copy of a private repo. Hostnames,
> registry URLs, group names and credentials have been replaced with
> `example.com` placeholders, and the two real image sources have been
> swapped for the sample projects under `projects/`. The pipeline logic,
> the scripts and the tests are unchanged. See
> [What to change if you fork this](#what-to-change-if-you-fork-this).

```mermaid
flowchart TB
  dev["you\n(workstation)"]

  subgraph gitlab_srv["self-hosted GitLab"]
    src["projects/&lt;name&gt; source repos\ndashboard (private, SSH) + docs-site"]
    repo["build repo\n.gitlab-ci.yml + submodules"]
    runner["k3s-build-runner\nKubernetes executor on k3s\nprivileged pods, docker-in-docker"]
    repo -->|push to main| runner
  end

  subgraph gh["GitHub"]
    ghmirror["&lt;org&gt;/&lt;name&gt;\nread-only replica"]
  end

  subgraph reg["container registry\n(GitLab built-in by default, zot or Harbor)"]
    images["&lt;registry path&gt;/&lt;image&gt;:&lt;submodule SHA&gt;"]
  end

  trivy["Trivy\nreads images straight from the registry"]

  deployrepo["deploy repo\ncompose pins + git_stack version"]

  dev -->|commit + push| src
  src -->|GitLab push mirror| ghmirror
  dev -->|sync-submodule.sh\nbumps the pointer| repo
  runner -->|detect-changes\nwhich submodule moved| runner
  runner -->|build-and-push| images
  runner -->|open-deploy-mr\none MR per stack| deployrepo
  images -.->|trivy-check after every push\nreport only unless TRIVY_FAIL_ON| trivy
  trivy -.->|cve-scan, daily 07:00\nissue per image| repo
  src -.->|submodule-check compares pins\ndaily 07:30, MR if behind| repo
  deployrepo -->|merge -> auto-deploy| fleet["the host that runs it"]
```

## Quick reference

| | |
|---|---|
| Add an image source | `scripts/add-submodule.sh <repo-url> [name]` |
| Mirror it to GitHub | `scripts/add-mirror.sh <gitlab-path> <gh-owner/repo>` |
| Ship a change | `scripts/sync-submodule.sh <name> "message"` |
| Rebuild without a change | manual `rebuild` job, `REBUILD_SUBMODULES=<name>` |
| Run the tests | `python3 -m unittest discover -s tests` |
| Daily checks | `cve-scan` 07:00 opens issues, `submodule-check` 07:30 opens a bump MR |
| Pick the registry | `REGISTRY_URL` and friends, nothing set = GitLab's registry, see [Registry](#registry) |
| Pick the CVE scanner | `CVE_BACKEND=trivy` (default) or `harbor`, see [CVE scanning](#cve-scanning) |

Nothing hand-lists which images exist, a tracked `Dockerfile` under a
submodule is the only registration one needs.

## How it works

### The unit of change is a pointer

Source lives in its own repos and appears here as submodules under
`projects/`. This repo stores only a SHA per submodule, the gitlink, and
moving that SHA is what triggers everything else.

That choice shapes the pipeline. `git diff --name-only` reports a
submodule as a change to its own path, never to a file inside it, so
`detect-changes` learns which submodule moved without fetching any
submodule content, which matters because `dashboard` is private and needs
an SSH identity to fetch at all. The cost is that it cannot tell what
inside one moved either, so a multi-image submodule rebuilds all of its
images whenever its pointer moves.

It also means a pointer moved backwards silently un-ships a change:
nothing fails, the pipeline is green, and the fix simply is not in the
image. `sync-submodule.sh` refuses to bump from a detached HEAD for
that reason, and `submodule-check` proposes bumps as a merge request
rather than as commands to retype.

### What a push to main does

| Stage | Job | |
|---|---|---|
| `validate` | `test` | stdlib unittest, and the only job a merge request runs |
| `detect` | `detect-changes` | diffs the push range against `.gitmodules`, writes `changed_submodules.txt` |
| `build` | `build-and-push` | checks out submodules over SSH, builds, pushes to the registry |
| `check` | `trivy-check` | Trivy on the images just pushed, report only unless `TRIVY_FAIL_ON` is set |
| `open-mr` | `open-deploy-mr` | bumps the pins in `services/deploy`, one merge request per stack |

Merging that merge request is what redeploys, via deploy's own
auto-deploy.

### How an image gets its name and tag

`discover-images.sh` names an image after its submodule, or
`<submodule>-<subdir>` when the `Dockerfile` is nested. Two contexts
resolving to one name is an error rather than a warning, both would
push the same registry tag.

`build-images.sh` tags each image with the submodule's own short commit
SHA, and skips the build when the registry already holds that tag, so the
same source is a no-op however often it runs. `FORCE_REBUILD=true`
overrides that, which is right for a rebuild against a patched base
image and wrong under a stack that already deployed the tag.

The full reference, whichever registry, is what ends up in
`built_images.env`, and so in the deploy repo's compose file. GitLab's
registry puts the project in the path, Harbor and zot do not:

| Registry | Image reference |
|---|---|
| GitLab built-in | `registry.gitlab.example.com/<group>/<project>/<image>:<sha>` |
| Harbor | `registry.example.com/<project>/<image>:<sha>` |
| zot | `registry1.example.com:5000/<project>/<image>:<sha>` |

Two files carry the result forward: `built_images.env` for the image
tags, `built_submodules.tsv` for the checkout pins. `open_deploy_mr.py`
bumps both, and only ever edits something already pointing at this
exact artifact, never creating a stack and never guessing.

### Two ways to build, one code path

`build-and-push` runs on a push, `rebuild` is the manual lever
(`REBUILD_SUBMODULES`, `FORCE_REBUILD`) so recovering never requires an
empty submodule bump. Both run `build-images.sh`.

`open-deploy-mr` names neither in `needs:`. A manual job named there
skips its dependents whenever nobody plays it, so this one waits on
stage order instead and collects artifacts from whichever producer
actually ran.

### Why the rules look paranoid

A push to `main` is the thing that publishes, so what may cause one is
the whole of this repo's security surface. A scheduled pipeline still
has `CI_COMMIT_BRANCH == main`, so without an explicit refusal it would
satisfy `.main_only` and start pushing images on a timer. Hence the
workflow rules letting a schedule create a pipeline for only the two
named tasks, the separate `schedule -> never` guard on every publishing
job on top of that, and `tests/test_pipeline.py` asserting both halves
so neither can be quietly dropped in an edit.

The same reasoning covers the rest. Merge request pipelines run `test`
only. `resource_group` serialises registry pushes and merge request
writes, separately, so neither queues behind the other. The daily bump
opens a merge request and never commits to `main`, and a test keeps it
from merging what it opens. Jobs are deliberately not `interruptible`,
because `detect-changes` only diffs its own push range, so a cancelled
pipeline would take an unbuilt bump with it.

## Registry

`scripts/registry.py` is the one place that decides where images go. It
reads these variables, first match wins:

| Setting | New name | Old name (still works) | GitLab default |
|---|---|---|---|
| host[:port], no scheme | `REGISTRY_URL` | `HARBOR_URL` | `CI_REGISTRY` |
| namespace | `REGISTRY_PROJECT` | `HARBOR_PROJECT` | path of `CI_REGISTRY_IMAGE` |
| login | `REGISTRY_USER` | `HARBOR_ROBOT_USER` | `CI_REGISTRY_USER` |
| password or token | `REGISTRY_PASSWORD` (or `REGISTRY_TOKEN`) | `HARBOR_ROBOT_TOKEN` | `CI_REGISTRY_PASSWORD`, else `CI_JOB_TOKEN` |

- **Nothing set, running in GitLab CI**: the instance's own container
  registry. Images go to `$CI_REGISTRY_IMAGE/<image>:<tag>` and the job
  logs in with its own credentials. There is nothing to create or install.
- **`REGISTRY_*` set**: that registry, any OCI registry (zot, Harbor,
  Gitea, ...). `REGISTRY_PROJECT` may be empty for a registry that allows
  images at its root (zot), the images are then `host/<image>:<tag>`.
- **Only the old `HARBOR_*` set**: unchanged. An existing Harbor setup
  needs no edit, and `REGISTRY_*` names win over `HARBOR_*` as soon as
  both exist. The variables are resolved one by one, so a half-migrated
  setup still resolves.

The registry in the deploy repo's `image:` lines has to be the same one
the build pushes to: `open_deploy_mr.py` only edits a line that already
points at this exact path, and says so and skips when none does. Moving
to another registry therefore means changing the pins in deploy once, by
hand, and from then on the merge requests follow.

## CVE scanning

Two scanners, one issue logic. Either way there is one GitLab issue per
affected image (label `cve-scan`), updated in place by every run and
closed automatically when the image is clean. `CVE_ISSUE_ON` picks what
opens one: `fixable` (default, a patched version exists) or `critical`.

| `CVE_BACKEND` | Job | Where the results come from |
|---|---|---|
| `trivy` (default) | `cve-scan` | The job lists which images the deploy repo has pinned right now (compose `image:` lines under this build's registry path) and runs `trivy image` on each one, straight from the registry by digest or tag. Works with any registry. |
| `harbor` | `cve-scan-harbor` | Harbor's own scan results over its API (`scan_overview` of the newest image), no scanner runs. Needs Harbor with scanning on. Unchanged from before. |

Trivy backend details:

- It scans what is **deployed**, not what was last built. An image that
  was built but never merged into deploy is not scanned here, the
  build-time check below covers that moment.
- The registry login reaches Trivy as `TRIVY_USERNAME` and
  `TRIVY_PASSWORD`, never on a command line. Severities are
  `HIGH,CRITICAL` unless `TRIVY_SEVERITY` says otherwise, so the totals in
  an issue are not all-severity counts. A registry on plain HTTP or with
  a self-signed certificate needs `TRIVY_INSECURE=true`.
- The vulnerability database is kept in the CI cache (`TRIVY_CACHE_DIR`,
  `.trivycache/`). ghcr.io rate limits the download, and a Kubernetes
  runner needs a distributed cache set up for the cache to persist.
  `TRIVY_DB_REPOSITORY` points it at a mirror.
- It needs `DEPLOY_READ_TOKEN`: a read-only project access token on the
  deploy repo (Reporter, `read_api`). Deliberately not
  `DEPLOY_API_TOKEN`: the scheduled jobs must not hold a token that can
  open merge requests there, and a test enforces that.
- Scope is every image under the build's registry path. In a Harbor
  project shared with images nothing here builds, set `CVE_IMAGE_NAMES` to
  the names you build, or use the Harbor backend, which scopes by this
  repo's submodules.
- A scan that cannot run (expired password, registry down) fails the
  job and leaves the issues as they are: not scanned is unknown, not
  clean.

Set up once in Settings > CI/CD > Schedules: a daily cron and the
variable `SCHEDULE_TASK=cve-scan` (plus `CVE_BACKEND=harbor` for the
Harbor backend).

### Trivy check at build time

`trivy-check` runs after `build-and-push` (or a manual `rebuild`) and
before `open-deploy-mr`, scanning exactly the images that were just
pushed. It prints the worst findings per image into the job log and keeps
the full JSON in `trivy-reports/` as an artifact for a week.

| Variable | Effect |
|---|---|
| (nothing) | **report only**: the job is `allow_failure`, a finding shows as a warning and the merge request still opens |
| `TRIVY_FAIL_ON=CRITICAL` | the job fails if any image has a finding at that severity (`CRITICAL,HIGH` works too) and the pipeline stops before the merge request. The images are already in the registry, but nothing proposes to deploy them. |
| `TRIVY_SEVERITY` | which severities are reported, default `HIGH,CRITICAL` |
| `TRIVY_CHECK=false` | skips the job |

Both Trivy jobs run in `aquasec/trivy` pinned to an exact version (check
the Trivy releases and security advisories before first use or a bump),
because the CI image has no Trivy. That image has no Python, so the jobs
add `python3` at start with `apk`. To avoid depending on a package mirror
at job time, bake Trivy into your own CI image and change `image:`.

## Why GitLab CI and not GitHub Actions

A registry on a private network is unreachable from GitHub's cloud
runners, and exposing it just to let one push isn't worth doing. So the
build runs on a self-hosted runner on the same network, tag `build`:
a `k3s-build-runner` on a k3s cluster (Kubernetes executor, privileged
pods for dind), set up in
[j551n-ncloud/k3s-lxc](https://github.com/j551n-ncloud/k3s-lxc), separate
from `deploy`'s `k3s-runner` so a slow image build never queues behind a
fleet deploy. It replaced docker-executor runner LXCs; a host alias for
`registry.example.com -> 192.0.2.4` is part of its config.

## What to change if you fork this

The scripts under `scripts/` hold no infrastructure literals. Everything
they need arrives as an environment variable, so the logic is portable
as-is. What is hardcoded, and has to be edited, is this:

| Where | What |
|---|---|
| `.gitmodules` | the source repo URLs, and the SSH host and port for private ones |
| `.gitlab-ci.yml`, `.gitlab/ci/*.yml` | the job image `ghcr.io/example-org/build-ci-image:latest` |
| `.gitlab-ci.yml`, `.gitlab/ci/*.yml` | the `ssh-keyscan` line naming `ssh.gitlab.example.com` port 2224 |
| `tests/` | expected tags are spelled `registry.example.com/library/...` |
| `.gitlab-ci.yml`, `.gitlab/ci/cve-scan.yml` | the pinned `aquasec/trivy` tag |
| `vault.yml.example` | copy to `vault.yml` (gitignored) and fill in |

Everything else is a CI/CD variable, documented in the header of
`.gitlab-ci.yml`: the registry (`REGISTRY_URL`, `REGISTRY_PROJECT`,
`REGISTRY_USER`, `REGISTRY_PASSWORD`, or none of them for GitLab's own, or
the old `HARBOR_*` names), `DEPLOY_API_TOKEN`, `DEPLOY_READ_TOKEN`,
`BUILD_API_TOKEN`, `GIT_SSH_PRIVATE_KEY`, and the optional `CVE_BACKEND`,
`CVE_ISSUE_ON`, `CVE_IMAGE_NAMES`, `TRIVY_SEVERITY`, `TRIVY_FAIL_ON`,
`TRIVY_CHECK`. None of them are baked into a tracked file.

The Trivy image is pinned by version and digest
(`aquasec/trivy:0.76.2@sha256:8f6bb9...`). Keep the digest when you bump it:
the Trivy ecosystem had a supply-chain compromise in March 2026 (fixed in
0.69.3), and several later advisories were fixed up to 0.72.0, so check the
[Trivy security advisories](https://github.com/aquasecurity/trivy/security/advisories)
before changing the pin.

## Tests

```bash
python3 -m unittest discover -s tests
```

Standard library only, no pytest, no Docker, about eight seconds. That
constraint is the point: the CI job needs nothing beyond an interpreter,
so there is no reason not to run it before pushing.

Fixtures for the Trivy tests are plain JSON under `tests/fixtures/`.

`scripts/` is where this repo's real decisions live, which directories
become images, which tags get skipped, what gets written to the deploy
repo, and pushing to `main` is what builds and opens merge requests
there. So the scripts are tested directly: `fake_gitlab.py` stands in
for the API, `test_build_images.py` stubs `docker`, `test_trivy.py` stubs
`trivy`, `test_registry.py` covers the registry resolution (new names, old
`HARBOR_*` fallback, GitLab versus Harbor and zot image paths), and
`test_pipeline.py` asserts properties of `.gitlab-ci.yml` that are easy
to drop in an edit and invisible until something ships wrong.

## License

MIT, see [LICENSE](LICENSE).
