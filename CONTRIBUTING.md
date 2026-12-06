# Contributing

Thanks for helping out. Bug reports, fixes and improvements are all welcome.

## Before you open an issue

- **Remove personal information.** Don't post passwords, API secrets, tokens, your Nightscout
  address, your Tidepool user id, or glucose and insulin data. If a log line has any of these,
  replace them with `<redacted>`.
- For security problems, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
- Search existing issues first.

## Making a change

1. Fork the repository and create a branch.
2. Set up and run the tests (Python 3.11 or newer; with [mise](https://mise.jdx.dev) installed, `mise install` sets it up):

   ```sh
   python3 -m venv .venv
   .venv/bin/pip install -e .
   .venv/bin/python -m unittest discover -s tests
   ```

3. Add or update tests for what you changed. The tests use a fake Tidepool and Nightscout server
   ([tests/test_sync.py](tests/test_sync.py)), so they never touch real accounts.
4. Update the [README](README.md) if behaviour or options change, and add a line to
   [CHANGELOG.md](CHANGELOG.md) under **Unreleased**.
5. Open a pull request. The tests run automatically on GitHub.

## Guidelines

- Keep the only runtime dependency `requests`. Use the standard library for everything else.
- Anything written to Nightscout must be tagged with `ENTERED_BY` so `--wipe` can find it, and must
  never touch data from other uploaders.
- This software moves health data people may act on. Prefer skipping a record you can't convert
  correctly over uploading a guess.

By taking part you agree to follow the [code of conduct](CODE_OF_CONDUCT.md).
