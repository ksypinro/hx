import argparse

from .report import render

ap = argparse.ArgumentParser(prog="ledger")
sub = ap.add_subparsers(dest="cmd", required=True)
r = sub.add_parser("report")
r.add_argument("file")
r.add_argument("--month")
args = ap.parse_args()
print(render(args.file, args.month))
