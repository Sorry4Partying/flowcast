# Basemap data

`states-10m.json` is vendored unchanged from **us-atlas v3** (https://github.com/topojson/us-atlas).

* Geometry: US Census Bureau cartographic boundary files (2017, 1:10,000,000), public domain.
* Packaging (TopoJSON conversion) by us-atlas, ISC licence:

```
Copyright 2013-2019 Michael Bostock

Permission to use, copy, modify, and/or distribute this software for any purpose
with or without fee is hereby granted, provided that the above copyright notice
and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS
OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER
TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.
```

`docs/assets/geo/us-states.json` is derived from it by `scripts/build_geo.py` (contiguous states
only, Albers-projected, simplified).

Airport coordinates in `src/*/data/airports.json` come from OurAirports (https://ourairports.com/data/,
public domain). Cargo ranks and landed weights come from the FAA's *CY 2023 Qualifying Cargo Airports,
Rank Order, and Percent Change from 2022* (final, published 27 August 2024).
