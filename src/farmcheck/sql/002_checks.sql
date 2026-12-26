-- Each step works on a whole farm list at once. Every repair and every problem
-- becomes a row in finding, so a person can see why a plot got its status.

CREATE PROCEDURE repair_locations(p_list bigint) LANGUAGE plpgsql AS $$
BEGIN
    -- Latitude and longitude swapped: outside the region as sent, inside once flipped.
    WITH swapped AS (
        UPDATE plot p SET geom = ST_FlipCoordinates(p.geom)
        FROM farm_list l
        WHERE l.id = p_list AND p.list_id = p_list
          AND NOT ST_Intersects(l.region, p.geom)
          AND ST_Intersects(l.region, ST_FlipCoordinates(p.geom))
        RETURNING p.id
    )
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'swapped_coordinates', 'fixed',
           'Latitude and longitude were swapped and have been put back'
    FROM swapped;

    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT p.id, 'check', 'outside_region', 'block', 'Location is outside the expected region'
    FROM plot p JOIN farm_list l ON l.id = p.list_id
    WHERE p.list_id = p_list AND NOT ST_Intersects(l.region, p.geom);

    -- Broken outlines. A repair that splits the plot in two needs a person to look at it.
    WITH repaired AS (
        UPDATE plot SET geom = ST_CollectionExtract(ST_MakeValid(geom), 3)
        WHERE list_id = p_list AND ST_Dimension(geom) = 2 AND NOT ST_IsValid(geom)
        RETURNING id, geom, ST_IsValidReason(source_geom) AS reason
    )
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'broken_outline',
           CASE WHEN ST_IsEmpty(geom) THEN 'block'
                WHEN ST_NumGeometries(geom) > 1 THEN 'review'
                ELSE 'fixed' END,
           CASE WHEN ST_IsEmpty(geom) THEN 'Outline has no area'
                WHEN ST_NumGeometries(geom) > 1
                    THEN format('Outline crosses itself and became %s parts', ST_NumGeometries(geom))
                ELSE 'Outline repaired: ' || reason END
    FROM repaired;

    UPDATE plot SET geom = NULL WHERE list_id = p_list AND ST_IsEmpty(geom);
END $$;


CREATE PROCEDURE measure_plots(p_list bigint) LANGUAGE sql AS $$
    -- A point has no outline, so a circle of the declared size stands in for it.
    -- With no declared size it is 4 ha, the default TRACES uses for a point.
    UPDATE plot SET
        area_ha = CASE WHEN ST_Dimension(geom) = 2
                       THEN ST_Area(geom::geography) / 10000 ELSE declared_ha END,
        footprint = CASE WHEN ST_Dimension(geom) = 2 THEN geom
                         ELSE ST_Buffer(geom::geography,
                                        sqrt(coalesce(declared_ha, 4) * 10000 / pi()))::geometry END
    WHERE list_id = p_list AND geom IS NOT NULL;

    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'polygon_needed', 'block',
           format('%s ha sent as a point. Plots over 4 ha need an outline', round(declared_ha::numeric, 2))
    FROM plot
    WHERE list_id = p_list AND ST_Dimension(geom) = 0 AND declared_ha > 4;

    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'area_mismatch', 'review',
           format('Declared %s ha but the outline measures %s ha',
                  round(declared_ha::numeric, 2), round(area_ha::numeric, 2))
    FROM plot
    WHERE list_id = p_list AND ST_Dimension(geom) = 2 AND declared_ha > 0
      AND (area_ha > declared_ha * 1.5 OR area_ha < declared_ha / 1.5);
$$;


