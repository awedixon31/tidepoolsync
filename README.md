# tidepoolsync

[![Tests](https://github.com/awedixon31/tidepoolsync/actions/workflows/tests.yml/badge.svg)](https://github.com/awedixon31/tidepoolsync/actions/workflows/tests.yml)
[![CodeQL](https://github.com/awedixon31/tidepoolsync/actions/workflows/codeql.yml/badge.svg)](https://github.com/awedixon31/tidepoolsync/actions/workflows/codeql.yml)
[![Dependabot Updates](https://github.com/awedixon31/tidepoolsync/actions/workflows/dependabot/dependabot-updates/badge.svg)](https://github.com/awedixon31/tidepoolsync/actions/workflows/dependabot/dependabot-updates)
[![Dependency Graph](https://github.com/awedixon31/tidepoolsync/actions/workflows/dependabot/update-graph/badge.svg)](https://github.com/awedixon31/tidepoolsync/actions/workflows/dependabot/update-graph)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Sync CGM readings, insulin, carbs and pump data from Tidepool to Nightscout. Unofficial bridge that pulls from the Tidepool API and uploads to your Nightscout site. Not affiliated with Tidepool or Nightscout.

> [!WARNING]
> **Medical disclaimer.** tidepoolsync is not a medical device and is not approved by the FDA or
> any other regulator. It copies data between two services, and that data can be late, incomplete,
> duplicated or wrong. **Don't use it to make treatment decisions.** Always check your glucose and
> insulin on your pump, CGM or meter, and talk to your healthcare team before changing therapy
> settings. It's provided "as is", without warranty of any kind (see [LICENSE](LICENSE)). You use
> it at your own risk.

Written in Python (3.11+). The only dependency is `requests`. Based on ideas from
[TidepoolToNightScoutSync](https://github.com/skalahonza/TidepoolToNightScoutSync) and
[tconnectsync](https://github.com/jwoglom/tconnectsync).

## What gets synced

Each kind of Tidepool data, what it becomes in Nightscout, the `SYNC_FEATURES` name that
[turns it off](#configuration), and the [`--wipe`](#undoing-a-sync) name that deletes it again.

| Tidepool data | Shows up in Nightscout as | `SYNC_FEATURES` | `--wipe` |
|---|---|---|---|
| CGM readings (`cbg`) | The glucose line: `sgv` entries, with `direction` and `delta` from the device's trend (or calculated) | `cgm` | `cgm` |
| Fingersticks (`smbg`) | A red calibration dot (`mbg` entry) and a `BG Check` treatment. CGM readings that came back into Tidepool through Apple Health as fingersticks are recognised and skipped | `bg` | `bg` |
| CGM calibrations | `BG Check`, noted "CGM calibration" | `events` | `bg` |
| Boluses (`bolus` + `wizard`) | `Meal Bolus` when there are carbs (from the bolus calculator, or a food entry within 3 minutes), otherwise `Correction Bolus`. `Combo Bolus` for extended/dual-wave. Automated boluses are flagged `automatic` and never paired with carbs; interrupted ones are noted | `bolus` | `bolus` |
| Bolus calculator with carbs but no bolus | `Carb Correction` | `bolus` | `carbs` |
| Food (`food`) | Carbs eaten with a bolus (taken within 3 minutes) are added to that bolus, making it a `Meal Bolus`, as one treatment. Otherwise a `Carb Correction`. Fat, protein and absorption time are kept | `carbs` | `carbs` (and `bolus` for Meal Boluses) |
| Basal (`basal`) | `Temp Basal` for every scheduled, temp, automated and suspended segment | `basal` | `basal` |
| Pen and injection insulin (`insulin`) | `Correction Bolus` (or `Meal Bolus` with carbs logged alongside), noted "Injection" | `insulin` | `bolus` (removes pump correction boluses too) |
| Reservoir change | `Insulin Change` | `events` | `events` |
| Cannula prime / tubing prime | `Site Change` / `Note` | `events` | `events` |
| Pump suspended / resumed | `Suspend Pump` / `Resume Pump` | `events` | `events` |
| Pump alarms | `Note` | `events` | `events` |
| Overrides and presets (exercise, sleep, ...) | `Temporary Override` | `events` | `overrides` |
| Exercise (`physicalActivity`) | `Exercise` | `activity` | `activity` |
| Blood ketones (`bloodKetone`) | `Note` | `ketones` | `events` (shares `Note` with alarms) |
| Pump settings (`pumpSettings`) | A Nightscout profile: basal schedules, carb ratios, ISF, targets, DIA. A new one is only made when the settings change | `profile` | `profiles` |

Glucose is converted from Tidepool's mmol/L to mg/dL. Profiles use your Nightscout site's display
units. Everything is marked as coming from `tidepoolsync` (the `ENTERED_BY` setting), which is how
`--wipe` tells it apart from your other apps' data.

## Nightscout access token

tidepoolsync signs in to Nightscout with an access token, not your `API_SECRET`. A token can be
limited to one role and revoked on its own, so your master secret never has to leave Nightscout.
tidepoolsync trades the token for a short-lived login pass (a JWT, valid for about 8 hours) and sends
only that with each request, never the token in a URL.

1. Open your Nightscout site, then **☰ → Admin Tools**, and log in with your `API_SECRET` if asked.
2. Under **Subjects**, click **Add new Subject**. Name it `tidepoolsync`, put `admin` in **Roles**
   and save.
3. Copy the access token shown next to it (it looks like `tidepoolsync-0123456789abcdef`). That's
   your `NS_TOKEN`.

If it ever leaks, delete the subject in Admin Tools and make a new one. Nothing else needs to change.

## Deploy to Heroku

[![Deploy to Heroku](https://www.herokucdn.com/deploy/button.svg)](https://www.heroku.com/deploy?template=https://github.com/awedixon31/tidepoolsync)

1. Click the button (the GitHub repository must be public). Fill in your Tidepool email and
   password, your Nightscout URL and your [Nightscout access token](#nightscout-access-token).
2. Click **Deploy app**. A single `worker` dyno starts and syncs every 5 minutes. There's no web
   page; open **More → View logs** to watch it work.

To copy your history as well, set `INITIAL_DAYS` (e.g. `3650`) before the first deploy. If you
add it later, run a one-off backfill:

```sh
heroku run --app your-app-name -- python -m tidepoolsync --all
```

Without the button, use the Heroku CLI:

```sh
heroku create your-app-name
heroku config:set TIDEPOOL_EMAIL=you@example.com TIDEPOOL_PASSWORD='...' \
  NS_URL=https://your-nightscout.herokuapp.com NS_TOKEN='...'
git push heroku main
heroku ps:scale worker=1
heroku logs --tail
```

Heroku wipes the dyno's disk on every restart (at least once a day). When there's no local state
file, tidepoolsync finds the newest record it uploaded to Nightscout and carries on from there,
so restarts don't lose or duplicate data. A backfill interrupted by a restart resumes the same
way. The app uses a `basic` dyno by default; on an Eco plan you can switch it with
`heroku ps:type worker=eco`.

### Status page (optional)

The sync runs as a `worker` dyno, which has no web page, so Heroku's dashboard says "No web dynos
present" and **Open app** shows an error. Both are normal. If you'd like a page that shows whether
syncing is working, turn on the small `web` dyno:

```sh
heroku ps:scale web=1:eco --app your-app-name     # or web=1:basic
```

**Open app** then shows how old the newest data is in Tidepool and in Nightscout, and what that means:

| Status | Meaning | What to do |
|---|---|---|
| 🟢 **Syncing** | Both are recent | Nothing |
| 🔴 **Sync stuck** | Tidepool has data that's more than `STATUS_STUCK_MINUTES` (default 20) newer than Nightscout's, so the sync isn't getting it across | Check the worker's logs, or restart it: `heroku restart worker` |
| 🟠 **Waiting for pump data** | Nothing new in Tidepool for `STATUS_STALE_MINUTES` (default 60). The sync is fine | Check that your phone and pump app are uploading |
| 🔴 **Can't reach Tidepool / Nightscout** | The page's own check failed, so the sync is very likely failing too | Check the login config vars and that Nightscout is up, then the logs |

It only reads from Tidepool and Nightscout and never writes anything, and it shows no glucose values or
other health data. It checks only while someone is viewing it, at most once every 5 minutes however
many people open it (the page refreshes itself every 5 minutes), and asks Tidepool for just the last
3 hours of data.
`/status.json` returns the same as JSON, with HTTP 503 for the two red states, so you can point an
uptime monitor at it. Tidepool's newest data is normally about 15–25 minutes old, because that's how
long pump data takes to get there.

It's a second dyno with its own cost. An `eco` dyno is cheapest but sleeps after 30 minutes without
visitors, so the dashboard shows it as sleeping and the page takes a few seconds to wake up. That
doesn't affect syncing. A `basic` dyno always shows as awake. Turn it off with `heroku ps:scale web=0`.

## Run it on your own computer

You need Python 3.11 or newer. If you use [mise](https://mise.jdx.dev), `run.sh` installs and uses the Python pinned in `mise.toml` (3.12, the same as Heroku); otherwise set `PYTHON=/path/to/python3`. The `python3` that comes with macOS is 3.9, which is too old.

```sh
git clone https://github.com/awedixon31/tidepoolsync && cd tidepoolsync
./run.sh
```

The first time, `run.sh` creates a virtualenv, installs everything and asks for your Tidepool
and Nightscout details. It saves them to `.env` (readable only by you), checks that both logins
work, then syncs every 5 minutes until you press Ctrl-C. After that, `./run.sh` goes straight to
syncing. Any arguments are passed through to `tidepoolsync` (see the
[command reference](#command-reference)):

```sh
./run.sh --check                       # test the Tidepool and Nightscout logins
./run.sh --setup                       # change your saved settings
./run.sh --dry-run --since 2024-11-01  # show what would be uploaded, write nothing
./run.sh --all                         # backfill your whole history, then exit
./run.sh --loop --all                  # backfill everything, then keep syncing
```

### Docker

```sh
cp .env.example .env    # fill it in (or run ./run.sh --setup once)
docker compose up -d    # syncs every 5 minutes; state is kept in ./data
docker compose run --rm tidepoolsync --all    # one-off full backfill
```

### cron

Instead of looping, you can run a single sync on a schedule (after running `./run.sh --setup` once):

```cron
*/5 * * * * cd /path/to/tidepoolsync && .venv/bin/tidepoolsync >> sync.log 2>&1
```

## Command reference

`./run.sh` with no arguments is the same as `tidepoolsync --loop`. You can also call
`.venv/bin/tidepoolsync` directly (or `python -m tidepoolsync` on Heroku). With no arguments it
syncs once and exits.

| Option | What it does |
|---|---|
| *(none)* | Sync once, from where the last run ended (minus `LOOKBACK_HOURS`), then exit. The very first run copies the last `INITIAL_DAYS` days |
| `--loop` | Keep running, syncing every `INTERVAL_SECONDS` (default 5 minutes). Errors are logged and retried on the next round |
| `--all` | Copy your whole history (everything since 2010), 7 days per request |
| `--since DATE` | Sync from this date instead, e.g. `2022-01-01` or `2022-01-01T08:00:00Z` (UTC) |
| `--until DATE` | Stop at this date instead of now. Use it with `--since` to re-sync a specific period (ignored with `--loop`) |
| `--dry-run` | Fetch and convert, but write nothing to Nightscout. Logs the first few records it would upload |
| `--setup` | Ask for your Tidepool and Nightscout details, save them to `.env`, then run `--check` |
| `--check` | Test the Tidepool login and that your Nightscout credentials can write data, then exit |
| `--wipe [WHAT]` | Delete what tidepoolsync uploaded to Nightscout, then exit: everything, or only `WHAT` (e.g. `basal` or `"cgm, BG Check"`). Limit the dates with `--since`/`--until`. Shows what it found and asks you to type `delete` first. See [Undoing a sync](#undoing-a-sync) |
| `--yes` | With `--wipe`: skip the confirmation (needed on Heroku, where there's no keyboard) |
| `--status-page` | Serve the [status page](#status-page-optional) on `$PORT` (default 8000) instead of syncing |
| `-v`, `--verbose` | Debug logging, including which Tidepool records were skipped and why |
| `--version` | Print the version |
| `-h`, `--help` | List the options |

Options can be combined. `--loop` with `--all` or `--since` does that sync first, then continues
as normal. `--dry-run` works with everything.

### When do I need `--all`?

Only to copy history that's older than your first sync. Normal syncing never needs it: each run
continues from the last one by itself. You have two ways to backfill:

- Set `INITIAL_DAYS` (for example `3650`) **before the first run**. The first sync then copies that
  much history. This is the easy option on Heroku, because it needs no extra command.
- Run `--all` (or `--since DATE`) any time, for example after you've already been syncing for a
  while. It's safe to run more than once: anything already in Nightscout is overwritten, not
  duplicated.

### Undoing a sync

`--wipe` deletes what tidepoolsync uploaded to Nightscout, so you can clean up and sync again. It
first lists what it found, counted by type, and only deletes after you type `delete`.

**Commands**

```sh
./run.sh --wipe --dry-run                          # list everything tidepoolsync uploaded, delete nothing
./run.sh --wipe                                    # delete everything tidepoolsync uploaded
./run.sh --wipe bg                                 # delete only fingersticks and BG Checks
./run.sh --wipe "basal, Site Change"               # several kinds at once (quotes needed for spaces)
./run.sh --wipe --since 2026-02-20                 # everything from that date on (UTC)
./run.sh --wipe cgm --since 2026-02-20 --until 2026-02-23   # one kind, one period
./run.sh --wipe bg --yes                           # skip the "type delete" question
```

On Heroku there's no keyboard to answer the question, so add `--yes` (try `--dry-run` first):

```sh
heroku run --app your-app-name -- python -m tidepoolsync --wipe bg --dry-run
heroku run --app your-app-name -- python -m tidepoolsync --wipe bg --yes
```

**What you can wipe**

Give one name or several separated by commas. Leave it out to delete everything.

| Name | Deletes |
|---|---|
| `all` (default) | Everything in this table |
| `cgm` | CGM readings (`sgv` entries) |
| `bg` | Fingersticks and calibrations: `mbg` entries and `BG Check` treatments |
| `bolus` | `Meal Bolus` (including its carbs), `Correction Bolus` (pump and pen), `Combo Bolus` |
| `carbs` | `Carb Correction` (carbs eaten without a bolus) |
| `basal` | `Temp Basal` |
| `overrides` | `Temporary Override` |
| `events` | `Insulin Change`, `Site Change`, `Suspend Pump`, `Resume Pump`, `Note` (alarms, tubing primes, ketones) |
| `activity` (or `exercise`) | `Exercise` |
| `profiles` | Profiles made from your pump settings |
| `entries` | All entries (`cgm` + the `mbg` part of `bg`) |
| `treatments` | All treatments |
| An event type | Just that one, e.g. `"Temp Basal"`, `"Site Change"`, `"BG Check"`, `Note` (any capitalisation) |

The [What gets synced](#what-gets-synced) table shows which name covers each kind of data.

**What it won't touch:** anything another app uploaded. Only entries whose `device`, and treatments
and profiles whose `enteredBy`, is `ENTERED_BY` (default `tidepoolsync`) are deleted, so Loop,
xDrip, tconnectsync and the rest stay.

**After a wipe** the local state file is reset, so the next sync uploads that period again. Close
and reopen any Nightscout report pages: they keep showing data they had already loaded.

## Configuration

Settings come from environment variables (Heroku config vars), or from a `.env` file in the
current directory or in `~/.config/tidepoolsync/.env`. `./run.sh --setup` writes the four
required ones for you.

| Setting | Default | Description |
|---|---|---|
| `TIDEPOOL_EMAIL` | *required* | Your Tidepool login |
| `TIDEPOOL_PASSWORD` | *required* | Your Tidepool password |
| `NS_URL` | *required* | Your Nightscout site |
| `NS_TOKEN` | *required* | A Nightscout access token whose subject has the `admin` role (see [Nightscout access token](#nightscout-access-token)). `NS_API_SECRET` is no longer used |
| `TIDEPOOL_USER_ID` | your account | Sync someone else's data that they shared with you |
| `SYNC_FEATURES` | all | Comma-separated subset of `cgm,bg,bolus,carbs,basal,insulin,events,activity,ketones,profile` (see [What gets synced](#what-gets-synced)) |
| `INITIAL_DAYS` | `1` | How much history the first run copies |
| `LOOKBACK_HOURS` | `24` | How far back each run re-checks, for data that reaches Tidepool late |
| `INTERVAL_SECONDS` | `300` | Time between syncs with `--loop` |
| `CHUNK_DAYS` | `7` | Days of data fetched per Tidepool request |
| `STATE_FILE` | `tidepoolsync_state.json` | Where to keep track of what was uploaded |
| `PROFILE_DIA` | `4` | Insulin duration (hours) for profiles, when the pump settings don't include it |
| `PROFILE_CARBS_HR` | `20` | Carb absorption rate for profiles |
| `PROFILE_DELAY` | `20` | Carb absorption delay for profiles |
| `PROFILE_TIMEZONE` | `TZ` | Timezone for profiles, e.g. `America/Denver` |
| `STATUS_STALE_MINUTES` | `60` | The [status page](#status-page-optional) shows "Waiting for pump data" after this many minutes without new data in Tidepool |
| `STATUS_STUCK_MINUTES` | `20` | The status page shows "Sync stuck" when Tidepool's newest data is this many minutes ahead of Nightscout's |
| `ENTERED_BY` | `tidepoolsync` | Name shown as `enteredBy` / `device` in Nightscout |
| `NS_SKIP_TLS_VERIFY` | `false` | Accept a self-signed certificate on your Nightscout site |

## How syncing works

Each run starts from where the previous one ended, minus `LOOKBACK_HOURS` (default 24), so data
that reaches Tidepool late is still picked up. A small state file
(`tidepoolsync_state.json`) records what was recently uploaded, so unchanged records aren't sent
again. Nightscout also matches incoming entries and treatments on their timestamp and type, and
overwrites a match instead of adding a duplicate. That makes overlapping runs and re-running a
backfill safe.

Sometimes a treatment changes after it was uploaded. For example, carbs reach Tidepool a few minutes
before their bolus, so they're first uploaded as a `Carb Correction` and then become part of a
`Meal Bolus`. When that happens within `LOOKBACK_HOURS`, the outdated copy is removed from
Nightscout so nothing is counted twice. For older data, use `--wipe` and re-sync that period.

## Notes

- Your Tidepool account must use an email and password. Accounts that sign in with Google or
  another single sign-on provider can't use `/auth/login`. If yours does, set a password in your
  Tidepool account settings.
- To sync data that someone shared with you, set `TIDEPOOL_USER_ID` to their Tidepool user id.
- Everything uploaded is tagged `enteredBy`/`device` = `tidepoolsync` (set by `ENTERED_BY`), with
  the original record's id in `tidepool_id`. This makes the uploads easy to find or delete.
- Don't sync the same data from another uploader as well (for example tconnectsync, or the pump
  or CGM app's own Nightscout upload). You'll get duplicate treatments.

## Development

```sh
.venv/bin/python -m unittest discover -s tests
```

The tests run on GitHub for every push and pull request (Python 3.11, 3.12 and 3.15), and Dependabot opens
pull requests when dependencies have updates. See [CONTRIBUTING.md](CONTRIBUTING.md) to help out and
[CHANGELOG.md](CHANGELOG.md) for what's changed.

## Security

Please report security problems privately as described in [SECURITY.md](SECURITY.md), not in a
public issue. When you ask for help, never post your passwords, API secrets, Nightscout address or
health data.

## License

[MIT](LICENSE). This project follows a [code of conduct](CODE_OF_CONDUCT.md).
