# Postman API smoke check

Import the collection and local environment in Postman, select the environment,
and attach `fixtures/sample.csv` to both multipart requests. Run the collection
against a running stack with at least one recent indexed event. CI seeds this
precondition with its upload timing test.

From the repository root:

```sh
npx --yes newman@6.2.1 run docs/api/sentinelops.postman_collection.json \
  --environment docs/api/sentinelops.local.postman_environment.json \
  --working-dir docs/api --no-insecure-file-read
```

The collection creates a test upload and records a search. Use synthetic data
and a scratch stack when you need to keep those writes out of the demo stack.
