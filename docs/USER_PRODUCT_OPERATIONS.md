# User product — operations: backup, restore, migrations, retention

Written 2026-12-25 for `feat/users` at `5d9ffe8da`. It covers the multi-user
product only (`api/user_product/`, PostgreSQL). For the personal agent's SQLite
files see `PRODUCTION.md` §6.

**Status: written from the code, not run.** Commands marked **[untested]** have
never been executed against a real database, server or container. The restore
drill (§2) has not been performed. This document does not close any release gate
in `USER_PRODUCT.md` §5.

What was checked while writing: the `pg_dump`, `pg_restore`, `pg_dumpall`,
`createdb` and `dropdb` options exist in the PostgreSQL 17.4 clients; the
Alembic `history` and `--sql` commands run without a database; the check script
in §2.5 was run against made-up rows and files.

Commands are for Linux or Git Bash, run from the repository root with the
project's virtual environment active. Do not pipe a dump in Windows PowerShell
5.1: it changes binary data.

## The three things that must survive

| What | Where it lives | If it is lost |
|---|---|---|
| PostgreSQL database `remote_job_users` | the PostgreSQL server | every account, profile, job, tracker entry and saved AI key |
| CV files | `USER_CV_DIR` (default `data/user_cvs`), one folder per workspace ID | the original PDF/DOCX files. The extracted text survives in the database |
| `USER_SECRET_KEY` | the server environment or `.env` | every saved AI key becomes unreadable for good. Users must enter their keys again |

Names used below:

| Role | Who uses it | Bypasses row security? |
|---|---|---|
| `postgres` (or `--admin`) | migrations and restores. Owns the tables | yes, as a superuser |
| `remote_job_user_app` | the API and the worker (`USER_DATABASE_URL`) | **no** |
| `remote_job_user_backup` | backups only. **Does not exist yet**, see §1.2 | yes, read only |

## 1. Backup

### 1.1 What forced row-level security means for `pg_dump`

Twelve tables have `ENABLE` and `FORCE ROW LEVEL SECURITY`. Their rows are
visible only when `app.workspace_id` is set, which a dump never does. `FORCE`
applies the rule to the table owner too, so owning the tables is not enough.

| Dump taken as | Expected result |
|---|---|
| `remote_job_user_app` | **Fails loudly.** `setup_user_db.py` revokes its access to `alembic_version`, so locking the tables is refused. Even without that, `pg_dump` turns row security off and PostgreSQL answers with an error instead of hiding rows |
| `remote_job_user_app` with `--enable-row-security` and `alembic_version` excluded | **Fails silently.** The dump finishes with exit code 0, but the twelve protected tables are empty. Never use `--enable-row-security` for a backup |
| a table owner that is not a superuser and lacks `BYPASSRLS` | Fails loudly, because of `FORCE` |
| a superuser, or a role with `BYPASSRLS` and read access | Complete dump |

The same trap applies to checks: `SELECT count(*)` as the app role returns 0 for
a protected table, whatever it holds.

### 1.2 Create the backup role (once) [untested]

Do not give the app role `BYPASSRLS`, and do not put the `postgres` password in a
nightly job. Run as `postgres` in `psql`:

```sql
CREATE ROLE remote_job_user_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS;
GRANT pg_read_all_data TO remote_job_user_backup;
ALTER ROLE remote_job_user_backup SET default_transaction_read_only = on;
\password remote_job_user_backup
```

`pg_read_all_data` needs PostgreSQL 14 or later. It also covers tables added by
later migrations. This role can read every user's data, so store its password
like the admin one: in `~/.pgpass` with mode `600`, not in `.env` or on a command
line.

A managed PostgreSQL service may not let you create a `BYPASSRLS` role. That is
unverified for OCI and must be checked before choosing it.

### 1.3 Prepare encryption (once) [untested]

A backup holds emails, password hashes, CVs, phone numbers and form answers.
Encrypt it before it leaves the server. `deploy/setup-vm.sh` already installs
`gnupg`.

1. Create a key pair on a **different** computer: `gpg --full-generate-key`.
2. Export the public half: `gpg --armor --export <key-id> > backup-public.asc`.
3. On the server: `gpg --import backup-public.asc`.
4. Keep the private key and its passphrase off the server, in two places.

The server can then write backups but cannot read them.

### 1.4 Keep `USER_SECRET_KEY` separate

AI keys are stored as AES-256-GCM ciphertext in
`workspace_integrations.vault_secret_ref`. The database alone does not reveal
them, and neither does `USER_SECRET_KEY` alone. Together they do.

