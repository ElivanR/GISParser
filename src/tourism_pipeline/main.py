import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from .connectors import SOURCES, bounds, clean
from .reports import export
from .storage import database, dispatch, enqueue, initialize, recover, status
from .worker import execute


def main():
    parser = argparse.ArgumentParser(description="Сбор туристических данных")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("demo", "export"):
        sub = commands.add_parser(action)
        sub.add_argument("--out", type=Path, help="Новая папка с результатами")
        if action == "export":
            sub.add_argument("jobs", nargs="+", help="UUID завершённых заданий")
    commands.add_parser("init")
    commands.add_parser("dispatch")
    commands.add_parser("status").add_argument("job")
    for action in ("run", "submit"):
        sub = commands.add_parser(action)
        sub.add_argument("source", choices=SOURCES)
        sub.add_argument("inputs", nargs="*", help="Пути или URL")
        sub.add_argument("--territory", required=True)
        sub.add_argument("--bbox", nargs=4, type=float, metavar=("S", "W", "N", "E"))
        sub.add_argument("--allow-html", action="store_true")
    args = parser.parse_args()
    if args.action in ("demo", "export"):
        folder = args.out or Path("results") / datetime.now().strftime(
            f"{args.action}_%Y%m%d_%H%M%S_%f"
        )
        try:
            if args.action == "demo":
                print(export(folder))
            else:
                print(export(folder, database(), args.jobs))
        except (OSError, ValueError, SQLAlchemyError) as error:
            parser.error(str(error))
        return
    db = database()
    if args.action == "init":
        initialize(db)
        return
    if args.action == "dispatch":
        from .broker import publish

        while True:
            try:
                recover(db)
                dispatch(db, publish)
            except Exception:
                logging.getLogger(__name__).exception("Ошибка диспетчера")
            time.sleep(5)
    if args.action == "status":
        job = args.job
    else:
        if args.source in ("overpass", "osm_map"):
            try:
                bounds(args.bbox or [])
            except ValueError:
                parser.error("Укажите --bbox юг запад север восток")
            if args.source == "overpass" and not args.inputs:
                args.inputs = ["https://overpass-api.de/api/interpreter"]
        if not args.inputs or not args.territory.strip():
            parser.error("Укажите входные данные и код территории")
        inputs = [
            x if x.startswith(("http://", "https://")) else str(Path(x).resolve())
            for x in args.inputs
        ]
        spec = {
            "source": args.source,
            "territory": clean(args.territory),
            "inputs": inputs,
            "bbox": args.bbox,
            "allow_html": args.allow_html,
        }
        if args.action == "run":
            initialize(db)
        job = enqueue(db, spec)
        if args.action == "submit":
            print(job)
            return
        print(job, flush=True)
        while True:
            recover(db)
            row = status(db, job)
            if row["status"] in ("COMPLETED", "FAILED"):
                break
            if row["status"] == "QUEUED":
                execute(db, job, row["version"], "local", [row["queue"]])
            else:
                time.sleep(1)
    row = dict(status(db, job))
    for field in ("stats", "spec"):
        if row[field]:
            row[field] = json.loads(row[field])
    print(json.dumps(row, ensure_ascii=False, indent=2))
    if row["status"] == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
