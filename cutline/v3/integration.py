"""Bridge V3 to the existing authenticated studio and one shared worker.

Installing a capacity reader is unconditional: disabling new local generation
must never erase the capacity of retained or uncertain V3 work.
"""
from contextlib import contextmanager
import os
import uuid

from ..admission import AuthorityUnavailable, ConfirmedNonAdmission
from ..db import Conflict
from ..engine import Engine
from .motion_preview import MotionPreviewAPI
from .private_gain_revision import GAIN_PARK_REASON, is_parked_gain_admission
from .execution import TrustedScope
from .render import offline_handlers
from .store import V3Store
from .worker import Worker


def reservation_id(request_id):
    """Map a bounded API id to the legacy authority's UUID namespace."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "cutline:v3:request:" + request_id))


def capacity_snapshot(store):
    with store.tx(False, timeout=0.1) as cx:
        tables = {row[0] for row in cx.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('v3_workspace','v3_runs','v3_nodes')")}
        if not tables:
            return {}
        if tables != {"v3_workspace", "v3_runs", "v3_nodes"}:
            raise AuthorityUnavailable("Saved V3 capacity data is incomplete. Restore it before admitting work.")
        identity = cx.execute("SELECT workspace_id,schema_version FROM v3_workspace WHERE singleton=1").fetchone()
        if identity is None or identity["schema_version"] != 1 or identity["workspace_id"] != store.workspace_id:
            raise AuthorityUnavailable("The saved V3 capacity contract is unsupported.")
        rows = cx.execute("SELECT r.id,r.state,r.request_id,r.public_error,"
            "EXISTS(SELECT 1 FROM v3_nodes n WHERE n.run_id=r.id "
            "AND n.state IN ('dispatching','accepted','uncertain')) AS unresolved FROM v3_runs r").fetchall()
        rows = [row for row in rows if not (
            row["state"] == "hold" and row["public_error"] == GAIN_PARK_REASON and not row["unresolved"]
            and is_parked_gain_admission(cx, row["id"]))]
    return {row["id"]: {"active": row["state"] in ("queued", "running") or bool(row["unresolved"]),
                        "request_id": reservation_id(row["request_id"])} for row in rows}


def install(studio):
    studio.v3_offline_enabled = os.getenv("CUTLINE_V3_OFFLINE") == "1"
    studio.v3_local_render_recovery = os.getenv("CUTLINE_V3_LOCAL_RENDER_RECOVERY") == "1"
    # The spending GET uses this fixed startup flag; a request cannot override it.
    studio.store.suggestion_spending_read_enabled = studio.v3_offline_enabled
    studio.v3_review_ui_enabled = studio.v3_offline_enabled and os.getenv("CUTLINE_V3_REVIEW_UI") == "1"
    studio.v3_export_technical_status_enabled = (studio.v3_review_ui_enabled
        and not studio.accounts.public_signup and not studio.live.deployment_enabled)
    studio.v3_compiled_storyboard_enabled = (studio.v3_export_technical_status_enabled
        and os.getenv("CUTLINE_V3_REVIEW_STORYBOARD") == "1")
    studio.v3_director_journal_enabled = studio.v3_offline_enabled and os.getenv("CUTLINE_V3_DIRECTOR_JOURNAL") == "1"
    studio.v3_repair_selection_enabled = (studio.v3_offline_enabled
        and os.getenv("CUTLINE_V3_REPAIR_SELECTION") == "1" and not studio.accounts.public_signup
        and not studio.live.deployment_enabled)
    studio.v3_long_silent_enabled = (studio.v3_offline_enabled
        and os.getenv("CUTLINE_V3_LONG_SILENT_RENDER") == "1" and not studio.accounts.public_signup
        and not studio.live.deployment_enabled)
    studio.v3_quiet_join_mix_enabled = (studio.v3_review_ui_enabled
        and os.getenv("CUTLINE_V3_QUIET_JOINS") == "1"
        and not studio.accounts.public_signup and not studio.live.deployment_enabled)
    studio.v3_repair_quote_rehearsal_epoch = None
    if (studio.v3_review_ui_enabled and studio.v3_repair_selection_enabled
            and os.getenv("CUTLINE_V3_REPAIR_QUOTE_REHEARSAL") == "1"):
        # A fresh process or Studio instance may not activate prior test
        # acknowledgements. The durable records are only historical audit.
        from .execution import digest_json
        studio.v3_repair_quote_rehearsal_epoch = digest_json({"boot": uuid.uuid4().hex})
    studio.v3_private_native_readback = None
    studio.v3_offline_normalization = None
    if (studio.v3_review_ui_enabled and not studio.accounts.public_signup and not studio.live.deployment_enabled
            and os.getenv("CUTLINE_V3_OFFLINE_NORMALIZATION_REVIEW") == "1"):
        from .offline_normalization_review import OfflineNormalizationReview
        studio.v3_offline_normalization = OfflineNormalizationReview.from_startup(os.environ, studio.store.root)
    if (studio.v3_review_ui_enabled and not studio.accounts.public_signup
            and not studio.live.deployment_enabled and (os.getenv("CUTLINE_V3_PRIVATE_EXPORT_VAULT")
                 or os.getenv("CUTLINE_V3_PRIVATE_GAIN_REVIEW_PACKET")
                 or os.getenv("CUTLINE_V3_PRIVATE_NARRATED_DISSOLVE_REVIEW_PACKET"))):
        from .private_native_readback import PrivateNativeReadback
        studio.v3_private_native_readback = PrivateNativeReadback.from_startup(os.environ, studio.store.root)
    if studio.v3_private_native_readback is not None or studio.v3_offline_normalization is not None:
        from .private_native_readback import install_private_stream_lifetime
        install_private_stream_lifetime(studio)
    studio.tenants.admission.register_kind("v3", 1, capacity_snapshot)
    # Install only the isolated private duration dispatcher, using the same
    # per-instance integration seam as private stream custody. Never change
    # ordinary Studio startup, admission lock, or API parser.
    if (os.getenv("CUTLINE_V3_DIRECTOR_FREEZE") == "1" and studio.v3_director_journal_enabled
            and studio.v3_export_technical_status_enabled and not studio.accounts.public_signup
            and not studio.live.deployment_enabled):
        from .director_duration_wsgi import install as install_private_duration
        install_private_duration(studio, adoption_enabled=os.getenv("CUTLINE_V3_DIRECTOR_NATIVE_DURATION_ADOPT") == "1")


def api_for(studio, member, workspace_id, store):
    @contextmanager
    def admission(request_id, revision_digest, *, new_run, run_id=None, rejection_check=None):
        # Revision ownership and replay equality are checked by V3API/V3Store;
        # queue capacity is independently fenced by the shared authority.
        authority = studio.tenants.admission
        # The optional check is supplied only by a trusted lineage service.
        # Keep the same writer fence across reconciliation and absence checks;
        # an HTTP conflict alone never proves that another request is safe.
        with authority.guard():
            try:
                with authority.slot(member, workspace_id, reservation_id(request_id),
                        kind="v3", version=1, hosted=studio.accounts.public_signup,
                        new_run=new_run, run_id=run_id) as ticket:
                    yield ticket
            except AuthorityUnavailable:
                raise
            except Conflict:
                if rejection_check is None or not new_run or run_id is not None:
                    raise
                authority.sync_workspace(member, workspace_id, store)
                with authority.root.tx(False) as cx:
                    row = cx.execute("SELECT version,state,run_id,new_run FROM admission_slots "
                        "WHERE account=? AND workspace=? AND kind='v3' AND reservation_id=?",
                        (member or "owner", workspace_id, reservation_id(request_id))).fetchone()
                if row is None or tuple(row) != (1, "rejected", None, 1):
                    raise
                with store.tx(False) as cx:
                    if cx.execute("SELECT 1 FROM v3_runs WHERE request_id=?", (request_id,)).fetchone():
                        raise AuthorityUnavailable("The rejected request conflicts with retained work. Preserve the original request.")
                    rejection_check(cx)
                raise ConfirmedNonAdmission(request_id, member or "owner", workspace_id) from None
    api = MotionPreviewAPI(store, TrustedScope(member or "owner", workspace_id),
                 enabled=studio.v3_offline_enabled, admission=admission,
                 director_enabled=studio.v3_director_journal_enabled,
                 repair_selection_enabled=(getattr(studio, "v3_repair_selection_enabled", False) and member is None
                     and not studio.accounts.public_signup and not studio.live.deployment_enabled),
                 long_silent_enabled=_long_silent_worker(studio, member),
                 quiet_join_mix_enabled=(member is None and getattr(studio, "v3_quiet_join_mix_enabled", False)
                    and not studio.accounts.public_signup and not studio.live.deployment_enabled),
                 repair_quote_rehearsal_epoch=(getattr(studio, "v3_repair_quote_rehearsal_epoch", None)
                      if member is None and studio.v3_review_ui_enabled and studio.v3_offline_enabled
                      and studio.v3_repair_selection_enabled and not studio.accounts.public_signup
                      and not studio.live.deployment_enabled else None),
                 private_native_readback=(getattr(studio, "v3_private_native_readback", None)
                     if member is None and workspace_id == "default" and studio.v3_review_ui_enabled
                     and studio.v3_offline_enabled and not studio.accounts.public_signup
                     and not studio.live.deployment_enabled else None),
                 offline_normalization=_offline_normalization(studio, member, workspace_id),
                 export_technical_status_enabled=(member is None
                     and getattr(studio, "v3_export_technical_status_enabled", False)
                     and studio.v3_review_ui_enabled and studio.v3_offline_enabled
                     and not studio.accounts.public_signup and not studio.live.deployment_enabled),
                  offline_recovery_enabled=(member is None and studio.v3_review_ui_enabled
                      and studio.v3_offline_enabled and not studio.accounts.public_signup
                      and not studio.live.deployment_enabled),
                  offline_recovery_guard=(studio.tenants.admission.guard
                      if getattr(studio, "v3_local_render_recovery", False) else None))
    return api


def _offline_normalization(studio, member, workspace_id):
    if (member is None and workspace_id == "default" and getattr(studio, "v3_review_ui_enabled", False)
            and studio.v3_offline_enabled and not studio.accounts.public_signup and not studio.live.deployment_enabled):
        return getattr(studio, "v3_offline_normalization", None)
    return None


def _long_silent_worker(studio, member):
    return (getattr(studio, "v3_long_silent_enabled", False) and member is None
            and not studio.accounts.public_signup and not studio.live.deployment_enabled)


class WorkspaceWorker:
    """One supervisor tick performs at most one engine's work, fairly."""
    def __init__(self, studio, member, workspace_id, store, *, receipt_fixture=None):
        self.legacy = Engine(store, allow_live=studio.live.deployment_enabled)
        if receipt_fixture is not None:
            from .receipt_fixture import _ReceiptWorker
            scope = TrustedScope(member or "owner", workspace_id)
            if (type(receipt_fixture) is not _ReceiptWorker or not studio.v3_offline_enabled
                    or studio.live.deployment_enabled or receipt_fixture.store.legacy is not store
                    or receipt_fixture.store.scope != scope):
                raise Conflict("The receipt fixture needs its original offline workspace.")
            self.v3 = receipt_fixture
        else:
            self.v3 = None
            if studio.v3_offline_enabled:
                scope = TrustedScope(member or "owner", workspace_id)
                long_silent = _long_silent_worker(studio, member)
                from .quiet_join_render_handlers import with_quiet_join_handlers
                handlers = with_quiet_join_handlers(offline_handlers())
                if member is None and not studio.accounts.public_signup and not studio.live.deployment_enabled:
                    from .ordinary_export_handlers import with_ordinary_export_checks
                    handlers = with_ordinary_export_checks(handlers)
                if long_silent:
                    from .long_silent_run import with_long_silent_handlers
                    handlers = with_long_silent_handlers(handlers)
                self.v3 = Worker(V3Store(store, scope, long_silent_worker=long_silent), handlers=handlers)
        self.prefer_v3 = True
        self.private_normalization = _offline_normalization(studio, member, workspace_id)
        self.prefer_normalization = True

    def set_dispatch_guard(self, guard):
        self.legacy.dispatch_guard = guard
        if self.v3 is not None:
            self.v3.dispatch_guard = lambda run_id: guard(run_id, kind="v3", version=1)

    def tick(self):
        if self.v3 is None:
            return self.legacy.tick()
        first, second = (self.v3, self.legacy) if self.prefer_v3 else (self.legacy, self.v3)
        self.prefer_v3 = not self.prefer_v3
        # Share time fairly, but never submit private work to the normal
        # admission/dispatch guard. Its separate worker knows only local nodes.
        if self.private_normalization is None:
            return first.tick() or second.tick()
        prefer_normalization = self.prefer_normalization
        self.prefer_normalization = not prefer_normalization
        if prefer_normalization:
            return self.private_normalization.tick() or first.tick() or second.tick()
        return first.tick() or second.tick() or self.private_normalization.tick()


def worker_factory(studio):
    return lambda member, workspace_id, store: WorkspaceWorker(studio, member, workspace_id, store)
