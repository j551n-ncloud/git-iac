# What is verified

| Where | What |
|---|---|
| **In production, in the private original** | creating LXCs with `bin/kickstart`, bootstrap, base and unattended upgrades, `patch.yml`, deploy with snapshot and auto-deploy, the image update MRs, build with Harbor and its CVE scan, k3s runners |
| **Run on a real Proxmox in the private original, then ported** | the doctor, cloud-init VMs, Tang, LUKS with Clevis including reboot, Tang down, recovery and the refusal to format a non-blank disk (2026-11-30, see [infra/README.md](../../infra/README.md#what-is-verified)) |
| **Run nightly in the private original since 2026-12-01, then ported** | restic backup of `/DATA` to S3 on 7 hosts, one restore test; the weekly prune has not run yet |
| **Run here** | `ansible-inventory --graph`, `--syntax-check` on every playbook, `bash -n` on every script, Jinja rendering of the k3s templates, the unit tests in `build/`, `proxmox-api-token.sh` against a stand-in for `pveum` |
| **Tested** | the `gitlab_runner` role, the first-node handling in `k3s`, the `zot` role, the k3s registry mirror options, the Trivy jobs, the `harbor` role on plain HTTP (2026-12-04) |
| **Not tested** | the `harbor` role with TLS, its upgrade path, and a `harbor.yml` change on a running install |

Details per repo: [infra/README.md](../../infra/README.md#what-is-verified),
[build/README.md](../../build/README.md#cve-scanning).

## Sanitized copy

- Hostnames, domains, registry URLs, group names and account names are placeholders (`example.com`, `example-org`).
- IP addresses are documentation addresses. The inventory of `infra/` uses `192.168.1.x` and names such as `pve1`, `app1` and `runner1`.
- Replace these addresses and names with your values.
- The repo contains no secrets. Vault files are `.example` files with `CHANGE-ME` or `REPLACE_ME` values.
- Credentials of the pipelines are CI/CD variables. The header of each `.gitlab-ci.yml` explains them.
- `build/` has two sample projects. `deploy/` has a small selection of stacks
  (`ghost`, `homepage`, `vaultwarden`, `auth`, `gitlab`, `dashboard`, and the unassigned database example `miniflux`).

The READMEs of `deploy` and `build` have a section "What to change if you fork this".
