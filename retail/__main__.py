"""显式导入官方数据，或将业务状态导出为官方 JSON。"""
import argparse
import json
from pathlib import Path

from retail.retail_store import RetailStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("import")
    init.add_argument("--seed", required=True, type=Path)
    init.add_argument("--db", required=True, type=Path)
    export = commands.add_parser("export")
    export.add_argument("--db", required=True, type=Path)
    export.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "import":
        RetailStore(args.db, args.seed)
    else:
        snapshot = RetailStore(args.db).business_snapshot()
        with args.out.open("x", encoding="utf8") as target:
            json.dump(snapshot, target, ensure_ascii=False)


if __name__ == "__main__":
    main()

