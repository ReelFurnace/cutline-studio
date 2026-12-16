"""Compatibility is a reader contract. No provider calls, live rows or credential material."""
import hashlib
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from cutline import saved_contract as contract
from cutline.engine import Engine
import test_run_actions as fixtures


class SavedRunVersions(unittest.TestCase):
    setUp = fixtures.RunActions.setUp
    configure_sessions = fixtures.RunActions.configure_sessions
    store = fixtures.RunActions.store
    payload = fixtures.RunActions.payload
    call = fixtures.RunActions.call
    restart = fixtures.RunActions.restart
    make_run = fixtures.RunActions.make_run
    remove_current_key = fixtures.RunActions.remove_current_key
    resume = fixtures.RunActions.resume

    def snapshot(self, rid):
        with self.store().tx(False) as cx:
            return {name: list(map(tuple,cx.execute("SELECT * FROM "+name+" WHERE "+key+"=? ORDER BY rowid",(rid,))))
                    for name,key in (("runs","id"),("steps","run_id"),("events","run_id"),("budget_records","run_id"))}

    def read_media(self, route):
        seen=[]
        body=b"".join(self.studio({"PATH_INFO":route,"REQUEST_METHOD":"GET","HTTP_COOKIE":self.accounts[0],
            "HTTP_X_CUTLINE_WORKSPACE":self.accounts[0]+"/default","wsgi.input":BytesIO()},lambda st,h:seen.append(st)))
        return seen[0], hashlib.sha256(body).hexdigest()

    def test_legacy_and_explicit_versions_at_real_approval_and_caption_export_routes(self):
        for payload in ({},{"action_version":contract.ACTION}):
            rid,_=self.make_run(accepted=False,later_done=True)
            directory=self.store().root/rid
            for name in ("video.mp4","captions.vtt","video-captioned-v1.mp4"):
                (directory/name).write_bytes(name.encode())
            with self.store().tx() as cx:
                cx.execute("UPDATE runs SET state='review' WHERE id=?",(rid,))
            route="/api/runs/"+rid
            before=self.snapshot(rid)
            original=[self.read_media(route+"/"+name) for name in ("video","captions","video-captioned")]
            self.assertTrue(all(status.startswith("200 ") for status,_ in original))
            deadline=(directory/"video-captioned-v1.mp4").stat().st_mtime_ns
            with patch("cutline.server.captioned_export",side_effect=AssertionError("unknown client cannot render")):
                for value in (None, 1, False, {}, [], "cutline.saved-action.v2"):
                    for suffix in ("/approve","/video-captioned","/resume","/replace"):
                        status,body=self.call(route+suffix,{"action_version":value})
                        self.assertEqual((status,body["error_version"],body["code"]),
                                         (409,contract.ERROR,"UNSUPPORTED_SAVED_ACTION_VERSION"))
            self.assertEqual(before,self.snapshot(rid))
            self.assertEqual((directory/"video-captioned-v1.mp4").stat().st_mtime_ns,deadline)
            self.restart()
            self.assertEqual(before,self.snapshot(rid))
            self.assertEqual(original,[self.read_media(route+"/"+name) for name in ("video","captions","video-captioned")])
            with patch("cutline.server.captioned_export",return_value=None) as exported:
                self.assertEqual(self.call(route+"/video-captioned",payload)[0],200)
                exported.assert_called_once_with(directory)
            self.assertEqual(self.call(route+"/approve",payload)[0],200)
            self.assertEqual(self.store().view(rid)["state"],"approved")

    def test_review_actions_round_trip_top_level_version_without_recovery_eligibility(self):
        rid,_=self.make_run(accepted=False,later_done=True)
        with self.store().tx() as cx:
            cx.execute("UPDATE runs SET state='review' WHERE id=?",(rid,))
        route="/api/runs/"+rid
        status,view=self.call(route)
        self.assertEqual(status,200)
        self.assertFalse(view["actions"]["resume"]["eligible"])
        self.assertEqual(view["action_version"], contract.ACTION)
        payload={"action_version":view["action_version"]}
        with patch("cutline.server.captioned_export",return_value=None) as export:
            self.assertEqual(self.call(route+"/video-captioned",payload)[0],200)
            export.assert_called_once_with(self.store().root/rid)
        self.assertEqual(self.call(route+"/approve",payload)[0],200)
        self.assertEqual(self.store().view(rid)["state"],"approved")

    def test_unknown_saved_shape_holds_before_planning_and_keeps_paid_refs(self):
        rid,_=self.make_run()
        with self.store().tx() as cx:
            row=cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()
            edit=json.loads(row[0]);edit[0]["versioned_future_input"]="synthetic"
            cx.execute("UPDATE runs SET manifest=? WHERE id=?",(json.dumps(edit),rid))
        old=self.snapshot(rid)
        status,body=self.call("/api/runs/"+rid)
        self.assertEqual((status,body["actions"]["resume"]["reason_code"]),(200,"UNSUPPORTED_SAVED_EXECUTION"))
        with self.store().tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?",(rid,))
        with patch("cutline.engine.Live",side_effect=AssertionError("must stay offline")):
            self.assertTrue(Engine(self.store()).tick())
        now=self.snapshot(rid)
        self.assertEqual((now["steps"],now["budget_records"]),(old["steps"],old["budget_records"]))
        self.assertIn("compatible",self.store().view(rid)["public_error"])

    def test_missing_edit_cannot_regenerate_already_purchased_shots(self):
        rid,_=self.make_run()
        with self.store().tx() as cx:
            cx.execute("UPDATE runs SET manifest=NULL WHERE id=?",(rid,))
        saved=self.snapshot(rid)
        self.assertEqual(self.call("/api/runs/"+rid)[1]["actions"]["resume"]["reason_code"],"UNSUPPORTED_SAVED_EXECUTION")
        with self.store().tx() as cx:
            cx.execute("UPDATE runs SET state='queued' WHERE id=?",(rid,))
        with patch("cutline.engine.Live",side_effect=AssertionError("No new plan or purchase")):
            self.assertTrue(Engine(self.store()).tick())
        now=self.snapshot(rid)
        self.assertEqual((now["steps"],now["budget_records"]),(saved["steps"],saved["budget_records"]))

    def test_compact_archive_can_read_only_original_pinned_receipt(self):
        rid,pin=self.make_run()
        store=self.store()
        with store.tx() as cx:
            full=json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()[0])
            shot={k:full[0][k] for k in ("beat","seconds","ceiling","model")}
            cx.execute("UPDATE runs SET manifest=? WHERE id=?",(json.dumps([shot]),rid))
        self.remove_current_key()
        old=self.snapshot(rid)
        p,code,body=self.resume(rid)
        self.assertEqual((code,p["kind"],p["action_version"]),(200,"poll",contract.ACTION),body)
        with patch("cutline.engine.Live",autospec=True) as fake:
            fake.return_value.enabled=False
            fake.return_value.poll.return_value={"id":"original-operation-123","status":"completed"}
            # Explicit recovery of original work is allowed even while new live purchases are paused.
            self.assertTrue(Engine(store,poll_delay=0,allow_live=False).tick())
            self.assertEqual(fake.call_args.kwargs["key"],"offline-not-a-real-provider-key")
            fake.return_value.poll.assert_called_once_with("original-operation-123")
            fake.return_value.submit.assert_not_called()
            fake.return_value.download.assert_not_called()
        now=self.snapshot(rid)
        self.assertEqual((now["steps"],now["budget_records"]),(old["steps"],old["budget_records"]))
        with store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT provider_key_version FROM runs WHERE id=?",(rid,)).fetchone()[0],pin)
        self.assertFalse((store.root/rid/"video.mp4").exists())
        self.assertEqual(store.view(rid)["state"],"hold")

    def test_compact_receipt_without_stored_recovery_intent_respects_both_live_gates(self):
        rid,_=self.make_run()
        store=self.store()
        with store.tx() as cx:
            full=json.loads(cx.execute("SELECT manifest FROM runs WHERE id=?",(rid,)).fetchone()[0])
            cx.execute("UPDATE runs SET manifest=?,recovery_only=0 WHERE id=?",
                       (json.dumps([{k:full[0][k] for k in ("beat","seconds","ceiling","model")}]),rid))
        for workspace_live,deployment_live in ((False,True),(True,False)):
            with self.subTest(workspace_live=workspace_live,deployment_live=deployment_live):
                with store.tx() as cx:
                    cx.execute("UPDATE runs SET state='queued' WHERE id=?",(rid,))
                before=self.snapshot(rid)
                with patch("cutline.engine.Live",autospec=True) as fake:
                    fake.return_value.enabled=deployment_live
                    self.assertTrue(Engine(store,poll_delay=0,allow_live=workspace_live).tick())
                    fake.return_value.poll.assert_not_called()
                    fake.return_value.submit.assert_not_called()
                    if not workspace_live:
                        fake.assert_not_called()
                self.assertEqual(store.view(rid)["state"],"hold")
                after=self.snapshot(rid)
                for name in ("steps","budget_records"):
                    self.assertEqual(after[name],before[name])
                with store.tx(False) as cx:
                    self.assertEqual(cx.execute("SELECT count(*) FROM legacy_video_poll_cursor WHERE run_id=?",(rid,)).fetchone()[0],0)

    def test_newer_fields_are_never_dropped_or_interpreted_by_older_action(self):
        for action in contract.FIELDS:
            self.assertEqual(contract.validate_versions({"new_option":False},action)["code"],"UNSUPPORTED_SAVED_ACTION_FIELDS")
        for encoded in (b'{"action_version":null,"action_version":"cutline.saved-action.v1"}', b'[]', b'{"ceiling":NaN}'):
            with self.assertRaises(ValueError):
                contract.decode_action(encoded)

    def test_named_script_quote_claims_match_before_admission(self):
        from cutline.db import SCRIPT_JSON_FAILURE
        self._check_replacement("script",SCRIPT_JSON_FAILURE)

    def test_narration_quote_omits_kind_and_accepts_original_legacy_form(self):
        from cutline.db import NARRATION_FORMAT_FAILURE
        self._check_replacement("narration 1",NARRATION_FORMAT_FAILURE)

    def _check_replacement(self,step,reason):
        def quoted(step,reason):
            status,data=self.call("/api/runs",self.payload())
            self.assertEqual(status,201,data)
            rid=data["id"]
            store=self.store()
            with store.tx() as cx:
                cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
            store.step(rid,step,0,"gemini",10);store.dispatch(rid,step)
            store.transition(rid,step,"rejected",reason=reason);store.hold(rid,reason)
            quote=self.call("/api/runs/"+rid)[1]["actions"]["replace"]["quote"]
            self.assertEqual(quote["name"],step)
            return rid,quote
        rid,quote=quoted(step,reason)
        before=self.snapshot(rid)
        with self.store().tx(False) as cx:
            before_history=[tuple(r) for r in cx.execute("SELECT * FROM replaced_script_attempts")], [
                tuple(r) for r in cx.execute("SELECT * FROM replaced_narration_attempts")]
        missing_kind={k:v for k,v in quote.items() if k!="kind"}
        invalid=[{**quote,"name":v} for v in ("some other step",None,False)] + [
            {**quote,"ceiling":v} for v in (11,10.0,True)] + [
            {**quote,"kind":None}, {**quote,"kind":"other"}]
        if "kind" in quote:
            invalid.append(missing_kind)
        with patch.object(self.studio.tenants.admission,"slot",side_effect=AssertionError("no admission before terms match")):
            for candidate in invalid:
                with self.subTest(step=step,candidate=candidate):
                    code,error=self.call("/api/runs/"+rid+"/replace",{**candidate,"confirmed":True})
                    self.assertEqual((code,error["error_version"]),(409,contract.ERROR))
        self.assertEqual(before,self.snapshot(rid))
        with self.store().tx(False) as cx:
            self.assertEqual(before_history,([tuple(r) for r in cx.execute("SELECT * FROM replaced_script_attempts")],
                [tuple(r) for r in cx.execute("SELECT * FROM replaced_narration_attempts")]))
        # New exact echo and the real legacy no-name, no-version form both work.
        accepted=quote if step=="script" else {k:v for k,v in quote.items() if k not in ("name","action_version","quote_version")}
        code,body=self.call("/api/runs/"+rid+"/replace",{**accepted,"confirmed":True})
        self.assertEqual(code,200,body)
        self.assertEqual(self.store().view(rid)["exposure"],10)

    def test_versioned_replacement_agreement(self):
        for wrong in (None,False,2,"cutline.replacement-quote.v2"):
            self.assertIsNotNone(contract.validate_versions({"action_version":contract.ACTION,"quote_version":wrong},"replace"))
        for ambiguous in ({"action_version":contract.ACTION},{"quote_version":contract.QUOTE}):
            self.assertIsNotNone(contract.validate_versions(ambiguous,"replace"))
        self.assertIsNone(contract.validate_versions({"action_version":contract.ACTION,"quote_version":contract.QUOTE},"replace"))
        self.assertIsNone(contract.validate_versions({},"replace"))

