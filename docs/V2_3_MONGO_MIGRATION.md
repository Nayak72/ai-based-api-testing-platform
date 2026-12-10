# MongoDB migration verification

On 10 December 2026, the opt-in check passed against the configured remote MongoDB cluster: **1 passed**. It created a randomly named disposable database, verified its initial collection list was empty, and removed that database after the check. Cleanup was verified by checking that its collections were gone. The application database was not modified by this check.

Run it from `backend/`:

```bash
COE_RUN_REMOTE_MIGRATION=1 .venv312/bin/pytest -q tests/test_remote_mongo_migration.py
```

The test reads `COE_MONGO_TEST_URI` if set, otherwise `MONGODB_URI` from `backend/.env`. The account needs permission to create collections, create and drop indexes, and drop its temporary database. Do not paste credentials into the command, logs, or a tracked file. The test refuses to modify a randomly selected database if it already contains collections.

The fixture contains synthetic legacy-style user, specification, session, encrypted-credential placeholder, test case, run, result, finding, and report records. After startup index creation, the check confirmed these records were unchanged, the old single expected status and report could be read, missing prepared/body evidence remained unavailable, and the finding's dismissed review state was retained. It then checked that a compatible session snapshot could be extended while a changed model could not, that legacy unique indexes were replaced, and that standalone and session cases with the same fingerprint remained separate across string and BSON specification IDs. Multiple reports for the same run were also accepted. These checks do not establish compatibility for every historical record or verify the frontend's presentation of missing evidence.

Before upgrading an existing installation, stop application workers and take a restorable database backup or Atlas snapshot together with the report files. Verify the backup by restoring it to a separate database or cluster and checking representative records; protect the backup and its credentials. Record the application revision, database version, and index definitions used before the upgrade.

If rollback is necessary, stop the new application before making changes. Restore the verified backup and report files into an isolated destination, inspect representative records and indexes, and point the prior application version to that restored destination only after verification. Restoring a backup to an existing database can overwrite newer work, so coordinate any production restore with its owner. Startup index changes and session snapshot upgrades are not automatically reversed by changing the application version.
