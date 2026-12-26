"""Time the two heaviest checks with and without the design choice that makes them fast.

    DATABASE_URL=... python bench/bench.py --plots 20000

All data is made up and rolled back at the end. Slow variants stop at --timeout seconds.
"""

import argparse
import functools
import json
import math
import random
import statistics
import time

import psycopg
from shapely.geometry import Polygon, mapping

from farmcheck import db

print = functools.partial(print, flush=True)  # show each result as it arrives

FOREST = """SELECT count(*) FROM (
    SELECT p.id, sum(ST_Area(ST_Intersection(p.footprint, f.geom)::geography))
    FROM plot p JOIN {table} f ON ST_Intersects(p.footprint, f.geom)
    WHERE p.list_id = %s GROUP BY p.id) x"""
OVERLAP = """SELECT count(*) FROM plot a JOIN plot b
    ON b.list_id = a.list_id AND b.id > a.id AND ST_Intersects(a.geom, b.geom)
    WHERE a.list_id = %s"""


def forest_shape(rng, lon, lat, corners):
    """One large forest with a ragged edge, 6 to 11 km from its centre."""
    waves = [(rng.randint(3, 400), rng.uniform(0, 6.28), rng.uniform(0, 0.004)) for _ in range(12)]
    ring = []
    for i in range(corners):
        angle = 2 * math.pi * i / corners
        radius = 0.075 + sum(size * math.sin(k * angle + phase) for k, phase, size in waves) / 2
        ring.append((lon + radius * math.cos(angle), lat + radius * math.sin(angle)))
    return Polygon(ring)


def timed(conn, sql, list_id, timeout, runs):
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        try:
            with conn.transaction():
                conn.execute(f"SET LOCAL statement_timeout = '{timeout}s'")
                rows = conn.execute(sql, (list_id,)).fetchone()["count"]
        except psycopg.errors.QueryCanceled:
            return f"stopped after {timeout} s", None
        times.append(time.perf_counter() - start)
    return f"{statistics.median(times):.2f} s", rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plots", type=int, default=20_000)
    parser.add_argument("--corners", type=int, default=20_000, help="corners per forest")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    rng = random.Random(1)

    with db.connect() as conn:
        db.migrate(conn)
        conn.commit()
        conn.execute("SELECT setseed(0.1)")
        shapes = [forest_shape(rng, 36.8 + 0.2 * i, -0.5, args.corners) for i in range(4)]
        bbox = [36.6, -1.0, 37.6, 0.0]
        collection = {
            "bbox": bbox,
            "features": [{"properties": {}, "geometry": mapping(s)} for s in shapes],
        }
        db.load_forest(conn, collection)
        conn.execute("CREATE TEMP TABLE forest_whole (geom geometry(Polygon, 4326))")
        for shape in shapes:
            conn.execute(
                "INSERT INTO forest_whole SELECT ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)",
                (json.dumps(mapping(shape)),),
            )
        conn.execute("CREATE INDEX ON forest_whole USING gist (geom)")
        list_id = conn.execute(
            "INSERT INTO farm_list (name, region)"
            " VALUES ('bench', ST_MakeEnvelope(33.9, -4.8, 41.9, 5.1, 4326)) RETURNING id"
        ).fetchone()["id"]
        conn.execute(
            """INSERT INTO plot (list_id, row_number, farm_id, raw, source_geom)
               SELECT %s, n, 'F' || n, '{}', ST_MakeEnvelope(x, y, x + 0.0007, y + 0.0007, 4326)
               FROM (SELECT n, 36.7 + random() * 0.8 AS x, -0.9 + random() * 0.8 AS y
                     FROM generate_series(1, %s) n) s""",
            (list_id, args.plots),
        )
        conn.execute("ANALYZE plot, forest_whole")
        start = time.perf_counter()
        conn.execute("CALL check_farm_list(%s)", (list_id,))
        print(f"All checks on {args.plots:,} plots: {time.perf_counter() - start:.1f} s")
        conn.execute("ANALYZE plot")

        for label, sql in (
            ("Forest check, whole forests", FOREST.format(table="forest_whole")),
            ("Forest check, subdivided", FOREST.format(table="forest_2020")),
            ("Overlap check, with GiST index", OVERLAP),
        ):
            took, rows = timed(conn, sql, list_id, args.timeout, args.runs)
            print(f"{label}: {took}" + (f" ({rows:,} rows)" if rows is not None else ""))
        conn.execute("DROP INDEX plot_geom_idx")
        took, rows = timed(conn, OVERLAP, list_id, args.timeout, 1)
        print(
            f"Overlap check, no index: {took}" + (f" ({rows:,} rows)" if rows is not None else "")
        )
        conn.rollback()


if __name__ == "__main__":
    main()