- Store the key in a password manager or on offline media. Do not place it, or
  `.env`, in the same archive, bucket or folder as the database backup.
- A whole-disk or VM snapshot contains the database, the CV files **and** `.env`
  together. It cancels the separation, so treat it as holding readable AI keys.
- There is no key rotation tool. Changing `USER_SECRET_KEY` makes every stored
  key unreadable, and users must save theirs again. If the key leaks, tell users
  to replace their AI keys at the provider too.
- Record a fingerprint with each backup, so you know which key belongs to it. It
  does not reveal the key:

```bash
python -c "import base64,hashlib,os; from dotenv import load_dotenv; load_dotenv(); print(hashlib.sha256(base64.b64decode(os.environ['USER_SECRET_KEY'])).hexdigest()[:16])"
```

### 1.5 Keep the database and files consistent

The code writes and deletes in this order:

- Upload: file first, then the row (`cv_router.py`).
- Delete one CV: file first, then the row commits.
- Delete an account: rows deleted, folder renamed to
  `.deleted-<time>-<workspace-id>`, commit, folder removed.

A dump and a file copy taken at different moments can therefore disagree. **Use a
short stop:** stop the worker and the API, back up both, start them again. This is
the only method described here as consistent.

If a stop is not possible, copy the files, take the dump, then copy the files
again **without removing anything from the first copy**. Files never change after
they are written, so the combined copy covers the dump, except for a CV both
uploaded and deleted during the backup. Extra files are possible.

### 1.6 Take a backup [untested]

Stop the worker, then the API (§3.4). Then:

```bash
set -euo pipefail
umask 077

export PGHOST=localhost PGPORT=5432 PGUSER=remote_job_user_backup
export USER_DB=remote_job_users
CV_ROOT="$PWD/data/user_cvs"             # the folder USER_CV_DIR points to
BACKUP_KEY="<gpg-key-id>"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$HOME/user-backups/$STAMP"          # outside the repository
mkdir -p "$OUT" "$CV_ROOT"

encrypt() { gpg --batch --trust-model always --encrypt --recipient "$BACKUP_KEY" --output "$1"; }

# 1. Database, custom format
pg_dump --format=custom "$USER_DB" | encrypt "$OUT/db.dump.gpg"

# 2. CV files, including any .deleted-* folder
tar -C "$(dirname "$CV_ROOT")" -cf - "$(basename "$CV_ROOT")" | encrypt "$OUT/cvs.tar.gpg"

# 3. Roles, without passwords
pg_dumpall --roles-only --no-role-passwords --database="$USER_DB" | encrypt "$OUT/roles.sql.gpg"

# 4. Row counts, to compare after a restore
psql --dbname="$USER_DB" -At -F ' ' -v ON_ERROR_STOP=1 > "$OUT/row-counts.txt" <<'SQL'
SELECT relname,
       (xpath('/row/n/text()',
              query_to_xml(format('SELECT count(*) AS n FROM public.%I', relname), false, true, '')))[1]
FROM pg_class
WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace
ORDER BY relname;
SQL

# 5. Versions and checksums
{ git rev-parse HEAD; psql --dbname="$USER_DB" -At -c "SHOW server_version"; } > "$OUT/versions.txt"
(cd "$OUT" && sha256sum -- *.gpg row-counts.txt versions.txt > SHA256SUMS)
```

Start the API, then the worker. Add the §1.4 fingerprint to `versions.txt`. Copy
the folder off the server and check the copy with `sha256sum -c SHA256SUMS`. A
backup that exists only on the server it protects is not a backup.

Notes:

- `pg_dump` does not include roles. The roles file is for reference:
  `setup_user_db.py` recreates the app role with a new password, so its old
  password is never needed.
- Use client tools of the same major version as the server. CI uses PostgreSQL
  16. A dump made with newer tools may not restore into an older server.
- `pipefail` matters. Without it, a failed `pg_dump` still leaves an encrypted
  but useless file. Delete the folder of any run that stopped early.
- Nothing schedules this, reports a failure or deletes old backups yet.

### 1.7 Export the list of live workspaces [untested]

This makes it possible to delete an account again after a restore (§4.3). Run it
more often than the backup, for example every hour, and send it off the server:

```bash
export PGHOST=localhost PGPORT=5432 PGUSER=remote_job_user_backup
LIVE="$HOME/user-backups/live-workspaces.txt"
{ date -u +'# %Y-%m-%dT%H:%M:%SZ'; psql --dbname=remote_job_users -At -v ON_ERROR_STOP=1 \
    -c "SELECT id FROM workspaces ORDER BY id"; } > "$LIVE.new" && mv "$LIVE.new" "$LIVE"
```

