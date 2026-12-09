"""Real owned process/lock cleanup, no app/provider/Unix transport proof."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

PATH=Path(__file__).resolve().parents[1]/'tools/qualify_managed_pair.py'
spec=importlib.util.spec_from_file_location('owned_pair_driver',PATH)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

LEAF=r'''
import fcntl,os,signal,sys,time
from pathlib import Path
signal.signal(signal.SIGTERM,signal.SIG_IGN)
f=open(sys.argv[1],'w');fcntl.flock(f,fcntl.LOCK_EX)
Path(sys.argv[2]).write_text(str(os.getpid()))
time.sleep(30)
'''
PARENT=r'''
import subprocess,sys,time
subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3]],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
time.sleep(30)
'''

class OwnedProcessCleanupTests(unittest.TestCase):
    def paths(self):
        folder=tempfile.TemporaryDirectory(prefix='owned-pair-cleanup-');self.addCleanup(folder.cleanup)
        p=Path(folder.name);return p/'lease',p/'pid'
    def command(self,lock,pid):return [sys.executable,'-c',PARENT,LEAF,str(lock),str(pid)]
    def assert_released(self,lock,pid):
        self.assertTrue(pid.exists(),'grandchild must actually have acquired lock')
        with lock.open('r') as stream:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        # A transient adopted zombie has no descriptors/locks and cannot run;
        # direct child is reaped by run_owned, native descendants additionally
        # have the unshare PID-namespace kernel teardown boundary.
        status=Path('/proc')/pid.read_text()/'status'
        if status.exists():
            state=next(line for line in status.read_text().splitlines() if line.startswith('State:'))
            self.assertIn('Z',state,'owned descendant still executing')
    def test_timeout_kills_term_ignoring_descendant_not_unrelated_process(self):
        lock,pid=self.paths()
        old_handlers={sig:signal.getsignal(sig) for sig in (signal.SIGINT,signal.SIGTERM)}
        neighbor=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                module.run_owned(self.command(lock,pid),env={'PATH':os.defpath},timeout=.5,terminate_grace=.1)
            self.assert_released(lock,pid)
            self.assertIsNone(neighbor.poll(),'unrelated process must never be signaled')
            self.assertEqual({sig:signal.getsignal(sig) for sig in old_handlers},old_handlers)
        finally:neighbor.terminate();neighbor.wait(timeout=3)
    def test_normal_completion_returns_output(self):
        result=module.run_owned([sys.executable,'-c','print("ok")'],env={'PATH':os.defpath},timeout=3)
        self.assertEqual((result.returncode,result.stdout),(0,'ok\n'))
    def test_real_sigterm_and_sigint_cleanup(self):
        wrapper=r'''
import importlib.util,sys
spec=importlib.util.spec_from_file_location('driver',sys.argv[1]);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
try:m.run_owned([sys.executable,'-c',sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5]],env={'PATH':'/usr/bin:/bin'},timeout=30,terminate_grace=.1)
except m.FixtureCancelled:raise SystemExit(73)
'''
        for sig in (signal.SIGTERM,signal.SIGINT):
            with self.subTest(signal=sig):
                lock,pid=self.paths()
                runner=subprocess.Popen([sys.executable,'-c',wrapper,str(PATH),PARENT,LEAF,str(lock),str(pid)])
                try:
                    deadline=time.monotonic()+5
                    while not pid.exists() and time.monotonic()<deadline:
                        self.assertIsNone(runner.poll());time.sleep(.01)
                    self.assertTrue(pid.exists())
                    runner.send_signal(sig)
                    self.assertEqual(runner.wait(timeout=5),73)
                    self.assert_released(lock,pid)
                finally:
                    if runner.poll() is None:runner.kill();runner.wait()
    def test_native_command_uses_kernel_descendant_boundary(self):
        source=PATH.read_text()
        self.assertIn("'--pid', '--fork', '--kill-child=SIGKILL'",source)

    def test_real_popen_return_handoff_buffers_term_and_int_until_owned(self):
        for sig in (signal.SIGTERM,signal.SIGINT):
            with self.subTest(signal=sig):
                old_handlers={s:signal.getsignal(s) for s in (signal.SIGINT,signal.SIGTERM)}
                neighbor=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])
                observed=[]
                def at_return(frame,event,arg):
                    if (event=='return' and frame.f_code.co_name=='__init__'
                            and isinstance(frame.f_locals.get('self'),subprocess.Popen)):
                        process=frame.f_locals['self']
                        if process.pid:
                            sys.setprofile(None)
                            observed.append(process)
                            # Actual kernel signal at the real constructor
                            # return, before run_owned can assign the handle.
                            os.kill(os.getpid(),sig)
                try:
                    sys.setprofile(at_return)
                    with self.assertRaises(module.FixtureCancelled):
                        module.run_owned([sys.executable,'-c','import time;time.sleep(30)'],
                            env={'PATH':os.defpath},timeout=5,terminate_grace=.05)
                    self.assertEqual(len(observed),1)
                    self.assertIsNotNone(observed[0].returncode)
                    with self.assertRaises(ChildProcessError):os.waitpid(observed[0].pid,os.WNOHANG)
                    self.assertIsNone(neighbor.poll())
                    self.assertEqual({s:signal.getsignal(s) for s in old_handlers},old_handlers)
                finally:
                    sys.setprofile(None)
                    for process in observed:
                        if process.poll() is None:process.kill();process.wait()
                    neighbor.terminate();neighbor.wait(timeout=3)

    def test_second_signal_during_cleanup_is_nonthrowing(self):
        lock,pid=self.paths()
        observed=[]
        def during_cleanup(frame,event,arg):
            if event=='call' and frame.f_code.co_name=='_wait_owned_group_quiescent':
                sys.setprofile(None);observed.append(True)
                os.kill(os.getpid(),signal.SIGTERM)
                os.kill(os.getpid(),signal.SIGINT)
        try:
            sys.setprofile(during_cleanup)
            with self.assertRaises(subprocess.TimeoutExpired):
                module.run_owned(self.command(lock,pid),env={'PATH':os.defpath},timeout=.5,terminate_grace=.05)
            self.assertEqual(observed,[True])
            self.assert_released(lock,pid)
        finally:sys.setprofile(None)
