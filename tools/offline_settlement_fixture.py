"""Runnable #78 operator walkthrough, isolated from Studio and real account data."""
import argparse
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from cutline.db import Store
from cutline.v3.costing import BudgetLedger, CATEGORIES, Charge, Quote, Tariff
from cutline.v3.offline_settlement import FixtureEvidence, OfflineSettlement


def emit(label, value):
    print(label + ": " + json.dumps(value, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("confirmed-charge", "confirmed-non-charge", "continued-hold"))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="cutline-offline-settlement-") as folder:
        ledger = BudgetLedger(Store(Path(folder) / "generated"), "fixture-operator/default")
        attempt = "fixture:operator-walkthrough"
        now = int(time.time())
        tariff = Tariff("synthetic", "v1", "operation", 700000, evidence_ref="fixture:evidence")
        q = Quote(ledger.scope, "synthetic-run", "synthetic-revision", "a"*64, "synthetic-registry",
                  (Charge("one", "video", tariff, 1, 1, 1),),
                  tuple((c, "Outside the synthetic walkthrough operation.") for c in sorted(CATEGORIES-{"video"})),
                  now, now+300)
        ledger.reserve(q, attempt_id=attempt, approved_cents=70, run_cap_cents=100,
                       credential_version="fixture-pin", provider_model="fixture-motion")
        # Seed a historical accepted/uncertain scenario without calling anything.
        ledger.mark_dispatching(attempt)
        ledger.record_outcome(attempt, state="uncertain", receipt_ref="fixture-private-receipt")
        with ledger.store.tx(False) as cx:
            binding = OfflineSettlement.binding(ledger._row(cx, attempt))
        evidence = FixtureEvidence("fixture-witness", binding, ("confirmed_no_charge" if args.case == "confirmed-non-charge"
                                                       else args.case.replace("-", "_")),
                                   42 if args.case == "confirmed-charge" else 0,
                                   now if args.case == "confirmed-charge" else None,
                                   "The isolated fixture provides verified synthetic evidence.")
        svc = OfflineSettlement(ledger, actor="fixture-local-console", evidence=(evidence,),
                                preview_key=secrets.token_bytes(32))
        emit("Inspect", svc.audit(attempt))
        preview = svc.preview(attempt, evidence.evidence_id)
        emit("Preview", {k: v for k,v in preview.items() if not k.endswith("_digest")})
        print("Type APPLY FIXTURE to commit this synthetic decision only.", flush=True)
        try:
            confirmed = input()
        except EOFError:
            confirmed = ""
        if confirmed != "APPLY FIXTURE":
            print("Not committed. The temporary fixture will be removed.")
            return 1
        amt = svc.commit(attempt,evidence.evidence_id,preview["version"],
                         preview["before_digest"],preview["preview_digest"])
        emit("Committed", amt)
        emit("Redacted audit", svc.audit(attempt))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
