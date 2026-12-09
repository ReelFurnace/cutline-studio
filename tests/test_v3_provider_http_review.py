"""Independent transport review probes; all external socket I/O is forbidden."""
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import io
import sqlite3
from threading import Barrier
import unittest
from unittest.mock import patch
from urllib import request as urlrequest
from urllib.response import addinfourl

from cutline.v3.provider_http import HTTPTransportError,secure_opener
import test_v3_provider_http as fixtures


class IndependentHTTPReview(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.HTTPTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        # Tests must fail locally before any socket or DNS request if a mocked
        # handler is accidentally bypassed.
        for target in ("socket.create_connection","socket.socket.connect"):
            guard=patch(target,side_effect=AssertionError("External I/O is forbidden by the review harness"))
            guard.start();self.addCleanup(guard.stop)

    def durable_claim(self):
        database=self.fixture.directory/"permit-review.sqlite3"
        cx=sqlite3.connect(database)
        cx.execute("CREATE TABLE claims (permit_id TEXT PRIMARY KEY)")
        cx.close()
        def claim(permit):
            cx=sqlite3.connect(database,timeout=3)
            try:
                with cx:
                    won=cx.execute("INSERT OR IGNORE INTO claims VALUES (?)",(permit.permit_id,)).rowcount==1
                return won
            finally:
                cx.close()
        return database,claim

    @staticmethod
    def outcome(transport):
        try:
            return transport.request(fixtures.request()).status
        except HTTPTransportError as error:
            return error.code

    def test_two_instances_and_a_restart_share_one_durable_claim(self):
        database,claim=self.durable_claim()
        together=Barrier(2)
        def issue(*args):
            permit=self.fixture.permit(*args)
            together.wait(timeout=3)
            return permit
        transports=[self.fixture.transport(permit_issuer=issue,claim_permit=claim) for _ in range(2)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(self.outcome,transports))
        self.assertCountEqual(outcomes,[200,"PERMIT_CLAIM_REFUSED"])
        self.assertEqual(sum(len(t.opener.calls) for t in transports),1)
        restarted=self.fixture.transport(claim_permit=claim)
        self.assertEqual(self.outcome(restarted),"PERMIT_CLAIM_REFUSED")
        self.assertEqual(restarted.opener.calls,[])
        cx=sqlite3.connect(database)
        try:
            self.assertEqual(cx.execute("SELECT count(*) FROM claims").fetchone()[0],1)
        finally:
            cx.close()

    def test_committed_claim_with_lost_ack_never_reaches_network_or_replays(self):
        _,claim=self.durable_claim()
        def interrupted(permit):
            won=claim(permit)
            if won:
                raise OSError(fixtures.SECRET)
            return False
        first=self.fixture.transport(claim_permit=interrupted)
        error=self.fixture.rejected(first,code="PERMIT_CLAIM_UNAVAILABLE")
        self.assertFalse(error.public()["releases_reservation"])
        self.assertEqual(first.opener.calls,[])
        restarted=self.fixture.transport(claim_permit=claim)
        self.assertEqual(self.outcome(restarted),"PERMIT_CLAIM_REFUSED")
        self.assertEqual(restarted.opener.calls,[])

    def test_real_default_urllib_handler_chain_does_not_follow_redirects(self):
        class FixtureHTTPS(urlrequest.BaseHandler):
            handler_order=100
            def __init__(self):
                self.requests=[]
            def https_open(self,request):
                self.requests.append(request.full_url)
                headers=Message()
                headers["Location"]="https://foreign.invalid/must-not-receive-the-key"
                headers["Content-Type"]="application/json"
                response=addinfourl(io.BytesIO(b"{}"),headers,request.full_url,302)
                response.msg="Found"
                return response
        handler=FixtureHTTPS()
        opener=secure_opener()
        opener.add_handler(handler)
        transport=self.fixture.transport(opener=opener)
        self.fixture.rejected(transport,code="REDIRECT_DENIED",sent=True)
        self.assertEqual(handler.requests,[fixtures.INTERACTIONS])

    def test_private_symlink_spool_refuses_before_claim_or_request(self):
        destination=self.fixture.directory/"private"
        destination.mkdir(mode=0o700)
        alias=self.fixture.directory/"alias"
        alias.symlink_to(destination,target_is_directory=True)
        transport=self.fixture.transport(spool_directory=alias)
        self.fixture.rejected(transport,fixtures.request("download"),code="PRIVATE_SPOOL_REQUIRED")
        self.assertEqual(self.fixture.claimed,[])
        self.assertEqual(transport.opener.calls,[])
        self.assertEqual(list(destination.iterdir()),[])


if __name__=="__main__":
    unittest.main()
