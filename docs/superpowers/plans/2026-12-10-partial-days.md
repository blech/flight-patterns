# Partial Days Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish each local day as soon as adsb.lol releases its UTC file, up to 00:00Z (a *partial* day), and re-publish it whole when the next UTC file lands, so the site runs ~5 h behind instead of ~1½ days.

**Architecture:** `export_web.py --partial` cuts the local-day window at the UTC midnight after its start and marks `meta.partial`, with `meta.full_end` the day's real end. Every export names its chunk and flights files by content hash, so a re-exported day never mixes with cached files. `index.json` gains a `partial` list. `update_web.py` plans two kinds of work per region: complete the days whose next UTC file is out, and export the newest UTC day partially. `deploy_web.py` replaces a re-exported day's folder whole and allows short partial days. The player fetches `meta.json` past the cache, draws the missing hours on the slider and notes "to HH:MM" on the day button.

**Tech Stack:** Python 3.11 stdlib + numpy/pandas (`uv run`), pytest via `tests/run.sh`, plain JS/CSS in `web/`.

**Spec:** this plan's Design section (agreed in conversation on 2026-12-10). There's no separate spec document.

## Design

- A run that finds UTC file D exports local day D **partial** (03:00 local D → 00:00Z D+1: 16 h US, 21 h Europe in winter) and **completes** local day D−1 (needs D, already the rule). Names stay `<date>-<region>`; no back-fill. If the next UTC file is already out, a partial day is never published (a back-fill of old days is always complete).
- `meta.json`: `partial: true` and `full_end` (the whole day's end, UTC seconds) on a partial day; `end` is where the data stops. Complete days have neither key (old exports unchanged).
- File names: `chunk-NN-<h>.bin.gz` and `flights-<h>.json`, where `<h>` is the first 10 hex characters of the SHA-1 of the file's bytes. gzip is written with `mtime=0`, so an unchanged chunk keeps its name and Netlify doesn't upload it again. The player and `pull_web.py` already read file names from `meta.json`; old exports with `chunk-NN.bin.gz` stay valid.
- `index.json`: `{"datasets": [...all names...], "partial": [...names whose meta.partial...]}`, written by `export_web.update_index`, `pull_web.write_index` and `deploy_web.build`, from one helper.
- Caching: the player fetches `meta.json` and `index.json` with `{cache: "no-cache"}`; `web/_headers` adds `/data/*/meta.json` no-cache as well. Hashed files keep the one-day `max-age`.
- Deploy: a day with a local `meta.json` replaces all of that day's live files (no stale hashed chunks left behind). A local partial day whose name the live index lists as complete is dropped with a warning (never downgrade). `check_complete`: complete days need 23–25 chunks, partial days 1–25.
- Player: the slider's `max` is `full_end − start`; the time can't go past `end − start` (input clamped, playback already stops at `end`); the track shows played / available / missing in three shades (`--p`, `--a`). The day button reads e.g. `Tue, 8 Dec 2026 · to 19:00` (ISO: `2026-12-08 · to 00:00Z`) and its title says the rest is published after adsb.lol's next release. Default day stays the newest (partial or not).
- Not changed: the converter, flights.py, the holding-pattern analysis, the renderers, the workflow schedule.

## Global Constraints

- A partial day's window: `[start, min(full_end, UTC midnight after start))`, where `start, full_end = local_day_window(day, day_start, tz)`.
- Hash: `hashlib.sha1(data).hexdigest()[:10]`; gzip `gzip.compress(body, 6, mtime=0)`.
- The day button's partial note: `" · to "` + the end time in the clock's format without the date (`hour: "numeric", minute: "2-digit"`, region tz), or `HH:MMZ` in ISO mode.
- Nothing published may lose days: existing `check_kept` stays.
- CLAUDE.md, the `update_web.py` docstring and `web/about/index.html` describe the new behaviour.

## Review Focus

1. A laptop with an old partial export in `web/data` deploying after the Action has completed that day: the live complete day must survive (Task 3 test `test_build_never_replaces_a_complete_day_with_a_partial_one`).
2. A re-exported day leaves no old hashed chunk on the site, and the deploy's chunk count matches meta (Task 3 test `test_merge_replaces_a_reexported_day_whole`).
3. A back-fill (`--days`) ending at the newest UTC day: the newest is exported partial, earlier ones complete (Task 2 test `test_plan_live_backfill_makes_the_newest_day_partial`).
4. Playing or dragging into the missing hours: time stops at the data's end, never past it (Task 4, checked in the browser).
5. `pull_web.py` on a laptop that pulled a day while it was partial: it pulls it again once it's complete, without leaving old files (Task 3 test `test_missing_days_include_local_partial_days`).

---

### Task 1: Export partial days with hashed file names

**Files:**
- Modify: `scripts/livesite.py` (index helpers, stdlib only)
- Modify: `scripts/export_web.py` (`--partial`, hashed names, `update_index`)
- Test: `tests/test_export_web.py`

**Interfaces:**
- Produces: `livesite.index_doc(root: Path) -> dict` → `{"datasets": [names with meta.json], "partial": [those whose meta has partial]}`, both sorted; `livesite.live_listing(base=SITE_URL) -> tuple[list[str], set[str]]` (names, partial names; `([], set())` on 404; old list-shaped index has no partial); `live_index` unchanged (wraps `live_listing`). `export_web.partial_end(start: float, end: float) -> float` (UTC midnight after `start`, capped at `end`). `export_web.update_index(root)` writes `index_doc(root)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_partial_end_is_the_utc_midnight_after_the_start():
    from export_web import partial_end
    from flightgeo import local_day_window
    from zoneinfo import ZoneInfo
    s, e = local_day_window("2026-12-08", "03:00", ZoneInfo("America/New_York"))   # 08:00Z → 08:00Z
    assert partial_end(s, e) - s == 16 * 3600
    s, e = local_day_window("2026-12-08", "03:00", ZoneInfo("Europe/London"))      # 03:00Z → 03:00Z
    assert partial_end(s, e) - s == 21 * 3600

def test_export_partial_day(tmp_path):
    # rows 2026-11-13 09:00Z .. 2026-11-14 02:00Z; --day 2026-11-13 --partial (US): data stops at 00:00Z
    meta = ...
    assert meta["partial"] is True and meta["end"] == 1794614400.0 and meta["full_end"] == meta["start"] + 86400
    assert all(c["t0"] < meta["end"] for c in meta["chunks"])
    assert json.loads((tmp_path / "web" / "index.json").read_text())["partial"] == ["2026-11-13-us"]

def test_export_names_files_by_content(tmp_path):
    # export_end_to_end run twice into two folders: same file names; names match chunk-NN-<10 hex>.bin.gz
```

Update `test_export_end_to_end`: chunk names match `r"chunk-0[123]-[0-9a-f]{10}\.bin\.gz"`, read `meta["flights"]` for the flights file, and no `partial` key.

- [ ] **Step 2: Run `tests/run.sh tests/test_export_web.py` and check that the new tests fail**
- [ ] **Step 3: Implement.** `--partial` (with `--day` only, else `ap.error`) sets `end = partial_end(start, end)` and adds `partial`/`full_end` to meta. Remove old `chunk-*.bin.gz` and `flights*.json` before writing. `meta.sources` stays as given.
- [ ] **Step 4: Run the suite (`tests/run.sh`) and check that it passes**
- [ ] **Step 5: Commit** "Export: partial days and content-named files"

### Task 2: Plan partial and completing exports

**Files:**
- Modify: `scripts/update_web.py`
- Test: `tests/test_update_web.py`

**Interfaces:**
- Consumes: `livesite.live_listing`, `export_web.py --partial`.
- Produces: `to_export(converted: set[date], complete: set[date], partial: set[date]) -> list[tuple[date, bool]]` (day, partial?), where a day is due complete if D+1 is converted and D isn't complete, and due partial if D is the newest converted day, D+1 isn't converted and D isn't published at all; `plan_live(published, partial, newest_utc, regions, days, max_days, force) -> dict[str, list[tuple[date, bool]]]`, with the same rule over `newest_utc` (and with `days`: the range, skipping complete days, or partial days that would stay partial, unless `force`); `batches(days: list[tuple[date, bool]], converted, size)` unchanged in shape, carrying the tuples; `export_batch` passes `--partial` and only folder D for a partial day; `exported_days(folder, region) -> tuple[set[date], set[date]]` (complete, partial), read from each `meta.json`.

- [ ] **Step 1: Write the failing tests** (rewrite the `to_export`/`plan_live` tests for tuples):

```python
def test_to_export_completes_partial_days_and_starts_the_newest():
    converted = days("2026-11-12", "2026-11-30")
    assert to_export(converted, days("2026-11-12", "2026-11-28"), {date(2026, 11, 29)}) == \
        [(date(2026, 11, 29), False), (date(2026, 11, 30), True)]

def test_to_export_leaves_a_partial_day_alone_until_the_next_utc_day():
    assert to_export(days("2026-11-12", "2026-11-30"), days("2026-11-12", "2026-11-29"), {date(2026, 11, 30)}) == []

def test_plan_live_nightly():   # 12-08 partial published, 12-09 out: complete 12-08, start 12-09
    p = plan_live({"us": days("2026-11-12", "2026-12-08")}, {"us": {date(2026, 12, 8)}}, date(2026, 12, 9), ["us"], None, 14, False)
    assert p == {"us": [(date(2026, 12, 8), False), (date(2026, 12, 9), True)]}

def test_plan_live_backfill_makes_the_newest_day_partial():
    p = plan_live({}, {}, date(2026, 12, 9), ["us"], (date(2026, 12, 7), date(2026, 12, 9)), 14, False)
    assert p["us"] == [(date(2026, 12, 7), False), (date(2026, 12, 8), False), (date(2026, 12, 9), True)]

def test_export_batch_partial_day_reads_one_folder(monkeypatch):
    # export_web command for (12-09, True): folders == ["parquet/2026-12-09-us"], "--partial" in cmd
```

Keep the retry, lookback, cap, skip-region and prune tests, adjusted to tuples.

- [ ] **Step 2: Run `tests/run.sh tests/test_update_web.py` and check that the new tests fail**
- [ ] **Step 3: Implement.** In `live_run`, `needed` is D−1..D+1 clipped to `newest`. Laptop messages: "nothing to export". Docstring step 2 describes partial days.
- [ ] **Step 4: Run `tests/run.sh` and check that it passes**
- [ ] **Step 5: Commit** "update_web: publish the newest day partial, complete it next run"

### Task 3: Deploy and pull partial days safely

**Files:**
- Modify: `scripts/deploy_web.py`, `scripts/pull_web.py`, `web/_headers`
- Test: `tests/test_deploy_web.py`, `tests/test_pull_web.py`

**Interfaces:**
- Consumes: `livesite.live_listing`, `livesite.index_doc` shape.
- Produces: `merge(local, live, remove)`, where a day with `/data/<d>/meta.json` in `local` drops every live `/data/<d>/` file; `check_complete(files, names, partial: set[str])`; `build(web, live, live_names, live_partial: set[str], remove) -> (files, blobs, names)`, which reads local `meta.json` for partial flags, drops local partial days the live index lists as complete (warning on stderr), and writes `index.json` as `{"datasets", "partial"}`; `pull_web.missing_days(names, data)` also returns days whose local meta is partial, and `pull_day` clears the day's old chunk/flights files first.

- [ ] **Step 1: Write the failing tests**

```python
def test_merge_replaces_a_reexported_day_whole():
    live = {"/data/d1-us/meta.json": "m", "/data/d1-us/chunk-00-aaaa.bin.gz": "a", "/data/d2-us/meta.json": "n"}
    local = {"/data/d1-us/meta.json": "m2", "/data/d1-us/chunk-00-bbbb.bin.gz": "b"}
    assert merge(local, live, set()) == {**local, "/data/d2-us/meta.json": "n"}

def test_check_complete_allows_short_partial_days():
    files = {"/data/p-us/chunk-00-ab.bin.gz": "1"}
    check_complete(files, ["p-us"], {"p-us"})
    with pytest.raises(SystemExit, match="p-us"):
        check_complete(files, ["p-us"], set())

def test_build_never_replaces_a_complete_day_with_a_partial_one(tmp_path, capsys):
    # local web/data/d-us has partial meta + 1 chunk; live has d-us complete with 24 chunks
    files, blobs, names = build(web, live, ["d-us"], set(), set())
    assert files["/data/d-us/meta.json"] == live["/data/d-us/meta.json"] and "partial" in capsys.readouterr().err

def test_build_index_lists_partial_days(tmp_path):
    # local partial day p-us (new), live complete c-us: index == {"datasets": ["c-us", "p-us"], "partial": ["p-us"]}

def test_missing_days_include_local_partial_days(tmp_path):
    # data/a-us partial meta, data/b-us complete meta: missing_days(["a-us","b-us","c-us"], data) == ["a-us","c-us"]
```

- [ ] **Step 2: Run `tests/run.sh tests/test_deploy_web.py tests/test_pull_web.py` and check that the new tests fail**
- [ ] **Step 3: Implement.** In `_headers`, add `/data/*/meta.json` with `Cache-Control: no-cache`. The chunk regex in `check_complete` becomes `chunk-\d+(-[0-9a-f]+)?\.bin\.gz`. `main` uses `live_listing`. `pull_web.write_index` uses `livesite.index_doc`.
- [ ] **Step 4: Run `tests/run.sh` and check that it passes**
- [ ] **Step 5: Commit** "Deploy and pull: partial days, whole-day replacement"

### Task 4: Player shows the missing hours

**Files:**
- Modify: `web/app.js`, `web/style.css`, `web/about/index.html`

**Interfaces:**
- Consumes: `meta.partial`, `meta.full_end`, `meta.end`.

- [ ] **Step 1: Fetch past the cache.** Give `fetchJSON(url, opts)` an options argument; `meta.json` and `index.json` pass `{cache: "no-cache"}`.
- [ ] **Step 2: Slider.**
  - In `setCurrent`, `max` is `(meta.full_end ?? meta.end) − meta.start`.
  - Set `--a` (the available fraction) next to `--p` in `overlays`.
  - The `input` handler clamps `state.T` to `meta.end − meta.start` and writes the value back.
  - In CSS, the WebKit track gradient goes played `--p`, available to `--a` (`#4a4a52`), missing beyond (`#2a2a30`). Firefox: the `-moz-range-track` background shows the same `--a` split.
- [ ] **Step 3: Label.** `showDay` appends `partialNote(meta)` to `#date` when the loaded current day is partial. The button's `title` reads "Day (local time, from 03:00); the rest of this day appears after adsb.lol's next daily release". `setCurrent` calls `showDay` after the meta is in, so it already has it. In ISO mode the note is `· to 00:00Z`.
- [ ] **Step 4: About page.** Add a sentence after the 3am sentence: "The newest day stops at midnight UTC (7pm Eastern) until adsb.lol publishes the next day's data, usually a few hours later."
- [ ] **Step 5: Check in the browser.**
  - Export a partial US day locally (`export_web.py parquet/2026-11-13-us --day 2026-11-13 --partial ...`) and serve it with `python3 web/serve.py`.
  - The slider shows the dark stretch, dragging stops at 19:00, playback stops there, and the label reads "· to 7:00 PM" (or "to 19:00Z"/"00:00Z" in ISO).
  - A complete day looks as before.
- [ ] **Step 6: Commit** "Player: partial days on the slider and day button"

### Task 5: Docs

**Files:**
- Modify: `CLAUDE.md` (Browser player: export, updating, deploy, page bullets), `scripts/update_web.py` docstring (if not done in Task 2), `scripts/deploy_web.py` docstring

- [ ] **Step 1: Describe partial days, hashed names, the `partial` index list, whole-day replacement and the slider in the existing bullets** (same style; no new section).
- [ ] **Step 2: Run `tests/run.sh` and check that the full suite passes**
- [ ] **Step 3: Commit** "Docs: partial days"
