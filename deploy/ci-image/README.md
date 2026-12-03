# deploy-ci-image

This is the CI image for the deploy pipeline. It contains ansible-core, git, openssh-client and the collections.

Before, each job installed these tools. The installation often stopped on the runner, first at `git` and later at `openssh-client`.
One ready image is more reliable.

The Actions workflow publishes the image to `ghcr.io/you/deploy-ci-image`.
In the private original, this is a separate repo and a git submodule of deploy. Here, it is a normal directory.

## Change a version

1. Edit the `Dockerfile`.
2. Push the change. The workflow builds `:latest` automatically.
