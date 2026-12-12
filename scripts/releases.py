"""adsb.lol daily releases on GitHub: find a day's archive and stream its trace files without storing it.

Each day is published as a tar of readsb's globe_history folder, split into parts (.tar.aa, .tar.ab, …), in
github.com/adsblol/globe_history_YYYY, usually about three hours after the UTC day ends. YYYY is the year of
publication, not of the data: 31 December is only in the next year's repo (and the last few days of December in
both), so late-December days fall back to it. Ported from plane-view's
sources/archive.py: download links are probed directly (no GitHub API, which allows 60 requests an hour), and
staging is used only when clearly bigger than prod (prod was down that day).

A release under MIN_SHARE of the usual prod size (the median of the week before, typical_size) counts as not
published, prod or staging: on 2026-12-12 staging copies of three days appeared at 0.3-1.1 GB beside ~3.6 GB
prods, and an export from one would publish a thin day for good. report() and scripts/release_sizes.py show it.
"""
from __future__ import annotations

import statistics
import subprocess
import sys
import tarfile
import time
from datetime import date, timedelta
from typing import Callable, Iterator

UA = "flightpatterns"
PARTS = ("aa", "ab", "ac", "ad", "ae", "af")
MIN_SHARE = 0.6   # a release under this share of the usual prod size is treated as cut short
HISTORY = 7       # days before, whose prod sizes make the usual size


def probe(url: str) -> int:
    """Size in bytes of a download (HEAD, following redirects); 0 if it does not exist."""
    code = "000"
    for attempt in range(3):
        r = subprocess.run(["curl", "-sS", "-I", "-L", "-A", UA, "--max-time", "30", "-o", "/dev/null",
                            "-w", "%{http_code} %header{content-length}", url], capture_output=True, text=True)
        try:
            code, size = r.stdout.split()[:2]
        except ValueError:
            code, size = (r.stdout.split() or ["000"])[0], "0"
        if code == "200":
            return int(size or 0)
        if code == "404":
            return 0
        time.sleep(3 * (attempt + 1))  # no answer, 429 or 5xx: not the same as "does not exist"
    raise ConnectionError(f"GitHub did not answer for {url.rsplit('/', 1)[-1]} (HTTP {code})")


def _memo(probe: Callable[[str], int]) -> Callable[[str], int]:
    """probe, remembering answers for one lookup (the size check probes the week before too)."""
    seen: dict[str, int] = {}

    def cached(url: str) -> int:
        if url not in seen:
            seen[url] = probe(url)
        return seen[url]
    cached.memo = True  # type: ignore[attr-defined]
    return cached


def _years(day: date) -> list[int]:
    return [day.year] + ([day.year + 1] if day.month == 12 and day.day >= 20 else [])


def _kind(day: date, year: int, kind: str, probe: Callable[[str], int]) -> tuple[str, list[str], int] | None:
    """(tag, part URLs, total bytes) of one kind of release in one year's repo, or None."""
    tag = f"v{day:%Y.%m.%d}-planes-readsb-{kind}-0"
    base = f"https://github.com/adsblol/globe_history_{year}/releases/download/{tag}/{tag}.tar"
    urls, size = [], 0
    for suffix in PARTS:
        n = probe(f"{base}.{suffix}")
        if not n:
            break
        urls.append(f"{base}.{suffix}")
        size += n
    if not urls:
        n = probe(base)
        if n:
            urls, size = [base], n
    return (tag, urls, size) if urls else None


def _found(day: date, kind: str, probe: Callable[[str], int]) -> tuple[str, list[str], int] | None:
    for year in _years(day):
        found = _kind(day, year, kind, probe)
        if found is not None:
            return found
    return None


def _choose(day: date, probe: Callable[[str], int]) -> tuple[str, list[str], int] | None:
    """Prod, or staging when clearly bigger (prod was down that day); the first year's repo that has either."""
    for year in _years(day):
        best = None
        for kind in ("prod", "staging"):
            found = _kind(day, year, kind, probe)
            if found and (best is None or found[2] > best[2] * 1.15):
                best = found
        if best is not None:
            return best
    return None


def typical_size(day: date, probe: Callable[[str], int] = probe, back: int = HISTORY) -> int | None:
    """Median prod size of the `back` days before day; None with fewer than three of them published."""
    probe = probe if getattr(probe, "memo", False) else _memo(probe)
    sizes = [f[2] for k in range(1, back + 1) if (f := _found(day - timedelta(days=k), "prod", probe))]
    return int(statistics.median(sizes)) if len(sizes) >= 3 else None


