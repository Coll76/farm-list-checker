import json

import pytest

from farmcheck.readers import UnreadableFile, read


def rules(row):
    return [rule for rule, _, _ in row.findings]


def test_reads_common_column_names_and_converts_acres():
    (row,) = read("Member No,GPS Latitude,GPS Longitude,Area (acres)\nA1,-0.561234,36.951234,2\n")
    assert (row.farm_id, row.geom.x, row.geom.y) == ("A1", 36.951234, -0.561234)
    assert row.declared_ha == pytest.approx(0.809, abs=0.001)
    assert row.findings == []


@pytest.mark.parametrize(
    "lat, lon", [("", "36.9"), ("abc", "36.9"), ("0", "0"), ("nan", "36.9"), ("inf", "36.9")]
)
def test_unusable_locations_are_reported_not_dropped(lat, lon):
    (row,) = read(f"farm_id,lat,lon\nA1,{lat},{lon}\n")
    assert row.geom is None
    assert rules(row) == ["no_location"]


def test_one_lost_trailing_zero_is_not_low_precision():
    good, bad = read("lat,lon\n-0.56123,36.951234\n-0.56,36.95\n")
    assert rules(good) == []
    assert rules(bad) == ["low_precision"]


def test_bad_area_is_reported():
    (row,) = read("lat,lon,ha\n-0.561234,36.951234,-3\n")
    assert row.declared_ha is None
    assert rules(row) == ["bad_area"]


def test_unreadable_outline_does_not_stop_the_file():
    bad, good = read('farm_id,wkt\nA1,"POLYGON((1 2"\nA2,POINT(36.951234 -0.561234)\n')
    assert rules(bad) == ["no_location"]
    assert good.geom is not None


def test_geojson_keeps_going_past_a_feature_without_geometry():
    def feature(geometry):
        return {"type": "Feature", "properties": {"ProductionPlace": "A1"}, "geometry": geometry}

    point = {"type": "Point", "coordinates": [36.951234, -0.561234]}
    empty, good = read(
        json.dumps({"type": "FeatureCollection", "features": [feature(None), feature(point)]})
    )
    assert rules(empty) == ["no_location"]
    assert (good.farm_id, rules(good)) == ("A1", [])


@pytest.mark.parametrize("text", ["", "name,phone\nA,1\n", "lat,lon\n", "{}", "{bad"])
def test_files_that_are_not_farm_lists_are_refused(text):
    with pytest.raises(UnreadableFile):
        read(text)
