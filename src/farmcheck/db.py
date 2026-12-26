"""Everything that talks to PostgreSQL."""

import json
import os
from importlib import resources

import psycopg
import shapely
from psycopg.rows import dict_row

from .readers import Row

# west, south, east, north
REGIONS = {
    "KE": (33.9, -4.8, 41.9, 5.1),
    "UG": (29.5, -1.5, 35.1, 4.3),
    "ET": (32.9, 3.4, 48.0, 14.9),
}


def connect(url: str | None = None) -> psycopg.Connection:
    return psycopg.connect(url or os.environ["DATABASE_URL"], row_factory=dict_row)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply the SQL files that have not run yet, in name order, in one transaction."""
    done = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(20201231)")  # one migration at a time
        conn.execute("CREATE TABLE IF NOT EXISTS migration (name text PRIMARY KEY)")
        applied = {r["name"] for r in conn.execute("SELECT name FROM migration")}
        folder = resources.files("farmcheck") / "sql"
        for file in sorted(folder.iterdir(), key=lambda f: f.name):
            if file.name.endswith(".sql") and file.name not in applied:
                conn.execute(file.read_text())
                conn.execute("INSERT INTO migration VALUES (%s)", (file.name,))
                done.append(file.name)
    return done


def load_forest(conn: psycopg.Connection, collection: dict) -> int:
    """Replace the forest layers. Features with a year are tree loss, others 2020 forest.

    The collection needs a bbox (west, south, east, north) saying what area was mapped.
    Plots outside it are sent for review, because no forest there means nobody looked.

    One forest can have a hundred thousand corners, and every plot near it would pay for
    all of them. ST_Subdivide cuts it into pieces the index can tell apart.
    """
    bbox = collection.get("bbox")
    if not bbox or len(bbox) != 4:
        raise ValueError("The forest file needs a bbox of west, south, east, north")
    with conn.transaction():
        conn.execute("TRUNCATE forest_2020, forest_loss, forest_coverage")
        conn.execute(
            "INSERT INTO forest_coverage VALUES (ST_MakeEnvelope(%s, %s, %s, %s, 4326))", bbox
        )
        for feature in collection["features"]:
            geom = json.dumps(feature["geometry"])
            year = (feature.get("properties") or {}).get("year")
            pieces = "ST_Subdivide(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)), 128)"
            if year is None:
                conn.execute(f"INSERT INTO forest_2020 (geom) SELECT {pieces}", (geom,))
            else:
                conn.execute(
                    f"INSERT INTO forest_loss (year, geom) SELECT %s, {pieces}", (year, geom)
                )
        conn.execute("ANALYZE forest_2020, forest_loss, forest_coverage")
    return len(collection["features"])


def save_list(conn: psycopg.Connection, name: str, region: str, rows: list[Row]) -> int:
    """Store the rows and run every check. Nothing is kept if any step fails."""
    with conn.transaction():
        list_id = conn.execute(
            "INSERT INTO farm_list (name, region)"
            " VALUES (%s, ST_MakeEnvelope(%s, %s, %s, %s, 4326)) RETURNING id",
            (name, *REGIONS[region]),
        ).fetchone()["id"]
        with conn.cursor().copy(
            "COPY plot (list_id, row_number, farm_id, declared_ha, raw, source_geom) FROM STDIN"
        ) as copy:
            for row in rows:
                geom = None
                if row.geom is not None:
                    geom = shapely.to_wkb(shapely.set_srid(row.geom, 4326), True, include_srid=True)
                raw = json.dumps(row.raw).replace("\\u0000", "")
                copy.write_row((list_id, row.number, row.farm_id, row.declared_ha, raw, geom))
        ids = {
            r["row_number"]: r["id"]
            for r in conn.execute("SELECT id, row_number FROM plot WHERE list_id = %s", (list_id,))
        }
        with conn.cursor().copy(
            "COPY finding (plot_id, stage, rule, severity, detail) FROM STDIN"
        ) as copy:
            for row in rows:
                for finding in row.findings:
                    copy.write_row((ids[row.number], "read", *finding))
        conn.execute("ANALYZE plot")
        conn.execute("CALL check_farm_list(%s)", (list_id,))
    return list_id


def summary(conn: psycopg.Connection, list_id: int) -> dict | None:
    farm_list = conn.execute(
        "SELECT id, name, checked_at FROM farm_list WHERE id = %s", (list_id,)
    ).fetchone()
    if farm_list is None:
        return None
    status = conn.execute(
        "SELECT status, count(*) AS n FROM plot_status WHERE list_id = %s GROUP BY 1", (list_id,)
    )
    rules = conn.execute(
        "SELECT f.rule, count(*) AS n FROM finding f JOIN plot p ON p.id = f.plot_id"
        " WHERE p.list_id = %s GROUP BY 1 ORDER BY 2 DESC, 1",
        (list_id,),
    )
    return {
        **farm_list,
        "plots": {r["status"]: r["n"] for r in status},
        "findings": {r["rule"]: r["n"] for r in rules},
    }


def plots(
    conn: psycopg.Connection, list_id: int, status: str | None, after: int, limit: int
) -> list[dict]:
    return conn.execute(
        """
        SELECT p.row_number, p.farm_id, s.status, p.area_ha,
               coalesce((SELECT jsonb_agg(jsonb_build_object(
                             'rule', f.rule, 'severity', f.severity, 'detail', f.detail)
                         ORDER BY f.id)
                         FROM finding f WHERE f.plot_id = p.id), '[]') AS findings
        FROM plot p JOIN plot_status s ON s.plot_id = p.id
        WHERE p.list_id = %(list)s AND s.list_id = %(list)s AND p.row_number > %(after)s
          AND (%(status)s::text IS NULL OR s.status = %(status)s)
        ORDER BY p.row_number LIMIT %(limit)s
        """,
        {"list": list_id, "status": status, "after": after, "limit": limit},
    ).fetchall()


def ready_geojson(conn: psycopg.Connection, list_id: int) -> dict:
    """Plots with nothing left to look at, shaped for the EU TRACES upload."""
    return conn.execute(
        """
        SELECT jsonb_build_object('type', 'FeatureCollection', 'features',
            coalesce(jsonb_agg(jsonb_build_object(
                'type', 'Feature',
                'properties', jsonb_strip_nulls(jsonb_build_object(
                    'ProductionPlace', p.farm_id, 'Area', round(p.area_ha::numeric, 2))),
                'geometry', ST_AsGeoJSON(p.geom, 6)::jsonb) ORDER BY p.row_number), '[]')) AS doc
        FROM plot p JOIN plot_status s ON s.plot_id = p.id
        WHERE p.list_id = %(list)s AND s.list_id = %(list)s AND s.status IN ('ready', 'fixed')
        """,
        {"list": list_id},
    ).fetchone()["doc"]