def release(day: date, probe: Callable[[str], int] = probe,
            allow_small: bool = False) -> tuple[str, list[str], int] | None:
    """(tag, part URLs in order, total bytes) for a day, or None if nothing is published, or (unless
    allow_small) what is published is under MIN_SHARE of the usual prod size: most likely cut short."""
    probe = probe if getattr(probe, "memo", False) else _memo(probe)
    found = _choose(day, probe)
    if found is None or allow_small:
        return found
    usual = typical_size(day, probe)
    if usual is not None and found[2] < MIN_SHARE * usual:
        kind = "staging" if "-staging-" in found[0] else "prod"
        print(f"{day}: {kind} is {found[2] / 1e9:.2f} GB, under {MIN_SHARE:.0%} of the usual "
              f"{usual / 1e9:.2f} GB; treating it as not published (scripts/release_sizes.py)",
              file=sys.stderr, flush=True)
        return None
    return found


def report(day: date, probe: Callable[[str], int] = probe) -> dict:
    """Both kinds' sizes for a day, the usual size, what release() would choose, and whether it refuses."""
    probe = probe if getattr(probe, "memo", False) else _memo(probe)
    prod, staging = _found(day, "prod", probe), _found(day, "staging", probe)
    chosen = _choose(day, probe)
    usual = typical_size(day, probe)
    refused = chosen is not None and usual is not None and chosen[2] < MIN_SHARE * usual
    return {"day": day, "prod": prod[2] if prod else 0, "prod_parts": len(prod[1]) if prod else 0,
            "staging": staging[2] if staging else 0, "staging_parts": len(staging[1]) if staging else 0,
            "typical": usual, "chosen": None if chosen is None or refused else chosen[0],
            "size": chosen[2] if chosen else 0, "refused": refused}


def newest_published(today: date, probe: Callable[[str], int] = probe, back: int = 7) -> date | None:
    """The most recent day with a release (of a believable size), looking back from yesterday."""
    probe = probe if getattr(probe, "memo", False) else _memo(probe)
    for k in range(1, back + 1):
        d = today - timedelta(days=k)
        if release(d, probe) is not None:
            return d
    return None


def parse_days(spec: str) -> list[date]:
    """'2026-11-16' or an inclusive range '2026-11-16..2026-11-20'."""
    a, _, b = spec.partition("..")
    d0 = date.fromisoformat(a)
    d1 = date.fromisoformat(b) if b else d0
    if d1 < d0:
        raise ValueError(f"range runs backwards: {spec}")
    return [d0 + timedelta(days=k) for k in range((d1 - d0).days + 1)]


class _Counted:
    """A read-only stream that counts the bytes read through it."""

    def __init__(self, raw):
        self.raw, self.n = raw, 0

    def read(self, size=-1):
        b = self.raw.read(size)
        self.n += len(b)
        return b

    def drain(self) -> None:
        while self.read(1 << 20):
            pass


def stream_traces(urls: list[str], expected_size: int | None = None) -> Iterator[tuple[str, bytes]]:
    """Yield (member name, raw bytes) for every traces/…/trace_full_* file in the concatenated parts.
    Raises RuntimeError if the download fails or the archive is cut short. With expected_size (the release's total
    bytes), also checks every byte arrived: when one part fails mid-way and the next succeeds, tarfile sees a clean
    end and curl reports only the last URL's status."""
    proc = subprocess.Popen(["curl", "-sSfL", "--fail-early", "-A", UA, *urls], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=8 << 20)
    counted = _Counted(proc.stdout)
    try:
        try:
            with tarfile.open(fileobj=counted, mode="r|") as tar:
                for m in tar:
                    if not m.isfile() or "/traces/" not in "/" + m.name or "trace_full" not in m.name:
                        continue
                    f = tar.extractfile(m)
                    data = f.read() if f else b""
                    if len(data) != m.size:
                        raise RuntimeError(f"{m.name}: archive cut short")
                    yield m.name, data
            counted.drain()  # tar stops reading at its end marker; count the padding after it too
        except (tarfile.TarError, EOFError, OSError) as e:
            raise RuntimeError(f"archive stream failed: {e}") from e
        rc = proc.wait()
        if rc != 0:
            err = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
            raise RuntimeError(f"download failed (curl exit {rc}): {err}")
        if expected_size is not None and counted.n != expected_size:
            raise RuntimeError(f"received {counted.n:,} bytes of {expected_size:,}: archive incomplete")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
