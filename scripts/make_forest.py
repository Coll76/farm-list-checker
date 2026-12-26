# /// script
# requires-python = ">=3.12"
# dependencies = ["rasterio>=1.4"]
# ///
"""Cut a small area out of the public forest maps and save it as GeoJSON for load-forest.

    uv run scripts/make_forest.py --jrc JRC_GFC2020.tif --loss Hansen_lossyear.tif \\
        --bbox 36.88 -0.62 37.02 -0.50 --out data/othaya_forest.geojson

Both inputs can be local files or /vsicurl/ URLs. Pixels become polygons as they are, with no
smoothing, so areas match the maps.
"""

import argparse
import json

import rasterio
from rasterio.features import shapes
from rasterio.windows import Window, from_bounds


def polygons(path, bbox, keep):
    """Yield (value, geometry) for each patch of equal pixels inside bbox that keep accepts."""
    with rasterio.open(path) as source:
        if source.crs.to_epsg() != 4326:
            raise SystemExit(f"{path} is not in EPSG:4326")
        window = from_bounds(*bbox, source.transform).round_offsets().round_lengths()
        window = window.intersection(Window(0, 0, source.width, source.height))
        pixels = source.read(1, window=window)
        transform = source.window_transform(window)
        for geometry, value in shapes(pixels, mask=keep(pixels), transform=transform):
            geometry["coordinates"] = [
                [[round(x, 6), round(y, 6)] for x, y in ring] for ring in geometry["coordinates"]
            ]
            yield int(value), geometry


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--jrc", required=True, help="JRC Global Forest Cover 2020 tile")
    parser.add_argument("--loss", required=True, help="Hansen Global Forest Change lossyear tile")
    parser.add_argument("--bbox", required=True, nargs=4, type=float, metavar=("W", "S", "E", "N"))
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    features = [
        {"type": "Feature", "properties": {}, "geometry": geometry}
        for _, geometry in polygons(args.jrc, args.bbox, lambda p: p == 1)
    ]
    forest = len(features)
    # Hansen stores 1 for 2001, 2 for 2002 and so on. Only loss after 2020 matters here.
    features += [
        {"type": "Feature", "properties": {"year": 2000 + value}, "geometry": geometry}
        for value, geometry in polygons(args.loss, args.bbox, lambda p: p > 20)
    ]
    with open(args.out, "w") as file:
        json.dump(
            {"type": "FeatureCollection", "bbox": args.bbox, "features": features},
            file,
            separators=(",", ":"),
        )
    print(f"{forest} forest patches, {len(features) - forest} loss patches")


if __name__ == "__main__":
    main()
