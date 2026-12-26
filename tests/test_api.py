import pytest

from farmcheck import db
from farmcheck.api import create_app


@pytest.fixture
def client(database):
    with db.connect(database) as conn:
        db.load_forest(conn, {"bbox": [36.8, -0.7, 37.1, -0.4], "features": []})
    yield create_app(database).test_client()
    with db.connect(database) as conn:
        conn.execute("DELETE FROM farm_list WHERE name = 'api test'")


def test_upload_then_read_back(client):
    body = "farm_id,lat,lon,ha\nA1,-0.561234,36.951234,1\nA2,,,1\n"
    created = client.post("/farm-lists?name=api+test", data=body)
    assert created.status_code == 201
    assert created.json["plots"] == {"ready": 1, "blocked": 1}

    url = f"/farm-lists/{created.json['id']}"
    assert client.get(url).json["findings"] == {"no_location": 1}
    (blocked,) = client.get(f"{url}/plots?status=blocked").json["plots"]
    assert blocked["farm_id"] == "A2"
    assert len(client.get(f"{url}/ready.geojson").json["features"]) == 1


@pytest.mark.parametrize(
    "url, body",
    [
        ("/farm-lists", "hello"),
        ("/farm-lists", b"\xff\xfe"),
        ("/farm-lists?region=XX", "lat,lon\n1,2"),
    ],
)
def test_bad_uploads_get_a_clear_400(client, url, body):
    answer = client.post(url, data=body)
    assert answer.status_code == 400
    assert answer.json["error"]


def test_unknown_list_is_404(client):
    for path in ("", "/plots", "/ready.geojson"):
        assert client.get(f"/farm-lists/0{path}").status_code == 404
