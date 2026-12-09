"""Local state regressions, NOT authenticated transport qualification.

Validation is deliberately stubbed to isolate generator cancellation semantics;
only the release flock/context and shared real factory are exercised here.
"""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from cutline import managed_lifecycle as managed
from cutline.lifecycle_services import _ServiceFactory


class ManagedStateTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        release=root/'release';release.touch(mode=0o600)
        owner=root/'owner';owner.touch(mode=0o600)
        fd=os.open(owner,os.O_RDONLY);self.addCleanup(os.close,fd)
        b=self.binding=managed.ManagedLifecycle.__new__(managed.ManagedLifecycle)
        b._condition=threading.Condition();b._active=0;b._owner=fd
        b.authorized=True;b.committed=True;b.state='ready'
        b.manifest={'pins':{'release':managed.identity(release.stat())}}
        b.validate=lambda:None  # state-only probe; NEVER a policy/peer proof.
        self.enterContext(patch.dict(managed.PATHS,{'release':release}))
        self.services=_ServiceFactory(root,b,validator=lambda:None)

    def stream(self,fail=False):
        class Stream:
            closed=0
            def __iter__(self):return self
            def __next__(self):return b'chunk'
            def close(self):
                self.closed+=1
                if fail:raise OSError('fixture close error')
        stream=Stream()
        self.services.studio=lambda environ,start:stream
        response=iter(self.services({},lambda *args:None))
        self.assertEqual(next(response),b'chunk')
        self.assertEqual(self.binding._active,1)
        return stream,response

    def test_normal_early_wsgi_close_keeps_owner_ready(self):
        stream,response=self.stream()
        response.close()
        self.assertEqual(stream.closed,1)
        self.assertEqual(self.binding._active,0)
        self.assertEqual(self.binding.state,'ready')
        with self.binding.operation():self.assertEqual(self.binding._active,1)

    def test_delegate_close_failure_still_fails_lifecycle(self):
        stream,response=self.stream(fail=True)
        with self.assertRaises(OSError):response.close()
        self.assertEqual(stream.closed,1)
        self.assertEqual(self.binding._active,0)
        self.assertEqual(self.binding.state,'failed')
        with self.assertRaises(managed.ManagedUnavailable):
            with self.binding.operation():pass

    def test_worker_baseexception_closes_admission(self):
        stop=threading.Event()
        def fail(_):raise SystemExit('fixture unexpected worker exit')
        def close():self.binding.close_admission();stop.set()
        with self.assertRaises(SystemExit):managed._service_loop(stop,fail,.5,close)
        self.assertEqual(self.binding.state,'draining')
        self.assertTrue(stop.is_set())

    def test_worker_regular_exception_closes_admission(self):
        stop=threading.Event()
        def fail(_):raise OSError('fixture unexpected worker exit')
        def close():self.binding.close_admission();stop.set()
        managed._service_loop(stop,fail,.5,close)
        self.assertEqual(self.binding.state,'draining')
        self.assertTrue(stop.is_set())


class InvocationDeadlineTests(unittest.TestCase):
    def test_original_budget_survives_phase_transitions_without_refresh(self):
        deadline=managed.invocation_deadline(1110,clock=lambda:50,wall_clock=lambda:1000)
        self.assertEqual(deadline,160)
        # START after 30 seconds and COMMIT after 100 seconds share the same cap.
        self.assertEqual(managed.remaining_invocation(deadline,1110,clock=lambda:80,wall_clock=lambda:1030),80)
        self.assertEqual(managed.remaining_invocation(deadline,1110,clock=lambda:150,wall_clock=lambda:1100),10)

    def test_wall_clock_changes_never_extend_monotonic_budget(self):
        self.assertEqual(managed.remaining_invocation(160,1110,clock=lambda:150,wall_clock=lambda:900),10)
        self.assertEqual(managed.remaining_invocation(160,1110,clock=lambda:150,wall_clock=lambda:1107),3)
        for mono,wall in ((160,1000),(150,1110),(161,1111)):
            with self.assertRaises(managed.ManagedUnavailable):
                managed.remaining_invocation(160,1110,clock=lambda:mono,wall_clock=lambda:wall)

    def test_invalid_stale_or_overlong_ticket_is_rejected(self):
        for expires in (True,1000,999,1121,'1110',float('nan')):
            with self.assertRaises(managed.ManagedUnavailable):
                managed.invocation_deadline(expires,clock=lambda:50,wall_clock=lambda:1000)

    def test_monotonic_anchor_is_captured_before_wall_clock(self):
        calls=[]
        def mono():calls.append('mono');return 50
        def wall():calls.append('wall');return 1000
        self.assertEqual(managed.invocation_deadline(1110,clock=mono,wall_clock=wall),160)
        self.assertEqual(calls,['mono','wall'])


if __name__=='__main__':unittest.main()
