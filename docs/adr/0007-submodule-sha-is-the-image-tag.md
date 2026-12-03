# ADR 0007: The submodule SHA is the image tag

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Guide | [Design decisions](../wiki/design-decisions.md), "Images, updates and CVEs" |

## Context

- The lab builds its own images from source repos.
- A build must be traceable to one commit.
- Cached `apt upgrade` and `apk upgrade` layers do not run again. Trivy then reported packages that already had a fix.

## Decision

1. Each image source is a git submodule in `build/`.
2. A new submodule SHA starts a build. The SHA is the image tag.
3. The pipeline does not rebuild a tag that the registry already has.
4. The build cache is in the registry, with the tag `buildcache`. `BUILD_CACHE=false` turns it off.
5. Builds always pull the base image. `APT_REFRESH` and `APK_REFRESH` hold the current date, so the OS layer is new each day.
6. The build opens a deploy merge request with the new tag.

## Rejected options

| Option | Reason |
|---|---|
| Version tags made by hand | They drift from the source commit |
| A persistent BuildKit daemon | One more service to run. The registry cache is enough |
| `if-not-present` pulls | Old base images stay in use |

## Consequences

Advantages:

- Each image points to exactly one commit.
- A bump of the submodule is the only change that starts a build.

Disadvantages:

- A SHA tag says nothing about the version to a person.
- The daily OS layer makes a new image digest each day, also without a source change.
