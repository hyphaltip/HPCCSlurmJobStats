# HPCCSlurmJobStats

A phone-friendly SLURM job/quota snapshot tool. Pulls `squeue`, `sinfo`,
`sacctmgr`, and `sstat` on demand — no daemon, no server — and produces:

1. a compact terminal summary (drop-in replacement for a `squeue -u $USER`
   alias), and
2. a self-contained static HTML page you can publish to any web-served
   directory (e.g. `~/.html` on many HPC clusters), readable on a phone,
   installable as a home-screen PWA.

## Why

`squeue` tells you what's running and pending. It does not tell you *why* a
job is pending, or how close you are to your account's SLURM association
limits (`GrpTRES`). On clusters with per-account CPU/memory caps, most
"queue is busy" situations are actually "one number is maxed out" — this
tool surfaces that number first.

## What it shows

- **Quota headroom** — CPU/memory usage against your SLURM association's
  `GrpTRES` limits, broken out per partition (including partitions that
  share one account-wide pool, so a saturated shared pool doesn't hide
  behind an opaque single line).
- **Totals** — running/pending counts, CPUs, memory requested vs. actually
  used (via `sstat` MaxRSS).
- **Workflows** — jobs rolled up by name prefix (e.g. every
  `nf-RNASEQ_PREPARE_(species)` job collapses into one row), so a 400-job
  queue is still readable on a phone. Tap to expand into individual jobs.
- **Memory by partition** — a bar per partition comparing requested vs.
  actually-used memory, so over- or under-requesting stands out.
- **Near-walltime jobs** — running jobs close to their time limit, flagged
  before they get killed.

## Requirements

- **Python 3.6+**, standard library only — no `pip install` needed. Tested
  against Python 3.9.
- **SLURM** with `squeue --json` and `sinfo --json` support (SLURM ≥ 22.05;
  developed against 24.11). `sacctmgr` and `sstat` are also required (both
  ship with any standard SLURM install).
- No Python packages, no Node, no external services. The only optional
  external dependency is a web server able to serve a static directory
  (Apache `UserDir`/`~/.html`, nginx, GitHub Pages, etc.) if you want the
  web page — the terminal summary works with zero setup.

## Installation

```bash
git clone git@github.com:hyphaltip/HPCCSlurmJobStats.git
cd HPCCSlurmJobStats
python3 bin/jobsnap          # terminal summary, uses $USER automatically
```

Optionally alias it over your existing queue-status alias:

```bash
# ~/.bashrc or ~/.bash_aliases
alias sq='python3 /path/to/HPCCSlurmJobStats/bin/jobsnap'
```

### Publishing the web page

```bash
python3 bin/jobsnap --publish
```

By default this writes to `~/.html/private/JobStatus/` (override with
`--publish-dir`). It writes:

- `data.json` — rewritten on every run (the only thing that changes)
- `index.html`, `manifest.json`, `icon.png` — the static app shell, copied
  once and only overwritten if their content actually changes, so a phone
  browser can cache them
- `.htaccess` — sets `X-Robots-Tag: noindex` and disables directory listing

**Before publishing anywhere web-accessible, read the security note below.**
Job names commonly encode sensitive information (species being sequenced,
project codenames, etc.) — treat the publish directory accordingly.

## Customization

Everything below is either a CLI flag or a small, clearly-marked constant —
nothing about SLURM account names, partitions, or cluster hostnames is
hardcoded; all of that is discovered at runtime from `sacctmgr`/`squeue`/`sinfo`.

