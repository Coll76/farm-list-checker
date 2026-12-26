import argparse
import json
import sys
from pathlib import Path

from . import db
from .readers import UnreadableFile, read


def main() -> None:
    parser = argparse.ArgumentParser(prog="farmcheck")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the tables")
    forest = commands.add_parser("load-forest", help="replace the forest layers from GeoJSON")
    forest.add_argument("file", type=Path)
    check = commands.add_parser("check", help="check a CSV or GeoJSON farm list")
    check.add_argument("file", type=Path)
    check.add_argument("--region", choices=db.REGIONS, default="KE")
    args = parser.parse_args()

    with db.connect() as conn:
        if args.command == "migrate":
            print("Applied:", ", ".join(db.migrate(conn)) or "nothing new")
        elif args.command == "load-forest":
            print("Loaded", db.load_forest(conn, json.loads(args.file.read_text())), "shapes")
        else:
            try:
                rows = read(args.file.read_text(encoding="utf-8-sig"))
            except UnreadableFile as error:
                sys.exit(str(error))
            list_id = db.save_list(conn, args.file.name, args.region, rows)
            for plot in db.plots(conn, list_id, None, 0, 1000):
                reasons = "; ".join(f["detail"] for f in plot["findings"])
                farm = plot["farm_id"] or "-"
                print(f"{plot['row_number']:>5}  {farm:<10} {plot['status']:<8} {reasons}")
            print(json.dumps(db.summary(conn, list_id), default=str, indent=2))