CREATE PROCEDURE find_duplicates(p_list bigint) LANGUAGE sql AS $$
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'repeated_farm_id', 'review', format('Farm ID %s is on %s rows', farm_id, n)
    FROM (SELECT id, farm_id, count(*) OVER (PARTITION BY farm_id) AS n
          FROM plot WHERE list_id = p_list AND farm_id IS NOT NULL) c
    WHERE n > 1;

    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'same_location', 'review', format('Same location on rows %s', rows)
    FROM (SELECT unnest(array_agg(id)) AS id, string_agg(row_number::text, ', ' ORDER BY row_number) AS rows
          FROM plot WHERE list_id = p_list AND geom IS NOT NULL
          GROUP BY ST_AsBinary(ST_Normalize(geom)) HAVING count(*) > 1) d;

    -- Neighbours often share an edge or a sliver, so only overlaps above 10% of the
    -- smaller plot count. Exact copies are already reported above.
    WITH pair AS (
        SELECT a.id AS a_id, b.id AS b_id, a.row_number AS a_row, b.row_number AS b_row,
               ST_Area(ST_Intersection(a.geom, b.geom))
                   / nullif(least(ST_Area(a.geom), ST_Area(b.geom)), 0) AS share
        FROM plot a
        JOIN plot b ON b.list_id = a.list_id AND b.id > a.id AND ST_Intersects(a.geom, b.geom)
        WHERE a.list_id = p_list
          AND ST_Dimension(a.geom) = 2 AND ST_Dimension(b.geom) = 2
          AND NOT ST_Equals(a.geom, b.geom)
    )
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT side.id, 'check', 'overlap', 'review',
           format('Overlaps row %s by %s%% of the smaller plot', side.other_row, round(share::numeric * 100))
    FROM pair
    CROSS JOIN LATERAL (VALUES (a_id, b_row), (b_id, a_row)) AS side (id, other_row)
    WHERE share > 0.10;
$$;


CREATE PROCEDURE check_forest(p_list bigint, p_min_ha double precision) LANGUAGE sql AS $$
    -- Finding no forest only means something where there is a map to look at.
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT p.id, 'check', 'forest_not_checked', 'review', 'The forest map does not cover this plot'
    FROM plot p
    WHERE p.list_id = p_list AND p.footprint IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM forest_coverage c WHERE ST_Covers(c.geom, p.footprint))
      AND NOT EXISTS (SELECT 1 FROM finding x WHERE x.plot_id = p.id AND x.rule = 'outside_region');

    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT id, 'check', 'forest_2020', 'review',
           format('%s ha is forest on the 2020 map', round(ha::numeric, 2))
    FROM (SELECT p.id, sum(ST_Area(ST_Intersection(p.footprint, f.geom)::geography)) / 10000 AS ha
          FROM plot p JOIN forest_2020 f ON ST_Intersects(p.footprint, f.geom)
          WHERE p.list_id = p_list
          GROUP BY p.id) hit
    WHERE ha >= p_min_ha;

    -- Tree loss after 2020 blocks a plot only where the same plot also had forest in 2020.
    -- Elsewhere it may be pruning, shade trees or a harvested woodlot.
    INSERT INTO finding (plot_id, stage, rule, severity, detail)
    SELECT hit.id, 'check', 'tree_loss_after_2020',
           CASE WHEN EXISTS (SELECT 1 FROM finding x WHERE x.plot_id = hit.id AND x.rule = 'forest_2020')
                THEN 'block' ELSE 'review' END,
           format('%s ha of tree loss in %s', round(ha::numeric, 2), years)
    FROM (SELECT p.id,
                 sum(ST_Area(ST_Intersection(p.footprint, f.geom)::geography)) / 10000 AS ha,
                 string_agg(DISTINCT f.year::text, ', ' ORDER BY f.year::text) AS years
          FROM plot p JOIN forest_loss f ON ST_Intersects(p.footprint, f.geom)
          WHERE p.list_id = p_list AND f.year > 2020
          GROUP BY p.id) hit
    WHERE ha >= p_min_ha;
$$;


-- Safe to run again: it starts from the locations as sent.
CREATE PROCEDURE check_farm_list(p_list bigint, p_min_ha double precision DEFAULT 0.05)
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM finding f USING plot p
    WHERE p.id = f.plot_id AND p.list_id = p_list AND f.stage = 'check';
    UPDATE plot SET geom = source_geom, footprint = NULL, area_ha = NULL WHERE list_id = p_list;

    CALL repair_locations(p_list);
    CALL measure_plots(p_list);
    -- The columns above were just filled in. Without fresh statistics the planner can
    -- combine two indexes in the overlap check and take a minute instead of a second.
    ANALYZE plot (list_id, geom, footprint);
    CALL find_duplicates(p_list);
    CALL check_forest(p_list, p_min_ha);
    UPDATE farm_list SET checked_at = now() WHERE id = p_list;
END $$;
