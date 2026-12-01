# Flight Patterns

Reimplementing Aaron Koblin's [classic visualisation](https://www.aaronkoblin.com/project/flight-patterns/), daily, based on [adsb.lol](https://www.adsb.lol) traces.

## Starting Point

Initially, the project aimed to recreate the Flight Patterns animations for two days, 12 and 13 November, 2026. The first saw stormy weather that caused a long ground stop at New York's JFK, and the second saw a (thankfully rare) full ground stop across the US due to issues with FAA radar. I posted those videos to [Vimeo](https://vimeo.com/1246950134) and [Mastodon](https://sfba.social/@paulmison/117618642317586621).

## Continuation

Once I had the pipeline, it was easy to extend it- to Europe, and to keep it updated as new days were released on the globe-history site. I also realised that it would be possible to find holding patterns and see those, and that modern browsers were capable of rendering a prepared version of the data live, rather than having to use videos. That's roughly where the code is now.

## Data and credits

* Aircraft positions: <a href="https://adsb.lol">adsb.lol</a>’s daily <a href="https://github.com/adsblol/globe_history_2026">globe_history</a> releases, collected by volunteer receivers and published under the <a href="https://opendatacommons.org/licenses/odbl/1-0/">Open Database Licence (ODbL)</a>.
* Airports and routes: the US DOT’s T-100 traffic statistics (busiest airports by passengers and freight), Eurostat airport statistics, and OpenFlights airport locations - see <a href="https://t100.husk.org">t100.husk.org</a> for more.
* Map: coastlines from <a href="https://www.naturalearthdata.com">Natural Earth</a>, US state lines from the US Census Bureau via us-atlas, runways © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a> (ODbL).
* Airport codes are set in <a href="https://github.com/polarsys/b612">B612 Mono</a>, under the SIL Open Font Licence.