import base64
import json
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from cutline.db import Store
from cutline.google_accounts import (
    CHANNELS_URL, LOGIN, REVOKE_URL, SESSION_COOKIE, TOKEN_URL, YOUTUBE, YOUTUBE_SCOPE,
    GoogleAccounts, OAuthError, YOUTUBE_MAINTENANCE_RETRY, YOUTUBE_CHECK_INTERVAL,
)
from test_google_accounts import ENV, LOGIN_ID, ORIGIN, OWNER, b64


class WorkspaceYouTubeTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store=Store(temporary.name)
        self.now=2_100_000_000
        self.replies=[]
        self.calls=[]
        self.root=self.fresh()

    def fresh(self):
        return GoogleAccounts(self.store,env={**ENV,"CUTLINE_PUBLIC_SIGNUP":"1"},
                              clock=lambda:self.now,transport=self.transport)

    def transport(self,url,**kwargs):
        self.calls.append((url,kwargs))
        response=self.replies.pop(0)
        return response() if callable(response) else response

    def params(self,service,kind,cookie=""):
        url,opaque=service.begin(kind,cookie)
        return parse_qs(urlsplit(url).query),opaque.split(";",1)[0]

    def sign_in(self,subject):
        query,browser=self.params(self.root,LOGIN)
        claims={"iss":"https://accounts.google.com","aud":LOGIN_ID,"azp":LOGIN_ID,"sub":subject,
                "email":"owner@example.test","email_verified":True,"iat":self.now,
                "exp":self.now+3600,"nonce":query["nonce"][0]}
        token=".".join((b64(b'{"alg":"RS256"}'),b64(json.dumps(claims).encode()),"fixtureSignature"))
        self.replies.append({"id_token":token})
        _,cookies=self.root.finish(LOGIN,browser,{"code":["offline-login"],"state":query["state"]})
        cookie=next(c.split(";",1)[0] for c in cookies if c.startswith(SESSION_COOKIE+"="))
        return cookie,self.root.member(cookie)

    def workspace(self,member,workspace_id="default",root=None):
        root=self.root if root is None else root
        path=self.store.root if member is None else self.store.root/"members"/member
        if workspace_id!="default":
            path=path/"owner-workspaces"/workspace_id
        store=self.store if path==self.store.root else Store(path,allow_legacy_key=False)
        return root.youtube_for_workspace(store,member=member,workspace_id=workspace_id)

    def youtube_reply(self,label):
        return {"scope":YOUTUBE_SCOPE,"token_type":"Bearer","access_token":"fixture-access-"+label,
                "refresh_token":"fixture-refresh-"+label}

    def link(self,service,cookie,label):
        params,browser=self.params(service,YOUTUBE,cookie)
        self.assertEqual(params["scope"],[YOUTUBE_SCOPE])
        self.assertEqual(params["code_challenge_method"],["S256"])
        channel_id="UC"+label*22
        self.replies.extend([self.youtube_reply(label),{"items":[{"id":channel_id,"snippet":{"title":label}}]}])
        destination,_=service.finish(YOUTUBE,cookie+"; "+browser,{"code":["offline-youtube"],"state":params["state"]})
        self.assertEqual(destination,"/settings")
        self.assertEqual(self.calls[-2][0],TOKEN_URL)
        self.assertEqual(self.calls[-1][0].split("?")[0],CHANNELS_URL)
        return channel_id

    def denied(self,status,fn,*args):
        with self.assertRaises(OAuthError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.status,status)

    def test_each_account_and_workspace_keeps_its_own_connection(self):
        alice,a=self.sign_in("alice-fixture")
        bob,b=self.sign_in("bob-fixture")
        owner,_=self.sign_in(OWNER)
        alice_default=self.workspace(a)
        alice_extra=self.workspace(a,"a"*32)
        bob_default=self.workspace(b)
        saved_owner=self.workspace(None)
        self.assertIs(saved_owner,self.root)
        a_default=self.link(alice_default,alice,"A")
        a_extra=self.link(alice_extra,alice,"B")
        b_default=self.link(bob_default,bob,"C")
        root_channel=self.link(saved_owner,owner,"D")
        for service,cookie,expected in ((alice_default,alice,a_default),(alice_extra,alice,a_extra),
              (bob_default,bob,b_default),(saved_owner,owner,root_channel)):
            channels,status=service.youtube_overview(cookie)
            self.assertEqual([channel["id"] for channel in channels],[expected])
            self.assertEqual(status["status"],"connected")
        self.denied(401,alice_extra.youtube_overview,bob)
        self.denied(401,alice_extra.disconnect_youtube,bob)
        self.replies.append({})
        alice_extra.disconnect_youtube(alice)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"fixture-refresh-B"}}))
        self.assertEqual(alice_extra.youtube_overview(alice)[1]["status"],"not_connected")
        self.assertEqual([x["id"] for x in alice_default.youtube_overview(alice)[0]],[a_default])
        self.assertEqual([x["id"] for x in bob_default.youtube_overview(bob)[0]],[b_default])
        self.assertEqual([x["id"] for x in saved_owner.youtube_overview(owner)[0]],[root_channel])
        with self.assertRaisesRegex(ValueError,"does not belong"):
            self.root.youtube_for_workspace(bob_default.store,member=a,workspace_id="default")

    def test_disabled_linking_does_not_make_background_google_calls(self):
        owner,_=self.sign_in(OWNER)
        self.link(self.root,owner,"D")
        disabled=GoogleAccounts(self.store,env={**ENV,"CUTLINE_ENABLE_YOUTUBE_LINKING":"0"},
                                clock=lambda:self.now,transport=self.transport)
        self.assertFalse(disabled.youtube_enabled)
        self.denied(503,disabled.begin,YOUTUBE,owner)
        self.now+=YOUTUBE_CHECK_INTERVAL
        before=len(self.calls)
        disabled.maintain_youtube()
        self.assertEqual(len(self.calls),before)
        with self.store.tx(False) as db:
            self.assertFalse(db.execute("SELECT 1 FROM account_youtube_snapshot").fetchone())
            self.assertTrue(db.execute("SELECT 1 FROM account_youtube_connection").fetchone())

    def test_maintenance_preserves_rotated_grant_not_metadata_after_expiry(self):
        cookie,member=self.sign_in("alice-fixture")
        scope=self.workspace(member)
        self.link(scope,cookie,"A")
        with scope.store.tx(False) as db:
            old=db.execute("SELECT refresh_cipher FROM account_youtube_connection").fetchone()[0]
        self.now+=YOUTUBE_CHECK_INTERVAL
        self.replies.append({"token_type":"Bearer","access_token":"Rotated-Access","refresh_token":"Rotated-Refresh"})
        scope.maintain_youtube()
        self.assertEqual(self.calls[-1][0],TOKEN_URL)
        with scope.store.tx(False) as db:
            self.assertFalse(db.execute("SELECT 1 FROM account_youtube_snapshot").fetchone())
            row=db.execute("SELECT * FROM account_youtube_connection").fetchone()
            self.assertNotEqual(row["refresh_cipher"],old)
            self.assertEqual(scope._unseal(row),"Rotated-Refresh")
        before=len(self.calls)
        self.workspace(member,root=self.fresh()).maintain_youtube()
        self.assertEqual(len(self.calls),before)

    def test_transient_maintenance_and_unconfirmed_disconnect_retry_after_restart(self):
        cookie,member=self.sign_in("alice-fixture")
        scope=self.workspace(member)
        self.link(scope,cookie,"A")
        # Make the grant due without letting the browser session expire.
        with scope.store.tx() as db:
            db.execute("UPDATE account_youtube_maintenance SET next_attempt=?",(self.now,))

        def unavailable():
            raise OAuthError(502,"Temporary provider outage.")

        self.replies.append(unavailable)
        self.denied(502,scope.maintain_youtube)
        self.assertEqual(scope.youtube_connection()["status"],"connected")
        self.assertEqual(len(scope.youtube_channels()),1)
        restarted=self.workspace(member,root=self.fresh())
        before=len(self.calls)
        restarted.maintain_youtube()
        self.assertEqual(len(self.calls),before)
        self.replies.append(unavailable)
        self.denied(502,restarted.disconnect_youtube,cookie)
        self.assertEqual(restarted.youtube_connection()["status"],"disconnect_pending")
        self.assertEqual(restarted.youtube_channels(),[])
        before=len(self.calls)
        restarted.maintain_youtube()
        self.assertEqual(len(self.calls),before)
        self.now+=YOUTUBE_MAINTENANCE_RETRY
        self.replies.append({})
        self.workspace(member,root=self.fresh()).maintain_youtube()
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"fixture-refresh-A"}}))
        self.assertEqual(restarted.youtube_connection()["status"],"not_connected")

    def test_callbacks_require_original_workspace_account_and_exact_session_before_exchange(self):
        alice,a=self.sign_in("alice-fixture")
        same_account_other_session,a2=self.sign_in("alice-fixture")
        bob,b=self.sign_in("bob-fixture")
        self.assertEqual(a,a2)
        original=self.workspace(a)
        sibling=self.workspace(a,"a"*32)
        other=self.workspace(b)
        params,browser=self.params(original,YOUTUBE,alice)
        callback={"code":["offline-youtube"],"state":params["state"]}
        before=len(self.calls)
        self.denied(400,sibling.finish,YOUTUBE,alice+"; "+browser,callback)
        self.denied(400,other.finish,YOUTUBE,bob+"; "+browser,callback)
        self.denied(401,original.finish,YOUTUBE,bob+"; "+browser,callback)
        self.denied(401,original.finish,YOUTUBE,same_account_other_session+"; "+browser,callback)
        self.denied(503,original.begin,LOGIN,alice)
        self.assertEqual(len(self.calls),before)
        self.replies.extend([self.youtube_reply("A"),{"items":[{"id":"UC"+"A"*22,"snippet":{"title":"A"}}]}])
        original.finish(YOUTUBE,alice+"; "+browser,callback)
        self.denied(400,original.finish,YOUTUBE,alice+"; "+browser,callback)
        self.assertEqual(len(self.calls),before+2)
        self.assertEqual(sibling.youtube_overview(alice)[0],[])
        self.assertEqual(other.youtube_overview(bob)[0],[])

    def test_pre_policy_oauth_state_cannot_exchange_a_code(self):
        user,member=self.sign_in("alice-fixture")
        scope=self.workspace(member)
        params,browser=self.params(scope,YOUTUBE,user)
        with scope.store.tx() as cx:
            cx.execute("UPDATE account_oauth_pending SET client_binding=?",
                       (self.root._credentials[YOUTUBE].binding,))
        before=len(self.calls)
        self.denied(400,scope.finish,YOUTUBE,user+"; "+browser,
                    {"code":["offline-youtube"],"state":params["state"]})
        self.assertEqual(len(self.calls),before)

    def test_retains_durable_scope_but_refuses_legacy_alias_and_foreign_cipher(self):
        cookie,member=self.sign_in("alice-fixture")
        default=self.workspace(member)
        sibling_id="a"*32
        sibling=self.workspace(member,sibling_id)
        channel=self.link(default,cookie,"A")
        persisted=self.workspace(member,root=self.fresh())
        self.assertEqual(persisted.youtube_overview(cookie)[0][0]["id"],channel)
        with default.store.tx(False) as db:
            saved=db.execute("SELECT client_id,refresh_cipher FROM account_youtube_connection").fetchone()
        with sibling.store.tx() as db:
            for alias in (self.root._identity,self.root._youtube_identity,sibling._identity):
                db.execute("INSERT OR REPLACE INTO account_youtube_snapshot VALUES (?,?,?,?,?)",
                           (alias,channel,"Foreign legacy snapshot",None,self.now+100))
        self.assertEqual(sibling.youtube_overview(cookie),([],{"status":"not_connected","checked_at":None}))
        with sibling.store.tx() as db:
            db.execute("INSERT INTO account_youtube_connection VALUES (?,?,?,'connected',NULL)",
                       (sibling._youtube_identity,*saved))
        before=len(self.calls)
        self.denied(503,sibling.check_youtube,cookie)
        self.assertEqual(len(self.calls),before)

    def test_signout_during_google_exchange_only_saves_pending_revocation_in_origin(self):
        cookie,member=self.sign_in("alice-fixture")
        origin=self.workspace(member)
        sibling=self.workspace(member,"a"*32)
        params,browser=self.params(origin,YOUTUBE,cookie)

        def exchange_after_logout():
            self.root.logout(cookie)
            return self.youtube_reply("A")

        self.replies.append(exchange_after_logout)
        self.denied(401,origin.finish,YOUTUBE,cookie+"; "+browser,
                    {"code":["offline-youtube"],"state":params["state"]})
        updated,current=self.sign_in("alice-fixture")
        self.assertEqual(current,member)
        self.assertEqual(origin.youtube_overview(updated),([],{"status":"disconnect_pending","checked_at":None}))
        self.assertEqual(sibling.youtube_overview(updated),([],{"status":"not_connected","checked_at":None}))
        self.replies.append({})
        origin.disconnect_youtube(updated)
        self.assertEqual(self.calls[-1],(REVOKE_URL,{"post":{"token":"fixture-refresh-A"}}))


if __name__=="__main__":
    unittest.main()