It holds random IDs only, no email. Only the newest copy is needed.

## 2. Restore drill

Restores into a separate database and never touches the live one or its files.

> **Do not run `setup_user_db.py` for a drill on the live PostgreSQL server.** It
> resets the password of `remote_job_user_app`, which is shared by every database
> on that server, and rewrites `.env`. The live API and worker would stop being
> able to connect. A separate PostgreSQL server is safest.

### 2.1 Prepare [untested]

Use a machine that has the backup, the GPG private key, a checkout of the commit
in `versions.txt` with its dependencies, and `USER_SECRET_KEY` taken from its
**separate** store. Taking the key from the live server would not prove that the
stored copy works.

```bash
set -euo pipefail
umask 077
export PGHOST=localhost PGPORT=5432 PGUSER=postgres
export RESTORE_DB=remote_job_users_restore_test
BACKUP="$HOME/user-backups/<stamp>"
DRILL="$(mktemp -d)"
(cd "$BACKUP" && sha256sum -c SHA256SUMS)
```

### 2.2 Decrypt [untested]

```bash
gpg --output "$DRILL/db.dump" --decrypt "$BACKUP/db.dump.gpg"
gpg --decrypt "$BACKUP/cvs.tar.gpg" | tar -C "$DRILL" -xf -
pg_restore --list "$DRILL/db.dump" | head -n 20
```

### 2.3 Restore the database [untested]

On a different PostgreSQL server, first create the role that the grants name:
`psql -d postgres -c "CREATE ROLE remote_job_user_app NOLOGIN"`. On the same
server it already exists.

```bash
createdb --template=template0 "$RESTORE_DB"
pg_restore --exit-on-error --single-transaction --dbname="$RESTORE_DB" "$DRILL/db.dump"
```

### 2.4 Check the database [untested]

```bash
# Row counts must match exactly when the services were stopped for the backup
psql --dbname="$RESTORE_DB" -At -F ' ' -v ON_ERROR_STOP=1 > "$DRILL/row-counts.txt" <<'SQL'
SELECT relname,
       (xpath('/row/n/text()',
              query_to_xml(format('SELECT count(*) AS n FROM public.%I', relname), false, true, '')))[1]
FROM pg_class
WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace
ORDER BY relname;
SQL
diff "$BACKUP/row-counts.txt" "$DRILL/row-counts.txt" && echo "row counts match"

# Schema version: compare with the head shown by the second command
psql --dbname="$RESTORE_DB" -At -c "SELECT version_num FROM alembic_version"
python -m alembic -c alembic-user.ini heads

# Row security: 12 tables must show t|t
psql --dbname="$RESTORE_DB" -At -c "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace ORDER BY relname"

# Policies (12) and immutability triggers (3)
psql --dbname="$RESTORE_DB" -At -c "SELECT count(*) FROM pg_policies WHERE schemaname = 'public'"
psql --dbname="$RESTORE_DB" -At -c "SELECT tgrelid::regclass FROM pg_trigger WHERE NOT tgisinternal"
```

The twelve tables are `apply_attempts`, `evaluation_runs`, `job_applications`,
`job_observations`, `lifecycle_email_outbox`, `match_evidence`,
`material_records`, `profile_versions`, `user_cvs`, `workspace_automation`,
`workspace_integrations` and `workspace_scrape_runs`. The other five
(`user_accounts`, `workspaces`, `user_sessions`, `account_tokens`,
`alembic_version`) show `f|f` by design. The three triggers are on
`match_evidence`, `job_observations` and `profile_versions`.

Then prove isolation as the app role. Put a real workspace ID from the restored
database in place of the placeholder:

```bash
psql --dbname="$RESTORE_DB" -v ON_ERROR_STOP=1 -v ws="<workspace-id>" <<'SQL'
BEGIN;
SET LOCAL ROLE remote_job_user_app;
SELECT count(*) AS must_be_zero FROM profile_versions;
SELECT set_config('app.workspace_id', :'ws', true);
SELECT count(*) AS own_rows,
       count(*) FILTER (WHERE workspace_id <> :'ws') AS must_be_zero
FROM profile_versions;
ROLLBACK;
SQL
```

### 2.5 Check the CV files and the AI keys

Prints counts only, never a key or a user's data. Checked against made-up rows
and files; not yet run against a restored database.