class ArchivedRunMigration(unittest.TestCase):
    def test_predecessor_reader_and_current_wsgi_preserve_media_story_and_exposure(self):
        from base64 import b64encode
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from cutline.db import Store
        from cutline.server import Studio
        from test_budget_contract import legacy_db

        with TemporaryDirectory() as folder, patch.dict("os.environ",{},clear=True):
            old = legacy_db.Store(folder)
            rid = old.create("Legacy migration fixture","Kore","live",400)
            media = {key: (filename, ("synthetic paid "+key).encode()) for key, filename in
                    (("video","video.mp4"),("captions","captions.vtt"),("video-captioned","video-captioned-v1.mp4"))}
            original=Path(folder)/rid
            original.mkdir()
            for name,value in media.values():
                (original/name).write_bytes(value)
            manifest=[{"beat":i,"text":f"story {i}","prompt":f"scene {i}","frames":90,
                       "seconds":3,"ceiling":24,"model":"historical-model"} for i in range(1,5)]
            with old.tx() as cx:
                cx.execute("UPDATE runs SET state='running',manifest=? WHERE id=?",(json.dumps(manifest),rid))
            old.step(rid,"shot 1",11,"gemini_omni",24)
            old.dispatch(rid,"shot 1")
            old.transition(rid,"shot 1","accepted",receipt="archived-operation")
            old.transition(rid,"shot 1","done",artifact="shot-1.mp4")
            (original/"shot-1.mp4").write_bytes(b"paid motion fixture")
            with old.tx() as cx:
                cx.execute("UPDATE runs SET state='review' WHERE id=?",(rid,))
            historical=old.view(rid)
            self.assertNotIn("action_version",historical)
            def retained(store):
                with store.tx(False) as cx:
                    return {t:[tuple(row) for row in cx.execute("SELECT * FROM "+t)] for t in ("steps","budget_records")}
            ledger=retained(old)
            hashes={file.name:hashlib.sha256(file.read_bytes()).hexdigest() for file in original.iterdir() if file.is_file()}
            new=Store(folder,require_existing=True)
            app=Studio(new,"offline-password")
            def get(path):
                status=[]
                out=b"".join(app({"PATH_INFO":path,"REQUEST_METHOD":"GET","wsgi.input":BytesIO(),
                    "HTTP_AUTHORIZATION":"Basic "+b64encode(b"owner:offline-password").decode()},lambda s,h:status.append(s)))
                self.assertEqual(status,["200 OK"])
                return out
            route="/api/runs/"+rid
            visible=json.loads(get(route))
            self.assertEqual((visible["storyboard"],visible["exposure"]),(historical["storyboard"],24))
            self.assertEqual(visible["execution_revision_id"],rid)
            self.assertFalse(visible["actions"]["resume"]["eligible"])
            for key,(name,value) in media.items():
                self.assertEqual(hashlib.sha256(get(route+"/"+key)).hexdigest(),hashes[name])
            self.assertEqual(hashes,{file.name:hashlib.sha256(file.read_bytes()).hexdigest() for file in original.iterdir() if file.is_file()})
            self.assertEqual(ledger,retained(new))

