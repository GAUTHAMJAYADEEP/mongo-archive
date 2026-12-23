# Operations for a test environment

Use a disposable MongoDB replica set and test data for this prototype. The demo and tests create and drop their own randomly named databases. Never point them at a production cluster.

## Before a move

- Check that both collections exist, have appropriate indexes and accept the same documents. Avoid schema or index changes during runs. The engine declines a destination with a TTL index.
- Use a separate account with access only to the intended collections. Preview requires collection metadata and read access. Apply also inspects destination indexes, inserts at the destination and removes from the source. Restore reverses these roles.
- Store the URI outside the repository. Check backups and verify restore procedures before considering real data. Limit concurrent runs and review remaining eligible counts and errors after each run.
- A daily run can leave an eligible document active until the next successful run. A batch cap can add further delay. Choose scheduling and limits according to the acceptable lag. The report for 13 months never deletes archived documents.

## Docker example

Build from the repository root. Supply a test URI reachable from inside the container.

```sh
docker build -t mongo-archive:local .
docker run --rm -e MONGODB_URI -v "$PWD/examples:/settings:ro" mongo-archive:local status --config /settings/config.yaml
```

## Optional Lambda entry point

Package the Python project and dependencies for the target Lambda operating system and architecture. Include a YAML policy file at the deployment root as `config.yaml`, or set `MONGO_ARCHIVE_CONFIG` to its path. The handler is `mongo_archive.lambda_handler.handler`. Provide `MONGODB_URI` securely at runtime. An EventBridge schedule can invoke it with an empty JSON object.

The handler previews by default. Only the exact deployment setting `MONGO_ARCHIVE_APPLY=true` enables writes. A value supplied in the event has no effect. Set conservative batch limits, allow time for retries, and review JSON logs after a test invocation. No cloud resources are provisioned by this repository.
