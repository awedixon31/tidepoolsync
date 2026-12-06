# Changelog

All notable changes are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [semantic versioning](https://semver.org/).

## [Unreleased]

### Added
- `--wipe [WHAT]` removes what tidepoolsync uploaded to Nightscout: everything, or only some kinds
  (`cgm`, `bg`, `bolus`, `basal`, ..., or an event type), optionally within `--since`/`--until`.
  It previews counts and asks for confirmation first, and never touches other uploaders' data.
- Optional status page (`--status-page`, a separate `web` dyno on Heroku) that compares the newest
  data in Tidepool and Nightscout and shows whether syncing is working, stuck, or waiting for pump data.
  It checks at most every 5 minutes and only while someone is viewing it.
- Medical disclaimer, security policy, contributing guide, code of conduct, issue and pull request
  templates, Dependabot and a GitHub Actions test workflow.

### Changed
- **Breaking:** Nightscout sign-in now uses an access token (`NS_TOKEN`) instead of `NS_API_SECRET`.
  The token is exchanged for a short-lived JWT sent in the `Authorization` header, so neither the
  token nor anything derived from `API_SECRET` is sent with each request or put in a URL. See
  "Nightscout access token" in the README to create one.
- Requires Python 3.11 or newer (3.9 and 3.10 no longer get security fixes). `run.sh` uses the
  Python pinned in `mise.toml` when mise is installed, and rebuilds a `.venv` made with an older one.
- Carbs and the bolus taken for them (within 3 minutes) are uploaded as one `Meal Bolus` instead of
  a separate `Carb Correction` and `Correction Bolus`.
- When a treatment changes after it was uploaded (e.g. carbs later joined to their bolus), the
  outdated copy is removed from Nightscout so nothing is counted twice.

### Fixed
- CGM readings, boluses, carbs and basal that Tidepool Mobile re-imported from Apple Health are no
  longer uploaded a second time. CGM copies had shown up as fingersticks, calibrations and BG Checks.
- The sync now logs in to Tidepool again when Tidepool rejects a stale session with HTTP 403, instead
  of failing every run until restarted.

## [0.1.0]

- First release: syncs CGM, fingersticks, boluses, carbs, basal, pen insulin, pump events,
  exercise, ketones and pump settings (as profiles) from Tidepool to Nightscout, locally, with
  Docker or on Heroku.