class FutureWorkerRevision(unittest.TestCase):
    # Borrow the existing fixture producer, not the older reader's assertions.
    from test_v3_duration_intent_integration import IntentBoundary as _Fixture
    setUp=_Fixture.setUp
    sealed_workspace=_Fixture.sealed_workspace

    def test_future_graph_and_attempt_remain_opaque_across_recovery_and_claim(self):
        from cutline.v3.store import V3Store, UnsupportedSavedRevision
        from test_v3_duration_intent_integration import snapshot
        probe=self.sealed_workspace(1)
        v3=V3Store(probe,self.scope)
        with probe.tx() as cx:
            node=cx.execute("SELECT node_id FROM v3_nodes ORDER BY ordinal LIMIT 1").fetchone()[0]
            cx.execute("UPDATE v3_nodes SET state='running' WHERE node_id=?",(node,))
        before=snapshot(probe)
        with self.assertRaises(UnsupportedSavedRevision):
            v3.load_revision("future-run")
        v3.recover_interrupted()
        self.assertIsNone(v3.claim_next("future-run"))
        self.assertEqual(snapshot(probe),before)

    def test_restored_partial_graph_never_resets_an_existing_attempt(self):
        from cutline.v3.store import V3Store
        from test_v3_duration_intent_integration import snapshot
        root=self.root
        for phase in ("running","dispatching"):
            for mismatch in ("missing node","kind","digest","dependencies"):
                with self.subTest(phase=phase,mismatch=mismatch):
                    self.root=root/(phase+"-"+mismatch)
                    probe=self.sealed_workspace(1,future_schema=False)
                    store=V3Store(probe,self.scope)
                    claim=store.claim_next("future-run")
                    self.assertIsNotNone(claim)
                    if phase=="dispatching":
                        store.record_fixture_dispatch(claim)
                    # Model an incomplete/mixed restore in a disposable local store.
                    with probe.tx() as cx:
                        nid=cx.execute("SELECT node_id FROM v3_nodes WHERE node_id!=? ORDER BY ordinal LIMIT 1",
                                       (claim.node_id,)).fetchone()[0]
                        query={"missing node":"DELETE FROM v3_nodes WHERE node_id=?",
                               "kind":"UPDATE v3_nodes SET kind='different' WHERE node_id=?",
                               "digest":"UPDATE v3_nodes SET request_digest='other' WHERE node_id=?",
                               "dependencies":"UPDATE v3_nodes SET dependencies='null' WHERE node_id=?"}[mismatch]
                        cx.execute(query,(nid,))
                    before=snapshot(probe)
                    store.recover_interrupted()
                    self.assertEqual(snapshot(probe),before)
                    with probe.tx(False) as cx:
                        attempts=[tuple(row) for row in cx.execute("SELECT * FROM v3_attempts ORDER BY id")]
                        nodes=[tuple(row) for row in cx.execute("SELECT * FROM v3_nodes ORDER BY node_id")]
                        self.assertEqual(cx.execute("SELECT state FROM v3_attempts WHERE id=?",(claim.attempt_id,)).fetchone()[0],phase)
                    self.assertIsNone(store.claim_next("future-run"))
                    with probe.tx(False) as cx:
                        self.assertEqual(attempts,[tuple(row) for row in cx.execute("SELECT * FROM v3_attempts ORDER BY id")])
                        self.assertEqual(nodes,[tuple(row) for row in cx.execute("SELECT * FROM v3_nodes ORDER BY node_id")])
                        row=cx.execute("SELECT state,public_error FROM v3_runs").fetchone()
                        self.assertEqual(row["state"],"hold")
                        self.assertIn("EXECUTION_RECORD_INVALID",row["public_error"])
