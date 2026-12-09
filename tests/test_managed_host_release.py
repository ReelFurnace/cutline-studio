"""Offline host boundary: real flocks; scripted Docker only; kernel IPC where available."""
from contextlib import ExitStack
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1]/"deploy"/"node404"/"deploy-cutline"
loader = importlib.machinery.SourceFileLoader("managed_host_release_test", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
host = importlib.util.module_from_spec(spec)
loader.exec_module(host)

A = host.REGISTRY + "@sha256:" + "a"*64
B = host.REGISTRY + "@sha256:" + "b"*64
SESSION, HASH = "3"*32, "d"*64
CONTRACT = "cutline.execution.v1"


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.files = ExitStack()
        self.addCleanup(self.files.close)
        room = Path(self.files.enter_context(tempfile.TemporaryDirectory()))
        self.path = room/"admission"
        self.path.touch()
        self.fd = self.files.enter_context(self.path.open("rb"))
        self.gate = host.ManagedGate(self.fd.fileno(), self.path)
        self.gate.acquire()

    def assert_lock(self, held):
        with self.path.open("rb") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.assertTrue(held)
            else:
                self.assertFalse(held)

    def frame(self, kind):
        return host.control_frame(kind, SESSION, HASH)

    def dialog(self, messages=None, *, who=None, health=None, pid=None):
        class Peer:
            def __init__(peer):
                frames = [host.encoded(item) + b'\n' if isinstance(item,dict) else item for item in messages]
                peer.incoming = io.BytesIO(b''.join(frames))
            def __enter__(peer): return peer
            def __exit__(peer,*err): pass
            def getsockopt(peer,*args): return struct.pack('3i', *(who or (71,10001,10001)))
            def settimeout(peer,timeout): self.assertGreater(timeout,0)
            def recv(peer,n): return peer.incoming.read(n)
            def sendall(peer,raw):
                self.assert_lock(False)
                self.sent.append(json.loads(raw)["type"])
        self.sent = []
        messages = messages if messages is not None else [self.frame(k) for k in ("CONTROL_READY","DATA_READY","COMMITTED")]
        listener = Mock()
        listener.accept.return_value = (Peer(), None)
        host.paired_session(listener,uid=10001,peer_pid=pid or (lambda:71),gate=self.gate,check=lambda:None,
                            health=health or (lambda:self.assert_lock(False)),invocation=SESSION,digest=HASH,
                            deadline=time.monotonic()+3)

    def test_explicit_start_precedes_commit_after_data_ready(self):
        self.assert_lock(True)
        self.dialog()
        self.assertEqual(self.sent,["START","COMMIT"])

    def test_foreign_control_ack_does_not_release_gate_or_send_start(self):
        msg = dict(self.frame("CONTROL_READY"), invocation_id="f"*32)
        with self.assertRaisesRegex(RuntimeError,"control-ready"):
            self.dialog([msg])
        self.assert_lock(True)
        self.assertEqual(self.sent,[])

    def test_wrong_peer_uid_or_pid_refused_before_read(self):
        for peer in [(0,10001,10001),(71,0,0),(72,10001,10001)]:
            with self.subTest(peer=peer), self.assertRaisesRegex(RuntimeError,"PID and UID"):
                self.dialog(who=peer)
            self.assert_lock(True)
            self.assertEqual(self.sent,[])

    def test_unacknowledged_close_and_incomplete_frames_do_not_start(self):
        for item in [b'',b'{', b'{"a":0,"a":0}\n',b'x'*1025,b'NaN\n']:
            with self.subTest(item=item[:8]), self.assertRaises(RuntimeError):
                self.dialog([item])
            self.assert_lock(True)
            self.assertEqual(self.sent,[])

    def test_data_ready_for_another_digest_cannot_commit(self):
        with self.assertRaisesRegex(RuntimeError,"data-ready"):
            self.dialog([self.frame("CONTROL_READY"),dict(self.frame("DATA_READY"),manifest_sha256="c"*64)])
        self.assertEqual(self.sent,["START"])

    def test_health_failure_never_commits(self):
        with self.assertRaisesRegex(RuntimeError, "boundary failed"):
            self.dialog(health=Mock(side_effect=RuntimeError("boundary failed")))
        self.assertEqual(self.sent,["START"])

    def test_commit_delivery_is_not_commit_ack(self):
        with self.assertRaisesRegex(RuntimeError,"disconnected"):
            self.dialog([self.frame("CONTROL_READY"),self.frame("DATA_READY")])
        self.assertEqual(self.sent,["START","COMMIT"])

    def test_stale_commit_ack_rejected(self):
        with self.assertRaisesRegex(RuntimeError,"commit acknowledgement"):
            self.dialog([self.frame("CONTROL_READY"),self.frame("DATA_READY"),dict(self.frame("COMMITTED"),invocation_id="e"*32)])

    def test_candidate_pid_change_before_start_refuses(self):
        with self.assertRaisesRegex(RuntimeError,"identity changed"):
            self.dialog(pid=Mock(side_effect=[71,72]))
        self.assertEqual(self.sent,[])
        self.assert_lock(True)

    def test_partial_frame_absolute_deadline(self):
        peer = Mock()
        peer.recv.return_value = b"{"
        with patch.object(host.time,"monotonic",side_effect=[1,2,3]), self.assertRaisesRegex(RuntimeError,"expired"):
            host.receive(peer,2)
        self.assertEqual(peer.recv.call_count,1)

    def test_kernel_peer_pid_and_real_flock_with_local_subprocess(self):
        try:
            ls = socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        except PermissionError:
            self.skipTest("runner denies AF_UNIX creation; requires a Linux runner with local Unix sockets")
        sock = str(self.path.parent/"control")
        self.files.enter_context(ls)
        ls.bind(sock)
        ls.listen(1)
        code = r"""
import sys,socket,json,os,fcntl
path,gate,session,digest=sys.argv[1:]
s=socket.socket(socket.AF_UNIX);s.settimeout(4);s.connect(path)
f=s.makefile('rwb',buffering=0)
def write(k):
    f.write((json.dumps(dict(schema='cutline.managed-control.v1',type=k,invocation_id=session,manifest_sha256=digest))+'\n').encode())
def read(k):
    assert json.loads(f.readline())==dict(schema='cutline.managed-control.v1',type=k,invocation_id=session,manifest_sha256=digest)
with open(gate,'rb') as lock:
    try: fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError: pass
    else: raise RuntimeError('EX absent before ACK')
    write('CONTROL_READY');read('START')
    fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    write('DATA_READY');read('COMMIT');write('COMMITTED')
"""
        child = subprocess.Popen([sys.executable,"-c",code,sock,str(self.path),SESSION,HASH])
        try:
            host.paired_session(ls,uid=os.getuid(),peer_pid=lambda:child.pid,gate=self.gate,check=lambda:None,
                                health=lambda:None,invocation=SESSION,digest=HASH,deadline=time.monotonic()+5)
            self.assertEqual(child.wait(timeout=5),0)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.floor = {"schema_version":"cutline.reader-authority.v1","authority_id":"a"*32,
                      "generation":2,"required_contracts":[CONTRACT]}
        self.policy = {"schema":"cutline.managed-images.v1","authority_id":"a"*32,"minimum_generation":2,
                       "minimum_contracts":[CONTRACT],"images":{A:{"source_sha256":"c"*64,"supported_contracts":[CONTRACT]}}}

    def read(self,image=A):
        def raw(path,*args):
            return host.encoded(self.floor if path.name=="reader-floor.json" else self.policy), ("pin",)
        with patch.object(host,"read_protected",side_effect=raw):
            return host.managed_policy(image)

    def test_independent_immutable_policy_pins(self):
        ticket,*_ = self.read()
        self.assertEqual(ticket["authority_sha256"],hashlib.sha256(host.encoded(self.floor)).hexdigest())
        self.assertEqual(ticket["source_sha256"],"c"*64)
        for bad in [B,"cutline-studio-studio:release-deadbee",A.replace("@",":")]:
            with self.assertRaises(RuntimeError): self.read(bad)

    def test_weakened_malformed_unknown_authority(self):
        for changes in [{"generation":True},{"generation":1},{"required_contracts":["cutline.execution.v2"]},
                        {"required_contracts":[CONTRACT,CONTRACT]},{"authority_id":"f"*32},{"extra":"bad"}]:
            with self.subTest(changes=changes),patch.dict(self.floor,changes),self.assertRaises(RuntimeError):
                self.read()

    def test_partial_floor_always_disables_legacy(self):
        with tempfile.TemporaryDirectory() as td,patch.object(host,"CONFIG",Path(td)):
            self.assertFalse(host.managed_config_present())
            for name in ("managed-images.json","managed-reader","managed-sessions","managed-owner.lock"):
                path=Path(td)/name
                path.symlink_to("missing-target")
                self.assertTrue(host.managed_config_present())
                path.unlink()

    def test_untrusted_ancestor_rejected_even_when_file_looks_correct(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy=Path(tmp)/"reader-floor.json"
            policy.write_bytes(host.encoded(self.floor))
            with self.assertRaisesRegex(RuntimeError,"Untrusted managed directory"):
                host.read_protected(policy)


class SwitchTests(unittest.TestCase):
    def simulate(self, errors=(), *, same=False, forbidden=False, stop_failure=False):
        events = []
        self.events = events
        gate = Mock()
        gate.held = False
        def acquire():
            gate.held = True
            events.append("EX")
        gate.acquire.side_effect=acquire
        def check(image):
            events.append("policy:"+image[-1])
            if forbidden and image==B:
                raise RuntimeError("unqualified")
        def stop(*,retire=False,expected=None):
            events.append("retire" if retire else "stop")
            if retire and stop_failure:
                raise RuntimeError("Docker unavailable")
        effects = iter(errors)
        def attempt(image,*_):
            self.assertTrue(gate.held)
            gate.held=False
            events.append("attempt:"+image[-1])
            error = next(effects,None)
            if error is not None: raise error
        with tempfile.TemporaryDirectory() as tmp,patch.multiple(host,CONFIG=Path(tmp),managed_attempt=attempt,
            managed_policy=check, assert_idle=lambda *a,**k:events.append("idle"),stop_verified=stop):
            host.managed_switch(A,A if same else B,Path(tmp),gate,7)

    def test_fallback_gets_fresh_policy_ex_and_idle_after_verified_retirement(self):
        with self.assertRaisesRegex(RuntimeError,"restored"):
            self.simulate([RuntimeError("no ack")])
        self.assertEqual(self.events,["policy:a","EX","idle","stop","attempt:a","retire","policy:b","EX","idle","stop","attempt:b"])

    def test_unverified_stop_never_starts_fallback(self):
        with self.assertRaises(host.StopUnverified):
            self.simulate([RuntimeError("no ack")],stop_failure=True)
        self.assertNotIn("policy:b",self.events)

    def test_unqualified_historical_predecessor_never_runs(self):
        with self.assertRaisesRegex(RuntimeError,"unqualified"):
            self.simulate([RuntimeError("missing data ready")],forbidden=True)
        self.assertNotIn("attempt:b",self.events)

    def test_host_cancel_does_not_implicitly_resume_or_fallback(self):
        with self.assertRaises(InterruptedError):
            self.simulate([InterruptedError("host cancelled")])
        self.assertEqual(self.events[-1],"retire")
        self.assertNotIn("policy:b",self.events)

    def test_same_image_failure_does_not_retry_itself(self):
        with self.assertRaisesRegex(RuntimeError,"failed"):
            self.simulate([RuntimeError("failed")],same=True)
        self.assertEqual(self.events.count("attempt:a"),1)

    def test_override_disables_every_paid_feature_auto_restart_and_host_path_creation(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(host,"CONFIG",Path(tmp)):
            path=Path(tmp)/"current.image.json"
            host.managed_override(path,A,Path(tmp)/"launch")
            launch=json.loads(path.read_text())["services"]["studio"]
            self.assertEqual(launch["restart"],"no")
            self.assertTrue(all(launch["environment"][k]=="0" for k in host.M_OFF))
            self.assertEqual(launch["environment"]["CUTLINE_MANAGED_LAUNCH"],"/run/cutline-managed/ticket.json")
            self.assertEqual(len(launch["volumes"]),4)
            self.assertTrue(all(m["read_only"] and not m["bind"]["create_host_path"] for m in launch["volumes"]))

    def test_failed_termination_proof_cannot_be_confused_with_absence(self):
        cid="e"*64
        with patch.object(host,"cid_named",return_value=cid),patch.object(host,"invoke") as cmd,              patch.object(host,"inspect",return_value="true/123/false"),self.assertRaisesRegex(RuntimeError,"Cannot verify"):
            host.stop_verified(retire=True)
        self.assertNotIn("rm",[c.args[1] for c in cmd.call_args_list])

if __name__ == "__main__":
    unittest.main()
