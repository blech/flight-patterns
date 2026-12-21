# Continuations: only for scheduled operators

Findings from 2026-12-20, nothing built yet. For an agent working on `flights.py` continuations and on making
diversions available to the GitHub Action, which needs the same history (see the last section).

## The problem

The player's card shows "Continued from" / "Continues to" links (`continues` in the flights file, from
`flights.py`'s `next_flight`/`prev_flight`, see `continuations()`). The rule: same aircraft, same callsign, the next
flight leaves within 12 h from the airport this one landed at, and doesn't go back to where the chain began.

Business-jet operators keep one callsign per aircraft (NetJets' EJA149 is N149QS), so their charter hops chain up.
For example, EJA149 on 2026-12-19 flew PBI-TEB, then TEB-RDU, then RDU-BED, all linked, though nothing continued.
Example: `/us/2026-12-19?colour=capacity&airline=EJA&others=hide&flight=EJA149`.

Cross-region links ("Earlier in US", "Later in Japan"; `link_flights.py`, e.g. VIR19Z) are a separate mechanism:
neither facing end at an airport. Nothing here should change them.

## What was measured

All US flights tables in `analysis/` (7 November to 19 December, 3.8M flights, deduplicated on `icao, t0`).
Continuations from `flights-us-2026-12-14-to-2026-12-19.parquet`: 58,466 in all categories, 7,138 in airliner
categories A3-A5 (the ones the player shows), about 1,190 a day.

- **Callsign seen on other days: useless.** 98% of NetJets' continuations pass, because the callsign follows the
  aircraft.
- **Callsign plus route seen on other days, per continuation:** keeps 59% of airliner continuations and 0% of
  NetJets', but only 74% of likely diversions, because a diversion is by nature a route the callsign doesn't usually
  fly.
- **Per operator (recommended).** Score = the share of the operator's flights (both ends known, 30 Nov-19 Dec) whose
  callsign, origin and destination were flown on at least 4 distinct days. The scores split into two groups:
  - **Scheduled, 0.83-0.97:** SWA, AAL, DAL, UAL, MXY, ENY, RPA, SKW, ASA, JBU, EDV, FDX, UPS, ABX, CJT and others.
  - **Not scheduled, 0-0.12:** EJA (NetJets), LXJ (Flexjet), VJA (VistaJet), EJM, TWY, JUS, RCH (USAF AMC),
    VTM, CLX.
  - **In between:** almost nobody. GTI (Atlas) scores 0.55, KAL 0.66 and ANT 0.67.

  Any cut-off from 0.3 to 0.5 gives the same result: 76% of airliner continuations kept, and 98% of the 303 likely
  diversions of 14-19 December (from `analysis/diversions-us-*.csv`) still linked.

### Known costs

- Cargolux (CLX) changes its callsigns from day to day, so it scores 0.12 and loses its through flights' links.
- Callsigns with no ICAO airline prefix (N-numbers) have no operator, so they lose continuations. That is
  probably right.

## Proposed change

Keep a continuation only if the flight's `airline` (callsign prefix) is a scheduled operator: score 0.4 or more,
over the 14 days or so before the day, with some minimum number of flights so that rare operators aren't decided by
a handful of flights.

The scores need two to three weeks of history. Two ways to get it:

1. A committed list of scheduled operators, rebuilt now and then from `analysis/` on a laptop, as
   `web/capacity.json` is from T-100. It is simple and stable, since operators rarely change behaviour, but it goes
   stale slowly.
2. Computed from history at run time. This is the same need as diversions (below).

Days already published keep their old links until they are exported again.

## Why combine with the diversions work

`diversions.py` asks, for each callsign and origin, where it usually lands over the 14 local days before. The
operator score asks how often each callsign and route recurs over recent days. Both are counts of
(callsign, origin, destination) by day. One history table of that, keyed by region, would serve both:
`diversions.py` reads the usual destinations, and `flights.py` (or the export) reads the operator scores.

The Action keeps no `analysis/` history between runs; the live site is its only record. Each published day's
`flights-<h>.json` already has callsign, origin and destination per flight (dictionary-coded; about 0.8-1 MB for a
US day). So 14 days of history could probably be fetched over HTTP, as `scripts/pull_web.py` does. That is
unverified: check the size and time per run, and whether the published flights files carry everything the
diversions rules need (they hold only airliner categories, which is what both uses want).

## Reproducing the numbers

The measurements were throwaway scripts, not kept. In outline:

- Load every `analysis/flights-us-*.parquet` (not the `_legs` files) and deduplicate on `icao, t0`.
- Set day = UTC date of `t0`.
- For flights with known ends since 30 Nov, count distinct days per (callsign, origin, dest); a flight is
  "repeated" if that count is at least 4. Operator score = the mean of "repeated" by `airline`.
- Join the latest table's `next_flight` pairs to the scores by `airline`, restricted to categories A3-A5.
- For diversions, match `level == "likely"` rows of `analysis/diversions-us-2026-12-1[4-9]*.csv` to continuations
  on `icao`, `callsign`, `origin`, `dest`.
