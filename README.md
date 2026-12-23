# MongoArchive

Move older documents between two collections on a MongoDB replica set. Preview the policy, move a bounded number of documents, and restore individual records by ID. Each batch verifies the copied BSON before deleting the source documents inside the same transaction.

**0.1.0 · Alpha · Python 3.10+ · Apache-2.0**

## Try it in a browser

Open **Actions → Tests and demo** on GitHub. Select a completed run and read the summary, or use **Run workflow** on the default branch. The runner creates its own temporary MongoDB instance. You don't need credentials, a terminal or an Atlas account for this demo.

The [demo](examples/demo.py) fixes the clock at 23 December 2026 UTC. Its four synthetic documents include one exactly on the two-month boundary.

| Step | Active | Archive | What happened |
| --- | ---: | ---: | --- |
| Preview | 4 | 0 | Two documents qualify |
| Archive | 2 | 2 | The boundary document stays active |
| Run again | 2 | 2 | No additional moves |
| Restore one | 3 | 1 | The selected ID returns to the active collection |

## Define your policy

The [example configuration](examples/config.yaml) keeps two calendar months active. An extra 11 months sets a reporting threshold of 13 months from the **original document date**. A late transfer can spend less than 11 months in the archive before crossing that threshold. **This version never purges expired archive documents.**

```yaml
uri_env: MONGODB_URI
policies:
  - name: records
    database: application_db
    source: records
    archive: records_archive
    date_field: created_at
    retention_months: 2
    archive_retention_months: 11
    batch_size: 100
    max_batches: 10
```

- The UTC cutoff uses calendar arithmetic and clamps the day at month end. A date must be strictly earlier than the cutoff. Dates at the cutoff remain active.
- Use a scalar BSON date at the top level. Missing dates, strings, arrays and other types stay untouched. Audit these separately if you expect every record to age out.
- Omit `archive_retention_months` to skip the archive age report. Month settings accept 1–1200. Batch settings accept 1–1000.
- Add entries under `policies` for more collections. Each collection may appear only once within its database. Use simple names beginning with a letter or underscore and containing letters, digits, hyphens or underscores, up to 63 characters.
- Supported IDs include ObjectIds, strings and integers. Other ID types stop a move. Both collections must already exist and be ordinary collections in the same database. Writes require a replica set. The tool declines standalone and mongos connections for writes.

## Run against a test database

Start with disposable data. A move removes the active copy. Keep separate, recoverable backups. Both collections share a database and its failure risks.

1. Install the project from the repository root in your Python environment.

   ```sh
   python -m pip install .
   mongo-archive --help
   ```

2. Supply the connection string through the environment. Keep secrets out of source control. This example assumes an existing local test replica set.

   ```sh
   export MONGODB_URI='mongodb://127.0.0.1:27017/?replicaSet=rs0'
   ```

3. In a **new, disposable** database, create the example collections and indexes using mongosh. Skip collection creation for existing collections.

   ```javascript
   const app = db.getSiblingDB("application_db")
   app.createCollection("records")
   app.createCollection("records_archive")
   app.records.createIndex({created_at: 1, _id: 1})
   app.records_archive.createIndex({created_at: 1, _id: 1})
   app.records.insertMany([
     {_id: "sample-old", created_at: ISODate("2001-01-01T00:00:00Z")},
     {_id: "sample-new", created_at: new Date()}
   ])
   ```

4. Preview. Both commands are read-only. Counts can change with concurrent writes. A preview cannot predict every conflict, validator or permission issue.

   ```sh
   mongo-archive status --config examples/config.yaml
   mongo-archive run --config examples/config.yaml --policy records
   ```

5. Check the collection names and estimated count. To move the eligible sample, explicitly enable writes.

   ```sh
   mongo-archive run --config examples/config.yaml --policy records --apply
   ```

6. Restore one ID using MongoDB Extended JSON. The first command checks for its presence. The second moves it back. An ObjectId takes the form `'{"$oid":"507f1f77bcf86cd799439011"}'`. Restoring preserves the original date, so the next run can archive it again.

   ```sh
   mongo-archive restore --config examples/config.yaml --policy records --id '"sample-old"'
   mongo-archive restore --config examples/config.yaml --policy records --id '"sample-old"' --apply
   ```

## What happens on failure?

Each batch reads the oldest eligible documents first. It inserts the original BSON, reads it back and compares every byte, then checks the source delete count. The transaction uses snapshot reads and majority commit acknowledgement. PyMongo handles eligible transient transaction retries. The default cap is 100 documents per batch and 10 batches per policy. Batches also stop near 8 MiB of raw data, with a larger single document allowed by itself.

An existing destination ID or another unique-key conflict aborts that batch. Previously committed batches stay committed. Check both collections, reconcile the conflict and rerun. Never remove a conflicting record without checking its contents. If a connection fails around commit, check status and the relevant records before retrying. A reporting failure after a commit can also produce an error. The CLI emits one JSON object per successful policy and stops at the first error.

| Output field | Meaning |
| --- | --- |
| `eligible_before` | Source count at the start of the policy |
| `moved`, `batches` | Confirmed document and nonempty batch counts for this run |
| `eligible_after` | Remaining eligible records after an apply run, otherwise null |
| `past_archive_retention` | Current archive count past the total-age threshold, or null if disabled |

For privileges, monitoring, Docker and Lambda, see [Operations](OPERATIONS.md). To run the tests or propose a change, see [Contributing](CONTRIBUTING.md).

[Apache License 2.0](LICENSE) · [MongoDB transactions](https://www.mongodb.com/docs/languages/python/pymongo-driver/current/crud/transactions/) · [Deployment considerations](https://www.mongodb.com/docs/manual/core/transactions-production-consideration/)
