# ADR 0006: Pinned images and an own update checker, not Renovate

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Guide | [Design decisions](../wiki/design-decisions.md), "Images, updates and CVEs" |

## Context

- Each compose file pins its image tags.
- Fixes must arrive without manual work. Breaking changes need a person.
- Renovate needed an image that the lab runs itself, and two tokens.

## Decision

1. A daily job opens one merge request for each stack with a newer tag.
2. Patch and minor updates merge automatically. Major updates wait for a person.
3. `# image-check: ignore` excludes an image.
4. Trivy scans each pushed image. It only reports, or it is a gate with `TRIVY_FAIL_ON`.
5. A daily scan checks the images that `deploy` pins. It keeps one issue for each affected image and closes it when the image is clean.

## Rejected options

| Option | Reason |
|---|---|
| Renovate | More moving parts: its own image and two tokens |
| `latest` tags | A deploy is not reproducible, and nobody reviews the change |

## Consequences

Advantages:

- Each update is a merge request, so the deploy rules of [ADR 0004](0004-merge-deploys-changed-stacks.md) apply.
- One board shows the update merge requests and the CVE issues.

Disadvantages:

- The checker is own code, which the repo must maintain.
- It knows fewer version schemes than Renovate.