```bash
read -rsp "USER_SECRET_KEY from the separate store: " USER_SECRET_KEY; echo
export USER_SECRET_KEY
export RESTORE_URL="postgresql://postgres@localhost:5432/$RESTORE_DB"   # password: ~/.pgpass or PGPASSWORD
export RESTORE_CVS="$DRILL/user_cvs"
python - <<'PY'
import asyncio
import os
from pathlib import Path

import asyncpg

from api.user_product.local_custody import local_custody_from_env


async def main():
    connection = await asyncpg.connect(os.environ["RESTORE_URL"])
    cvs = await connection.fetch("SELECT object_storage_key, size_bytes FROM user_cvs")
    keys = await connection.fetch(
        "SELECT workspace_id, provider, vault_secret_ref FROM workspace_integrations"
    )
    await connection.close()

    root = Path(os.environ["RESTORE_CVS"])
    expected = {row["object_storage_key"]: row["size_bytes"] for row in cvs}
    on_disk = {p.relative_to(root).as_posix(): p.stat().st_size for p in root.rglob("*") if p.is_file()}
    print("CV rows:", len(expected))
    print("missing files (must be 0):", len(expected.keys() - on_disk.keys()))
    print("wrong size (must be 0):", sum(on_disk.get(k, size) != size for k, size in expected.items()))
    print("files without a row:", len(on_disk.keys() - expected.keys()))

    custody = local_custody_from_env()
    if custody is None:
        raise SystemExit("USER_SECRET_KEY is not set")
    unreadable = 0
    for row in keys:
        try:
            await custody.read_provider_secret(
                workspace_id=row["workspace_id"], provider=row["provider"],
                reference=row["vault_secret_ref"],
            )
        except Exception:
            unreadable += 1
    print("AI keys:", len(keys), "unreadable (must be 0):", unreadable)


asyncio.run(main())
PY
unset USER_SECRET_KEY
```

If every key is unreadable, the wrong `USER_SECRET_KEY` was stored. Compare the
fingerprints from §1.4. If there are no AI keys at all, this check proves nothing:
save a dummy key in a test account before the backup.

### 2.6 Clean up [untested]

Check the name before pressing Enter. `dropdb` cannot be undone.

```bash
echo "$RESTORE_DB"          # must end in _restore_test
dropdb --interactive "$RESTORE_DB"
rm -r -- "$DRILL"           # decrypted copies of user data
```

### 2.7 Results

Not yet performed.

| Date | Backup used | Commit | PostgreSQL version | Counts match | RLS and isolation | CV files | AI keys | Time taken | Done by | Result |
|---|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | | not yet performed |

### 2.8 A real recovery [untested]

Keep the damaged database for inspection by restoring under a new name.

1. Stop the worker and the API. Keep both off until step 7.
2. Decrypt as in §2.2. As `postgres`, run `createdb --template=template0
   remote_job_users_<date>`, then restore without old owners and grants:
   `pg_restore --exit-on-error --single-transaction --no-owner --no-acl
   --dbname=remote_job_users_<date> "$DRILL/db.dump"`.
3. Run `python setup_user_db.py --database remote_job_users_<date>`. It applies
   newer migrations, creates or resets the app role, grants access and points
   `USER_DATABASE_URL` in `.env` at the restored database.
4. Move the current CV folder aside, put the restored one at `USER_CV_DIR`, and
   give it to the user that runs the API and worker. Put `USER_SECRET_KEY` back.
5. Run the checks in §2.4 and §2.5 on the restored database.
6. **Remove access and work that the backup brought back.** A restore undoes every
   sign-out, password change, consent withdrawal and application made after the
   backup. As `postgres`:

   ```sql
   BEGIN;
   DELETE FROM user_sessions;
   UPDATE account_tokens SET used_at = now() WHERE used_at IS NULL;
   UPDATE workspace_automation SET auto_apply_enabled = false;
   UPDATE apply_attempts
      SET status = 'cancelled', reason_code = 'restored_from_backup',
          claim_id = NULL, lease_expires_at = NULL, updated_at = now()
    WHERE status IN ('queued', 'running');
   UPDATE apply_attempts
      SET status = 'unconfirmed', reason_code = 'restored_from_backup',
          claim_id = NULL, lease_expires_at = NULL, updated_at = now()
    WHERE status = 'submitting';
   COMMIT;
   ```

   Then delete again the accounts that were deleted after the backup (§4.3).
7. Start the API, check it (§3.4), then start the worker with
   `USER_AUTO_APPLY_ENABLED` unset.
8. Tell users the restore time. Old passwords and removed AI keys work again until
   changed. Applications sent after the backup are not recorded, so Auto-Apply
   could send them a second time: users should mark them in the tracker before
   turning it back on.
