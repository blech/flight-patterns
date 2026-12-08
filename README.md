# Flight Patterns

Reimplementing Aaron Koblin's [classic visualisation](https://www.aaronkoblin.com/project/flight-patterns/), daily, based on [adsb.lol](https://www.adsb.lol) traces.

## Starting Point

Initially, the project aimed to recreate the Flight Patterns animations for two days, 12 and 13 November, 2026. The first saw stormy weather that caused a long ground stop at New York's JFK, and the second saw a (thankfully rare) full ground stop across the US due to issues with FAA radar. I posted those videos to [Vimeo](https://vimeo.com/1246950134) and [Mastodon](https://sfba.social/@paulmison/117618642317586621).

## Continuation

Once I had the pipeline, it was easy to extend it - to Europe, and to keep it updated as new days were released on the globe-history site. I also realised that it would be possible to find holding patterns and see those, and that modern browsers were capable of rendering a prepared version of the data live, rather than having to use videos. That's roughly where the code is now, and you can see the <a href="https://flight-patterns.netlify.app/">browser version</a>.

## Data and credits

* Aircraft positions: [adsb.lol](https://adsb.lol)’s daily [globe\_history](https://github.com/adsblol/globe_history_2026) releases, collected by volunteer receivers and published under the [Open Database Licence (ODbL)](https://opendatacommons.org/licenses/odbl/1-0/).
* Airports and routes: the US DOT’s T-100 traffic statistics (busiest airports by passengers and freight), Eurostat airport statistics, and OpenFlights airport locations - see [t100.husk.org](https://t100.husk.org) for more.
* Map: coastlines from [Natural Earth](https://www.naturalearthdata.com), US state lines from the US Census Bureau via us-atlas, runways © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL).
* Airport codes are set in [B612 Mono](https://github.com/polarsys/b612), under the SIL Open Font Licence.
