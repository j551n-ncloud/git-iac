# build

This repo builds the container images, pushes them to a registry, and opens merge requests against `deploy`.
The registry can be GitLab's own (default), zot or Harbor. A merge in `deploy` deploys the new image.

The repo is separate from `deploy` on purpose. `deploy` uses only pinned image references, and this repo makes them.

> **Public fork.** This is a sanitized copy of a private repo. Hostnames, registry URLs,
> group names and credentials are `example.com` placeholders.
> Two sample projects in `projects/` replace the real image sources.
> See [What to change if you fork this](#what-to-change-if-you-fork-this).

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

No list of images exists. A tracked `Dockerfile` in a submodule registers an image.

## How it works

### The unit of change is a pointer

The sources are in their own repos. Here, they are submodules in `projects/`.
This repo stores only one SHA per submodule (the gitlink). A new SHA starts all other steps.

`git diff --name-only` shows a submodule change only as its path.
So `detect-changes` finds the changed submodules without a download of their content.
This is important because `dashboard` is private and needs an SSH identity.
The disadvantage is that a change rebuilds all images of a submodule with more than one image.

CAUTION: Do not move a pointer backwards. The pipeline stays green, but the image loses the newer change.

`sync-submodule.sh` refuses a detached HEAD for this reason.
`submodule-check` proposes new pointers as a merge request.

### What a push to main does

| Stage | Job | |
|---|---|---|
| `validate` | `test` | stdlib unittest, runs in merge requests too |
| `validate` | `gitleaks` | secret scan, runs in merge requests too |
| `detect` | `detect-changes` | diffs the push range against `.gitmodules`, writes `changed_submodules.txt` |
| `build` | `build-and-push` | checks out submodules over SSH, builds, pushes to the registry |
| `check` | `trivy-check` | Trivy on the images just pushed, report only unless `TRIVY_FAIL_ON` is set |
| `open-mr` | `open-deploy-mr` | bumps the pins in `services/deploy`, one merge request per stack |

The merge of this request starts the automatic deploy of `deploy`.

### Where the pipeline is

`.gitlab-ci.yml` includes the other files.

| File | Contents |
|---|---|
| `.gitlab-ci.yml` | CI/CD variables, includes, stages, workflow rules, defaults, `.main_only` |
| `.gitlab/ci/base.yml` | `.ssh_setup`, `.image_build` |
| `.gitlab/ci/validate.yml` | `test`, `gitleaks` |
| `.gitlab/ci/build.yml` | `detect-changes`, `build-and-push`, `rebuild`, `trivy-check` |
| `.gitlab/ci/deploy-mr.yml` | `open-deploy-mr` |
| `.gitlab/ci/cve-scan.yml` | `cve-scan`, `cve-scan-harbor` |
| `.gitlab/ci/submodule-check.yml` | `submodule-check` |

### How an image gets its name and tag

`discover-images.sh` gives an image the name of its submodule.
For a nested `Dockerfile`, the name is `<submodule>-<subdir>`.
Two images with the same name cause an error, because both would push the same registry tag.

`build-images.sh` uses the short commit SHA of the submodule as the tag.
It skips the build if the registry already has the tag. `FORCE_REBUILD=true` forces a build.

CAUTION: Do not use `FORCE_REBUILD` for a tag that a stack already uses. Use it only to rebuild with a patched base image.

`built_images.env` and the compose file of deploy contain the full reference.
GitLab's registry has the project in the path. Harbor and zot do not:

| Registry | Image reference |
|---|---|
| GitLab built-in | `registry.gitlab.example.com/<group>/<project>/<image>:<sha>` |
| Harbor (also `roles/harbor` in infra) | `registry.example.com/<project>/<image>:<sha>` |
| zot | `registry1.example.com:5000/<project>/<image>:<sha>` |

Two files pass on the result:

- `built_images.env` has the image tags.
- `built_submodules.tsv` has the checkout pins.

`open_deploy_mr.py` changes both pins. It changes only lines that already point at this artifact.
It does not create a stack.

### Two ways to build, one code path

- `build-and-push` runs on a push.
- `rebuild` is the manual job (`REBUILD_SUBMODULES`, `FORCE_REBUILD`). You do not need an empty submodule change to recover.

Both jobs run `build-images.sh`.

`open-deploy-mr` does not list these jobs in `needs:`. A manual job in `needs:` skips its dependents if nobody starts it.
So this job waits for the stage order and collects the artifacts of the job that ran.

### Why the rules look paranoid

A push to `main` publishes images. So the rules that permit a push are the main security boundary of this repo.

- A scheduled pipeline also has `CI_COMMIT_BRANCH == main`. Without a guard, it would push images on a timer.
- The workflow rules let a schedule start a pipeline only for two named tasks.
- Each publishing job also has a `schedule -> never` guard. `tests/test_pipeline.py` checks both.
- Merge request pipelines run only `test` and `gitleaks`.
- `resource_group` puts registry pushes and merge request writes in separate queues.
- The daily change opens a merge request and does not commit to `main`. A test prevents that it merges its own request.
- Jobs are not `interruptible`. `detect-changes` compares only its own push range, so a cancelled pipeline would lose a change that is not built.

## Registry

`scripts/registry.py` decides where the images go. It reads these variables, and the first match wins:

| Setting | New name | Old name (still works) | GitLab default |
|---|---|---|---|
| host[:port], no scheme | `REGISTRY_URL` | `HARBOR_URL` | `CI_REGISTRY` |
| namespace | `REGISTRY_PROJECT` | `HARBOR_PROJECT` | path of `CI_REGISTRY_IMAGE` |
| login | `REGISTRY_USER` | `HARBOR_ROBOT_USER` | `CI_REGISTRY_USER` |
| password or token | `REGISTRY_PASSWORD` (or `REGISTRY_TOKEN`) | `HARBOR_ROBOT_TOKEN` | `CI_REGISTRY_PASSWORD`, else `CI_JOB_TOKEN` |

- **No variable set in GitLab CI:** The job uses the container registry of the GitLab instance.
  Images go to `$CI_REGISTRY_IMAGE/<image>:<tag>`, and the job logs in with its own credentials. You do not need to install anything.
- **`REGISTRY_*` set:** The job uses that registry. It can be any OCI registry (zot, Harbor, Gitea, and others).
  `REGISTRY_PROJECT` can be empty for a registry that permits images at its root (zot). Then the images are `host/<image>:<tag>`.
- **Only `HARBOR_*` set:** An existing Harbor setup works without a change.
  `REGISTRY_*` has priority over `HARBOR_*`. The job resolves each variable separately, so a partial migration also works.

The `image:` lines of deploy must use the same registry as the build.
`open_deploy_mr.py` changes only lines with this exact path. If there are none, it reports this and skips the image.
To move to another registry, change the pins in deploy manually one time.

## CVE scanning

There are two scanners with the same issue rules. Each affected image has one GitLab issue (label `cve-scan`).
Each run updates the issue, and the issue closes when the image is clean.
`CVE_ISSUE_ON` sets what opens an issue: `fixable` (default, a patched version exists) or `critical`.

| `CVE_BACKEND` | Job | Where the results come from |
|---|---|---|
| `trivy` (default) | `cve-scan` | The job runs `trivy image` on each pinned image, straight from the registry by digest or tag. Works with any registry. |
| `harbor` | `cve-scan-harbor` | Harbor's own scan results over its API (`scan_overview` of each pinned image), no scanner runs. Needs Harbor with scanning on. |

Both backends judge the image that the deploy repo pins, not the newest one in the registry.
"Pinned" means an `image:` line in a compose file on `main` of the deploy repo, under this build's registry path.
A rebuild pushes a clean image before you merge its bump. The old image runs until then.
So the issue closes only when every pinned image is clean.
If two compose files pin different tags, the job judges each one.
The Harbor backend also reports when a newer image is clean.

| Case | Judged | Closes the issue if clean |
|---|---|---|
| Pinned in the deploy repo | the pinned tag or digest | yes |
| Not pinned there | Harbor: the newest image. Trivy: nothing | Harbor: yes. Trivy: no |
| A pin cannot be found (tag gone from Harbor, Harbor error on it) | the other pins (Harbor without one: the newest image) | no |
| `image:` line for it in a form that the scan cannot read | the other pins (Harbor without one: the newest image) | no |
| A pinned image has no scan (Trivy error, no completed scan in Harbor) | the other pins | no |
| No `DEPLOY_READ_TOKEN` | Harbor: the newest image. Trivy: nothing, the job fails | no |
| The deploy repo cannot be read with the token | Harbor: the newest image, the job fails. Trivy: nothing, the job fails | no |

A pin which cannot be read or found adds a note to an open issue, if the judged images are clean.
The issue keeps its earlier figures then.
After a failed or missing scan, the job does not change the issue, unless another pin has findings.
The job log names each problem. After a failed Trivy scan the job fails.

If the deploy repo cannot be read with the token, the Harbor job does not reopen a closed issue.
It does not replace the figures of an existing issue.
It can open a first issue for the newest image, which says that this is not a confirmed pin.

A pin is not always what runs:

- A deploy can fail or wait, and a person can deploy a stack by hand.
- A rebuild with `FORCE_REBUILD=true` puts new bytes under the same tag.
  Until the image changes on the host, the scan judges the new bytes while the old ones run.

The scan reads only the value on the `image:` line:

| Value which the scan cannot read | Effect |
|---|---|
| It names a known image after the namespace, or after a variable and `/` | that image does not close |
| It is empty (the value is on the next line), or starts with `*`, `>` or `\|` | no image closes |
| It starts with this build's registry path, and the name has a variable | no image closes |
| Any other value with a variable, for example `${IMG}` | **not checked**, the job log prints file and line |

CAUTION: The last case can close an issue for an image which still runs.
Do not put the name of an image of this build in a variable, unless the line starts with the literal registry path.

A known image is one in `CVE_IMAGE_NAMES` or the submodule list.
Without a list, it is one which a compose file pins or spells out behind the literal registry path or namespace.
Set `CVE_IMAGE_NAMES` if your pins start with a variable, for example `${CI_REGISTRY_IMAGE}/img:tag`.

Trivy backend details:

- The build-time check below covers images that are built but not merged.
- Trivy gets the registry login as `TRIVY_USERNAME` and `TRIVY_PASSWORD`, not on the command line.
- The default severities are `HIGH,CRITICAL`. `TRIVY_SEVERITY` changes them. So the totals in an issue do not include all severities.
- A registry with plain HTTP or a self-signed certificate needs `TRIVY_INSECURE=true`.
- The vulnerability database is in the CI cache (`TRIVY_CACHE_DIR`, `.trivycache/`), because ghcr.io limits the downloads.
  A Kubernetes runner needs a distributed cache to keep it. `TRIVY_DB_REPOSITORY` sets a mirror.
- It scans all images under the registry path of the build. A Harbor project can also contain other images.
  In this case, set `CVE_IMAGE_NAMES`, or use the Harbor backend, which uses the submodules of this repo.
- If a scan cannot run (expired password, registry down), the job fails and does not close the issue.
  An image that was not scanned is unknown, not clean.

Both backends read the deploy repo:

- Set `DEPLOY_READ_TOKEN`: a read-only project access token on deploy (Reporter, `read_api`).
- Do not use `DEPLOY_API_TOKEN`. The code and the job definitions of the scan do not use it, and a test checks this.
  GitLab gives a project variable to every job unless you scope it. So the scheduled jobs can still see that token.
- `scripts/deploy_repo.py` is the only code of the scan that reads this token. It only reads.
- `DEPLOY_READ_PROJECT_PATH` sets the project that the scan reads. Without it, the scan uses `DEPLOY_PROJECT_PATH`, then `services/deploy`.
- `CVE_DEPLOY_REF` sets the branch or tag that the scan reads. The default is `main`.

To set up the scan:

1. Open Settings > CI/CD > Schedules.
2. Make a daily schedule with the variable `SCHEDULE_TASK=cve-scan`.
3. For the Harbor backend, also set `CVE_BACKEND=harbor`.

### Trivy check at build time

`trivy-check` runs after `build-and-push` or `rebuild`, and before `open-deploy-mr`. It scans the images that were just pushed.
The job log shows the worst findings per image. The full JSON stays in `trivy-reports/` as an artifact for one week.

| Variable | Effect |
|---|---|
| (nothing) | **report only**: the job is `allow_failure`, a finding shows as a warning and the merge request still opens |
| `TRIVY_FAIL_ON=CRITICAL` | the job fails if any image has a finding at that severity (`CRITICAL,HIGH` works too) and the pipeline stops before the merge request. The images are already in the registry, but nothing proposes to deploy them. |
| `TRIVY_SEVERITY` | which severities are reported, default `HIGH,CRITICAL` |
| `TRIVY_CHECK=false` | skips the job |

Both Trivy jobs use `aquasec/trivy` with an exact version, because the CI image has no Trivy.
Check the Trivy releases and security advisories before the first use and before each version change.
The Trivy image has no Python, so the jobs install `python3` with `apk`.
To avoid a package mirror at job time, add Trivy to your own CI image and change `image:`.

## Why GitLab CI and not GitHub Actions

GitHub's cloud runners cannot reach a registry on a private network. It is not worth the effort to make the registry public for one push.
So a self-hosted runner in the same network (tag `build`) runs the build.

- It is a `k3s-build-runner` on a k3s cluster (Kubernetes executor, privileged pods for dind).
- [j551n-ncloud/k3s-lxc](https://github.com/j551n-ncloud/k3s-lxc) has the setup. It replaced runner LXCs with the docker executor.
- It is separate from the `k3s-runner` of deploy. So a slow image build does not delay a deploy.
- Its configuration has a host alias for `registry.example.com -> 192.0.2.4`.

## What to change if you fork this

The scripts in `scripts/` contain no infrastructure values. They read them from environment variables.
Change these fixed values:

| Where | What |
|---|---|
| `.gitmodules` | the source repo URLs, and the SSH host and port for private ones |
| `.gitlab-ci.yml`, `.gitlab/ci/*.yml` | the job image `ghcr.io/example-org/build-ci-image:latest` |
| `.gitlab-ci.yml`, `.gitlab/ci/*.yml` | the `ssh-keyscan` line naming `ssh.gitlab.example.com` port 2224 |
| `tests/` | expected tags are spelled `registry.example.com/library/...` |
| `.gitlab/ci/build.yml`, `.gitlab/ci/cve-scan.yml` | the pinned `aquasec/trivy` tag |
| `vault.yml.example` | copy to `vault.yml` (gitignored) and fill in |

All other settings are CI/CD variables. The header of `.gitlab-ci.yml` explains them, and no tracked file contains their values:

- The registry: `REGISTRY_URL`, `REGISTRY_PROJECT`, `REGISTRY_USER`, `REGISTRY_PASSWORD`. Set none of them for GitLab's own registry, or use the old `HARBOR_*` names.
- Tokens and keys: `DEPLOY_API_TOKEN`, `DEPLOY_READ_TOKEN`, `BUILD_API_TOKEN`, `GIT_SSH_PRIVATE_KEY`
- Optional: `DEPLOY_READ_PROJECT_PATH`, `CVE_DEPLOY_REF`, `CVE_BACKEND`, `CVE_ISSUE_ON`, `CVE_IMAGE_NAMES`, `TRIVY_SEVERITY`, `TRIVY_FAIL_ON`, `TRIVY_CHECK`

The Trivy image has a pinned version and digest (`aquasec/trivy:0.76.2@sha256:8f6bb9...`).
Keep the digest when you change the version. The Trivy ecosystem had a supply-chain compromise in March 2026 (fixed in 0.69.3).
More advisories had fixes up to 0.72.0.
Check the [Trivy security advisories](https://github.com/aquasecurity/trivy/security/advisories) before you change the pin.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use only the standard library, without pytest or Docker. They take about eight seconds.
The CI job needs only a Python interpreter, so run the tests before each push.

The fixtures for the Trivy tests are JSON files in `tests/fixtures/`.

The scripts make the important decisions: which directories become images, which tags to skip, and what to write to deploy.
So the tests run the scripts directly:

- `fake_gitlab.py` replaces the API.
- `test_build_images.py` replaces `docker`, and `test_trivy.py` replaces `trivy`.
- `test_registry.py` covers the registry settings: new names, the old `HARBOR_*` names, and the image paths of GitLab, Harbor and zot.
- `test_pipeline.py` checks properties of the pipeline (`.gitlab-ci.yml` and its includes) that an edit can remove without a visible error.

## License

MIT, see [LICENSE](LICENSE).
