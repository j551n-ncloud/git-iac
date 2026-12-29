# File backups with restic

This page explains how to install, check and restore the file backups.
The decision record is [ADR 0001](../adr/0001-restic-file-backups.md).

## Terms

| Term | Meaning |
|---|---|
| restic | The backup program. It encrypts, compresses and deduplicates the data |
| S3 | A common interface for online object storage |
| Repository | The place where restic keeps the backups of one host |
| Snapshot | One backup run in a repository |
| Hook | A script that runs before the backup |
| Timer | The systemd unit that starts the backup each night |

## What the backup covers

- Each host in `[backup_hosts]` sends `/DATA` to its own repository.
- The backup does not cover data outside `/DATA`.
- The backup does not replace whole-guest backups.
- In this sample, Ghost and Vaultwarden keep data outside `/DATA`. Move that data first.
- The sample GitLab host is not in the infra inventory. Add it to `[backup_hosts]` to back it up.

## How one run works

```mermaid
flowchart TD
    a["1. Run the hooks<br/>/opt/stacks/*/backup-pre.sh"] --> b["2. Copy each SQLite database<br/>to /DATA/.sqlite-dumps"]
    b --> c["3. Create the repository if it is missing<br/>and remove stale locks"]
    c --> d["4. Back up /DATA<br/>with all exclude files"]
    d --> e["5. Sundays: delete old snapshots<br/>keep 7 daily, 4 weekly, 6 monthly"]
    e --> f["6. First day of the month:<br/>read back 10% of the data"]
    f --> g["7. Write status.json"]
```

- The timer starts between 03:30 and 04:00 in the local time of the host.
- If a hook fails, the backup continues. The run then reports a failure.
- If a database file is damaged or cannot be read, the last good SQLite copy stays. The run then reports a failure.
- The run deletes old snapshots only if all previous steps were successful.
- A stack can ship `backup-pre.sh` and `backup-exclude` next to its compose file.
- A change to these two files does not recreate the stack.

## Install the backup

WARNING: Keep a second copy of the repository password outside the lab. Without the password, nobody can read the backups.

1. Create an S3 bucket and an access key.
2. Make sure that the host has `python3`.
3. Set `restic_backup_endpoint`, `restic_backup_region` and `restic_backup_bucket`.
4. Copy `vault_restic.yml.example` to `vault_restic.yml` in `infra/inventory/group_vars/backup_hosts/`.
5. Encrypt each value in `vault_restic.yml`.
6. Go to the `infra` directory.
7. Do a dry run:

   ```bash
   ansible-playbook playbooks/backup.yml --vault-password-file .vault_pass.txt --limit <host> --check --diff
   ```

8. Install the backup:

   ```bash
   ansible-playbook playbooks/backup.yml --vault-password-file .vault_pass.txt --limit <host>
   ```

9. Log in to the host as root.
10. Start the first backup:

    ```bash
    systemctl start restic-backup
    ```

The role stops if the endpoint is still the placeholder `s3.example.com`.

## Example: a stack with a database

`deploy/compose/miniflux/` is a news reader with a Postgres database. It is not assigned to a host.

| File | Use |
|---|---|
| `docker-compose.yml` | The app and the database. The data is in `/DATA/miniflux` |
| `env.j2` | Makes the `.env` file from the vault values |
| `backup-pre.sh` | Dumps the database to `/DATA/miniflux/dump/miniflux.sql` |
| `backup-exclude` | Leaves out the live database files |

To use the example:

1. Copy `vault_miniflux.yml.example` to `vault_miniflux.yml` in `deploy/inventory/group_vars/production/`.
2. Encrypt each value.
3. Change `BASE_URL` in the compose file.
4. Add the stack to the `host_vars` of a host in deploy:

   ```yaml
   stacks:
     - name: miniflux
       compose_src: compose/miniflux
       env_vault: true
   ```

5. Make sure that the host is in `[backup_hosts]` in infra.
6. Deploy the stack.
7. Start a backup with `systemctl start restic-backup`.
8. Make sure that `/DATA/miniflux/dump/miniflux.sql` exists.

To restore the database, restore `/DATA/miniflux/dump` to `/tmp/restore` first. See [Restore data](#restore-data).

CAUTION: These steps replace the current database. Make a dump of it first.

1. Go to `/opt/stacks/miniflux` as root.
2. Stop the app:

   ```bash
   docker compose stop miniflux
   ```

3. Load the dump:

   ```bash
   docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /tmp/restore/DATA/miniflux/dump/miniflux.sql
   ```

4. Start the app:

   ```bash
   docker compose start miniflux
   ```

The example passed the compose, script and template checks. It has not run on a host.

## Check the backup

1. Log in to the host as root.
2. Show the next run and the last run:

   ```bash
   systemctl list-timers restic-backup.timer
   ```

3. Show the log:

   ```bash
   journalctl -u restic-backup -n 100
   ```

4. List the snapshots:

   ```bash
   set -a; . /etc/restic/env; set +a
   restic --no-lock -o s3.bucket-lookup=path snapshots
   ```

A storage web page can show only the creation date of a folder.
To see new backups there, open the `snapshots` folder of the host.

## Restore data

CAUTION: Restore to an empty directory first. A restore to `/` can overwrite current data.

1. Log in to the host as root.
2. Load the settings:

   ```bash
   set -a; . /etc/restic/env; set +a
   ```

3. Restore one stack:

   ```bash
   restic -o s3.bucket-lookup=path restore latest --target /tmp/restore --include /DATA/<stack>
   ```

4. For SQLite databases, restore the copies as well:

   ```bash
   restic -o s3.bucket-lookup=path restore latest --target /tmp/restore --include /DATA/.sqlite-dumps/DATA/<stack>
   ```

5. Compare the restored files with the current files.
6. Stop the stack.
7. Copy the necessary files to `/DATA/<stack>`. For a database, use the SQLite copy.
8. Start the stack.

For GitLab, restore `/DATA/gitlab/config` first.
Then restore the archive with `gitlab-backup restore BACKUP=restic` in the container.

## Failure reports

- A failed run opens one GitLab issue for the host. The next failure adds a comment.
- The next good run closes the issue.
- The reports need a project access token with the Guest role and the `api` scope.
- Without a token, the result is only in the journal and in `status.json`.

## Limits

- No report arrives if the host is down or if the timer does not start.
- No report arrives if GitLab is down.
- The private original runs this role each night on 7 hosts since 2026-12-01.
- A restore test was successful on all 7 hosts (2026-12-03).
- The first weekly deletion of old snapshots ran without errors on all 7 hosts (2026-12-06).
- A full recovery of Vaultwarden onto another machine was tested on 2026-12-06: login, export and import work.
- This copy has not run against real storage.
