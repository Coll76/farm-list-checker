CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE farm_list (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    -- Where the farms are expected to be. Used to spot swapped coordinates.
    region      geometry(Polygon, 4326) NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    checked_at  timestamptz
);

CREATE TABLE plot (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    list_id      bigint NOT NULL REFERENCES farm_list ON DELETE CASCADE,
    row_number   integer NOT NULL,
    farm_id      text,
    declared_ha  double precision,
    raw          jsonb NOT NULL,                -- the customer's row, never changed
    source_geom  geometry(Geometry, 4326),      -- the location as sent, never changed
    geom         geometry(Geometry, 4326),      -- the location after repairs
    footprint    geometry(Geometry, 4326),      -- the land compared with the forest maps
    area_ha      double precision,
    UNIQUE (list_id, row_number)
);
CREATE INDEX plot_geom_idx ON plot USING gist (geom);

CREATE TABLE finding (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plot_id   bigint NOT NULL REFERENCES plot ON DELETE CASCADE,
    stage     text NOT NULL CHECK (stage IN ('read', 'check')),
    rule      text NOT NULL,
    severity  text NOT NULL CHECK (severity IN ('fixed', 'review', 'block')),
    detail    text NOT NULL
);
CREATE INDEX finding_plot_idx ON finding (plot_id);

-- Both forest layers are stored in small pieces. See load_forest in db.py.
CREATE TABLE forest_2020 (
    id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    geom  geometry(Polygon, 4326) NOT NULL
);
CREATE INDEX forest_2020_geom_idx ON forest_2020 USING gist (geom);

CREATE TABLE forest_loss (
    id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    year  integer NOT NULL,
    geom  geometry(Polygon, 4326) NOT NULL
);
CREATE INDEX forest_loss_geom_idx ON forest_loss USING gist (geom);

-- The area the loaded maps describe. No forest outside it means nobody looked.
CREATE TABLE forest_coverage (
    geom  geometry(Polygon, 4326) NOT NULL
);

CREATE VIEW plot_status AS
SELECT p.id AS plot_id,
       p.list_id,
       CASE
           WHEN bool_or(f.severity = 'block')  THEN 'blocked'
           WHEN bool_or(f.severity = 'review') THEN 'review'
           WHEN bool_or(f.severity = 'fixed')  THEN 'fixed'
           ELSE 'ready'
       END AS status
FROM plot p
LEFT JOIN finding f ON f.plot_id = p.id
GROUP BY p.id, p.list_id;
