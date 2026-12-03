# dashboard

This sample project shows a repo with two images.
It has two nested `Dockerfile`s. The image names are `<project>-<subdir>`: `dashboard-api` and `dashboard-worker`.

Both images share one commit SHA. One pipeline run builds both and puts them in one merge request against deploy.

In the real setup, this directory is a git submodule. Here, it is a normal directory, so you can run the pipeline without a private repo.
