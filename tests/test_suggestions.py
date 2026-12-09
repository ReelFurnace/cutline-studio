import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO
import json
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet

from cutline import suggestions
from cutline.db import Conflict, DAILY_CAP, MONTHLY_CAP, Store
from cutline.providers import DefiniteRejection, InvalidOutput, Live, ProviderError
from cutline.provider_settings import DEFAULT_MODELS, TEXT_CEILING, save_settings
from cutline.server import Studio
import test_public_accounts


def rss(now=None):
    now = now or datetime.now(timezone.utc)
    fresh, old = format_datetime(now), format_datetime(now - timedelta(days=4))
    return f"""<rss version="2.0"><channel>
      <item><title>Exoplanet weather</title><pubDate>{fresh}</pubDate></item>
      <item><title>exoplanet weather</title><pubDate>{fresh}</pubDate></item>
      <item><title>Old news</title><pubDate>{old}</pubDate></item>
      <item><title>No date</title></item></channel></rss>""".encode()


class TopicSuggestions(TestCase):
    def setUp(self):
        path = TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.root = Store(path.name)
        self.studio = Studio(self.root, "owner-fixture-only")
        env = patch.dict("os.environ", {
            "CUTLINE_ENABLE_TOPIC_SUGGESTIONS": "1", "CUTLINE_ENABLE_LIVE": "0",
            "CUTLINE_GEMINI_KEY": "unused-fixture-key", "CUTLINE_TRENDS_REGION": "IN",
            "CUTLINE_STORAGE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        })
        env.start()
        self.addCleanup(env.stop)
        self.profile = {"name":"Space", "brief":"Science Shorts about the solar system",
                        "voice":"Kore", "cap":400, "language":"English", "audience":"Curious adults"}
        self.root.save_workspace(self.profile)
        self.fetch = Mock(return_value=rss())
        self.adapter = Mock()
        self.adapter.gemini.return_value = [{"text":json.dumps(
            {"signal":1,"title":"The strangest alien forecast",
             "description":"Open with a rainstorm, then explain how astronomers study exoplanet atmospheres."})}]
        self.provider = Mock(return_value=self.adapter)

    def invoke(self, store=None, workspace="default"):
        return suggestions.draft(self.root, store or self.root, workspace, allow_legacy=workspace=="default" and store in (None,self.root),
                                 account=self.root, fetch=self.fetch, live=self.provider)

    def req(self, path="/api/topic-suggestion", *, method="POST", confirmed=True,
            auth=True, intent="studio", scope="default", cookie=""):
        body=json.dumps({"confirmed":confirmed}).encode()
        fields={
            "PATH_INFO":path,"REQUEST_METHOD":method,"CONTENT_LENGTH":str(len(body)),
            "CONTENT_TYPE":"application/json","wsgi.input":BytesIO(body),"HTTP_COOKIE":cookie,
            "HTTP_X_CUTLINE_WORKSPACE":scope,"HTTP_X_CUTLINE_INTENT":intent,
        }
        if auth:
            fields["HTTP_AUTHORIZATION"]="Basic "+base64.b64encode(b"owner:owner-fixture-only").decode()
        statuses=[]
        result=b"".join(self.studio(fields,lambda status,headers:statuses.append(status)))
        return int(statuses[0].split()[0]),json.loads(result)

    def test_current_signals_only_and_no_xml_expansion(self):
        self.assertEqual(suggestions.evidence(rss(),datetime.now(timezone.utc)),["Exoplanet weather"])
        self.assertEqual(suggestions.evidence(rss().replace(b"Exoplanet weather", b"<![CDATA[Exoplanet weather]]>"),
                                             datetime.now(timezone.utc)), ["Exoplanet weather"])
        with self.assertRaises(suggestions.SuggestionUnavailable):
            suggestions.evidence(b"<!DOCTYPE x [<!ENTITY a 'x'>]><rss>&a;</rss>",datetime.now(timezone.utc))

    def test_returns_editable_description_and_counts_account_spend_without_queueing(self):
        result=self.invoke()
        self.assertIn("The strangest alien forecast",result["description"])
        self.assertEqual(result["signal"],"Exoplanet weather")
        self.assertEqual(result["source"],"https://trends.google.com/trending?geo=IN")
        args=self.adapter.gemini.call_args.args
        self.assertEqual(args[0],DEFAULT_MODELS["text"])
        self.assertEqual(json.loads(args[1])["workspace"]["audience"],"Curious adults")
        self.adapter.gemini.assert_called_once()
        self.assertEqual(self.root.list(),[])
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM budget_records").fetchone()[0],0)

    def budget_run(self, store, amount):
        rid=store.create("Fixture for the spending limit","Kore","live",3000)
        with store.tx() as cx:
            cx.execute("UPDATE runs SET state='running' WHERE id=?",(rid,))
        store.step(rid,"script",1,"gemini",amount)
        return rid

    def test_paid_suggestion_reserves_before_call_and_blocks_sibling_generation(self):
        other_id=self.studio.workspaces.create("Different workspace")
        other=self.studio.workspaces.store(other_id)
        run=self.budget_run(other,DAILY_CAP)
        original=self.adapter.gemini.return_value
        def accepted(*args,**kwargs):
            with self.root.tx(False) as cx:
                row=cx.execute("SELECT ceiling,disposition FROM account_suggestion_spend").fetchone()
            self.assertEqual(tuple(row),(TEXT_CEILING,"reserved"))
            return original
        self.adapter.gemini.side_effect=accepted
        self.assertIsNotNone(self.invoke())
        with self.root.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT ceiling,disposition FROM account_suggestion_spend").fetchone()),
                             (TEXT_CEILING,"exposure"))
        with self.assertRaisesRegex(Conflict,"UTC day"):
            other.dispatch(run,"script")

    def test_sibling_generation_denies_suggestion_before_gemini(self):
        other=self.studio.workspaces.store(self.studio.workspaces.create("Different workspace"))
        other.dispatch(self.budget_run(other,DAILY_CAP),"script")
        with self.assertRaisesRegex(Conflict,"UTC day"):
            self.invoke()
        self.provider.assert_not_called()
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_suggestion_spend").fetchone()[0],0)

    def test_uncertain_provider_result_keeps_reservation_across_periods(self):
        self.adapter.gemini.side_effect=ProviderError("offline transport uncertainty")
        with self.assertRaises(suggestions.SuggestionUnavailable):
            self.invoke()
        with self.root.tx() as cx:
            self.assertEqual(tuple(cx.execute("SELECT ceiling,disposition FROM account_suggestion_spend").fetchone()),
                             (TEXT_CEILING,"reserved"))
            cx.execute("UPDATE account_suggestion_spend SET created=0")
        with self.assertRaisesRegex(Conflict,"UTC day"):
            self.root.reserve_topic_suggestion(DAILY_CAP)
        # Isolate the monthly window: the real daily limit would reject first.
        with patch("cutline.db.DAILY_CAP",MONTHLY_CAP+TEXT_CEILING), self.assertRaisesRegex(Conflict,"UTC month"):
            self.root.reserve_topic_suggestion(MONTHLY_CAP)
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_suggestion_spend").fetchone()[0],1)

    def test_timeout_response_explains_hold_without_exposing_private_details_or_retrying(self):
        self.adapter.gemini.side_effect=ProviderError("private transport body with unused-fixture-key")
        draft=suggestions.draft
        with patch("cutline.server.suggestions.draft",
                   side_effect=lambda *a, **kw: draft(*a, **kw, fetch=self.fetch, live=self.provider)):
            with self.assertLogs(level="WARNING"):
                status,payload=self.req()
            self.assertEqual(status,503)
            self.assertEqual(set(payload),{"error"})
            self.assertIn("not a confirmed charge",payload["error"])
            self.assertIn("separate charge",payload["error"])
            self.assertIn("Suggestion charges",payload["error"])
            self.assertEqual(self.req()[0],429)
        self.adapter.gemini.assert_called_once()
        # Restart is not evidence. The attempt stays reserved without leaking
        # its ID, the provider body, the credential, or the workspace brief.
        reopened=Store(self.root.root,require_existing=True)
        with reopened.tx(False) as cx:
            holds=cx.execute("SELECT id,ceiling,disposition FROM account_suggestion_spend").fetchall()
        self.assertEqual(len(holds),1)
        self.assertEqual(tuple(holds[0])[1:],(TEXT_CEILING,"reserved"))
        for sensitive in (holds[0]["id"], "private transport body", "unused-fixture-key", self.profile["brief"]):
            self.assertNotIn(sensitive,payload["error"])

    def test_create_serves_read_only_suggestion_help_without_creating_spend(self):
        auth="Basic "+base64.b64encode(b"owner:owner-fixture-only").decode()
        status=[]
        raw=b"".join(self.studio({"PATH_INFO":"/create","REQUEST_METHOD":"GET",
                                  "HTTP_AUTHORIZATION":auth},
                                 lambda code,headers:status.append(code))).decode()
        self.assertEqual(status,["200 OK"])
        part=raw.split('<details id="suggest-charge-help"',1)
        self.assertEqual(len(part),2)
        help_text=part[1].split("</details>",1)[0]
        self.assertIn("<summary>Suggestion charges</summary>",help_text)
        self.assertIn("Check saved suggestion",help_text)
        self.assertIn("If the studio says the estimate is still reserved",help_text)
        self.assertIn("not a confirmed charge",help_text)
        self.assertIn("cannot tell whether a reservation was made",help_text)
        self.assertIn("A provider rejection does not prove the final billed amount",help_text)
        self.assertIn("API key",help_text)
        self.assertNotRegex(help_text,r"<(?:a|button|form|script|input)\b")
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_suggestion_spend").fetchone()[0],0)

    def test_single_bounded_wire_request_with_thinking_headroom(self):
        with patch("cutline.providers.json_body", return_value={"candidates":[
                {"finishReason":"STOP","content":{"parts":self.adapter.gemini.return_value}}]}) as send:
            result=suggestions.draft(self.root,self.root,"default",allow_legacy=True,
                                     account=self.root,fetch=self.fetch,live=Live)
        self.assertIsNotNone(result)
        send.assert_called_once()
        config=send.call_args.args[1]["generationConfig"]
        self.assertEqual(config["maxOutputTokens"],2048)
        self.assertEqual(config["thinkingConfig"],{"thinkingLevel":"LOW"})
        self.assertEqual(send.call_args.kwargs["timeout"],45)

    def test_confirmed_rejection_settles_exposure_and_shows_actionable_error(self):
        self.adapter.gemini.side_effect=DefiniteRejection("HTTP 429: raw-response-do-not-log")
        draft=suggestions.draft
        with patch("cutline.server.suggestions.draft",
                   side_effect=lambda *a, **kw: draft(*a, **kw, fetch=self.fetch, live=self.provider)):
            with self.assertLogs(level="WARNING") as logs:
                status,response=self.req()
        self.assertEqual(status,503)
        self.assertIn("quota or rate limit",response["error"])
        self.assertNotIn("reserved",response["error"])
        self.assertIn("HTTP 429"," ".join(logs.output))
        self.assertNotIn("raw-response"," ".join(logs.output))
        self.adapter.gemini.assert_called_once()
        with self.root.tx(False) as cx:
            self.assertEqual(tuple(cx.execute("SELECT ceiling,disposition FROM account_suggestion_spend").fetchone()),
                             (TEXT_CEILING,"exposure"))

    def test_confirmed_unusable_gemini_output_is_not_an_unknown_charge(self):
        self.adapter.gemini.side_effect=InvalidOutput("Gemini did not complete generation (MAX_TOKENS).")
        with self.assertLogs(level="WARNING"):
            with self.assertRaisesRegex(suggestions.SuggestionUnavailable,"didn’t finish a usable suggestion"):
                self.invoke()
        self.adapter.gemini.assert_called_once()
        with self.root.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT disposition FROM account_suggestion_spend").fetchone()[0],"exposure")

    def test_rejects_reworded_short_and_excludes_foreign_and_demo_history(self):
        prior="Why are sunsets on Mars blue?"
        self.root.create(prior,"Kore","live",400)
        self.root.create("Fake demo history","Kore","fixture",0)
        other=self.studio.workspaces.create("Another workspace")
        self.studio.workspaces.store(other).create("Private other topic","Kore","live",400)
        self.adapter.gemini.return_value=[{"text":json.dumps(
            {"signal":1,"title":"Why Mars sunsets are blue",
             "description":"Use a red Earth sunset to introduce blue sunsets and compare their atmospheres."})}]
        self.assertIsNone(self.invoke())
        prompt=json.loads(self.adapter.gemini.call_args.args[1])
        self.assertEqual(prompt["recent_run_topics"],[prior])

    def test_no_fabrication_or_second_call(self):
        self.adapter.gemini.return_value=[{"text":'{"signal":2,"title":"Made up trend","description":"This should not be accepted."}'}]
        with self.assertRaises(suggestions.SuggestionUnavailable):
            self.invoke()
        with self.assertRaises(suggestions.SuggestionLimited):
            self.invoke()
        self.adapter.gemini.assert_called_once()

    def test_valid_signal_index_does_not_allow_an_unrelated_brief(self):
        self.adapter.gemini.return_value=[{"text":json.dumps(
            {"signal":1,"title":"How bread rises",
             "description":"Show a close-up of bubbles and explain the chemistry of yeast."})}]
        self.assertIsNone(self.invoke())

    def original_reply(self):
        return [{"text":json.dumps(
            {"signal":0,"title":"A sunrise that takes months",
             "description":"Follow an astronaut on Mercury as daylight creeps across a crater. Use a simple orbit animation to explain why the wait is so long."})}]

    def test_original_idea_when_feed_missing_stale_or_invalid_through_endpoint(self):
        draft=suggestions.draft
        for raw in (ProviderError("private diagnostic"), rss(datetime.now(timezone.utc)-timedelta(days=5)),
                    b"<!DOCTYPE x><rss></rss>"):
            with self.subTest(raw=type(raw).__name__):
                self.adapter.gemini.reset_mock()
                self.adapter.gemini.return_value=self.original_reply()
                self.fetch.side_effect=[raw]
                with self.root.tx() as cx:
                    cx.execute("DELETE FROM topic_suggestion_attempts")
                with patch("cutline.server.suggestions.draft",
                           side_effect=lambda *a, **kw: draft(*a, **kw, fetch=self.fetch, live=self.provider)):
                    status,response=self.req()
                self.assertEqual(status,200)
                idea=response["suggestion"]
                self.assertIn("A sunrise that takes months",idea["description"])
                self.assertIsNone(idea["signal"])
                self.assertIsNone(idea["source"])
                self.adapter.gemini.assert_called_once()
                self.assertEqual(json.loads(self.adapter.gemini.call_args.args[1])["signals"],{})
                self.assertEqual(self.root.list(),[])
        with self.root.tx(False) as cx:
            self.assertEqual([tuple(row) for row in cx.execute(
                "SELECT ceiling,disposition FROM account_suggestion_spend")],[(TEXT_CEILING,"exposure")]*3)

    def test_original_idea_allowed_even_when_trends_exist(self):
        self.adapter.gemini.return_value=self.original_reply()
        result=self.invoke()
        self.assertIsNone(result["source"])
        self.assertIn("Mercury",result["description"])
        self.adapter.gemini.assert_called_once()
        self.assertEqual(json.loads(self.adapter.gemini.call_args.args[1])["signals"],{"1":"Exoplanet weather"})

    def test_original_idea_still_checks_for_duplicate_and_does_not_retry(self):
        self.root.create("A sunrise that takes months","Kore","live",400)
        self.adapter.gemini.return_value=self.original_reply()
        self.assertIsNone(self.invoke())
        self.adapter.gemini.assert_called_once()

    def test_other_workspace_cannot_inherit_a_legacy_environment_key(self):
        other=self.studio.workspaces.create("Research")
        store=self.studio.workspaces.store(other)
        store.save_workspace({**self.profile,"name":"Research","brief":"Research local conservation"})
        cookie=self.studio.workspaces.cookie(other).split(";")[0]
        self.assertFalse(self.req("/api/runs",method="GET",cookie=cookie)[1]["topic_suggestions"])
        with patch("cutline.server.suggestions.draft", wraps=suggestions.draft):
            self.assertEqual(self.req(cookie=cookie,scope=other)[0],409)
        with store.tx() as cx:
            save_settings(cx,{"enabled":True,"key":"other-workspace-fixture-key","models":DEFAULT_MODELS})
        self.assertTrue(self.req("/api/runs",method="GET",cookie=cookie)[1]["topic_suggestions"])
        self.invoke(store,other)
        self.assertEqual(self.provider.call_args.kwargs["key"],"other-workspace-fixture-key")
        self.assertIn("Research local conservation",self.adapter.gemini.call_args.args[1])

    def test_authenticated_confirmed_workspace_endpoint_only(self):
        with patch("cutline.suggestions.draft", return_value=None) as draft:
            self.assertEqual(self.req(auth=False)[0],401)
            self.assertEqual(self.req(intent="")[0],403)
            self.assertEqual(self.req(scope="wrong")[0],409)
            self.assertEqual(self.req(confirmed=1)[0],400)
            with patch.dict("os.environ",{"CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"0"}):
                self.assertEqual(self.req()[0],403)
            draft.assert_not_called()
            self.assertEqual(self.req(),(200,{"suggestion":None,"workspace_id":"default","workspace_scope":"default"}))
            draft.assert_called_once_with(self.root,self.root,"default",allow_legacy=True,inherited_key=None,account=self.root)

    def test_daily_volume_does_not_block_a_scope_outside_its_cooldown(self):
        with self.root.tx() as cx:
            cx.executemany("INSERT INTO topic_suggestion_attempts VALUES (?,unixepoch())",
                           [("other-workspace",)]*7)
            cx.executemany("INSERT INTO topic_suggestion_attempts VALUES (?,unixepoch()-?)",
                           [("default",60+i*61) for i in range(7)])
        saved_draft=suggestions.draft
        with patch("cutline.server.suggestions.draft",
                   side_effect=lambda *a, **kw: saved_draft(*a, **kw, fetch=self.fetch, live=self.provider)):
            status, result = self.req()
        self.assertEqual(status,200)
        self.assertIsNotNone(result["suggestion"])
        self.adapter.gemini.assert_called_once()

    def test_cooldown_survives_new_app_instance_and_blocks_before_gemini(self):
        self.invoke()
        self.studio=Studio(Store(self.root.root),"owner-fixture-only")
        saved_draft=suggestions.draft
        with patch("cutline.server.suggestions.draft",
                   side_effect=lambda *a, **kw: saved_draft(*a, **kw, fetch=self.fetch, live=self.provider)):
            status,result=self.req()
        self.assertEqual(status,429)
        self.assertIn("Wait a minute",result["error"])
        self.adapter.gemini.assert_called_once()


    def test_parallel_requests_in_one_scope_admit_only_one_attempt(self):
        stores=(self.root,Store(self.root.root))
        gate=Barrier(2)
        def request(store):
            gate.wait(timeout=5)
            try:
                suggestions.reserve(store,"account/shared")
            except suggestions.SuggestionLimited:
                return "cooldown"
            return "accepted"
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(request,stores))
        self.assertCountEqual(outcomes,["accepted","cooldown"])

class PublicTopicSuggestions(TestCase):
    def test_account_scoped_access_cooldown_and_history(self):
        harness = test_public_accounts.PublicAccountsTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        with patch.dict("os.environ", {"CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"1"}):
            alice=harness.login("alice-suggestions")
            bob=harness.login("bob-suggestions")
            a=harness.settings(alice)["workspace_scope"]
            b=harness.settings(bob)["workspace_scope"]
            endpoints="/api/topic-suggestion"
            request={"confirmed":True}
            self.assertEqual(harness.post(endpoints,request,alice,a)[0],409)
            self.assertFalse(harness.call("/api/runs",cookie=alice)[2]["topic_suggestions_enabled"])
            for cookie,scope in ((alice,a),(bob,b)):
                self.assertEqual(harness.post("/api/settings",harness.setup,cookie,scope)[0],200)
                self.assertFalse(harness.call("/api/runs",cookie=cookie)[2]["topic_suggestions"])
                self.assertEqual(harness.post(endpoints,request,cookie,scope)[0],409)
                self.assertEqual(harness.post("/api/providers/key",{"key":"key-for-"+scope.replace("/","-")},cookie,scope)[0],200)
            self.assertEqual(harness.post(endpoints,request,bob,a)[0],409)
            self.assertEqual(harness.post(endpoints,request,alice,a,origin="https://wrong.example.test")[0],403)
            self.assertFalse(harness.root.list(finished=True))
            store=harness.studio.tenants.workspaces(harness.studio.accounts.member(alice)).store("default")
            store.create("Alice’s exclusion topic","Kore","live",400)
            adapter=Mock()
            adapter.gemini.return_value=[{"text":json.dumps(
                {"signal":1,"title":"Exoplanet weather forecast",
                 "description":"Use animation to explain how astronomers study distant atmospheres."})}]
            provider=Mock(return_value=adapter)

            draft=suggestions.draft

            def offline_draft(root, selected, scope, *, allow_legacy, inherited_key, account):
                self.assertFalse(allow_legacy)
                return draft(root,selected,scope,inherited_key=inherited_key,account=account,fetch=lambda *args,**kwargs:rss(),live=provider)

            with patch("cutline.server.suggestions.draft", side_effect=offline_draft):
                with patch.dict("os.environ",{"CUTLINE_ENABLE_TOPIC_SUGGESTIONS":"0"}):
                    self.assertFalse(harness.call("/api/runs",cookie=alice)[2]["topic_suggestions_enabled"])
                    self.assertEqual(harness.post(endpoints,request,alice,a)[0],403)
                for cookie,scope in ((alice,a),(bob,b)):
                    self.assertTrue(harness.call("/api/runs",cookie=cookie)[2]["topic_suggestions"])
                    status,_,result=harness.post(endpoints,request,cookie,scope)
                    self.assertEqual(status,200)
                    self.assertEqual(result["workspace_scope"],scope)
                    self.assertEqual(result["suggestion"]["signal"],"Exoplanet weather")
                self.assertEqual(harness.post(endpoints,request,alice,a)[0],429)
            self.assertEqual([c.kwargs["key"] for c in provider.call_args_list],["key-for-"+a.replace("/","-"),"key-for-"+b.replace("/","-")])
            self.assertEqual(json.loads(adapter.gemini.call_args_list[0].args[1])["recent_run_topics"],
                             ["Alice’s exclusion topic"])
            self.assertEqual(json.loads(adapter.gemini.call_args_list[1].args[1])["recent_run_topics"],[])
            self.assertEqual(provider.call_count,2)


