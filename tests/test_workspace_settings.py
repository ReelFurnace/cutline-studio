from io import BytesIO
import json
from tempfile import TemporaryDirectory
import unittest

from cutline.db import Store
from cutline.server import Studio


class WorkspaceSettingsTests(unittest.TestCase):
    def test_defaults_save_and_run_data_remain_separate(self):
        with TemporaryDirectory() as data:
            store=Store(data)
            studio=Studio(store,None)
            booked=store.create("Initial personal run","Kore","live",500)
            def call(method,path,payload=None,**extra):
                raw=json.dumps(payload or {}).encode()
                env={"REQUEST_METHOD":method,"PATH_INFO":path,"CONTENT_TYPE":"application/json",
                     "CONTENT_LENGTH":str(len(raw)),"wsgi.input":BytesIO(raw),**extra}
                headers=[]
                body=b"".join(studio(env,lambda status,fields:headers.extend([status,dict(fields)])))
                return headers[0],headers[1],body
            code,_,body=call("GET","/api/settings")
            self.assertEqual(code,"200 OK")
            self.assertEqual(json.loads(body)["workspace"],{"name":"ReelFurnace","brief":"","voice":"Kore","cap":550,"audience":"","language":"","tone":"","guardrails":"","genre":""})
            write={"name":" Science ","brief":" Space facts ","voice":"Charon","cap":650}
            self.assertEqual(call("POST","/api/settings",write)[0],"403 Forbidden")
            headers={"HTTP_X_CUTLINE_INTENT":"studio"}
            self.assertEqual(call("POST","/api/settings",{**write,"cap":True},**headers)[0],"400 Bad Request")
            code,_,body=call("POST","/api/settings",write,**headers)
            self.assertEqual(code,"200 OK")
            self.assertEqual(json.loads(body)["workspace"],Store(data).workspace())
            self.assertEqual(Store(data).workspace()["brief"],"Space facts")
            self.assertEqual(store.view(booked)["cap"],500)
            self.assertEqual(store.view(booked)["voice"],"Kore")

    def test_public_sign_in_keeps_runs_private_and_youtube_requires_http_post(self):
        with TemporaryDirectory() as data:
            from cutline.google_accounts import GoogleAccounts
            studio=Studio(Store(data),"passphrase-only-used-in-test")
            studio.accounts=GoogleAccounts(studio.store,env={})
            def get(path):
                meta=[]
                result=b"".join(studio({"REQUEST_METHOD":"GET","PATH_INFO":path},
                                 lambda state,headers:meta.extend([state,dict(headers)])))
                return *meta,result
            status,_,page=get("/sign-in")
            self.assertEqual(status,"200 OK")
            self.assertIn(b"Google sign-in isn't available",page)
            self.assertNotIn(b'href="/auth/google/start"',page)
            self.assertIn(b"Use the owner password",page)
            for path in ("/auth/google/start","/auth/google/callback"):
                status,headers,_=get(path)
                self.assertEqual(status,"303 See Other")
                self.assertEqual(headers["Location"],"/sign-in")
                self.assertNotIn("Set-Cookie",headers)
            self.assertEqual(get("/api/runs")[0],"401 Unauthorized")
            self.assertEqual(get("/auth/youtube/start")[0],"405 Method Not Allowed")
            self.assertNotIn(b"key_configured",get("/sign-in")[2])

    def test_google_and_youtube_flows_are_separate_through_wsgi(self):
        import base64
        from urllib.parse import parse_qs, urlencode, urlsplit
        from cutline.google_accounts import GoogleAccounts, TOKEN_URL, CHANNELS_URL, REVOKE_URL, YOUTUBE_SCOPE, YOUTUBE_TERMS_VERSION
        from cryptography.fernet import Fernet

        origin="https://studio.example.test"
        now=1800010000
        settings={"CUTLINE_PUBLIC_ORIGIN":origin,
                  "CUTLINE_GOOGLE_CLIENT_ID":"test-owner.apps.googleusercontent.com",
                  "CUTLINE_GOOGLE_CLIENT_SECRET":"test-login",
                  "CUTLINE_GOOGLE_OWNER_SUB":"test-only-owner",
                  "CUTLINE_ENABLE_YOUTUBE_LINKING":"1",
                  "CUTLINE_YOUTUBE_CLIENT_ID":"test-channel.apps.googleusercontent.com",
                  "CUTLINE_YOUTUBE_CLIENT_SECRET":"test-channel",
                  "CUTLINE_STORAGE_ENCRYPTION_KEY":Fernet.generate_key().decode()}
        claims={}
        def signed_field(data):
            return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
        def google(url,*,post=None,bearer=None):
            if url==TOKEN_URL and post["client_id"]==settings["CUTLINE_GOOGLE_CLIENT_ID"]:
                return {"id_token":signed_field({"alg":"RS256"})+"."+signed_field(claims)+".fixture"}
            if url==TOKEN_URL:
                self.assertEqual(post["client_id"],settings["CUTLINE_YOUTUBE_CLIENT_ID"])
                return {"access_token":"test-not-retained","token_type":"Bearer","scope":YOUTUBE_SCOPE,
                        "refresh_token":"test-refresh-do-not-print"}
            if url==REVOKE_URL:
                self.assertEqual(post["token"],"test-refresh-do-not-print")
                return {}
            self.assertTrue(url.startswith(CHANNELS_URL+"?"))
            self.assertEqual(parse_qs(urlsplit(url).query)["mine"],["true"])
            self.assertEqual(bearer,"test-not-retained")
            return {"items":[{"id":"UC"+"b"*22,"snippet":{"title":"My test channel","customUrl":"@test"}}]}
        with TemporaryDirectory() as data:
            store=Store(data)
            studio=Studio(store,"test-fallback")
            studio.accounts=GoogleAccounts(store,env=settings,clock=lambda:now,transport=google)
            def hit(path,method="GET",query="",cookie="",site=origin):
                events=[]
                raw=json.dumps({"consent":YOUTUBE_TERMS_VERSION} if path=="/auth/youtube/start" else {}).encode()
                env={"REQUEST_METHOD":method,"PATH_INFO":path,"QUERY_STRING":query,"HTTP_COOKIE":cookie,
                     "HTTP_ORIGIN":site,"CONTENT_LENGTH":str(len(raw)),"CONTENT_TYPE":"application/json",
                     "HTTP_X_CUTLINE_INTENT":"studio","wsgi.input":BytesIO(raw)}
                body=b"".join(studio(env,lambda status,headers:events.extend([status,headers])))
                status,headers=events
                return int(status.split()[0]),dict(headers),{
                    value.split("=",1)[0]:value.split(";",1)[0]
                    for name,value in headers if name.lower()=="set-cookie"},body
            status,_,_,page=hit("/sign-in")
            self.assertEqual(status,200)
            self.assertIn(b'href="/auth/google/start"',page)
            self.assertNotIn(b"Google sign-in isn't available",page)
            status,headers,state_cookie,_=hit("/auth/google/start")
            self.assertEqual(status,303)
            query=parse_qs(urlsplit(headers["Location"]).query)
            self.assertEqual(set(query["scope"][0].split()),{"openid","email"})
            self.assertEqual(query["redirect_uri"],[origin+"/auth/google/callback"])
            claims.update({"iss":"https://accounts.google.com","aud":settings["CUTLINE_GOOGLE_CLIENT_ID"],
                           "sub":settings["CUTLINE_GOOGLE_OWNER_SUB"],"nonce":query["nonce"][0],"exp":now+900,"iat":now})
            status,_,cookiejar,_=hit("/auth/google/callback",query=urlencode({"state":query["state"][0],"code":"login-code"}),
                                     cookie=state_cookie["__Host-cutline-google"])
            self.assertEqual(status,303)
            owner=cookiejar["__Host-cutline-owner"]
            self.assertEqual(hit("/api/runs",cookie=owner)[0],200)
            self.assertEqual(hit("/auth/youtube/start","POST",cookie=owner,site="https://other.test")[0],403)
            status,_,youtube_state,body=hit("/auth/youtube/start","POST",cookie=owner)
            self.assertEqual(status,200)
            query=parse_qs(urlsplit(json.loads(body)["url"]).query)
            self.assertEqual(query["scope"],[YOUTUBE_SCOPE])
            hit("/auth/youtube/callback",query=urlencode({"state":query["state"][0],"code":"youtube-code"}),
                cookie=owner+"; "+youtube_state["__Host-cutline-youtube"])
            body=json.loads(hit("/api/settings",cookie=owner)[3])
            self.assertEqual(body["youtube"]["channels"][0]["title"],"My test channel")
            self.assertEqual(body["youtube"]["status"],"connected")
            self.assertNotIn("test-not-retained",json.dumps(body))
            self.assertEqual(hit("/api/youtube/disconnect","POST",cookie=owner)[0],200)
            self.assertFalse(json.loads(hit("/api/settings",cookie=owner)[3])["youtube"]["channels"])
            self.assertEqual(hit("/api/auth/sign-out","POST",cookie=owner)[0],200)
            self.assertEqual(hit("/api/runs",cookie=owner)[0],401)
