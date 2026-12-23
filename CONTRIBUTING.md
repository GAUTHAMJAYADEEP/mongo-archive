# Contributing

Use synthetic data in examples and reports. Describe the expected behavior, the observed result and how to reproduce it. Keep credentials, customer information and private logs out of issues.

Run from the repository root with Python 3.10 or newer.

```sh
python -m pip install -e ".[test]"
python -m pytest -q -m "not integration"
```

To include transaction tests, set `MONGO_ARCHIVE_TEST_URI` to a disposable replica set where creating and dropping temporary databases is allowed. Then run `python -m pytest -q`. The integration tests skip when the variable is absent. The GitHub Actions workflow provisions its own disposable instance.

Include regression tests for changes to selection, retries or writes. Keep preview mode read-only and preserve rollback on conflicts.
