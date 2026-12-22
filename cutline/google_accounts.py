"""Google sign-in for isolated accounts and read-only workspace YouTube authorization.

Codes are exchanged over direct, certificate-verified HTTPS. Access and Google
sign-in tokens are never retained; only the YouTube refresh token is persisted,
encrypted and bound to the account/workspace and YouTube client.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import base64
import binascii
import hashlib
import fcntl
from http.client import HTTPException
from http.cookies import CookieError, SimpleCookie
import json
import os
import re
import secrets
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet=None

LOGIN, YOUTUBE = "google", "youtube"
CALLBACK = {LOGIN: "/auth/google/callback", YOUTUBE: "/auth/youtube/callback"}
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNELS_URL = "https://youtube.googleapis.com/youtube/v3/channels"
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SESSION_COOKIE = "__Host-cutline-owner"
OAUTH_COOKIE = {kind: "__Host-cutline-" + kind for kind in CALLBACK}
OAUTH_TTL = 600
SESSION_TTL = 12*60*60
CHANNEL_TTL = 24*60*60
YOUTUBE_CHECK_INTERVAL = 24*60*60
YOUTUBE_MAINTENANCE_RETRY = 60*60
YOUTUBE_TERMS_VERSION = "youtube-readonly-v1"
MAX_PENDING = 64
MAX_SESSIONS = 16
MAX_MEMBERS = 25
MAX_REPLY = 512*1024
OPAQUE = re.compile(r"[A-Za-z0-9_-]{43}")
SUBJECT = re.compile(r"[!-~]{1,255}")
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,150}\.apps\.googleusercontent\.com")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
BEARER = re.compile(r"[A-Za-z0-9._~+/=-]{1,8192}")

TABLES = (
    """CREATE TABLE IF NOT EXISTS account_oauth_pending (
       state_hash TEXT PRIMARY KEY, browser_hash TEXT NOT NULL,
       kind TEXT NOT NULL, identity TEXT NOT NULL,
       client_binding TEXT NOT NULL, verifier TEXT NOT NULL,
       nonce TEXT, session_hash TEXT, youtube_revision INTEGER,
       started INTEGER NOT NULL, expires INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS account_owner_session (
       token_hash TEXT PRIMARY KEY, identity TEXT NOT NULL,
       created INTEGER NOT NULL, expires INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS account_member (
       id TEXT PRIMARY KEY, subject TEXT NOT NULL UNIQUE, created INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS account_member_session (
       token_hash TEXT PRIMARY KEY, member_id TEXT NOT NULL REFERENCES account_member(id),
       identity TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS account_member_session_owner
       ON account_member_session(member_id,identity,expires)""",
    """CREATE TABLE IF NOT EXISTS account_youtube_revision (
       identity TEXT PRIMARY KEY, revision INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS account_youtube_connection (
       identity TEXT PRIMARY KEY, client_id TEXT NOT NULL, refresh_cipher TEXT NOT NULL,
       status TEXT NOT NULL CHECK(status IN ('connected','needs_reconnect','disconnect_pending')),
       checked_at INTEGER
    )""",
    """CREATE TABLE IF NOT EXISTS account_youtube_maintenance (
       identity TEXT PRIMARY KEY, next_attempt INTEGER NOT NULL,
       reconnect INTEGER NOT NULL DEFAULT 0 CHECK(reconnect IN (0,1))
    )""",
    """CREATE TABLE IF NOT EXISTS account_youtube_snapshot (
       identity TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
       handle TEXT, expires INTEGER NOT NULL, PRIMARY KEY(identity,id)
    )""",
)


class OAuthError(Exception):
    """Only a status and a fixed, user-safe message for the HTTP layer."""
    def __init__(self, status, message, *, invalid_grant=False):
        super().__init__(message)
        self.status = status
        self.public = message
        self.invalid_grant = invalid_grant


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _google_json(url, *, post=None, bearer=None):
    # No environment-configured HTTP proxy, redirects, or browser-supplied
    # endpoint. This direct TLS exchange is the origin authentication boundary.
    headers = {"Accept": "application/json"}
    if post is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer is not None:
        headers["Authorization"] = "Bearer " + bearer
    request = Request(url, data=urlencode(post).encode("ascii") if post is not None else None,
                      headers=headers)
    try:
        with build_opener(ProxyHandler({}), HTTPSHandler(), NoRedirect()).open(request,timeout=10) as response:
            if url==REVOKE_URL:
                if response.status!=200:
                    raise ValueError()
                return {}
            raw = response.read(MAX_REPLY+1)
        if len(raw)>MAX_REPLY:
            raise ValueError()
        result = json.loads(raw)
        if not isinstance(result,dict):
            raise ValueError()
        return result
    except HTTPError as exc:
        invalid_grant=False
        try:
            if url==TOKEN_URL and exc.code==400:
                body=json.loads(exc.read(4097))
                invalid_grant=isinstance(body,dict) and body.get("error")=="invalid_grant"
        except (OSError, ValueError, UnicodeError, HTTPException, RecursionError):
            pass
        finally:
            exc.close()
        raise OAuthError(502,"Google could not complete this request. Please try again.",
                         invalid_grant=invalid_grant) from None
    except (OSError, ValueError, UnicodeError, HTTPException, RecursionError):
        raise OAuthError(502,"Google could not complete this request. Please try again.") from None


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _cookie(name, value="", ttl=0):
    return f"{name}={value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={ttl}"


def _cookie_value(header, name):
    if not isinstance(header,str) or len(header)>16384:
        return None
    segments = [part.strip() for part in header.split(";") if part.split("=",1)[0].strip()==name]
    if len(segments)!=1:
        return None
    jar = SimpleCookie()
    try:
        jar.load(segments[0])
    except CookieError:
        return None
    item = jar.get(name)
    return item.value if item and OPAQUE.fullmatch(item.value) else None


def _origin(value):
    try:
        if any(c.isspace() or ord(c)<32 for c in value):
            return None
        target = urlsplit(value)
        if (target.scheme=="https" and target.hostname and target.username is None and
                target.path in ("","/") and not target.query and not target.fragment and
                all(c.isascii() and (c.isalnum() or c in ".-") for c in target.hostname)):
            host = target.hostname
            port = target.port
            if port==0:
                return None
            if port and port!=443:
                host += f":{port}"
            return "https://"+host
    except ValueError:
        pass
    return None


@dataclass(frozen=True, repr=False)
class Credentials:
    client_id: str
    secret: str

    @property
    def binding(self):
        # Changing effective credentials invalidates unfinished code exchanges.
        return _sha(json.dumps((self.client_id,self.secret)))


def _credentials(env, prefix):
    client = env.get(prefix+"_CLIENT_ID","")
    secret = env.get(prefix+"_CLIENT_SECRET","")
    return Credentials(client,secret) if CLIENT_ID.fullmatch(client) and 0<len(secret)<=256 else None


def _once(query, name, limit):
    values=query.get(name)
    return values[0] if (isinstance(values,list) and len(values)==1 and isinstance(values[0],str)
                         and 0<len(values[0])<=limit) else None


def _direct_id_claims(token):
    """Decode only the ID token returned by our authenticated backchannel.

    Google documents trusting this *direct* authenticated HTTPS exchange. No
    browser-supplied token enters this method; handle JWT/claim verification
    independently if the deployment ever changes that trust boundary.
    """
    if not isinstance(token,str) or len(token)>16384:
        raise OAuthError(502,"Google did not return a usable sign-in identity.")
    try:
        head,payload,signature = token.split(".")
        if not all(BASE64URL.fullmatch(value) for value in (head,payload,signature)):
            raise ValueError()
        fields = []
        for value in (head,payload):
            buf = base64.b64decode(value+"="*((-len(value))%4),altchars=b"-_",validate=True)
            fields.append(json.loads(buf))
        metadata,claims=fields
        if not isinstance(metadata,dict) or metadata.get("alg")!="RS256" or not isinstance(claims,dict):
            raise ValueError()
        return claims
    except (ValueError, TypeError, UnicodeError, binascii.Error, RecursionError):
        raise OAuthError(502,"Google did not return a usable sign-in identity.") from None


class GoogleAccounts:
    def __init__(self, store, *, env=None, clock=time.time, transport=None):
        env=os.environ if env is None else env
        self.store, self.clock, self._transport = store,clock,transport or _google_json
        self.public_origin=self.origin=_origin(env.get("CUTLINE_PUBLIC_ORIGIN",""))
        self.owner_sub=env.get("CUTLINE_GOOGLE_OWNER_SUB","")
        self.owner_email=env.get("CUTLINE_GOOGLE_OWNER_EMAIL","").strip().casefold()
        self._credentials={LOGIN:_credentials(env,"CUTLINE_GOOGLE"),YOUTUBE:_credentials(env,"CUTLINE_YOUTUBE")}
        login,youtube=self._credentials[LOGIN],self._credentials[YOUTUBE]
        self.login_enabled=bool(self.origin and login and SUBJECT.fullmatch(self.owner_sub))
        self.public_signup=env.get("CUTLINE_PUBLIC_SIGNUP")=="1"
        self._vault=None
        if Fernet is not None:
            try:
                key=env.get("CUTLINE_STORAGE_ENCRYPTION_KEY","")
                if len(key)==44 and re.fullmatch(r"[A-Za-z0-9_-]{43}=",key):
                    self._vault=Fernet(key.encode("ascii"))
            except ValueError:
                pass
        self.youtube_enabled=bool(env.get("CUTLINE_ENABLE_YOUTUBE_LINKING")=="1" and self._vault
                                  and self.login_enabled and youtube and youtube.client_id!=login.client_id)
        # Existing login sessions still invalidate on sign-in config edits.
        # A verified stable Google sub owns its durable grants even if the app
        # origin, email, or OAuth login credentials change.
        self._youtube_identity=_sha("cutline-youtube-owner-v1:"+self.owner_sub)
        self._identity=_sha(json.dumps((self.origin,login.binding if login else "",self.owner_sub,self.owner_email)))
        # Only the historical root workspace may recognize old snapshots keyed
        # by the previous login identity. New scopes use just their durable ID.
        self._youtube_snapshot_alias=self._identity
        self._youtube_workspaces={}
        self._youtube_workspace_lock=threading.Lock()
        self._install_storage()

    def _install_storage(self):
        with self.store.tx() as cx:
            for sql in TABLES:
                cx.execute(sql)
            self._prune(cx,self._now())

    @property
    def storage_ready(self):
        return self._vault is not None

    def _now(self):
        return int(self.clock())

    @staticmethod
    def _prune(cx, now):
        for table in ("account_oauth_pending","account_owner_session","account_member_session","account_youtube_snapshot"):
            cx.execute(f"DELETE FROM {table} WHERE expires<=?",(now,))

    def prune(self):
        """Called by the host at startup and periodically even if no one signs in."""
        with self.store.tx() as cx:
            self._prune(cx,self._now())

    def _session(self, cx, cookie_header, now):
        token=_cookie_value(cookie_header,SESSION_COOKIE)
        if not self.login_enabled or token is None:
            return None
        token_hash=_sha(token)
        row=cx.execute(
            "SELECT 1 FROM account_owner_session WHERE token_hash=? AND identity=? AND expires>?",
            (token_hash,self._identity,now),
        ).fetchone()
        return token_hash if row else None

    def authenticated(self,cookie_header):
        if not self.login_enabled or not _cookie_value(cookie_header,SESSION_COOKIE):
            return False
        with self.store.tx(False) as cx:
            return self._session(cx,cookie_header,self._now()) is not None

    def _member_session(self, cx, cookie_header, now):
        token=_cookie_value(cookie_header,SESSION_COOKIE)
        if not (self.public_signup and self.login_enabled and token):
            return None
        return cx.execute("""SELECT token_hash,member_id FROM account_member_session
            WHERE token_hash=? AND identity=? AND expires>?""",(_sha(token),self._identity,now)).fetchone()

    def member(self, cookie_header):
        if not self.public_signup or not _cookie_value(cookie_header,SESSION_COOKIE):
            return None
        with self.store.tx(False) as cx:
            row=self._member_session(cx,cookie_header,self._now())
            return row["member_id"] if row else None

    def members(self):
        if not self.public_signup:
            return ()
        with self.store.tx(False) as cx:
            return tuple(row[0] for row in cx.execute("SELECT id FROM account_member ORDER BY rowid"))

    def youtube_session_hash(self,cookie_header,now,*,member):
        """Exact verified root browser session, not just an account hint."""
        with self.store.tx(False) as cx:
            if member is None:
                return self._session(cx,cookie_header,now)
            row=self._member_session(cx,cookie_header,now)
            return row["token_hash"] if row and row["member_id"]==member else None

    def create_receipt_session_view(self, cookie_header, *, member, scope):
        """A read-only equality marker, never accepted as authentication."""
        session = self.youtube_session_hash(cookie_header, self._now(), member=member)
        return _sha("cutline-create-receipt-view-v1\0" + scope + "\0" + session) if session else None

    def youtube_for_workspace(self,store,*,member,workspace_id):
        """Return the YouTube service for a workspace resolved by the caller."""
        if member is not None and not (isinstance(member,str) and re.fullmatch(r"[a-f0-9]{32}",member)):
            raise ValueError("The account session is invalid.")
        if workspace_id!="default" and not (isinstance(workspace_id,str) and re.fullmatch(r"[a-f0-9]{32}",workspace_id)):
            raise ValueError("Choose an existing workspace.")
        account_root=self.store.root if member is None else self.store.root/"members"/member
        workspace_root=account_root if workspace_id=="default" else account_root/"owner-workspaces"/workspace_id
        if store.root!=workspace_root:
            raise ValueError("The workspace does not belong to the signed-in account.")
        if member is None and workspace_id=="default":
            return self
        scope=(member,workspace_id)
        with self._youtube_workspace_lock:
            if scope not in self._youtube_workspaces:
                capture=lambda cookie,now:self.youtube_session_hash(cookie,now,member=member)
                self._youtube_workspaces[scope]=_WorkspaceYouTube(
                    store,self,member=member,workspace_id=workspace_id,session_lookup=capture)
            return self._youtube_workspaces[scope]

    def member_sessions(self,cookie_header):
        now=self._now()
        with self.store.tx(False) as cx:
            current=self._member_session(cx,cookie_header,now)
            if current is None:
                raise OAuthError(401,"Sign in with Google before viewing sessions.")
            rows=[{"created_at":row["created"],"expires_at":row["expires"],
                   "current":row["token_hash"]==current["token_hash"]}
                  for row in cx.execute("""SELECT token_hash,created,expires FROM account_member_session
                    WHERE member_id=? AND identity=? AND expires>? ORDER BY created DESC,rowid DESC""",
                    (current["member_id"],self._identity,now))]
            return {"count":len(rows),"sessions":rows}

    def member_logout_other_sessions(self,cookie_header):
        with self.store.tx() as cx:
            current=self._member_session(cx,cookie_header,self._now())
            if current is None:
                raise OAuthError(401,"Sign in with Google before changing sessions.")
            return cx.execute("""DELETE FROM account_member_session
                WHERE member_id=? AND identity=? AND token_hash!=?""",
                (current["member_id"],self._identity,current["token_hash"])).rowcount

    def _configured(self, kind):
        enabled = self.login_enabled if kind==LOGIN else self.youtube_enabled if kind==YOUTUBE else False
        if not enabled:
            raise OAuthError(503,"This Google connection isn’t configured for the studio.")
        return self._credentials[kind]

    @contextmanager
    def _youtube_operation(self):
        # The single studio data volume supplies a process-safe lock across
        # HTTP workers. No DB transaction is held across network I/O. A crashed
        # process releases the lock; a pending revoke remains durable in SQLite.
        with (self.store.root/"youtube-oauth.lock").open("a") as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise OAuthError(409,"A YouTube account action is already running. Try again shortly.") from None
            yield

    def _connection(self,cx):
        return cx.execute("SELECT * FROM account_youtube_connection WHERE identity=?",
                          (self._youtube_identity,)).fetchone()

    def _advance_youtube(self,cx):
        cx.execute("""INSERT INTO account_youtube_revision(identity,revision) VALUES (?,1)
                        ON CONFLICT(identity) DO UPDATE SET revision=revision+1""",(self._youtube_identity,))
        return self._revision(cx)

    def _revision(self,cx):
        row=cx.execute("SELECT revision FROM account_youtube_revision WHERE identity=?",
                       (self._youtube_identity,)).fetchone()
        return row["revision"] if row else None

    def _clear_channels(self,cx):
        cx.execute("DELETE FROM account_youtube_snapshot WHERE identity IN (?,?)",
                   (self._youtube_snapshot_alias,self._youtube_identity))

    def _save_channels(self,cx,channels,now):
        self._clear_channels(cx)
        cx.executemany("""INSERT INTO account_youtube_snapshot(identity,id,title,handle,expires)
                          VALUES (?,?,?,?,?)""",
                       ((self._youtube_identity,id_,title,handle,now+CHANNEL_TTL)
                        for id_,title,handle in channels))
        cx.execute("UPDATE account_youtube_connection SET checked_at=? WHERE identity=?",
                   (now,self._youtube_identity))

    def _check_connection_can_start(self,cx,cred):
        previous=self._connection(cx)
        if previous and previous["status"]=="disconnect_pending":
            raise OAuthError(409,"Finish disconnecting the previous YouTube account first.")
        if previous and (previous["status"]=="connected" or previous["client_id"]!=cred.client_id):
            raise OAuthError(409,"Check or disconnect the saved YouTube connection before linking another one.")

    def _seal(self,token,client_id):
        if not isinstance(token,str) or not BEARER.fullmatch(token):
            raise OAuthError(502,"Google did not return offline YouTube authorization. Reconnect and grant consent.")
        payload=json.dumps([self._youtube_identity,client_id,token]).encode()
        return self._vault.encrypt(payload).decode("ascii")

    def _unseal(self,row):
        if self._vault is None:
            raise OAuthError(503,"Restore the studio storage key before managing the saved YouTube connection.")
        try:
            owner,client_id,token=json.loads(self._vault.decrypt(row["refresh_cipher"].encode("ascii")))
            if owner!=self._youtube_identity or client_id!=row["client_id"] or not BEARER.fullmatch(token):
                raise ValueError()
            return token
        except (InvalidToken,UnicodeError,ValueError,TypeError):
            raise OAuthError(503,"The studio cannot unlock the saved YouTube connection. Restore its original storage key.") from None

    @staticmethod
    def _client_binding(kind,cred):
        binding=cred.binding
        return _sha(binding+":"+YOUTUBE_TERMS_VERSION) if kind==YOUTUBE else binding

    def begin(self,kind,cookie_header):
        cred=self._configured(kind)
        state,browser,verifier=(secrets.token_urlsafe(32) for _ in range(3))
        nonce=secrets.token_urlsafe(32) if kind==LOGIN else None
        params={"client_id":cred.client_id,"redirect_uri":self.origin+CALLBACK[kind],
                "response_type":"code","scope":"openid email" if kind==LOGIN else YOUTUBE_SCOPE,
                "access_type":"offline" if kind==YOUTUBE else "online","include_granted_scopes":"false",
                "prompt":"consent select_account" if kind==YOUTUBE else "select_account",
                "state":state,"code_challenge":_b64(hashlib.sha256(verifier.encode()).digest()),
                "code_challenge_method":"S256"}
        if nonce:
            params["nonce"]=nonce
        guard=self._youtube_operation() if kind==YOUTUBE else nullcontext()
        with guard, self.store.tx() as cx:
            now=self._now()
            self._prune(cx,now)
            session,revision=None,None
            if kind==YOUTUBE:
                session=self._session(cx,cookie_header,now)
                if session is None:
                    raise OAuthError(401,"Sign in with Google before connecting YouTube.")
                self._check_connection_can_start(cx,cred)
                revision=self._advance_youtube(cx)
                cx.execute("DELETE FROM account_oauth_pending WHERE kind=? AND identity=?",
                           (YOUTUBE,self._identity))
            prior=_cookie_value(cookie_header,OAUTH_COOKIE[kind])
            if prior:
                cx.execute("DELETE FROM account_oauth_pending WHERE kind=? AND identity=? AND browser_hash=?",
                           (kind,self._identity,_sha(prior)))
            count=cx.execute("SELECT count(*) AS n FROM account_oauth_pending WHERE kind=?",(kind,)).fetchone()["n"]
            if count>=MAX_PENDING:
                raise OAuthError(429,"Too many sign-in attempts are pending. Try again in a few minutes.")
            cx.execute("""INSERT INTO account_oauth_pending
                (state_hash,browser_hash,kind,identity,client_binding,verifier,nonce,
                 session_hash,youtube_revision,started,expires) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (_sha(state),_sha(browser),kind,self._identity,self._client_binding(kind,cred),verifier,nonce,
                 session,revision,now,now+OAUTH_TTL))
        return AUTHORIZE+"?"+urlencode(params),_cookie(OAUTH_COOKIE[kind],browser,OAUTH_TTL)

    def _claim(self,kind,cred,cookie_header,query):
        state=_once(query,"state",43)
        browser=_cookie_value(cookie_header,OAUTH_COOKIE[kind])
        if not state or not OPAQUE.fullmatch(state) or not browser:
            raise OAuthError(400,"This Google link expired or doesn’t match this browser. Start again.")
        with self.store.tx() as cx:
            now=self._now()
            row=cx.execute("""SELECT * FROM account_oauth_pending WHERE state_hash=? AND browser_hash=?
                AND kind=? AND identity=? AND client_binding=? AND expires>?""",
                (_sha(state),_sha(browser),kind,self._identity,self._client_binding(kind,cred),now)).fetchone()
            if row is None:
                raise OAuthError(400,"This Google link expired or doesn’t match this browser. Start again.")
            if kind==YOUTUBE and self._session(cx,cookie_header,now)!=row["session_hash"]:
                raise OAuthError(401,"Sign in with Google again before importing YouTube channels.")
            # Delete and commit before touching Google. The same state can never
            # exchange a second code, including after timeout or user denial.
            cx.execute("DELETE FROM account_oauth_pending WHERE state_hash=?",(row["state_hash"],))
        return row

    def finish(self,kind,cookie_header,query):
        cred=self._configured(kind)
        row=self._claim(kind,cred,cookie_header,query)
        code=_once(query,"code",4096)
        issuer=_once(query,"iss",100)
        if "error" in query:
            raise OAuthError(400,"Google authorization was not completed. Nothing was changed.")
        if not code or ("iss" in query and issuer not in ISSUERS):
            raise OAuthError(400,"Google didn’t return a valid authorization. Start again.")
        post={"code":code,"client_id":cred.client_id,"client_secret":cred.secret,
              "redirect_uri":self.origin+CALLBACK[kind],"code_verifier":row["verifier"],
              "grant_type":"authorization_code"}
        if kind==LOGIN:
            reply=self._transport(TOKEN_URL,post=post)
            if self._now()>=row["expires"]:
                raise OAuthError(400,"This authorization expired. Start again.")
            new=self._create_session(cred,row,reply,cookie_header)
            return "/create",[_cookie(OAUTH_COOKIE[kind]),_cookie(SESSION_COOKIE,new,SESSION_TTL)]
        with self._youtube_operation():
            with self.store.tx(False) as cx:
                self._verify_youtube_callback(cx,row,cookie_header)
                self._check_connection_can_start(cx,cred)
            reply=self._transport(TOKEN_URL,post=post)
            access=self._youtube_access(reply)
            refresh=self._seal(reply.get("refresh_token"),cred.client_id)
            abandoned=None
            with self.store.tx() as cx:
                # Check for overwrite independently of the session. Under the
                # operation lock, this can replace only a revoked/invalid
                # credential for the same client, never another active grant.
                self._check_connection_can_start(cx,cred)
                try:
                    self._verify_youtube_callback(cx,row,cookie_header)
                except OAuthError as error:
                    # Google already issued an exact readonly grant, but a
                    # sign-out or timeout invalidated the local handoff. Retain
                    # its encrypted token solely for owner-confirmed revoke.
                    abandoned=error
                status="disconnect_pending" if abandoned else "connected"
                self._clear_channels(cx)
                cx.execute("""INSERT INTO account_youtube_connection
                    (identity,client_id,refresh_cipher,status,checked_at) VALUES (?,?,?,?,NULL)
                    ON CONFLICT(identity) DO UPDATE SET client_id=excluded.client_id,
                       refresh_cipher=excluded.refresh_cipher,status=excluded.status,checked_at=NULL""",
                       (self._youtube_identity,cred.client_id,refresh,status))
                cx.execute("DELETE FROM account_youtube_maintenance WHERE identity=?",(self._youtube_identity,))
                self._schedule_youtube(cx,self._now()+(0 if abandoned else YOUTUBE_CHECK_INTERVAL))
            if abandoned:
                raise abandoned
            channels=self._read_channels(access)
            with self.store.tx() as cx:
                self._verify_youtube_callback(cx,row,cookie_header)
                self._save_channels(cx,channels,self._now())
        return "/settings",[_cookie(OAUTH_COOKIE[kind])]

    def _verify_youtube_callback(self,cx,row,cookie_header):
        now=self._now()
        if self._session(cx,cookie_header,now)!=row["session_hash"]:
            raise OAuthError(401,"Sign in with Google again before connecting YouTube.")
        if now>=row["expires"] or self._revision(cx)!=row["youtube_revision"]:
            raise OAuthError(409,"A newer channel action took precedence. Start again if needed.")

    def _create_session(self,cred,row,reply,cookie_header):
        claims=_direct_id_claims(reply.get("id_token"))
        now=self._now()
        expiry,issued=claims.get("exp"),claims.get("iat")
        if (claims.get("iss") not in ISSUERS or claims.get("aud")!=cred.client_id or
                claims.get("azp",cred.client_id)!=cred.client_id or claims.get("nonce")!=row["nonce"] or
                type(expiry) is not int or type(issued) is not int or
                expiry<=now or issued>now+60 or issued<row["started"]-60 or expiry<=issued):
            raise OAuthError(403,"Google couldn’t verify this sign-in for the studio.")
        subject=claims.get("sub")
        email,verified=claims.get("email"),claims.get("email_verified")
        if subject!=self.owner_sub:
            if not (self.public_signup and isinstance(subject,str) and SUBJECT.fullmatch(subject)
                    and isinstance(email,str) and email and (verified is True or verified=="true")):
                raise OAuthError(403,"This Google account can’t sign in to the studio.")
            return self._create_member_session(subject,cookie_header,row["expires"],expiry)
        if (email is not None or self.owner_email) and (
             not isinstance(email,str) or not email or (verified is not True and verified!="true") or
             (self.owner_email and email.casefold()!=self.owner_email)):
            raise OAuthError(403,"This Google account isn’t the studio owner.")
        new=secrets.token_urlsafe(32)
        with self.store.tx() as cx:
            now=self._now()
            if now>=row["expires"] or now>=expiry:
                raise OAuthError(400,"This authorization expired. Start again.")
            self._prune(cx,now)
            self._remove_current_session(cx,cookie_header)
            cx.execute("INSERT INTO account_owner_session VALUES (?,?,?,?)",
                       (_sha(new),self._identity,now,now+SESSION_TTL))
            cx.execute("""DELETE FROM account_owner_session WHERE identity=? AND token_hash IN
                (SELECT token_hash FROM account_owner_session WHERE identity=? AND token_hash!=?
                 ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET ?)""",
                (self._identity,self._identity,_sha(new),MAX_SESSIONS-1))
        return new

    def _create_member_session(self,subject,cookie_header,state_expiry,token_expiry):
        new=secrets.token_urlsafe(32)
        with self.store.tx() as cx:
            now=self._now()
            if now>=min(state_expiry,token_expiry):
                raise OAuthError(400,"This authorization expired. Start again.")
            self._prune(cx,now)
            row=cx.execute("SELECT id FROM account_member WHERE subject=?",(subject,)).fetchone()
            if row:
                member_id=row["id"]
            else:
                if cx.execute("SELECT count(*) FROM account_member").fetchone()[0]>=MAX_MEMBERS:
                    raise OAuthError(429,"New accounts are temporarily full.")
                member_id=secrets.token_hex(16)
                cx.execute("INSERT INTO account_member VALUES (?,?,?)",(member_id,subject,now))
            self._remove_current_session(cx,cookie_header)
            cx.execute("INSERT INTO account_member_session VALUES (?,?,?,?,?)",
                       (_sha(new),member_id,self._identity,now,now+SESSION_TTL))
            cx.execute("""DELETE FROM account_member_session WHERE member_id=? AND identity=? AND token_hash IN
                 (SELECT token_hash FROM account_member_session WHERE member_id=? AND identity=? AND token_hash!=?
                  ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET ?)""",
                 (member_id,self._identity,member_id,self._identity,_sha(new),MAX_SESSIONS-1))
        return new

    @staticmethod
    def _remove_current_session(cx,cookie_header):
        token=_cookie_value(cookie_header,SESSION_COOKIE)
        if token:
            digest=_sha(token)
            cx.execute("DELETE FROM account_owner_session WHERE token_hash=?",(digest,))
            cx.execute("DELETE FROM account_member_session WHERE token_hash=?",(digest,))
            cx.execute("DELETE FROM account_oauth_pending WHERE session_hash=?",(digest,))

    def logout(self,cookie_header):
        session=_cookie_value(cookie_header,SESSION_COOKIE)
        login_browser=_cookie_value(cookie_header,OAUTH_COOKIE[LOGIN])
        if session or login_browser:
            with self.store.tx() as cx:
                if session:
                    self._remove_current_session(cx,cookie_header)
                if login_browser:
                    cx.execute("DELETE FROM account_oauth_pending WHERE browser_hash=? AND kind=?",
                               (_sha(login_browser),LOGIN))
        return _cookie(SESSION_COOKIE)

    def account_sessions(self,cookie_header):
        now=self._now()
        with self.store.tx(False) as cx:
            current=self._session(cx,cookie_header,now)
            if current is None:
                raise OAuthError(401,"Sign in with Google before viewing sessions.")
            rows=[{"created_at":row["created"],"expires_at":row["expires"],
                   "current":row["token_hash"]==current}
                  for row in cx.execute("""SELECT token_hash,created,expires FROM account_owner_session
                      WHERE identity=? AND expires>? ORDER BY created DESC,rowid DESC""",(self._identity,now))]
            return {"count":len(rows),"sessions":rows}

    def logout_other_sessions(self,cookie_header):
        now=self._now()
        with self.store.tx() as cx:
            current=self._session(cx,cookie_header,now)
            if current is None:
                raise OAuthError(401,"Sign in with Google before changing sessions.")
            self._prune(cx,now)
            cx.execute("""DELETE FROM account_oauth_pending WHERE session_hash IN
                          (SELECT token_hash FROM account_owner_session WHERE identity=? AND token_hash!=?)""",
                       (self._identity,current))
            return cx.execute("DELETE FROM account_owner_session WHERE identity=? AND token_hash!=?",
                              (self._identity,current)).rowcount

    @staticmethod
    def _youtube_access(reply,*,refresh=False):
        scope,token=reply.get("scope"),reply.get("access_token")
        # A refresh may omit scope only when it equals the existing grant.
        if not (refresh and "scope" not in reply) and (
                not isinstance(scope,str) or set(scope.split())!={YOUTUBE_SCOPE}):
            raise OAuthError(403,"Google did not grant only the requested YouTube read-only access.")
        if (reply.get("token_type")!="Bearer" or not isinstance(token,str) or not BEARER.fullmatch(token)):
            raise OAuthError(502,"Google did not return usable YouTube access.")
        return token

    def _read_channels(self,token):
        rows,page={},None
        for _ in range(5):
            params={"part":"snippet","mine":"true","maxResults":"50",
                    "fields":"nextPageToken,items(id,snippet(title,customUrl))"}
            if page:
                params["pageToken"]=page
            data=self._transport(CHANNELS_URL+"?"+urlencode(params),bearer=token)
            items=data.get("items",[])
            if not isinstance(items,list) or len(items)>50:
                raise OAuthError(502,"YouTube did not return a usable channel list.")
            for item in items:
                if not isinstance(item,dict) or not isinstance(item.get("snippet"),dict):
                    raise OAuthError(502,"YouTube returned an invalid channel record.")
                id_,snippet=item.get("id"),item["snippet"]
                title,handle=snippet.get("title"),snippet.get("customUrl")
                if (not isinstance(id_,str) or not CHANNEL_ID.fullmatch(id_) or
                        not isinstance(title,str) or not title.strip() or len(title)>255):
                    raise OAuthError(502,"YouTube returned an invalid channel record.")
                if (not isinstance(handle,str) or not handle.startswith("@") or len(handle)>100 or
                        not all(ch.isalnum() or ch in "@-._" for ch in handle)):
                    handle=None
                rows[id_]=(id_,title,handle)
            page=data.get("nextPageToken")
            if page is None:
                if not rows:
                    raise OAuthError(422,"This YouTube account doesn’t have a channel to import.")
                return tuple(rows.values())
            if not isinstance(page,str) or not 0<len(page)<=512:
                raise OAuthError(502,"YouTube did not return a usable channel list.")
        raise OAuthError(502,"Too many YouTube channel pages. No channel information was changed.")

    def _youtube_channels(self,cx,now):
        return [dict(row) for row in cx.execute(
            """SELECT id,title,handle,expires AS expires_at FROM account_youtube_snapshot
               WHERE identity IN (?,?) AND expires>? ORDER BY title,id""",
            (self._youtube_snapshot_alias,self._youtube_identity,now))]

    def youtube_channels(self):
        with self.store.tx(False) as cx:
            return self._youtube_channels(cx,self._now())

    def _youtube_connection(self,cx,now):
        row=self._connection(cx)
        if row:
            return {"status":row["status"],"checked_at":row["checked_at"]}
        if cx.execute("SELECT 1 FROM account_youtube_maintenance WHERE identity=? AND reconnect=1",
                      (self._youtube_identity,)).fetchone():
            return {"status":"needs_reconnect","checked_at":None}
        snapshot=cx.execute("""SELECT 1 FROM account_youtube_snapshot
            WHERE identity IN (?,?) AND expires>? LIMIT 1""",
            (self._youtube_snapshot_alias,self._youtube_identity,now)).fetchone()
        return {"status":"snapshot_only" if snapshot else "not_connected","checked_at":None}

    def youtube_connection(self):
        with self.store.tx(False) as cx:
            return self._youtube_connection(cx,self._now())

    def youtube_overview(self,cookie_header):
        """One authenticated snapshot of the workspace's channel and grant status."""
        with self.store.tx(False) as cx:
            now=self._now()
            if self._session(cx,cookie_header,now) is None:
                raise OAuthError(401,"Sign in with Google before managing YouTube.")
            return self._youtube_channels(cx,now),self._youtube_connection(cx,now)

    def _require_session(self,cx,cookie_header):
        if self._session(cx,cookie_header,self._now()) is None:
            raise OAuthError(401,"Sign in with Google before managing YouTube.")

    def _schedule_youtube(self,cx,next_attempt):
        cx.execute("""INSERT INTO account_youtube_maintenance(identity,next_attempt) VALUES (?,?)
                      ON CONFLICT(identity) DO UPDATE SET next_attempt=excluded.next_attempt""",
                   (self._youtube_identity,next_attempt))

    def _flag_reconnect(self,*,invalid_grant=False):
        with self.store.tx() as cx:
            self._clear_channels(cx)
            if invalid_grant:
                # Keep only a local UI status, never a rejected credential. Old
                # app versions see a disconnected workspace if rolled back.
                cx.execute("DELETE FROM account_youtube_connection WHERE identity=?",(self._youtube_identity,))
                self._schedule_youtube(cx,self._now())
                cx.execute("UPDATE account_youtube_maintenance SET reconnect=1 WHERE identity=?",
                           (self._youtube_identity,))
            else:
                cx.execute("""UPDATE account_youtube_connection SET status='needs_reconnect',checked_at=NULL
                              WHERE identity=?""",(self._youtube_identity,))

    def _refresh_youtube(self,row):
        """Refresh inside the scope lock, with no SQLite transaction held across I/O."""
        cred=self._configured(YOUTUBE)
        if cred.client_id!=row["client_id"]:
            raise OAuthError(409,"Disconnect the saved YouTube client before connecting a new one.")
        token=self._unseal(row)
        try:
            reply=self._transport(TOKEN_URL,post={
                "grant_type":"refresh_token","refresh_token":token,
                "client_id":cred.client_id,"client_secret":cred.secret,
            })
        except OAuthError as error:
            if not error.invalid_grant:
                raise
            self._flag_reconnect(invalid_grant=True)
            raise OAuthError(409,"Google no longer accepts this access. Reconnect YouTube.") from None
        # Save a rotated credential before checking scope, session or channel
        # metadata, so a disconnect can still revoke the current token.
        if "refresh_token" in reply:
            refresh=self._seal(reply["refresh_token"],cred.client_id)
            with self.store.tx() as cx:
                cx.execute("UPDATE account_youtube_connection SET refresh_cipher=? WHERE identity=?",
                           (refresh,self._youtube_identity))
        try:
            access=self._youtube_access(reply,refresh=True)
        except OAuthError as error:
            if error.status==403:
                self._flag_reconnect()
            raise
        with self.store.tx() as cx:
            self._schedule_youtube(cx,self._now()+YOUTUBE_CHECK_INTERVAL)
        return access

    def check_youtube(self,cookie_header):
        with self._youtube_operation():
            with self.store.tx(False) as cx:
                self._require_session(cx,cookie_header)
                row=self._connection(cx)
                if not row or row["status"]!="connected":
                    raise OAuthError(409,"Connect or reconnect YouTube before checking it.")
            access=self._refresh_youtube(row)
            channels=self._read_channels(access)
            with self.store.tx() as cx:
                self._require_session(cx,cookie_header)
                self._save_channels(cx,channels,self._now())
            return self.youtube_connection()

    def maintain_youtube(self):
        """Purge expired cards and reconcile only this workspace's offline grant."""
        now=self._now()
        scope=(self._youtube_snapshot_alias,self._youtube_identity,now)
        with self.store.tx(False) as cx:
            expired=cx.execute("""SELECT 1 FROM account_youtube_snapshot
                                  WHERE identity IN (?,?) AND expires<=? LIMIT 1""",scope).fetchone()
            row=self._connection(cx)
            scheduled=cx.execute("SELECT next_attempt FROM account_youtube_maintenance WHERE identity=?",
                                 (self._youtube_identity,)).fetchone()
        if expired:
            with self.store.tx() as cx:
                cx.execute("DELETE FROM account_youtube_snapshot WHERE identity IN (?,?) AND expires<=?",scope)
        if not self.youtube_enabled or not row or (scheduled and scheduled["next_attempt"]>now):
            return
        # Authorization/revocation I/O is never run during an app release or by
        # GET requests. Re-read after acquiring the same lock as manual changes.
        with self._youtube_operation():
            with self.store.tx() as cx:
                row=self._connection(cx)
                if not row or not self._vault:
                    return
                now=self._now()
                next_row=cx.execute("SELECT next_attempt FROM account_youtube_maintenance WHERE identity=?",
                                    (self._youtube_identity,)).fetchone()
                if next_row and next_row["next_attempt"]>now:
                    return
                # Persist the throttle before network I/O, including across crash/restart.
                self._schedule_youtube(cx,now+YOUTUBE_MAINTENANCE_RETRY)
            if row["status"]=="disconnect_pending":
                self._revoke_youtube(row)
            else:
                self._refresh_youtube(row)

    def _revoke_youtube(self,row):
        self._transport(REVOKE_URL,post={"token":self._unseal(row)})
        with self.store.tx() as cx:
            cx.execute("DELETE FROM account_youtube_connection WHERE identity=?",(self._youtube_identity,))
            cx.execute("DELETE FROM account_youtube_maintenance WHERE identity=?",(self._youtube_identity,))

    def disconnect_youtube(self,cookie_header):
        with self._youtube_operation():
            with self.store.tx() as cx:
                self._require_session(cx,cookie_header)
                row=self._connection(cx)
                # Immediately remove the metadata and fence any not-yet-started
                # consent flow. Do not silently discard an unrevoked credential.
                self._clear_channels(cx)
                self._advance_youtube(cx)
                cx.execute("DELETE FROM account_oauth_pending WHERE identity=? AND kind=?",
                           (self._identity,YOUTUBE))
                if not row:
                    cx.execute("DELETE FROM account_youtube_maintenance WHERE identity=?",(self._youtube_identity,))
                    return
                cx.execute("""UPDATE account_youtube_connection SET status='disconnect_pending',checked_at=NULL
                              WHERE identity=?""",(self._youtube_identity,))
                self._schedule_youtube(cx,self._now()+YOUTUBE_MAINTENANCE_RETRY)
            try:
                self._revoke_youtube(row)
            except OAuthError:
                raise OAuthError(502,"Local channel data was removed, but Google didn’t confirm revocation. Retry Disconnect.") from None


class _WorkspaceYouTube(GoogleAccounts):
    """YouTube-only auth view over one workspace's DB and root sessions."""

    def __init__(self,store,root,*,member,workspace_id,session_lookup):
        self.store,self.clock=store,root.clock
        self.origin=self.public_origin=root.origin
        self._transport=lambda url,**kwargs:root._transport(url,**kwargs)
        self._credentials={YOUTUBE:root._credentials[YOUTUBE]}
        self._vault=root._vault
        self.youtube_enabled=root.youtube_enabled
        self.login_enabled=self.public_signup=False
        self._session_lookup=session_lookup
        account=("legacy",root.owner_sub) if member is None else ("account",member)
        self._youtube_identity=_sha(json.dumps(
            ("cutline-youtube-workspace-v1",account,workspace_id),separators=(",",":")))
        # OAuth pending state is invalidated on root login reconfiguration,
        # without invalidating existing workspace-linked refresh grants.
        self._identity=_sha(json.dumps(("cutline-youtube-workspace-session-v1",
                                       root._identity,self._youtube_identity),separators=(",",":")))
        self._youtube_snapshot_alias=self._youtube_identity
        self._install_storage()

    def _session(self,cx,cookie_header,now):
        return self._session_lookup(cookie_header,now)
