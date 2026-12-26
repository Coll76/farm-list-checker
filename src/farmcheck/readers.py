"""Turn a customer's CSV or GeoJSON file into rows, noting problems along the way.

Only problems visible in the text are handled here, such as a missing location or too
few decimals. Everything that needs geometry happens in PostGIS.
"""

import csv
import io
import json
import math
import re
from dataclasses import dataclass, field

import shapely
from shapely.geometry import Point, shape

ACRE_HA = 0.40468564224

# Column names seen in the wild, mapped to ours. Compared in lower case without punctuation.
ALIASES = {
    "farm_id": ("farmid", "memberno", "membernumber", "plotid", "farmerid", "productionplace"),
    "lat": ("latitude", "lat", "gpslatitude", "y"),
    "lon": ("longitude", "lon", "lng", "long", "gpslongitude", "x"),
    "ha": ("areaha", "ha", "hectares", "area"),
    "acres": ("areaacres", "acres"),
    "wkt": ("boundarywkt", "wkt", "polygon", "geometry", "boundary"),
}


class UnreadableFile(ValueError):
    """The file as a whole cannot be read."""


@dataclass
class Row:
    number: int
    raw: dict
    farm_id: str | None = None
    declared_ha: float | None = None
    geom: shapely.Geometry | None = None
    findings: list[tuple[str, str, str]] = field(default_factory=list)

    def flag(self, rule: str, severity: str, detail: str) -> None:
        self.findings.append((rule, severity, detail))


def read(text: str) -> list[Row]:
    text = text.lstrip("\ufeff").strip()
    rows = _read_geojson(text) if text.startswith("{") else _read_csv(text)
    if not rows:
        raise UnreadableFile("The file has no farms in it")
    return rows


def _read_csv(text: str) -> list[Row]:
    reader = csv.DictReader(io.StringIO(text))
    columns = {}
    for name in reader.fieldnames or []:
        key = re.sub(r"[^a-z]", "", name.lower())
        for ours, aliases in ALIASES.items():
            if key in aliases:
                columns.setdefault(ours, name)
    if "wkt" not in columns and not {"lat", "lon"} <= columns.keys():
        raise UnreadableFile("No latitude and longitude columns, and no outline column")

    rows = []
    for number, raw in enumerate(reader, start=1):
        raw.pop(None, None)  # extra cells beyond the header
        cell = {ours: (raw.get(name) or "").strip() for ours, name in columns.items()}
        row = Row(number, raw, farm_id=cell.get("farm_id") or None)
        row.declared_ha = _area(row, cell)
        if cell.get("wkt"):
            _set_outline(row, cell["wkt"])
        else:
            _set_point(row, cell.get("lat", ""), cell.get("lon", ""))
        rows.append(row)
    return rows


def _read_geojson(text: str) -> list[Row]:
    try:
        # Keep numbers as text long enough to count their decimals.
        document = json.loads(text, parse_float=_Decimal)
        features = document["features"]
    except (ValueError, KeyError) as error:
        raise UnreadableFile("Not a GeoJSON FeatureCollection") from error

    rows = []
    for number, feature in enumerate(features, start=1):
        properties = feature.get("properties") or {}
        cell = {}
        for name, value in properties.items():
            key = re.sub(r"[^a-z]", "", name.lower())
            for ours in ("farm_id", "ha", "acres"):
                if key in ALIASES[ours] and value is not None:
                    cell.setdefault(ours, str(value))
        row = Row(number, properties, farm_id=cell.get("farm_id"))
        row.declared_ha = _area(row, cell)
        try:
            geom = shape(feature["geometry"])
            numbers = [n.text for n in _numbers(feature["geometry"]["coordinates"])]
            _accept(row, geom, numbers)
        except (KeyError, TypeError, AttributeError, ValueError, shapely.errors.ShapelyError):
            row.flag("no_location", "block", "Location is missing or cannot be read")
        rows.append(row)
    return rows


class _Decimal(float):
    def __new__(cls, text):
        value = super().__new__(cls, text)
        value.text = text
        return value


def _numbers(coordinates):
    for item in coordinates:
        if isinstance(item, list):
            yield from _numbers(item)
        elif isinstance(item, _Decimal):
            yield item


def _area(row: Row, cell: dict) -> float | None:
    for unit, factor in (("ha", 1.0), ("acres", ACRE_HA)):
        if cell.get(unit):
            try:
                value = float(cell[unit].replace(",", "")) * factor
            except ValueError:
                value = math.nan
            if math.isfinite(value) and value > 0:
                return value
            row.flag("bad_area", "review", f"Area {cell[unit]!r} is not a positive number")
            return None
    return None


def _set_point(row: Row, lat: str, lon: str) -> None:
    if not lat or not lon:
        row.flag("no_location", "block", "No location given")
        return
    try:
        point = Point(float(lon), float(lat))
    except ValueError:
        row.flag("no_location", "block", f"Cannot read location {lat!r}, {lon!r}")
        return
    _accept(row, point, [lat, lon])


def _set_outline(row: Row, wkt: str) -> None:
    try:
        geom = shapely.from_wkt(wkt)
    except shapely.errors.ShapelyError:
        row.flag("no_location", "block", "Outline cannot be read")
        return
    _accept(row, geom, re.findall(r"-?\d+\.\d+", wkt))


def _accept(row: Row, geom, numbers: list[str]) -> None:
    if geom is None or geom.is_empty or not all(map(math.isfinite, geom.bounds)):
        row.flag("no_location", "block", "Location is empty")
        return
    if geom.geom_type not in ("Point", "Polygon", "MultiPolygon"):
        row.flag("no_location", "block", f"A {geom.geom_type} is not a farm location")
        return
    if (geom.bounds[0], geom.bounds[1]) == (0, 0) and geom.geom_type == "Point":
        row.flag("no_location", "block", "Location is 0, 0, which phones save when GPS fails")
        return
    row.geom = shapely.force_2d(geom)

    # Spreadsheets drop trailing zeros, so 36.951230 arrives as 36.95123. Judging by the
    # most precise number avoids blaming a farm for one lost zero.
    decimals = max((len(n.partition(".")[2]) for n in numbers), default=0)
    if decimals < 6:
        row.flag("low_precision", "review", f"Location has {decimals} decimals. EUDR asks for 6")
