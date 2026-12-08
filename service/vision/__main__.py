"""Offline batch tool for images on disk, with local coordinate products."""

import argparse
import json
from pathlib import Path
from .batch import assemble
from .pairs import match_pair


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("images", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--sparse-pair",
        action="store_true",
        help="Try two-view parallax as well as a local plane.",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.sparse_pair:
        if len(args.images) != 2:
            parser.error("--sparse-pair expects two images")
        result = match_pair(*args.images, args.out)
    else:
        result = assemble(args.images, args.out)
    (args.out / "registration.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    )
    print(args.out / "registration.json")


if __name__ == "__main__":
    main()
