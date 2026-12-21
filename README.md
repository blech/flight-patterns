# Flight Patterns

Reimplementing Aaron Koblin's [classic visualisation](https://www.aaronkoblin.com/project/flight-patterns/), daily, based on [adsb.lol](https://www.adsb.lol) traces rather than FAA data, aiming towards automatic timeliness.

## Starting Point

Initially, the project aimed to recreate the Flight Patterns animations for two days, 12 and 13 November, 2026. The first saw stormy weather that caused issues around New York City, and the second saw a (thankfully rare) full ground stop across the US due to issues with FAA radar. I posted those videos to [Vimeo](https://vimeo.com/1246950134) and [Mastodon](https://sfba.social/@paulmison/117618642317586621).

## Continuation

Once I had the pipeline, it was easy to extend it - to Europe, and to keep it updated as new days were released on the [globe-history repository](https://github.com/adsblol/globe_history_2026). I also realised that it would be possible to find holding patterns and see those, and that modern browsers were capable of rendering a prepared version of the data live, rather than having to use videos. That's roughly where the code is now, and you can see the <a href="https://patterns.husk.org/">browser version</a>.

## Running Locally

### Getting Started

The website is probably the most interesting thing to run locally. However, a clean checkout is missing the data. The easiest way to fix that is to pull the same data that the live site uses, and then start the server (which runs on port 8800). Make sure `uv` and `curl` are available, and if not on macOS or BSD, modify the `date` arguments (`date -u -d '2 days ago' +%F` should do the trick).

```shell
 uv run scripts/pull_web.py --since `date -u -v-2d +"%Y-%m-%d"` --region us
 uv run web/serve.py
```

This pulls the most recent two days of US data, at under 10MB for each day, along with the base maps - which usually produces one full day, and one partial. Change the 'since' and 'region' arguments for more.

### Fetching New Data

The data for the website is specially packed to make it efficient for the player to load, and (at the time of writing) only goes back to November 2026. For local running with older data, that will need to be fetched. These commands filter and store the region's aircraft locations, and then process them into the data for the web player, before starting that player.

```shell
 uv run scripts/traces_to_parquet.py --stream 2026-10-01..2026-10-02 --region europe
 uv run scripts/update_web.py --no-fetch --region europe
 uv run web/serve.py
```

The first command fetches positions from the adsb.lol GitHub release and stores them in Parquet files. (These can use up to 800MB for a full US day, although Europe is more like 280MB; expect weeks of data to consume a fair bit of space, and take a while to download.) The second processes that: assembling the points into flights and determining origin / destination, before saving them into the web data format.

Some more notes. Once there's a day in the `parquet` directory, you can omit `--no-fetch` (but not '--region') and `update_web` will automatically fetch any days between the newest day on disk and the most recent release. As noted, that can chew up disk space and bandwidth. (Doing so after running for `2026-10-02`, for example, would currently fetch a couple of months and need nearly 20GB.) Processing also requires memory- the `flights.py` script called by `update_web.py` can use up to 10GB for a US day, observed on a Linux runner, so be careful if running this on constrained hardware.

`update_web` now also builds a history file, used for detecting continuations and diversions. This requires 14 days of data to be available; without it, any repeated callsign will be treated as a continuation. Adding `--no-diversions` avoids outputting the diversions data file.

Finally, the web player runs from 3am to 3am, locally (Europe/London, America/New_York, or Asia/Tokyo for the three regions). Since that doesn't line up with UTC days anywhere, to show a full day requires two days of data: for 2026-12-07 in full, 2026-12-08 (US, Europe) or 2026-12-06 (Northeast Asia) also needs to be available.

The commands above only fetch and generate flight traces, not the base map. Generating that requires information from additional repositories. However, `update_web` will generate a partial map; if the map has no coastline, the live version can be downloaded using `pull_web`, although this also fetches some data (under 20MB).

```shell
uv run scripts/pull_web.py --region europe --force-basemap --since `date -u -v-2d +"%Y-%m-%d"`
```

## Other Files

This repository also contains some analysis projects, of various maturity. They rely on the Parquet data. I'm hoping to eventually expose these as part of the site, but for now, they're left as an exercise for the curious. Some generate movies, which will require `ffmpeg`.

## Data and credits

* Aircraft positions: [adsb.lol](https://adsb.lol)’s daily `globe_history` releases, collected by volunteer receivers and published under the [Open Database Licence (ODbL)](https://opendatacommons.org/licenses/odbl/1-0/).
* Airports: the US DOT’s T-100 traffic statistics (busiest airports by passengers and freight), Eurostat airport statistics, and OpenFlights airport locations are used for the basemap - see [t100.husk.org](https://t100.husk.org) and the supporting repo for more. Japan and South Korea's sources are noted in the website's [about page](https://patterns.husk.org/about/). The T-100 statistics are also used to sanity-check US route estimates.
* Map: coastlines from [Natural Earth](https://www.naturalearthdata.com), US state lines from the US Census Bureau via us-atlas, runways © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL).
* Airport codes are set in [B612 Mono](https://github.com/polarsys/b612), under the SIL Open Font Licence.

### Geographical Note

The site uses the slug 'neasia' for a bounding box containing Japan, the Korean peninsula, and Taiwan, along with China, and Russia. Strictly, 'northeast Asia' is understaood as a larger area, but it seemed like a better choice than 'jp_kr' or something similar.
