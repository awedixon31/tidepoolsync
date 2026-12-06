# tidepoolsync

Sync CGM readings, insulin, carbs and pump data from Tidepool to Nightscout. Unofficial bridge that pulls from the Tidepool API and uploads to your Nightscout site. Not affiliated with Tidepool or Nightscout.

Written in Python (3.9+). The only dependency is `requests`. Based on ideas from
[TidepoolToNightScoutSync](https://github.com/skalahonza/TidepoolToNightScoutSync) and
[tconnectsync](https://github.com/jwoglom/tconnectsync).

## What gets synced

| Tidepool data | Nightscout |
|---|---|
| `cbg` (CGM) | `entries` of type `sgv`, with `direction` and `delta` (from the device's trend if present, otherwise calculated) |
| `smbg` (fingersticks) | `entries` of type `mbg`, plus a `BG Check` treatment |
| `bolus` + `wizard` | `Meal Bolus` (with carbs and BG from the bolus calculator), `Correction Bolus`, or `Combo Bolus` for extended/dual-wave boluses. Automated boluses are flagged `automatic`, interrupted boluses are noted |
| `wizard` with no bolus | `Carb Correction` |
| `food` | `Carb Correction` (with fat, protein and absorption time if present) |
| `basal` | `Temp Basal` for every scheduled, temp, automated and suspended segment |
| `insulin` (pens, injections) | `Correction Bolus` |
| `deviceEvent` | `reservoirChange` → `Insulin Change`, cannula prime → `Site Change`, suspend/resume → `Suspend Pump` / `Resume Pump`, `pumpSettingsOverride` (exercise, sleep, presets) → `Temporary Override`, calibration → `BG Check`, alarms → `Note` |
| `physicalActivity` | `Exercise` |
| `bloodKetone` | `Note` |
| `pumpSettings` | Nightscout profile (all basal schedules, carb ratios, ISF, targets, DIA). A new profile is only created when the settings actually change |

Glucose is converted from Tidepool's mmol/L to mg/dL. Profiles use your Nightscout site's display units.

## Deploy to Heroku

[![Deploy to Heroku](https://www.herokucdn.com/deploy/button.svg)](https://www.heroku.com/deploy?template=https://github.com/awedixon31/tidepoolsync)

1. Click the button (the GitHub repository must be public). Fill in your Tidepool email and
   password, your Nightscout URL and your Nightscout `API_SECRET`.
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
  NS_URL=https://your-nightscout.herokuapp.com NS_API_SECRET='...'
git push heroku main
heroku ps:scale worker=1
heroku logs --tail
```

Heroku wipes the dyno's disk on every restart (at least once a day). When there's no local state
file, tidepoolsync finds the newest record it uploaded to Nightscout and carries on from there,
so restarts don't lose or duplicate data. A backfill interrupted by a restart resumes the same
way. The app uses a `basic` dyno by default; on an Eco plan you can switch it with
`heroku ps:type worker=eco`.

## Run it on your own computer

You need Python 3.9 or newer.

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

If a sync put something in Nightscout you don't want, wipe it and sync again:

```sh
./run.sh --wipe --dry-run                                # show what would be deleted
./run.sh --wipe                                          # delete everything tidepoolsync uploaded
./run.sh --wipe --since 2026-02-20 --until 2026-02-23    # only that period (UTC)
./run.sh --wipe bg                                       # only fingersticks / BG Checks
./run.sh --wipe "basal, Site Change" --since 2026-02-20  # several kinds, from a date
heroku run --app your-app-name -- python -m tidepoolsync --wipe --yes
```

`WHAT` is a comma separated list of any of these (put it in quotes if it has spaces):

| Name | Deletes |
|---|---|
| `all` (default) | Everything below, plus profiles |
| `cgm` | CGM readings (`sgv` entries) |
| `bg` | Fingersticks: `mbg` entries and `BG Check` treatments |
| `bolus` | `Meal Bolus`, `Correction Bolus` (includes pen injections), `Combo Bolus` |
| `carbs` | `Carb Correction` |
| `basal` | `Temp Basal` |
| `overrides` | `Temporary Override` |
| `events` | `Insulin Change`, `Site Change`, `Suspend Pump`, `Resume Pump`, `Note` (alarms, ketones, tubing primes) |
| `exercise` | `Exercise` |
| `profiles` | Profiles created from your pump settings |
| `entries` / `treatments` | All entries / all treatments |
| any event type | That exact Nightscout event type, e.g. `Temp Basal` or `Site Change` (any capitalisation) |

Only records tidepoolsync created are touched: entries whose `device`, and treatments and profiles
whose `enteredBy`, is `ENTERED_BY` (default `tidepoolsync`). Data from Loop, xDrip, tconnectsync
or anything else stays. The local state file is reset, so the next sync uploads that period again.
Nightscout's report pages keep data they've already loaded, so reload them afterwards.

## Configuration

Settings come from environment variables (Heroku config vars), or from a `.env` file in the
current directory or in `~/.config/tidepoolsync/.env`. `./run.sh --setup` writes the four
required ones for you.

| Setting | Default | Description |
|---|---|---|
| `TIDEPOOL_EMAIL` | *required* | Your Tidepool login |
| `TIDEPOOL_PASSWORD` | *required* | Your Tidepool password |
| `NS_URL` | *required* | Your Nightscout site |
| `NS_API_SECRET` | | Your Nightscout `API_SECRET` (`API_SECRET` works too). Needed unless you set `NS_TOKEN` |
| `NS_TOKEN` | | Instead of the secret, a Nightscout access token whose subject has the `admin` role |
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
| `ENTERED_BY` | `tidepoolsync` | Name shown as `enteredBy` / `device` in Nightscout |
| `NS_SKIP_TLS_VERIFY` | `false` | Accept a self-signed certificate on your Nightscout site |

## How syncing works

Each run starts from where the previous one ended, minus `LOOKBACK_HOURS` (default 24), so data
that reaches Tidepool late is still picked up. A small state file
(`tidepoolsync_state.json`) records what was recently uploaded, so unchanged records aren't sent
again. Nightscout also matches incoming entries and treatments on their timestamp and type, and
overwrites a match instead of adding a duplicate. That makes overlapping runs and re-running a
backfill safe.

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
