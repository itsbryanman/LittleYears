# Upgrading from Baby Buddy

LittleYears uses Baby Buddy's database schema as its base. Its own features add
new tables and never rename or drop Baby Buddy's tables or columns, so an
existing Baby Buddy database can be upgraded in place.

## Supported starting points

| Baby Buddy version | Status                                 |
| ------------------ | -------------------------------------- |
| 2.11.0             | Base of this fork; upgrade is tested   |
| older 2.x          | Upgrade Baby Buddy to 2.11.0 first     |
| 1.x                | Not supported; upgrade to 2.11.0 first |

A database that has already been migrated by a _newer_ Baby Buddy release than
2.11.0 may contain migrations LittleYears does not know about. The preflight
check below refuses to continue in that case.

## Before you start

1. Stop the Baby Buddy service so nothing writes to the database.
2. Back up everything:
   - the database (copy the SQLite file, or `pg_dump` for PostgreSQL),
   - the media directory (child pictures),
   - your environment or settings file.
3. Keep the backup somewhere other than the server you are upgrading.

Do not run the upgrade against your only copy of a family's records.

## Upgrade

Point LittleYears at the same database and media directory, then:

```shell
# Report pending migrations and save current row counts. Changes nothing.
python manage.py preflight --save counts-before.json

# Apply LittleYears' additional migrations.
python manage.py migrate

# Confirm that no Baby Buddy table lost rows.
python manage.py preflight --compare counts-before.json
```

With Docker, prefix each command with `docker compose run --rm web`.

## What is preserved

- Children, including IDs and slugs
- Every activity record, note, tag, timer and measurement, with timestamps
- Users and their password hashes, groups and permissions
- API tokens, so existing scripts and Home Assistant keep working
- Webhook endpoints, their secrets and the webhook payload format
- The `/api/` routes; new endpoints are added under `/api/v2/`

## Rolling back

Django migrations can be reversed, but reversing does not undo data that was
written after the upgrade, and some LittleYears tables would simply be dropped.
The supported way back is the snapshot you took before upgrading:

1. Stop LittleYears.
2. Restore the database file or dump and the media directory from the backup.
3. Start Baby Buddy 2.11.0 against the restored data.

Anything recorded in LittleYears after the upgrade is lost by this procedure.
Export it first (Settings → Data export) if you need it.
