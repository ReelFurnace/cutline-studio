import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from cryptography.fernet import Fernet

from cutline.db import Store
from cutline.google_accounts import CHANNELS_URL, LOGIN, SESSION_COOKIE, TOKEN_URL, YOUTUBE_SCOPE, GoogleAccounts
from cutline.provider_settings import ProviderSettingsError, load_for_run
from cutline.public_accounts import MAX_ACCOUNT_RUNS
from cutline.server import Studio

ORIGIN = "https://studio.example.test"
SUB_OWNER = "studio-admin-sub"
CLIENT = "studio-login.apps.googleusercontent.com"


def signed_fixture(claims):
    def pack(o):
        return base64.urlsafe_b64encode(json.dumps(o).encode()).decode().rstrip("=")
    return pack({"alg":"RS256"})+"."+pack(claims)+".Zml4dHVyZQ"


class PublicAccountsTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Store(tmp.name)
        fixture={"CUTLINE_PUBLIC_SIGNUP":"1","CUTLINE_PUBLIC_LIVE":"1","CUTLINE_ENABLE_LIVE":"1",
                 "CUTLINE_PUBLIC_ORIGIN":ORIGIN,"CUTLINE_GOOGLE_CLIENT_ID":CLIENT,
                 "CUTLINE_GOOGLE_CLIENT_SECRET":"local-client-fixture","CUTLINE_GOOGLE_OWNER_SUB":SUB_OWNER,
                 "CUTLINE_GOOGLE_OWNER_EMAIL":"same@example.test","CUTLINE_GEMINI_KEY":"private-owner-fixture-key",
                 "CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()}
        env=patch.dict("os.environ",fixture,clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.studio=Studio(self.root,"must-not-be-accepted-in-public")
        self.assertTrue(self.studio.accounts.login_enabled and self.studio.accounts.storage_ready)
        self.owner_run=self.root.create("Private owner upload","Kore","fixture",0)
        self.setup={"name":"Science","brief":"Astronomy Shorts for beginners","voice":"Kore","cap":400}

    def call(self, path, *, method="GET", data=None, cookie="", scope=None, origin=ORIGIN, extra=None):
        url=urlparse(path)
        raw=json.dumps({} if data is None else data).encode()
        e={"PATH_INFO":url.path,"QUERY_STRING":url.query,"REQUEST_METHOD":method,
           "HTTP_COOKIE":cookie,"CONTENT_TYPE":"application/json","CONTENT_LENGTH":str(len(raw)),
           "HTTP_X_CUTLINE_INTENT":"studio","HTTP_ORIGIN":origin,"wsgi.input":io.BytesIO(raw)}
        if scope is not None:
            e["HTTP_X_CUTLINE_WORKSPACE"]=scope
        e.update(extra or {})
        meta=[]
        body=b"".join(self.studio(e,lambda status,headers:meta.extend([status,headers])))
        if ("Content-Type","application/json") in meta[1]:
            body=json.loads(body)
        return int(meta[0].split()[0]),meta[1],body

    def login(self,subject,email="same@example.test", verified=True, prior="", *, expected=303):
        status, headers, _=self.call("/auth/google/start",cookie=prior)
        self.assertEqual(status,303)
        hh=dict(headers)
        arguments=parse_qs(urlparse(hh["Location"]).query)
        state,nonce=(arguments[k][0] for k in ("state","nonce"))
        now=self.studio.accounts._now()
        claims={"iss":"https://accounts.google.com","aud":CLIENT,"sub":subject,"nonce":nonce,
                "exp":now+500,"iat":now,"email":email,"email_verified":verified}
        def transport(url,*,post):
            self.assertEqual(url,TOKEN_URL)
            self.assertEqual(post["redirect_uri"],ORIGIN+"/auth/google/callback")
            return {"id_token":signed_fixture(claims)}
        prior=("; "+prior) if prior else ""
        with patch.object(self.studio.accounts,"_transport",side_effect=transport):
            status, headers, _=self.call("/auth/google/callback?state="+state+"&code=stub",
                                           cookie=hh["Set-Cookie"].split(";",1)[0]+prior)
        self.assertEqual(status,expected)
        if verified:
            self.assertEqual(dict(headers)["Location"],"/create")
        return next((v.split(";",1)[0] for k,v in headers if k=="Set-Cookie" and v.startswith(SESSION_COOKIE+"=")),"")

    def settings(self,cookie):
        status,_,data=self.call("/api/settings",cookie=cookie)
        self.assertEqual(status,200)
        return data

    def post(self, path, data, cookie, scope, **opts):
        return self.call(path,method="POST",data=data,cookie=cookie,scope=scope,**opts)

    def test_public_landing_is_read_only_and_owner_password_cannot_sign_in(self):
        self.assertEqual(self.call("/")[0],200)
        self.assertEqual(self.call("/home.css")[0],200)
        self.assertEqual(self.call("/privacy")[0],200)
        self.assertNotIn(b"owner password",self.call("/sign-in")[2])
        self.assertIn(b'href="/sign-up"',self.call("/")[2])
        self.assertIn(b"Create your account",self.call("/sign-up")[2])
        self.assertIn(b'href="/auth/google/start"',self.call("/sign-up")[2])
        self.assertIn(b"Sign in to ReelFurnace",self.call("/sign-in")[2])
        self.assertIn(b'href="/create" hidden',self.call("/")[2])
        self.assertIn(b'id="top" class="home-start"',self.call("/")[2])
        self.assertIn(b'class="back-to-top" href="#top"',self.call("/")[2])
        for asset in ("/auth.css","/shell.css","/shell.js","/edit-bay.css","/controls.css","/controls.js"):
            self.assertEqual(self.call(asset)[0],200)
        code,headers,_=self.call("/create")
        self.assertEqual((code,dict(headers)["Location"]),(303,"/sign-in"))
        self.assertEqual(self.call("/api/runs")[0],401)
        forged="Basic "+base64.b64encode(b"owner:must-not-be-accepted-in-public").decode()
        self.assertEqual(self.call("/api/runs",extra={"HTTP_AUTHORIZATION":forged})[0],401)
        self.assertEqual(self.call("/api/runs/"+self.owner_run+"/video")[0],401)

    def test_onboarding_required_key_optional_no_legacy_funding(self):
        alice=self.login("alice-sub")
        profile=self.settings(alice);scope=profile["workspace_scope"]
        self.assertTrue(profile["onboarding_required"])
        code,headers,_=self.call("/create",cookie=alice)
        self.assertEqual((code,dict(headers)["Location"]),(303,"/onboarding"))
        code, _, page=self.call("/onboarding",cookie=alice)
        self.assertEqual(code,200)
        self.assertIn(b"STEP 1 OF 3",page)
        self.assertIn(b'id="brief-step" hidden',page)
        self.assertIn(b'id="key-step" hidden',page)
        self.assertIn(b"Skip for now",page)
        self.assertEqual(self.post("/api/providers/key",{"key":"local-not-real-key"},alice,scope)[0],409)
        self.assertEqual(self.post("/api/settings",{**self.setup,"brief":""},alice,scope)[0],400)
        self.assertEqual(self.post("/api/settings",self.setup,alice,scope,origin="https://example.invalid")[0],403)
        self.assertEqual(self.post("/api/settings",self.setup,alice,"default")[0],409)
        self.assertEqual(self.post("/api/settings",self.setup,alice,scope)[0],200)
        self.assertFalse(self.settings(alice)["onboarding_required"])
        for path,active in (("/create","/create"),("/runs","/runs"),("/library","/library"),
                            ("/settings","/settings"),("/publishing","/publishing")):
            code,_,html=self.call(path,cookie=alice)
            self.assertEqual(code,200)
            self.assertIn(b'id="studio-sidebar"',html)
            self.assertIn(('href="'+active+'" aria-current="page"').encode(),html)
            self.assertEqual(html.count(b'aria-current="page"'),1)
            self.assertIn(b'href="/edit-bay.css"',html)
            self.assertIn(b'src="/controls.js"',html)
            self.assertIn(b'id="sidebar-collapse"',html)
            self.assertNotIn(b'id="sidebar-menu"',html)
            if path=="/runs":
                self.assertIn(b'id="runs-filter"',html)
                self.assertIn(b'Loading runs',html)
        self.assertEqual(self.call("/api/providers",cookie=alice)[2]["key"]["source"],"missing")
        runs=self.call("/api/runs",cookie=alice)[2]
        self.assertTrue(runs["generation_available"])
        self.assertFalse(runs["live"])
        request={"topic":"A star’s life","mode":"live","voice":"Kore","cap":400,"confirmed":True,"request_id":str(uuid4())}
        self.assertEqual(self.post("/api/runs",request,alice,scope)[0],409)
        self.assertEqual(self.post("/api/runs",{**request,"mode":"fixture","cap":0},alice,scope)[0],409)
        private="unused-alice-api-key-fixture"
        self.assertEqual(self.post("/api/providers/key",{"key":private},alice,scope)[0],200)
        code,_,data=self.post("/api/runs",request,alice,scope)
        self.assertEqual(code,201)
        self.assertEqual(self.post("/api/runs",request,alice,scope)[2]["id"],data["id"])
        self.assertEqual(self.post("/api/runs",{**request,"request_id":str(uuid4())},alice,scope)[0],409)
        self.assertNotIn(private,json.dumps(self.call("/api/providers",cookie=alice)[2]))
        member=self.studio.accounts.member(alice)
        store=self.studio.tenants.workspaces(member).store("default")
        with store.tx(False) as db:
            pinned=dict(db.execute("SELECT * FROM runs WHERE id=?",(data["id"],)).fetchone())
            self.assertEqual(load_for_run(db,pinned,allow_legacy=False)[0],private)
            with self.assertRaises(ProviderSettingsError):
                load_for_run(db,{},allow_legacy=False)

    def test_provider_mask_is_authenticated_and_workspace_scoped(self):
        me=self.login("alice-sub")
        other=self.login("bob-sub")
        owner=self.login(SUB_OWNER)
        scope=self.settings(me)["workspace_scope"]
        self.assertEqual(self.post("/api/settings",self.setup,me,scope)[0],200)
        fixture="test-only-workspace-key-example-3456"
        self.assertEqual(self.post("/api/providers/key",{"key":fixture},me,scope)[0],200)
        code,headers,payload=self.call("/api/providers",cookie=me)
        self.assertEqual(code,200)
        self.assertEqual(dict(headers)["Cache-Control"],"no-store")
        self.assertEqual(payload["key"]["masked"],"****3456")
        self.assertNotIn(fixture,json.dumps(payload))
        self.assertEqual(self.call("/api/providers")[0],401)
        self.assertIsNone(self.call("/api/providers",cookie=other)[2]["key"]["masked"])
        self.assertIsNone(self.call("/api/providers",cookie=owner)[2]["key"]["masked"])
        self.assertNotIn("****3456",json.dumps(self.call("/api/settings",cookie=me)[2]))
        self.assertEqual(self.post("/api/providers/key",{"remove":True},me,scope)[0],200)
        self.assertIsNone(self.call("/api/providers",cookie=me)[2]["key"]["masked"])

    def test_accounts_share_rules_but_never_a_gemini_default(self):
        alice=self.login("alice-sub")
        bob=self.login("bob-sub")
        owner=self.login(SUB_OWNER)
        defaults={}
        for cookie, key in ((alice,"fake-account-a-default-1234"),(bob,"fake-account-b-default-3333"),
                            (owner,"fake-original-account-default-7890")):
            scope=self.settings(cookie)["workspace_scope"]
            self.assertEqual(self.post("/api/settings",self.setup,cookie,scope)[0],200)
            self.assertEqual(self.post("/api/providers/account-key",{"key":key},cookie,scope)[0],200)
            defaults[cookie]=key
            self.assertEqual(self.call("/api/providers",cookie=cookie)[2]["key"]["masked"],"****"+key[-4:])
        scope=self.settings(alice)["workspace_scope"]
        for j in range(3):
            self.assertEqual(self.post("/api/workspaces",{"name":f"Other {j}"},alice,scope)[0],200)
        code,headers,created=self.post("/api/workspaces",{"name":"History"},alice,scope)
        self.assertEqual(code,200)
        second=alice+"; "+dict(headers)["Set-Cookie"].split(";",1)[0]
        new_scope=self.settings(second)["workspace_scope"]
        self.assertNotEqual(new_scope,scope)
        prefs={**self.setup,"name":"History","genre":"historical mysteries"}
        self.assertEqual(self.post("/api/settings",prefs,second,new_scope)[0],200)
        self.assertEqual(self.settings(second)["workspace"]["genre"],"historical mysteries")
        providers=self.call("/api/providers",cookie=second)[2]
        self.assertEqual(providers["key"]["source"],"account")
        self.assertEqual(providers["key"]["masked"],"****1234")
        self.assertEqual(self.post("/api/providers/key",{"key":"fake-workspace-override-2222"},second,new_scope)[0],200)
        self.assertEqual(self.call("/api/providers",cookie=second)[2]["key"]["masked"],"****2222")
        self.assertEqual(self.call("/api/providers",cookie=alice)[2]["key"]["masked"],"****1234")
        self.assertEqual(self.post("/api/providers/key",{"inherit":True},second,new_scope)[0],200)
        request=dict(topic="A vanished city",voice="Kore",mode="live",cap=550,confirmed=True,request_id=str(uuid4()))
        status,_,run=self.post("/api/runs",request,second,new_scope)
        self.assertEqual(status,201,run)
        member=self.studio.accounts.member(alice)
        store=self.studio.tenants.workspaces(member).store(created["id"])
        with store.tx(False) as cx:
            pinned=dict(cx.execute("SELECT * FROM runs WHERE id=?", (run["id"],)).fetchone())
            self.assertEqual(load_for_run(cx,pinned,allow_legacy=False)[0],defaults[alice])
            self.assertEqual(json.loads(pinned["creative_context"])["genre"],"historical mysteries")
        self.assertNotIn(run["id"],json.dumps(self.call("/api/runs",cookie=bob)[2]))
        request["request_id"]=str(uuid4())
        self.assertEqual(self.post("/api/runs",request,alice,scope)[0],409)
        self.assertEqual(self.post("/api/runs",request,bob,self.settings(bob)["workspace_scope"])[0],201)

    def test_youtube_http_callback_is_bound_to_the_active_workspace(self):
        with patch.dict("os.environ",{"CUTLINE_YOUTUBE_CLIENT_ID":"studio-youtube.apps.googleusercontent.com",
                                      "CUTLINE_YOUTUBE_CLIENT_SECRET":"local-youtube-fixture"}):
            self.studio=Studio(self.root,"test-only")
        user=self.login("alice-youtube")
        other=self.login("bob-youtube")
        scope=self.settings(user)["workspace_scope"]
        self.assertEqual(self.post("/api/settings",self.setup,user,scope)[0],200)
        _,new_headers,_=self.post("/api/workspaces",{"name":"Extra"},user,scope)
        second=user+"; "+dict(new_headers)["Set-Cookie"].split(";",1)[0]
        second_scope=self.settings(second)["workspace_scope"]
        def begin(cookie,current_scope):
            code,headers,data=self.post("/auth/youtube/start",{},cookie,current_scope)
            self.assertEqual(code,200,data)
            state=parse_qs(urlparse(data["url"]).query)["state"][0]
            browser=dict(headers)["Set-Cookie"].split(";",1)[0]
            return "/auth/youtube/callback?state="+state+"&code=local",browser
        callback,browser=begin(user,scope)
        with patch.object(self.studio.accounts,"_transport",side_effect=AssertionError("must not exchange")):
            _,headers,_=self.call(callback,cookie=second+"; "+browser)
            self.assertIn("youtube-error",dict(headers)["Location"])
        callback,browser=begin(user,scope)
        with patch.object(self.studio.accounts,"_transport",side_effect=[
            {"scope":YOUTUBE_SCOPE,"token_type":"Bearer","access_token":"fixture-access-a","refresh_token":"fixture-refresh-a"},
            {"items":[{"id":"UC"+"A"*22,"snippet":{"title":"Ancient Worlds"}}]},
        ]) as transport:
            _,headers,_=self.call(callback,cookie=user+"; "+browser)
            self.assertIn("youtube-connected",dict(headers)["Location"])
            self.assertEqual(transport.call_args_list[0].args[0],TOKEN_URL)
            self.assertEqual(transport.call_args_list[1].args[0].split("?")[0],CHANNELS_URL)
        self.assertEqual(self.settings(user)["youtube"]["channels"][0]["title"],"Ancient Worlds")
        self.assertEqual(self.settings(second)["youtube"]["channels"],[])
        self.assertEqual(self.settings(other)["youtube"]["channels"],[])

    def test_production_owner_cannot_queue_or_resume_offline_demo(self):
        owner=self.login(SUB_OWNER)
        scope=self.settings(owner)["workspace_scope"]
        demo=dict(topic="An old demo",voice="Kore",mode="fixture",cap=0,
                  confirmed=True,request_id=str(uuid4()))
        self.assertEqual(self.post("/api/runs",demo,owner,scope)[0],409)
        with self.root.tx() as cx:
            cx.execute("UPDATE runs SET state='hold' WHERE id=?",(self.owner_run,))
        self.assertEqual(self.post("/api/runs/"+self.owner_run+"/resume",{},owner,scope)[0],409)
        self.assertEqual(self.post("/api/runs/"+self.owner_run+"/replace",{"confirmed":True},owner,scope)[0],409)
        self.assertEqual(self.root.view(self.owner_run)["state"],"hold")

    def test_separate_subjects_same_email_and_workspace_ids_never_share_private_data(self):
        owner=self.login(SUB_OWNER)
        alice=self.login("alice-sub")
        bob=self.login("bob-sub")
        scope_a=self.settings(alice)["workspace_scope"]
        scope_b=self.settings(bob)["workspace_scope"]
        self.assertNotEqual(scope_a,scope_b)
        for cookie,scope in ((alice,scope_a),(bob,scope_b)):
            self.assertEqual(self.post("/api/settings",self.setup,cookie,scope)[0],200)
            self.assertEqual(self.call("/api/runs/"+self.owner_run,cookie=cookie)[0],404)
            self.assertEqual(self.call("/api/runs/"+self.owner_run+"/video",cookie=cookie)[0],404)
            self.assertEqual(self.post("/auth/youtube/start",{},cookie,scope)[0],503)
        self.assertEqual(self.call("/api/runs/"+self.owner_run,cookie=owner)[0],200)
        member=self.studio.accounts.member(alice)
        store=self.studio.tenants.workspaces(member).store("default")
        r=store.create("Secret fixture from Alice","Kore","fixture",0)
        with store.tx() as db:
            db.execute("UPDATE runs SET state='review' WHERE id=?",(r,))
        (store.root/r).mkdir()
        (store.root/r/"video.mp4").write_bytes(b"Alice private video")
        self.assertEqual(self.call("/api/runs/"+r+"/video",cookie=bob)[0],404)
        self.assertEqual(self.call("/api/runs/"+r+"/video",cookie=owner)[0],404)
        self.assertEqual(self.call("/api/runs/"+r+"/video",cookie=alice)[2],b"Alice private video")
        self.assertEqual(self.post("/api/settings",{**self.setup,"name":"Wrong tab"},bob,scope_a)[0],409)
        self.assertEqual(self.settings(bob)["workspace"]["name"],"Science")
        self.assertEqual(self.call("/api/library",cookie=bob)[2]["runs"],[])
        self.assertEqual(self.post("/api/runs/"+r+"/approve",{},bob,scope_b)[0],409)

    def test_session_rotation_and_sign_out_do_not_change_another_account(self):
        alice=self.login("alice-sub")
        bob=self.login("bob-sub")
        scope=self.settings(alice)["workspace_scope"]
        self.login("unverified",verified=False)
        self.assertEqual(len(self.studio.accounts.members()),2)
        fresh=self.login("alice-sub",email="new-address@example.test",prior=alice)
        self.assertEqual(self.call("/api/runs",cookie=alice)[0],401)
        self.assertEqual(self.settings(fresh)["workspace_scope"],scope)
        self.assertEqual(self.post("/api/auth/sign-out",{},fresh,scope)[0],200)
        self.assertEqual(self.call("/api/runs",cookie=fresh)[0],401)
        self.assertEqual(self.call("/api/runs",cookie=bob)[0],200)

    def test_hosted_run_limit_blocks_new_admission_but_idempotent_lookup_survives(self):
        alice=self.login("alice-sub")
        scope=self.settings(alice)["workspace_scope"]
        self.assertEqual(self.post("/api/settings",self.setup,alice,scope)[0],200)
        self.assertEqual(self.post("/api/providers/key",{"key":"unused-alice-key-fixture"},alice,scope)[0],200)
        store=self.studio.tenants.workspaces(self.studio.accounts.member(alice)).store("default")
        for i in range(MAX_ACCOUNT_RUNS):
            store.create("Saved fixture "+str(i),"Kore","fixture",0)
        with store.tx() as db: db.execute("UPDATE runs SET state='approved'")
        payload={"topic":"A star’s life","mode":"live","voice":"Kore","cap":400,"confirmed":True,"request_id":str(uuid4())}
        self.assertEqual(self.post("/api/runs",payload,alice,scope)[0],409)
        rid=store.create(payload["topic"],"Kore","live",400,payload["request_id"],pin_provider=True)
        self.assertEqual(self.post("/api/runs",payload,alice,scope)[2]["id"],rid)