9. When the recovery is accepted, delete the damaged database, the old CV folder
   and all decrypted copies. They hold user data too.

## 3. Migrations, rollback, starting and stopping

### 3.1 Migration order

`0001_workspace_profile_foundation` → `0002_account_tokens_and_sessions` →
`0003_workspace_integrations` → `0004_lifecycle_email_outbox` →
`0005_workspace_jobs_runs_materials` → `0006_workspace_scrape_runs` →
`0007_workspace_cvs` → `0008_automation_tracker` → `0009_apply_safety` →
`0010_account_deletion` → `0011_job_checks` → `0012_match_digest` →
`0013_review_before_send` (head).

One `upgrade` runs in one transaction. If a step fails, the whole upgrade is
undone.

### 3.2 Upgrade

1. Stop the worker, then the API.
2. Take a backup (§1.6) and check it.
3. Check out the new version and install its dependencies.
4. Read the SQL first. This does not connect to a database, but a PostgreSQL URL
   must be set:

   ```bash
   USER_DATABASE_URL='postgresql+asyncpg://postgres@localhost:5432/remote_job_users' \
     python -m alembic -c alembic-user.ini upgrade 0009_apply_safety:head --sql
   ```

   Replace `0009_apply_safety` with the version now in `alembic_version`.
5. Run `python setup_user_db.py`. Its options are `--host`, `--port`, `--admin`,
   `--database`, `--env-file` and `--create-user`.
6. Start the API, check it, then start the worker.

**Prefer `setup_user_db.py` to a bare `alembic upgrade head`.** Alembic alone does
not grant the app role access to newly created tables, so the API and worker
would fail with "permission denied". If you must use Alembic directly, repeat the
`GRANT` on all tables and the `REVOKE` on `alembic_version` from
`setup_user_db.py`.

Each run of `setup_user_db.py` also gives the app role a **new password** and
rewrites `USER_DATABASE_URL`. Everything that uses the old URL must be restarted.
A `USER_DATABASE_URL` set in the shell or by Compose wins over `.env`.

`alembic` does not read `.env`. It needs `USER_DATABASE_URL` in the environment,
with the **admin** role. The app role does not own the tables and cannot migrate.

### 3.3 Rollback

Choose the first one that fits:

1. **Code only.** Works when the older code can use the newer schema. `0010` only
   replaces a trigger function, so code written for `0009` still works. Code
   older than `0009` cannot queue applications on a newer schema, because
   `apply_attempts.posting_key` is required.
2. **Downgrade the schema** [untested]. Only when the table below shows an
   acceptable loss. Run it with the newer code still checked out:

   ```bash
   USER_DATABASE_URL='postgresql+asyncpg://postgres@localhost:5432/remote_job_users' \
     python -m alembic -c alembic-user.ini downgrade 0009_apply_safety
   ```

   The password comes from `PGPASSWORD` or `~/.pgpass`, so it stays out of the URL.
3. **Restore the backup** from before the upgrade (§2.8). Everything users did
   since then is lost.

| Downgrade | Effect |
|---|---|
| `0013` → `0012` | Stop the worker first. Cancels unsent reviewed applications, switches Auto-Apply off for everyone using review, and drops the records of what was sent |
| `0012` → `0011` | Drops who opted in to the daily email, and its stop links stop working |
| `0011` → `0010` | Drops the "still open?" results. The worker can check again after an upgrade |
| `0010` → `0009` | No data lost, but **account deletion stops working** for anyone with a saved profile or job |
| `0009` → `0008` | Drops `posting_key` and `claim_id`. A later upgrade cannot rebuild the real posting keys, so the same posting could be sent twice |
| `0008` → `0007` | Drops the tracker, automation settings, saved answers and application history. Deletes AI keys longer than 512 characters |
| `0007` → `0006` | Drops all CV rows. The files stay on disk with nothing pointing to them |
| `0006` → `0005` and lower | Drops search runs, then jobs, matches and materials, and finally accounts |

### 3.4 Start and stop

Start PostgreSQL, then the API, then the worker. Stop in the reverse order.

```bash
# API: one process only, because rate limits are kept in memory
python -m uvicorn api.app:app --host 127.0.0.1 --port 8000 --workers 1

# Worker: one process
python user_worker.py
python user_worker.py --once      # one pass, then exit
```

`--once` is real work: it sends queued email, runs searches that are due and, if
`USER_AUTO_APPLY_ENABLED=true`, sends real applications.

Any bind other than localhost needs `API_TOKEN`, or the API refuses to start.

