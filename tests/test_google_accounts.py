import base64
import hashlib
import json
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from cutline.db import Store
from cutline.google_accounts import (
    CHANNELS_URL, CHANNEL_TTL, LOGIN, MAX_PENDING, OAUTH_TTL, SESSION_TTL,
    REVOKE_URL, TOKEN_URL, YOUTUBE, YOUTUBE_SCOPE, GoogleAccounts, OAuthError,
)

ORIGIN = "https://studio.invalid"
LOGIN_ID = "login-mocked.apps.googleusercontent.com"
YOUTUBE_ID = "youtube-mocked.apps.googleusercontent.com"
OWNER = "12345678901"
EXAMPLE_CHANNEL = "UC"+"A"*22
ENV = {
    "CUTLINE_PUBLIC_ORIGIN":ORIGIN,
    "CUTLINE_GOOGLE_CLIENT_ID":LOGIN_ID,
    "CUTLINE_GOOGLE_CLIENT_SECRET":"fake-google-secret",
    "CUTLINE_GOOGLE_OWNER_SUB":OWNER,
    "CUTLINE_GOOGLE_OWNER_EMAIL":"owner@example.test",
    "CUTLINE_ENABLE_YOUTUBE_LINKING":"1",
    "CUTLINE_YOUTUBE_CLIENT_ID":YOUTUBE_ID,
    "CUTLINE_YOUTUBE_CLIENT_SECRET":"fake-youtube-secret",
    "CUTLINE_STORAGE_ENCRYPTION_KEY":base64.urlsafe_b64encode(b"f"*32).decode(),
}


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class GoogleAccountsTests(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store=Store(work.name)
        self.now=2_000_000_000
        self.replies,self.calls=[],[]
        self.accounts=self.fresh()

    def fresh(self,**changes):
        return GoogleAccounts(self.store,env={**ENV,**changes},clock=lambda:self.now,
                              transport=self.transport)

    def transport(self,url,**kwargs):
        self.calls.append((url,kwargs))
        response=self.replies.pop(0)
        return response() if callable(response) else response

    def begin(self,kind=LOGIN,header=""):
        uri,setting=self.accounts.begin(kind,header)
        self.assertIn("Secure",setting)
        self.assertIn("HttpOnly",setting)
        self.assertIn("SameSite=Lax",setting)
        self.assertIn("Path=/",setting)
        self.assertNotIn("Domain",setting)
        return parse_qs(urlsplit(uri).query),setting.split(";",1)[0]

    def complete(self,kind,browser,params):
        return self.accounts.finish(kind,browser,{"code":["fixture-code"],"state":params["state"]})

    def sign_in_reply(self,params,**changes):
        claims={
            "iss":"https://accounts.google.com", "aud":LOGIN_ID, "azp":LOGIN_ID,
            "sub":OWNER, "email":"Owner@example.test", "email_verified":True,
            "iat":self.now, "exp":self.now+3600, "nonce":params["nonce"][0],**changes,
        }
        token=".".join((b64(b'{"alg":"RS256"}'),b64(json.dumps(claims).encode()),"fixtureSignature"))
        self.replies.append({"id_token":token,"access_token":"login-token-never-persisted"})

    def sign_in(self):
        params,browser=self.begin()
        self.sign_in_reply(params)
        redirect,cookies=self.complete(LOGIN,browser,params)
        self.assertEqual(redirect,"/create")
        return cookies[1].split(";",1)[0],params

    def assert_status(self,status,fn,*args):
        with self.assertRaises(OAuthError) as exc:
            fn(*args)
        self.assertEqual(exc.exception.status,status)
        self.assertNotIn("fixture-code",exc.exception.public)

    def test_disabled_without_https_subject_and_separate_clients(self):
        self.assertTrue(self.accounts.login_enabled)
        self.assertTrue(self.accounts.youtube_enabled)
        self.assertEqual(self.accounts.public_origin,ORIGIN)
        for changes in ({"CUTLINE_PUBLIC_ORIGIN":"http://studio.invalid"},
                        {"CUTLINE_PUBLIC_ORIGIN":"https://studio.invalid/path"},
                        {"CUTLINE_GOOGLE_OWNER_SUB":""}):
            a=self.fresh(**changes)
            self.assertFalse(a.login_enabled)
            self.assert_status(503,a.begin,LOGIN,"")
        a=self.fresh(CUTLINE_YOUTUBE_CLIENT_ID=LOGIN_ID)
        self.assertTrue(a.login_enabled)
        self.assertFalse(a.youtube_enabled)
        self.assertFalse(self.calls)

    def test_pkce_session_hash_revocation_and_config_rotation(self):
        cookie,params=self.sign_in()
        self.assertEqual(params["scope"],["openid email"])
        self.assertEqual(params["include_granted_scopes"],["false"])
        self.assertEqual(params["redirect_uri"],[ORIGIN+"/auth/google/callback"])
        self.assertEqual(params["code_challenge_method"],["S256"])
        url,details=self.calls[0]
        self.assertEqual(url,TOKEN_URL)
        verifier=details["post"]["code_verifier"]
        self.assertEqual(params["code_challenge"],[b64(hashlib.sha256(verifier.encode()).digest())])
        self.assertEqual(details["post"]["redirect_uri"],params["redirect_uri"][0])
        raw=cookie.split("=",1)[1]
        with self.store.tx(False) as cx:
            row=cx.execute("SELECT * FROM account_owner_session").fetchone()
        self.assertEqual(row["token_hash"],hashlib.sha256(raw.encode()).hexdigest())
        self.assertNotIn(raw,json.dumps(dict(row)))
        self.assertTrue(self.accounts.authenticated(cookie))
        self.assertFalse(self.accounts.authenticated(cookie+"; "+cookie))
        self.assertFalse(self.fresh(CUTLINE_GOOGLE_CLIENT_SECRET="rotation").authenticated(cookie))
        self.assertIn("Max-Age=0",self.accounts.logout(cookie))
        self.assertFalse(self.accounts.authenticated(cookie))

    def test_wrong_browser_duplicate_state_replay_and_expiry(self):
        params,browser=self.begin()
        self.assert_status(400,self.complete,LOGIN,"",params)
        self.assert_status(400,self.complete,LOGIN,browser,{"state":params["state"]*2})
        self.assertFalse(self.calls)
        self.sign_in_reply(params)
        self.complete(LOGIN,browser,params)
        self.assert_status(400,self.complete,LOGIN,browser,params)
        self.assertEqual(len(self.calls),1)
        params,browser=self.begin()
        self.now+=OAUTH_TTL
        self.assert_status(400,self.complete,LOGIN,browser,params)
        self.assertEqual(len(self.calls),1)

    def test_untrusted_claims_never_create_session(self):
        fields=[
            {"sub":"wrong"}, {"email_verified":False}, {"email_verified":1},
            {"email":"impostor@example.test"}, {"aud":"wrong-client"},
            {"iss":"https://untrusted.invalid"}, {"azp":"wrong-client"},
            {"exp":self.now}, {"iat":self.now+61}, {"nonce":"wrong-nonce"},
        ]
        for changed in fields:
            with self.subTest(changed=changed):
                params,browser=self.begin()
                self.sign_in_reply(params,**changed)
                self.assert_status(403,self.complete,LOGIN,browser,params)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_owner_session").fetchone()[0],0)

    def test_pending_capacity_cleanup_and_cancel(self):
        for _ in range(MAX_PENDING):
            self.begin()
        self.assert_status(429,self.accounts.begin,LOGIN,"")
        self.now+=OAUTH_TTL
        params,browser=self.begin()
        self.assert_status(400,self.accounts.finish,LOGIN,browser,
                           {"state":params["state"],"error":["access_denied"]})
        self.assert_status(400,self.complete,LOGIN,browser,params)
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_oauth_pending").fetchone()[0],0)
        self.assertFalse(self.calls)

    def stub_youtube(self,scope=YOUTUBE_SCOPE):
        self.replies.extend([
            {"scope":scope,"token_type":"Bearer","access_token":"fixture-youtube-token",
             "refresh_token":"fixture-unexpected-refresh"},
            {"items":[{"id":EXAMPLE_CHANNEL,"snippet":{"title":"Demo channel","customUrl":"@channel"}}]},
        ])

    def test_readonly_link_requires_owner_and_stores_encrypted_refresh_and_metadata(self):
        self.assert_status(401,self.accounts.begin,YOUTUBE,"")
        owner,_=self.sign_in()
        params,browser=self.begin(YOUTUBE,owner)
        self.assertEqual(params["scope"],[YOUTUBE_SCOPE])
        self.assertEqual(params["access_type"],["offline"])
        self.assertEqual(set(params["prompt"][0].split()),{"consent","select_account"})
        self.assertEqual(params["client_id"],[YOUTUBE_ID])
        self.assertNotIn("nonce",params)
        self.assert_status(400,self.complete,LOGIN,owner+"; "+browser,params)
        self.assert_status(401,self.complete,YOUTUBE,browser,params)
        self.stub_youtube()
        redirect,_=self.complete(YOUTUBE,owner+"; "+browser,params)
        self.assertEqual(redirect,"/settings")
        url,request=self.calls[-1]
        self.assertEqual(url.split("?")[0],CHANNELS_URL)
        self.assertEqual(parse_qs(urlsplit(url).query)["mine"],["true"])
        self.assertNotIn("fixture-youtube-token",url)
        self.assertEqual(request,{"bearer":"fixture-youtube-token"})
        self.assertEqual(self.accounts.youtube_channels(),[{
            "id":EXAMPLE_CHANNEL,"title":"Demo channel","handle":"@channel","expires_at":self.now+CHANNEL_TTL,
        }])
        with self.store.tx(False) as cx:
            dump="".join(cx.iterdump())
        self.assertNotIn("fixture-youtube-token",dump)
        self.assertNotIn("fixture-unexpected-refresh",dump)
        self.assertNotIn("login-token-never-persisted",dump)
        self.assert_status(401,self.accounts.disconnect_youtube,"")
        self.replies.append({})
        self.accounts.disconnect_youtube(owner)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"fixture-unexpected-refresh"}}))
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.assertEqual(self.accounts.youtube_connection()["status"],"not_connected")

    def test_foreign_scope_and_late_response_after_disconnect_never_saved(self):
        owner,_=self.sign_in()
        params,browser=self.begin(YOUTUBE,owner)
        self.stub_youtube(YOUTUBE_SCOPE+" https://www.googleapis.com/auth/youtube.upload")
        self.assert_status(403,self.complete,YOUTUBE,owner+"; "+browser,params)
        self.assertEqual(self.calls[-1][0],TOKEN_URL)
        self.replies.clear()
        params,browser=self.begin(YOUTUBE,owner)
        self.accounts.disconnect_youtube(owner)
        self.assert_status(400,self.complete,YOUTUBE,owner+"; "+browser,params)
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.assertEqual(self.calls[-1][0],TOKEN_URL)

    def link(self,owner):
        params,browser=self.begin(YOUTUBE,owner)
        self.stub_youtube()
        self.complete(YOUTUBE,owner+"; "+browser,params)
        return {"items":[{"id":EXAMPLE_CHANNEL,"snippet":{"title":"Updated"}}]}

    def test_durable_connection_disabled_without_a_usable_storage_key(self):
        for key in ("","not-a-key"):
            a=self.fresh(CUTLINE_STORAGE_ENCRYPTION_KEY=key)
            self.assertTrue(a.login_enabled)
            self.assertFalse(a.youtube_enabled)
            self.assert_status(503,a.begin,YOUTUBE,"")

    def test_restart_refresh_rotation_and_no_plaintext(self):
        owner,_=self.sign_in()
        refreshed=self.link(owner)
        self.accounts=self.fresh()
        self.now+=29
        self.replies.extend([{"token_type":"Bearer","access_token":"Rotated-Access",
                              "refresh_token":"Rotated-Refresh"},refreshed])
        self.assertEqual(self.accounts.check_youtube(owner),{"status":"connected","checked_at":self.now})
        self.assertEqual(self.accounts.youtube_channels()[0]["title"],"Updated")
        self.assertEqual(self.calls[-2][1]["post"]["refresh_token"],"fixture-unexpected-refresh")
        with self.store.tx(False) as cx:
            row=cx.execute("SELECT * FROM account_youtube_connection").fetchone()
            dump="".join(cx.iterdump())
        self.assertTrue(row["refresh_cipher"].startswith("gAAAA"))
        self.assertNotIn("Rotated-Refresh",dump)
        self.assertNotIn("Rotated-Access",dump)
        self.replies.append({})
        self.accounts.disconnect_youtube(owner)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"Rotated-Refresh"}}))

    def test_failed_channel_fetch_preserves_accepted_grant_and_check_recovers(self):
        owner,_=self.sign_in()
        params,browser=self.begin(YOUTUBE,owner)
        self.stub_youtube()
        channels=self.replies.pop()
        def unavailable():
            raise OAuthError(502,"Temporary provider outage.")
        self.replies.append(unavailable)
        self.assert_status(502,self.complete,YOUTUBE,owner+"; "+browser,params)
        self.assertEqual(self.accounts.youtube_connection(),{"status":"connected","checked_at":None})
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.replies.extend([{"token_type":"Bearer","access_token":"Available"},channels])
        self.accounts.check_youtube(owner)
        self.assertEqual(self.accounts.youtube_channels()[0]["title"],"Demo channel")

    def test_refresh_confirmed_invalid_grant_requires_reconnect(self):
        owner,_=self.sign_in()
        self.link(owner)
        def provider_error():
            raise OAuthError(502,"Temporary provider outage.")
        self.replies.append(provider_error)
        self.assert_status(502,self.accounts.check_youtube,owner)
        self.assertEqual(self.accounts.youtube_connection()["status"],"connected")
        self.assertEqual(len(self.accounts.youtube_channels()),1)
        def invalid_grant():
            raise OAuthError(502,"Google rejected a refresh.",invalid_grant=True)
        self.replies.append(invalid_grant)
        self.assert_status(409,self.accounts.check_youtube,owner)
        self.assertEqual(self.accounts.youtube_connection()["status"],"needs_reconnect")
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.link(owner)

    def test_failed_revoke_hides_metadata_and_halts_refresh_and_reconnect_until_retry(self):
        owner,_=self.sign_in()
        self.link(owner)
        def unknown():
            raise OAuthError(502,"Temporary provider outage.")
        self.replies.append(unknown)
        self.assert_status(502,self.accounts.disconnect_youtube,owner)
        self.assertEqual(self.accounts.youtube_connection()["status"],"disconnect_pending")
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.assert_status(409,self.accounts.check_youtube,owner)
        self.assert_status(409,self.accounts.begin,YOUTUBE,owner)
        self.accounts=self.fresh()
        self.replies.append({})
        self.accounts.disconnect_youtube(owner)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"fixture-unexpected-refresh"}}))
        self.assertEqual(self.accounts.youtube_connection(),{"status":"not_connected","checked_at":None})

    def test_state_and_lock_prevent_concurrent_account_actions(self):
        owner,_=self.sign_in()
        self.link(owner)
        self.assert_status(409,self.accounts.begin,YOUTUBE,owner)
        another_server=self.fresh()
        with self.accounts._youtube_operation():
            self.assert_status(409,another_server.disconnect_youtube,owner)
            self.assert_status(409,another_server.check_youtube,owner)
        self.assertEqual(self.accounts.youtube_connection()["status"],"connected")

    def test_owner_isolation_and_key_rotation_do_not_expose_or_replace_grant(self):
        owner,_=self.sign_in()
        self.link(owner)
        other=self.fresh(CUTLINE_GOOGLE_OWNER_SUB="other")
        self.assertEqual(other.youtube_connection()["status"],"not_connected")
        self.assertEqual(other.youtube_channels(),[])
        self.assert_status(401,other.disconnect_youtube,owner)
        rotated=self.fresh(CUTLINE_STORAGE_ENCRYPTION_KEY=base64.urlsafe_b64encode(b"x"*32).decode())
        self.assert_status(503,rotated.check_youtube,owner)
        self.assertFalse(any("grant_type" in kwargs.get("post",{}) and
            kwargs["post"]["grant_type"]=="refresh_token" for _,kwargs in self.calls))
        self.assert_status(409,rotated.begin,YOUTUBE,owner)

    def test_legacy_channel_snapshot_does_not_become_durable_authorization(self):
        owner,_=self.sign_in()
        with self.store.tx() as cx:
            cx.execute("INSERT INTO account_youtube_snapshot VALUES (?,?,?,?,?)",
                (self.accounts._identity,EXAMPLE_CHANNEL,"Legacy","@old",self.now+CHANNEL_TTL))
        self.assertEqual(self.accounts.youtube_connection()["status"],"snapshot_only")
        self.assertEqual(self.accounts.youtube_channels()[0]["title"],"Legacy")
        self.assert_status(409,self.accounts.check_youtube,owner)
        before=len(self.calls)
        self.accounts.disconnect_youtube(owner)
        self.assertEqual(len(self.calls),before)
        self.assertEqual(self.accounts.youtube_channels(),[])

    def test_other_session_revocation_keeps_only_current_session(self):
        current,_=self.sign_in()
        other,_=self.sign_in()
        details=self.accounts.account_sessions(current)
        self.assertEqual(details["count"],2)
        self.assertEqual(sum(row["current"] for row in details["sessions"]),1)
        self.assertFalse(any("token" in row or "id" in row for row in details["sessions"]))
        self.assertEqual(self.accounts.logout_other_sessions(current),1)
        self.assertFalse(self.accounts.authenticated(other))
        self.assertTrue(self.accounts.authenticated(current))
        self.assert_status(401,self.accounts.logout_other_sessions,other)

    def test_late_google_grant_after_session_loss_can_only_be_revoked(self):
        owner,_=self.sign_in()
        params,browser=self.begin(YOUTUBE,owner)
        def grant_after_sign_out():
            self.accounts.logout(owner)
            return {"scope":YOUTUBE_SCOPE,"token_type":"Bearer","access_token":"Late-Access",
                    "refresh_token":"Late-Refresh"}
        self.replies.append(grant_after_sign_out)
        self.assert_status(401,self.complete,YOUTUBE,owner+"; "+browser,params)
        self.assertEqual(self.calls[-1][0],TOKEN_URL)
        self.assertEqual(self.accounts.youtube_connection()["status"],"disconnect_pending")
        self.assertEqual(self.accounts.youtube_channels(),[])
        with self.store.tx(False) as cx:
            self.assertNotIn("Late-Refresh","".join(cx.iterdump()))
        new_owner,_=self.sign_in()
        self.assert_status(409,self.accounts.check_youtube,new_owner)
        self.assert_status(409,self.accounts.begin,YOUTUBE,new_owner)
        self.replies.append({})
        self.accounts.disconnect_youtube(new_owner)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"Late-Refresh"}}))
        self.assertEqual(self.accounts.youtube_connection()["status"],"not_connected")

    def test_settings_returns_401_if_google_session_expires_before_read(self):
        from unittest.mock import patch
        from cutline.server import Studio

        owner,_=self.sign_in()
        studio=Studio(self.store,None)
        studio.accounts=self.accounts
        original=self.accounts.authenticated
        def expire_after_outer_check(cookie):
            result=original(cookie)
            self.now+=SESSION_TTL
            return result
        seen=[]
        with patch.object(self.accounts,"authenticated",side_effect=expire_after_outer_check):
            body=studio({"REQUEST_METHOD":"GET","PATH_INFO":"/api/settings","HTTP_COOKIE":owner},
                        lambda status,headers:seen.append(status))
        self.assertEqual(seen,["401 Unauthorized"])
        self.assertIn("Sign in with Google",json.loads(b"".join(body))["error"])

    def test_expired_session_and_youtube_snapshot_are_not_served_and_pruned(self):
        owner,_=self.sign_in()
        params,browser=self.begin(YOUTUBE,owner)
        self.stub_youtube()
        self.complete(YOUTUBE,owner+"; "+browser,params)
        self.now+=SESSION_TTL
        self.assertFalse(self.accounts.authenticated(owner))
        self.now+=CHANNEL_TTL-SESSION_TTL
        self.assertEqual(self.accounts.youtube_channels(),[])
        self.accounts.prune()
        with self.store.tx(False) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM account_youtube_snapshot").fetchone()[0],0)
            self.assertEqual(cx.execute("SELECT count(*) FROM account_owner_session").fetchone()[0],0)


if __name__=="__main__":
    unittest.main()

