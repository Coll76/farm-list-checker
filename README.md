# farm-list-checker

Coffee buyers selling into the EU have to show where each farm is and that it was not
cleared from forest after 2020. The farm lists they receive are messy: swapped coordinates,
outlines that cross themselves, the same field listed twice. This service takes a list as CSV
or GeoJSON, repairs what is safe to repair, checks every plot against forest maps, and gives a
reason for each decision.

It is a small Python service. The checks run inside PostgreSQL with PostGIS.

## What it checks

| Problem | Result |
| --- | --- |
| Latitude and longitude swapped | fixed |
| Outline crosses itself | fixed, or review if the repair splits the plot |
| Fewer than 6 decimals | review |
| Declared area far from the measured area | review |
| Same farm ID, same location, or overlap above 10% | review |
| Forest on the 2020 map | review |
| Forest map missing, or does not cover the plot | review |
| Tree loss after 2020 | review, or blocked if the plot also had forest in 2020 |
| Plot over 4 ha sent as a point | blocked |
| No usable location, or outside the expected region | blocked |

A plot takes its most serious result. Plots that are `ready` or `fixed` can be exported as
GeoJSON with the property names EU TRACES uses.

## Run it

```bash
docker compose up --build --detach --wait
docker compose exec api farmcheck load-forest /data/othaya_forest.geojson
curl --data-binary @data/sample.csv 'localhost:8000/farm-lists?name=sample&region=KE'
curl 'localhost:8000/farm-lists/1/plots?status=blocked'
curl 'localhost:8000/farm-lists/1/ready.geojson'
```

Or against your own PostGIS database:

```bash
uv sync
export DATABASE_URL=postgresql://...
uv run farmcheck migrate
uv run farmcheck load-forest data/othaya_forest.geojson
uv run farmcheck check data/sample.csv
```

Tests need a PostGIS database they can write to:

```bash
TEST_DATABASE_URL=postgresql://... uv run pytest
```

## Data

`data/othaya_forest.geojson` is real. It was cut from two public maps with
`scripts/make_forest.py`, which turns the pixels into polygons:

- Forest in 2020: European Commission, Joint Research Centre, Global map of forest cover 2020,
  version 4.
- Tree loss from 2021 to 2024: Hansen/UMD/Google/USGS/NASA, Global Forest Change v1.12,
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

The farms in `data/sample.csv` are made up. Some were placed on mapped forest on purpose, so
they say nothing about real farms there.

## Design choices

- **The customer's data is never overwritten.** Each plot keeps the original row and the
  location as sent. Repairs go in a separate column and are recorded as findings, so checks can
  be run again when a rule or a map changes.
- **One bad row does not stop the file.** It is stored as `blocked` with the reason.
- **Text problems are found in Python, geometry problems in SQL.** Decimals can only be counted
  before a number is parsed. Everything else runs on the whole list at once in stored procedures.
- **A point is checked as a circle of its declared size.** Without a size it is 4 ha, the
  default TRACES uses.
- **No map is never a pass.** The forest file states the area it covers. A plot outside it goes
  to review, because finding no forest there means nobody looked.
- **A forest match asks for a review.** Maps can mistake shade trees for forest, so a match alone
  does not block a farm.

## Speed

Measured on a 4-core laptop with 20,000 made-up plots and 4 forests of 20,000 corners each,
median of 3 runs (`bench/bench.py`):

| Query | Time |
| --- | --- |
| Forest check, whole forests | 5.22 s |
| Forest check, forests cut up with `ST_Subdivide` | 0.34 s |
| Overlap check with a GiST index | 0.85 s |
| Overlap check without the index | stopped after 15 s |

An index on whole forests helps little because one bounding box covers thousands of farms, and
each of them is then compared with every corner. Small pieces let the index rule most of them
out.

Running every check on the list takes about 8 s. On a new database it used to take 67 s. The
planner had no statistics for the locations filled in moments earlier, so for each farm the
overlap check read tens of thousands of entries from the primary key index. Running `ANALYZE`
between the two steps fixed it.

## Limits

- The forest map in `data/` covers one small area around Othaya, Kenya. Use
  `scripts/make_forest.py` to cut out another.
- Uploads are checked during the request. Large lists would need a queue.
- There is no login. Do not put it on the open internet as it is.
- Regions are plain boxes, for Kenya, Uganda and Ethiopia only.
- This is not legal advice on the EU Deforestation Regulation.