| Want to change | Where |
|---|---|
| Publish directory | `--publish-dir /some/other/path` (default `~/.html/private/JobStatus`) |
| Skip the `sstat` memory-usage call (faster, ~0.4s instead of ~2-3s, no "used" numbers) | `--publish --no-mem-usage` |
| Which user's jobs to show | `-u otheruser` (default: current OS user) |
| How many jobs a workflow group can list in detail before truncating | `_SHELL_FILES`/group cap in `jobprogress/publish.py` (`jobs[:25]`) |
| Near-walltime / near-quota alert thresholds (80%/95%) | `_color_for_pct` in `jobprogress/render_term.py`, `pctClass` in `web/index.html` |
| How job names are rolled up into workflow groups | `jobprogress/rollup.py` — currently strips a trailing `_(...)` parenthetical; adjust the regex for your naming convention |
| Page look/theme | `web/index.html` — plain inline CSS, dark-mode aware via `prefers-color-scheme` |
| SLURM bin directory search paths (if `squeue` isn't found from cron) | `_SLURM_BIN_GLOBS` in `jobprogress/collect.py` |
| Terminal colors | ANSI constants at the top of `jobprogress/render_term.py` |

The pending-reason keys treated as "blocked by a quota" (`AssocGrpCpuLimit`,
etc.) are in `quotas.QUOTA_PENDING_REASONS` — extend that set if your site
uses other GrpTRES-family reasons (e.g. `AssocGrpGRES` for GPU caps you want
tracked the same way).

## Setting up the cron job

The web page is only as fresh as its last `--publish` run. A cron job is the
simplest way to keep it current without running anything persistently.

**Run it on a login/head node, not a compute node.** SLURM compute nodes
typically block user `crontab` via PAM (you'll get "not allowed to access
crontab"), and a cron entry installed on one only fires while that specific
node happens to be up — compute nodes are ephemeral. Log into your cluster's
actual login node (check `$SLURM_SUBMIT_HOST` from inside a job, or ask your
site admin) and run `crontab -e` there.

**Cron runs with a bare environment.** No `.bashrc`, no `/etc/profile.d`, so
`PATH` is often just `/usr/bin:/bin` — `squeue`/`sinfo`/`sacctmgr` won't be
found even though they work fine in your interactive shell. `jobsnap`
already works around this (`collect._ensure_slurm_on_path` globs for SLURM's
bin directory and prepends it to `PATH` itself), but you still need to
invoke Python with a full, non-`PATH`-dependent path:

```bash
which python3    # find the interpreter your interactive shell uses
```

Example crontab entry (hourly):

```cron
0 * * * * /usr/bin/python3 /path/to/HPCCSlurmJobStats/bin/jobsnap --publish --quiet >> /path/to/HPCCSlurmJobStats/cron.log 2>&1
```

- `--quiet` suppresses the terminal summary (cron already discards stdout
  unless redirected, but this also skips the ANSI-stripping work).
- The `>> ... 2>&1` redirect matters: cron silently discards output
  otherwise, so if something ever breaks (e.g. a SLURM upgrade changes the
  `--json` schema) you'll have somewhere to look instead of a page that
  quietly stops updating.
- Every run costs roughly 0.4s (without `--no-mem-usage` the `sstat` memory
  lookup adds another 1-3s depending on how many jobs are running) — at an
  hourly cadence this is negligible load on the SLURM controller.

Verify it's installed with `crontab -l`, and check `cron.log` is empty (or
at least error-free) after the first couple of scheduled runs.

## Security note on publishing

The web page discloses your job names, which frequently encode sensitive
information — organism/species being processed, project codenames, timing
of work. Before running `--publish` anywhere web-reachable:

- Use an unguessable, non-listable directory (the default,
  `~/.html/private/JobStatus`, is created `chmod 711` — traversable only if
  you know the exact name, not listable).
- The bundled `.htaccess` sets `X-Robots-Tag: noindex, nofollow` and
  `Options -Indexes` to keep it out of search engines and prevent directory
  listing, assuming your web server honors `.htaccess` (`AllowOverride`).
- For anything more sensitive, put HTTP Basic Auth in front of the
  directory (requires `AllowOverride AuthConfig` — check with your site
  admin) rather than relying on obscurity alone.

## Repository layout

```
bin/jobsnap                 # CLI entry point
jobprogress/
  collect.py                 # squeue/sinfo/sacctmgr/sstat wrappers (--json / -P only)
  quotas.py                  # GrpTRES limit parsing + job-to-quota matching
  rollup.py                  # groups jobs by name prefix
  publish.py                 # builds the data.json snapshot, writes the site
  render_term.py              # ANSI terminal summary
web/
  index.html                  # the whole app: inline CSS + JS, no dependencies
  manifest.json                # PWA manifest (installable, home-screen icon)
tests/
  test_quotas.py               # regression tests for the quota-matching logic
  fixtures/                    # captured (and anonymized) squeue/sinfo/sacctmgr output
```

## Testing

```bash
python3 tests/test_quotas.py
```

The fixtures in `tests/fixtures/` are a real captured queue snapshot with
all job names, usernames, emails, and filesystem paths replaced by synthetic
placeholders — kept specifically because it exercises a genuinely tricky
case: an account-wide CPU pool shared by several partitions, where one
partition (`stajichlab` account/partition combo) had no limit at all and an
earlier version of the matching logic let its usage leak into the shared
pool's total.

## Roadmap

Implemented so far: a collector + terminal summary, and a static page + PWA
manifest for publishing to a phone-reachable directory. Not yet implemented:
a 24h job-history/throughput sparkline, and optional push notifications
(e.g. via [ntfy.sh](https://ntfy.sh)) when quota headroom or walltime
crosses a threshold.
