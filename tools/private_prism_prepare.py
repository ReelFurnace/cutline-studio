"""Offline-only journal preparation in the already isolated Settings workspace.

No signer, account pricing, key resolution, reservation, launch, or automatic enrollment.
"""
import os
from pathlib import Path
import sys


def prepare():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from private_prism_launch import startup, check
    startup()
    check([line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]]
          == ["lo"])

    def offline(event, _args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                             "os.fork", "os.system", "urllib.Request")):
            raise PermissionError("Offline preparation only")

    sys.addaudithook(offline)
    print(*initialize(Path.cwd()), sep=" ")


def initialize(root):
    from private_prism_launch import check, private, journal, HOME
    from cutline.v3.director_runner import instance_digest
    from cutline.provider_settings import _eligible
    from cutline.v3.director import ModelRequest
    from tools.v3_prism_quote import _wire, prism

    # Explicit single-use isolated layout, never infer production/self-enroll.
    private(root)
    workspace, controls = root / "workspace", root / "controls"
    for path in (workspace, controls):
        private(path)
        check(not path.is_relative_to(HOME) and not HOME.is_relative_to(path))
    check({file.name for file in controls.iterdir()} == {"admission.lock", "epoch"})
    service = journal(workspace)
    with service.store.tx(False) as cx:
        source, version, models = _eligible(cx, None, False)
        check(source == "workspace" and models["text"] == prism.MODEL and version
              and cx.execute("SELECT count(*) FROM cutline_provider_versions").fetchone()[0] == 1
              and cx.execute("SELECT count(*) FROM owner_workspaces").fetchone()[0] == 1)
        for table in ("runs", "v3_runs", "v3_spend_reservations", "budget_records",
                      "cutline_account_provider_versions", "v3_director_jobs", "v3_director_contexts"):
            check(not cx.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone())
    brief, candidate = prism.prism()
    revision = service.create_context({"request_id": "prism-source", "sources": brief.pop("sources")})
    job = service.create_job({"request_id": "prism-job", "mode": "offline_import", "brief": brief,
                              "source_context_revision_id": revision["revision_id"],
                              "responses": [prism.canonical(candidate)]})["job_id"]
    check(service.execute(job)["state"] == "valid_draft")
    saved = service.view(job, include_evidence=True)["attempts"]
    check(len(saved) == 1)
    _wire(ModelRequest(**saved[0]["intent"]["request"]))
    print("Inventory only; not enrolled, reserved or sent.")
    return job, instance_digest(workspace, controls)


if __name__ == "__main__":
    try:
        prepare()
    except BaseException:
        print("Preparation refused. Preserve state; do not retry in place.")
        sys.exit(1)
