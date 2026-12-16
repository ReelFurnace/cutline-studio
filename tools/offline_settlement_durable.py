"""No-network durable #78 walkthrough on generated synthetic fixtures only."""
import argparse

from cutline.db import Conflict
from tools.offline_settlement_fixture import emit
from tools.settlement_fixture_authority import ATTEMPT, provision, open_authority


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("provision").add_argument("--observe-untracked", action="store_true")
    for name in ("audit", "settle", "admit"):
        commands.add_parser(name).add_argument("fixture")
    args = parser.parse_args()
    if args.command == "provision":
        # Path is a local handle for the operator, never part of the audit.
        print(provision(observe_untracked=args.observe_untracked))
        return 0
    try:
        with open_authority(args.fixture) as (svc, apply, admit):
            if args.command == "audit":
                emit("Redacted audit", svc.audit(ATTEMPT))
                return 0
            if args.command == "admit":
                emit("Synthetic reservation", admit())
                return 0
            evidence_id = "fixture-known-charge"
            preview = svc.preview(ATTEMPT, evidence_id)
            emit("Preview", {k:v for k,v in preview.items() if not k.endswith("_digest")})
            print("Type APPLY FIXTURE to commit only this synthetic decision.", flush=True)
            try:
                confirmation = input()
            except EOFError:
                confirmation = None
            if confirmation != "APPLY FIXTURE":
                print("Not committed.")
                return 1
            emit("Decision", apply(preview))
            emit("Redacted audit", svc.audit(ATTEMPT))
            return 0
    except (Conflict, OSError, ValueError, KeyError, TypeError):
        print("Fixture held: verified authority, scope, checkpoint or budget was unavailable.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