**Check the API and its database:**

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/user/v1/profile
```

`401` means the API reached the database. `503` means the database is not
configured or not reachable. `/api/health/live` only shows that the process
answers, and `/api/user/v1/auth/me` returns `401` without a cookie even when the
database is down. None of them shows a missing migration.

**Check the worker:** its first line is
`[user-worker] started (email=…, keys=…, auto-apply=…)`. There is no health check
or heartbeat.

**Stop the worker** with Ctrl+C (SIGINT), which closes its connections. To avoid
interrupting an application, first check as `postgres` that this returns nothing:

```sql
SELECT status, count(*) FROM apply_attempts
WHERE status IN ('running', 'submitting') GROUP BY status;
```

A hard stop loses no records. After the 10-minute lease ends, `running` returns to
the queue, or fails after three tries. `submitting` becomes `unconfirmed` and is
never sent again automatically. A search cut off by an API restart is marked
failed once it is 30 minutes old, when the worker or a new search checks it.

## 4. Retention and deletion

### 4.1 Where data lives and how long to keep it

**No retention period is implemented today.** Data stays until the user deletes it
or the account. Every period below is a proposal for the owner to accept or
change, not a rule and not legal advice.

| Data | Where | Account deletion today | PROPOSED period (**owner decision**) |
|---|---|---|---|
| Email, password hash | `user_accounts`, `workspaces` | removed | life of the account |
| Accounts that never confirmed their email | same | removed only if deleted | 30 days |
| Sessions (hash, times) | `user_sessions` | removed | 7 days after expiry |
| Email and reset tokens (hash) | `account_tokens` | removed | 7 days after expiry or use |
| Email queue state | `lifecycle_email_outbox` | removed | 30 days after `sent` or `failed` |
| Profile versions | `profile_versions` | removed | life of the account |
| CV details and extracted text | `user_cvs` | removed | until the user deletes the CV |
| CV files | `USER_CV_DIR/<workspace-id>/` | folder set aside, then removed after the commit | until the user deletes the CV |
| Folder left by an interrupted deletion | `USER_CV_DIR/.deleted-*` | worker removes it after 1 hour, **only while the worker runs** | 1 day |
| Encrypted AI keys | `workspace_integrations` | removed | until the user removes the key |
| AI keys in OCI Vault, if used | OCI Vault | **not removed** | delete with the account; needs code |
| Saved jobs, matches, evaluation runs | `job_observations`, `match_evidence`, `evaluation_runs` | removed | 12 months |
| Search runs and events | `workspace_scrape_runs` | removed | 90 days |
| Cover letters and notes | `material_records` | removed | life of the account |
| Tracker | `job_applications` | removed | life of the account |
| Applicant details, answers, consent time | `workspace_automation` | removed | life of the account |
| Application attempts | `apply_attempts` | removed | 24 months |
| Data downloads | `rja-export-*.zip` in the system temp folder | not removed if left behind | 1 hour; today a leftover goes only when someone next exports |
| CV copy made while applying | system temp folder | not removed if the worker was killed | 1 day |
| Server, proxy and worker logs | terminal or container logs | **not removed** | 30 days |
| Database and CV backups | backup storage | **not removed** | 30 days, then deleted |
| Live workspace list (§1.7) | backup storage | next export drops the ID | newest copy only |
| `USER_SECRET_KEY` | separate key store | not user data | as long as any backup that needs it |
| Sent applications, delivered email, text sent to the user's AI provider | outside our control | **not removed** | say so in the privacy notice |

Before setting periods, note:

- `job_observations`, `match_evidence` and `profile_versions` refuse deletion
  unless the whole workspace is being removed. Deleting old rows needs a reviewed
  migration or a dedicated purge command.
- A purge job must work through one workspace at a time, as the worker does. The
  app role without a workspace deletes nothing and reports no error.
- Expired sessions stop working but their rows stay. Only the absolute limit
  (`USER_SESSION_TTL_HOURS`) is enforced; there is no idle limit yet.
- `USER_PRODUCT_LOCAL_MODE=true` prints email addresses and working sign-up and
  reset links in the log. Never set it on a public server.

### 4.2 What account deletion does

`POST /api/user/v1/account/delete` needs the password. It is refused with `409`
while an application is being sent. It removes every row of the workspace in one
transaction and then the CV folder. If the folder cannot be moved, nothing is
deleted. If it cannot be removed afterwards, the worker finishes the job.
**Backups taken earlier still hold the account.**

### 4.3 A restored backup brings deleted accounts back

Deletion leaves no record of which account went, so after a restore nothing in the
database shows who must be deleted again.

**Proposed handling (owner decision, not built).** Use the list from §1.7:

1. Export the live workspace IDs every hour and keep the newest copy off the server.
2. After a restore and before opening to users, compare. A workspace that is in the
   restored database but not in the newer list was deleted after the backup.
3. Delete those accounts again with the product's own code.
4. Expire all backups after the chosen period, so deleted data disappears for good.

The gap is one export interval: an account deleted after the last list would come
back. Tell users in the privacy notice how long backups are kept.

Compare, as `postgres` on the restored database [untested]:

```bash
grep -v '^#' live-workspaces.txt > live-ids.txt
wc -l live-ids.txt          # stop if this is 0 or far too small
psql --dbname="<restored-db>" -At -F ' ' -v ON_ERROR_STOP=1 > delete-again.txt <<'SQL'
\set QUIET on
CREATE TEMP TABLE live (id text PRIMARY KEY);
\copy live FROM 'live-ids.txt'
SELECT w.account_id, w.id FROM workspaces w
WHERE NOT EXISTS (SELECT 1 FROM live WHERE live.id = w.id);
SQL
wc -l delete-again.txt      # a person must confirm this number
```

The list must be **newer** than the backup. With an older list, accounts created
in between would look deleted.

Delete, after steps 1–6 of §2.8 and with `.env` pointing at the restored database.
This cannot be undone [untested]:

```bash
python - delete-again.txt <<'PY'
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
from api.user_product import cv_files
from api.user_product.account_data import delete_account
from api.user_product.database import UserDatabase


