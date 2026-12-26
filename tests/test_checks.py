import pytest
from shapely.geometry import box, mapping

from farmcheck import db
from farmcheck.readers import read


def square(lon, lat, size=0.001):
    """About 1.2 ha near the equator."""
    return box(lon, lat, lon + size, lat + size)


def check(conn, *lines, header="farm_id,ha,wkt"):
    """Check a small list and return {row number: (status, {rule: severity})}."""
    text = "\n".join([header, *lines])
    list_id = db.save_list(conn, "test", "KE", read(text))
    return list_id, {
        p["row_number"]: (p["status"], {f["rule"]: f["severity"] for f in p["findings"]})
        for p in db.plots(conn, list_id, None, 0, 1000)
    }


def outline(farm_id, geom, ha=""):
    return f'{farm_id},{ha},"{geom.wkt}"'


@pytest.fixture(autouse=True)
def forest(conn):
    """Forest east of 36.96, and one patch of it cut in 2022."""
    db.load_forest(
        conn,
        {
            "bbox": [36.8, -0.7, 37.1, -0.4],
            "features": [
                {"properties": {}, "geometry": mapping(box(36.96, -0.6, 36.98, -0.5))},
                {"properties": {"year": 2022}, "geometry": mapping(box(36.97, -0.6, 36.98, -0.5))},
                {"properties": {"year": 2022}, "geometry": mapping(box(36.90, -0.6, 36.91, -0.5))},
                {"properties": {"year": 2015}, "geometry": mapping(box(36.92, -0.6, 36.93, -0.5))},
            ],
        },
    )


def test_clean_plot_is_ready(conn):
    _, plots = check(conn, outline("A1", square(36.950001, -0.560001), 1.2))
    assert plots == {1: ("ready", {})}


def test_swapped_coordinates_are_put_back_and_the_original_kept(conn):
    list_id, plots = check(conn, "A1,1,36.951234,-0.561234", header="farm_id,ha,latitude,longitude")
    assert plots[1] == ("fixed", {"swapped_coordinates": "fixed"})
    row = conn.execute(
        "SELECT ST_X(geom) AS lon, ST_X(source_geom) AS sent, raw->>'latitude' AS raw"
        " FROM plot WHERE list_id = %s",
        (list_id,),
    ).fetchone()
    assert row == {"lon": 36.951234, "sent": -0.561234, "raw": "36.951234"}


def test_farm_in_another_country_is_blocked(conn):
    _, plots = check(conn, "A1,1,POINT(2.351234 48.851234)")
    assert plots[1] == ("blocked", {"outside_region": "block"})


def test_outline_that_crosses_itself_goes_to_a_person(conn):
    bowtie = (
        '"POLYGON((36.950001 -0.56,36.951 -0.559,36.951 -0.56,36.950001 -0.559,36.950001 -0.56))"'
    )
    _, plots = check(conn, f"A1,,{bowtie}")
    assert plots[1] == ("review", {"broken_outline": "review"})


def test_outline_with_no_area_is_blocked(conn):
    line = '"POLYGON((36.950001 -0.56,36.951 -0.56,36.952 -0.56,36.950001 -0.56))"'
    _, plots = check(conn, f"A1,,{line}")
    assert plots[1] == ("blocked", {"broken_outline": "block"})


@pytest.mark.parametrize("ha, status", [("4", "ready"), ("4.1", "blocked")])
def test_only_points_over_four_hectares_need_an_outline(conn, ha, status):
    _, plots = check(conn, f"A1,{ha},POINT(36.941234 -0.561234)")
    assert plots[1][0] == status


def test_area_typo_is_reported(conn):
    _, plots = check(conn, outline("A1", square(36.950001, -0.560001), 12))
    assert plots[1] == ("review", {"area_mismatch": "review"})


def test_duplicates_and_overlaps_mark_both_plots(conn):
    a = square(36.950001, -0.560001)
    _, plots = check(
        conn,
        outline("A1", a),
        outline("A2", a),
        outline("B1", square(36.940001, -0.560001)),
        outline("B2", square(36.940501, -0.560001)),
        outline("C1", square(36.930001, -0.560001)),
        outline("C1", square(36.931001, -0.560001)),  # shares an edge with the row above
    )
    assert plots[1][1] == plots[2][1] == {"same_location": "review"}
    assert plots[3][1] == plots[4][1] == {"overlap": "review"}
    assert plots[5][1] == plots[6][1] == {"repeated_farm_id": "review"}


def test_lists_do_not_affect_each_other(conn):
    line = outline("A1", square(36.950001, -0.560001))
    check(conn, line)
    _, plots = check(conn, line)
    assert plots == {1: ("ready", {})}


def test_forest_and_tree_loss(conn):
    _, plots = check(
        conn,
        outline("forest", square(36.965001, -0.560001)),
        outline("cleared", square(36.975001, -0.560001)),
        outline("loss only", square(36.905001, -0.560001)),
        outline("old loss", square(36.925001, -0.560001)),
        outline("edge", square(36.9590005, -0.560001)),  # touches forest by a sliver
    )
    assert plots[1] == ("review", {"forest_2020": "review"})
    assert plots[2] == ("blocked", {"forest_2020": "review", "tree_loss_after_2020": "block"})
    assert plots[3] == ("review", {"tree_loss_after_2020": "review"})
    assert plots[4] == ("ready", {})
    assert plots[5] == ("ready", {})


def test_a_point_is_checked_as_a_circle_of_its_declared_size(conn):
    # 60 m west of the forest: a 0.5 ha circle (40 m) misses it, a 4 ha one (113 m) does not.
    _, plots = check(
        conn, "small,0.5,POINT(36.959461 -0.561234)", "large,4,POINT(36.959461 -0.551234)"
    )
    assert plots[1] == ("ready", {})
    assert plots[2] == ("review", {"forest_2020": "review"})


def test_no_forest_map_means_review_not_ready(conn):
    conn.execute("TRUNCATE forest_2020, forest_loss, forest_coverage")
    _, plots = check(conn, outline("A1", square(36.950001, -0.560001)))
    assert plots[1] == ("review", {"forest_not_checked": "review"})


def test_plot_partly_outside_the_forest_map_is_not_ready(conn):
    _, plots = check(conn, outline("A1", square(37.099501, -0.560001)))
    assert plots[1] == ("review", {"forest_not_checked": "review"})


def test_forest_file_must_say_what_it_covers(conn):
    with pytest.raises(ValueError, match="bbox"):
        db.load_forest(conn, {"features": []})


def test_checking_again_gives_the_same_answer(conn):
    list_id, before = check(
        conn, "A1,1,36.951234,-0.561234", header="farm_id,ha,latitude,longitude"
    )
    conn.execute("CALL check_farm_list(%s)", (list_id,))
    again = db.plots(conn, list_id, None, 0, 10)
    assert [f["rule"] for f in again[0]["findings"]] == list(before[1][1])


def test_ready_file_leaves_out_plots_that_need_attention(conn):
    list_id, _ = check(
        conn,
        outline("ok", square(36.950001, -0.560001)),
        outline("forest", square(36.965001, -0.560001)),
    )
    features = db.ready_geojson(conn, list_id)["features"]
    assert [f["properties"]["ProductionPlace"] for f in features] == ["ok"]
    assert features[0]["geometry"]["coordinates"][0][0] == pytest.approx([36.951001, -0.560001])
