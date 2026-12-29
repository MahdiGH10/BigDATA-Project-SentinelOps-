# Postman API smoke check

Import the collection and local environment in Postman, select the environment,
and attach `fixtures/sample.csv` to both multipart requests. Run the collection
against a running stack with at least one recent indexed event. CI seeds this
precondition with its upload timing test.

The API needs a session. Create an account first (see "Accounts and roles" in the main README), then give its credentials to
the run. The **Authentication** folder signs in and every POST carries the CSRF token it receives. In Postman fill `username` and
`password` in the environment; with Newman:

From the repository root:

```sh
cd docs/api
npx --yes newman@6.2.1 run sentinelops.postman_collection.json \
  --environment sentinelops.local.postman_environment.json \
  --env-var username=alice --env-var "password=$SENTINELOPS_PASSWORD" \
  --no-insecure-file-read
```

The collection creates a test upload and records a search. Use synthetic data
and a scratch stack when you need to keep those writes out of the demo stack.