async def main():
    database = UserDatabase()
    for line in Path(sys.argv[1]).read_text().splitlines():
        account_id, workspace_id = line.split()
        async with database.transaction(workspace_id) as session:
            await delete_account(session, account_id=account_id, workspace_id=workspace_id)
        folder = cv_files.set_aside(workspace_id)
        if folder is not None:
            cv_files.purge(folder)
        print("deleted again:", workspace_id)
    await database.dispose()


asyncio.run(main())
PY
```

Then delete `live-ids.txt` and `delete-again.txt`.

## 5. Docker Compose: what is missing

`docker-compose.yml` runs the personal agent only: `scheduler`, `runner`, `api` and
`caddy`. For this product it lacks:

- **PostgreSQL**, its volume, and a step that migrates and creates the app role.
- **The worker.** Nothing runs `user_worker.py`, so no queued email retries, daily
  searches or Auto-Apply.
- **Separate credentials.** The existing `api` loads the owner's `.env` and mounts
  `keys.json` and `my_cv.pdf`. A process open to other users should have none of
  them.
- **A safe stop for the worker.** Docker sends SIGTERM, which Python ignores as the
  container's first process, so the worker would be killed after 10 seconds.
- **A public address** for the user pages in `deploy/Caddyfile`, plus email settings
  and `USER_PRODUCT_PUBLIC_URL`.
- **Backups, log limits, worker health checks and alerts.**

### Proposed file [UNTESTED]

A proposal for `docker-compose.user.yml`. **The file does not exist and this
snippet has never been started.** Only its YAML syntax was checked. PostgreSQL 16
is what CI tests; pin an exact minor version before deploying.

```yaml
x-user-build: &user-build
  context: .
  args:
    APP_UID: ${RJA_APP_UID:-1000}
    APP_GID: ${RJA_APP_GID:-1000}

x-user-logging: &user-logging
  driver: json-file
  options:
    max-size: "10m"
    max-file: "5"

