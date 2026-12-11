"""adsb.lol daily releases on GitHub: find a day's archive and stream its trace files without storing it.

Each day is published as a tar of readsb's globe_history folder, split into parts (.tar.aa, .tar.ab, …), in
github.com/adsblol/globe_history_YYYY, usually about three hours after the UTC day ends. YYYY is the year of
publication, not of the data: 31 December is only in the next year's repo (and the last few days of December in
both), so late-December days fall back to it. Ported from plane-view's
sources/archive.py: download links are probed directly (no GitHub API, which allows 60 requests an hour), and
staging is used only when clearly bigger than prod (prod was down that day).
"""
from __future__ import annotations

import subprocess
import tarfile
import time
from datetime import date, timedelta
from typing import Callable, Iterator

UA = "flightpatterns"
PARTS = ("aa", "ab", "ac", "ad", "ae", "af")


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


def release(day: date, probe: Callable[[str], int] = probe) -> tuple[str, list[str], int] | None:
    """(tag, part URLs in order, total bytes) for a day, or None if nothing is published."""
    years = [day.year] + ([day.year + 1] if day.month == 12 and day.day >= 20 else [])
    for year in years:
        found = _release_in(day, year, probe)
        if found is not None:
            return found
    return None


def _release_in(day: date, year: int, probe: Callable[[str], int]) -> tuple[str, list[str], int] | None:
    best = None
    for kind in ("prod", "staging"):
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
        if urls and (best is None or size > best[2] * 1.15):
            best = (tag, urls, size)
    return best


def newest_published(today: date, probe: Callable[[str], int] = probe, back: int = 7) -> date | None:
    """The most recent day with a release, looking back from yesterday."""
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