services:
  user-db:
    image: postgres:16
    restart: unless-stopped
    environment:
      POSTGRES_PASSWORD_FILE: /run/secrets/user_db_admin_password
    secrets:
      - user_db_admin_password
    volumes:
      - user_db_data:/var/lib/postgresql/data
    networks:
      - user_data                 # no published port
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres -h 127.0.0.1"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 30s
    logging: *user-logging

  # Run by hand: creates the database, migrates, resets the app role's password
  # and writes USER_DATABASE_URL to user.env. Asks for the admin password.
  user-db-setup:
    build: *user-build
    profiles: ["user-setup"]
    command: ["python", "setup_user_db.py", "--host", "user-db", "--env-file", "/run/user-env/user.env"]
    volumes:
      - ${USER_ENV_DIR:?set USER_ENV_DIR}:/run/user-env
    networks:
      - user_data
    depends_on:
      user-db:
        condition: service_healthy

  user-api:
    build: *user-build
    restart: unless-stopped
    command: [
      "python", "-m", "uvicorn", "api.app:app",
      "--host", "0.0.0.0", "--port", "8000", "--workers", "1",
      "--proxy-headers",
      "--forwarded-allow-ips", "${RJA_INTERNAL_SUBNET:-172.28.0.0/16}",
    ]
    env_file:
      - ${USER_ENV_DIR:?set USER_ENV_DIR}/user.env
    environment:
      API_HOST: 0.0.0.0
      USER_CV_DIR: data/user_cvs
      USER_SESSION_COOKIE_SECURE: "true"
    volumes:
      - ${USER_CV_HOST_DIR:?set USER_CV_HOST_DIR}:/app/data/user_cvs
    networks:
      - default
      - user_data
    depends_on:
      user-db:
        condition: service_healthy
    healthcheck:
      # 401 = the API reached the database; 503 = it did not
      test: ["CMD-SHELL", "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/user/v1/profile | grep -q 401"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 60s
    logging: *user-logging

  user-worker:
    build: *user-build
    restart: unless-stopped
    command: ["python", "user_worker.py"]
    stop_signal: SIGINT           # Python handles this one and closes cleanly
    stop_grace_period: 2m
    env_file:
      - ${USER_ENV_DIR:?set USER_ENV_DIR}/user.env
    environment:
      USER_CV_DIR: data/user_cvs
    volumes:
      - ${USER_CV_HOST_DIR:?set USER_CV_HOST_DIR}:/app/data/user_cvs
    networks:
      - default
      - user_data
    depends_on:
      user-db:
        condition: service_healthy
    logging: *user-logging

networks:
  user_data:
    internal: true

volumes:
  user_db_data:

secrets:
  user_db_admin_password:
    file: ${USER_ENV_DIR:?set USER_ENV_DIR}/admin-password
```

`user.env` would hold `USER_DATABASE_URL` (written by the setup step), `API_TOKEN`,
`USER_SECRET_KEY`, `USER_PRODUCT_PUBLIC_URL` and the `USER_SMTP_*` settings. It must
not hold the owner's LLM keys or Google settings.

First start [untested]. `USER_ENV_DIR` must be outside the repository: `.dockerignore`
would not keep it out of the image.

```bash
export USER_ENV_DIR=/etc/remote-job-agent-user USER_CV_HOST_DIR=/srv/remote-job-agent-user/cvs
sudo install -d -m 700 -o 1000 -g 1000 "$USER_ENV_DIR" "$USER_CV_HOST_DIR"
sudo install -m 600 -o 1000 -g 1000 /dev/null "$USER_ENV_DIR/user.env"
# Fill in user.env, and write the admin password to $USER_ENV_DIR/admin-password
# Run these as user 1000 (RJA_APP_UID), which owns the folder

user_compose() { docker compose -f docker-compose.yml -f docker-compose.user.yml "$@"; }
user_compose up -d user-db
user_compose run --rm user-db-setup
user_compose up -d --build user-api user-worker
```

After each later run of `user-db-setup`, use
`user_compose up -d --force-recreate user-api user-worker`. `restart` does not
re-read `user.env`, so the old database password would stay in use.

With this layout, back up the database with
`user_compose exec -T user-db pg_dump -U postgres --format=custom remote_job_users`
piped to `encrypt` from §1.6, and the files from `USER_CV_HOST_DIR` [untested].

**Never run `docker compose down -v` with these files.** It deletes the database
volume.

Still open even with this file: the Caddy site for `user-api:8000` (it must set
`X-Forwarded-For` and `X-Forwarded-Proto` like the existing block), a landing page
(`/` still sends visitors to the personal agent's login), a worker heartbeat, a
scheduled backup, memory limits for Chromium, and a test on the ARM server.

## 6. Owner decisions needed

| # | Decision | Proposal |
|---|---|---|
| 1 | Where PostgreSQL runs: a container on the VM, or a managed OCI service | Container first. For managed, first check that `setup_user_db.py` and a `BYPASSRLS` backup role work there |
| 2 | How much data loss is acceptable, which sets how often to back up | One day, with a nightly backup and a short stop |
| 3 | Where backups go, and who holds the GPG private key | Off the server, with two key holders |
| 4 | Where `USER_SECRET_KEY` is kept | A password manager, apart from the backups |
| 5 | Retention periods (§4.1) | As listed |
| 6 | Deleting accounts again after a restore (§4.3) | Hourly list of live IDs |
| 7 | Separate `user-api` service, or the shared `api` | Separate, without the owner's credentials |
| 8 | Who runs the restore drill, and how often | Before launch, then every three months |
