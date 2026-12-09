"""Driver mechanics only; not native/transport acceptance."""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

PATH=Path(__file__).resolve().parents[1]/'tools/qualify_managed_pair.py'
spec=importlib.util.spec_from_file_location('independent_pair',PATH)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class DriverContractTests(unittest.TestCase):
    def test_exact_binding(self):
        raw=json.dumps({'source_files':module.source_binding()}).encode()
        self.assertEqual(module.validate_binding(raw),hashlib.sha256(raw).hexdigest())
    def test_wrong_source_refused(self):
        values=module.source_binding();values['cutline/server.py']='0'*64
        with self.assertRaises(ValueError):module.validate_binding(json.dumps({'source_files':values}).encode())
    def test_duplicate_binding_refused(self):
        with self.assertRaises(ValueError):module.validate_binding(b'{"source_files":{},"source_files":{}}')
    def test_probe_compiles(self):
        compile(module.PROBE,'namespace-probe','exec')
    def test_full_qualification_not_implemented(self):
        self.assertIn("'full_integration_qualified':False",PATH.read_text())
        self.assertIn('Actual Docker helper driver not implemented',PATH.read_text())

    def test_every_case_has_exact_non_generic_refusal_and_trace(self):
        tree=ast.parse(module.PROBE)
        assignment=next(n for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='expected' for t in n.targets))
        cases=ast.literal_eval(assignment.value)
        self.assertEqual(set(cases),set(module.CASES))
        self.assertIsNone(cases['positive'][0])
        for name,(reason,trace,checks) in cases.items():
            if name!='positive':
                self.assertTrue(reason.startswith('RuntimeError: '))
                self.assertNotIn('COMMITTED',trace)
        self.assertEqual(cases['changed_authority'][1],['CONTROL_READY','START'])
        self.assertEqual(cases['wrong_peer'][1:],([],0))
    def test_exact_peer_and_refusal_guards_present_in_executable_probe(self):
        tree=ast.parse(module.PROBE)
        guards=[ast.unparse(n.test) for n in ast.walk(tree) if isinstance(n,ast.Assert)]
        self.assertIn('error == expected_error',guards)
        self.assertIn('len(checks) == expected_checks',guards)
        self.assertTrue(any(g.startswith('peer_observations ==') for g in guards))

    def test_authority_observation_accepts_only_exact_typed_transition(self):
        record={'event':'reader_revalidation_exception','pid':123,
            'source':'/app/cutline/reader_authority.py','function':'assert_current',
            'exception_type':'ReaderAuthorityUnavailable','exception_module':'cutline.reader_authority',
            'code':'AUTHORITY_CHANGED','before_digest':'a'*64,'after_digest':'b'*64}
        module.validate_authority_evidence([record],123,'a'*64,'b'*64)
        for change in ({'exception_type':'PermissionError','exception_module':'builtins','code':None},
                       {'exception_type':'OSError'}, {'pid':124}, {'code':'AUTHORITY_UNAVAILABLE'},
                       {'after_digest':'a'*64}, {'before_digest':'b'*64}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                module.validate_authority_evidence([dict(record,**change)],123,'a'*64,'b'*64)
        for records in ([],[record,record]):
            with self.assertRaises(ValueError):module.validate_authority_evidence(records,123,'a'*64,'b'*64)
        with self.assertRaises(ValueError):module.validate_authority_evidence([record],123,'a'*64,'a'*64)

class PreflightTests(unittest.TestCase):
    def probe(self, *, rc=0, out='', err='', error=None):
        import subprocess
        from unittest.mock import patch
        fixture = subprocess.CompletedProcess([],rc,out,err)
        with patch.object(module,'run_owned',return_value=fixture,side_effect=error) as runner:
            result = module.native_namespace_preflight()
        argv = runner.call_args.args[0]
        self.assertEqual(tuple(argv[:len(module.NATIVE_NAMESPACE)]), module.NATIVE_NAMESPACE)
        self.assertEqual(tuple(argv[:5]), ('unshare','-Urnm','--pid','--fork','--kill-child=SIGKILL'))
        self.assertNotIn('cutline.server', ' '.join(argv))
        return result

    def test_namespace_refusal_is_bounded_and_not_ready(self):
        reason = 'unshare: write failed /proc/self/uid_map: Operation not permitted'
        result = self.probe(rc=1,err=reason+' '*500+'tail')
        self.assertEqual((result['status'],result['capability'],result['returncode']),
                         ('blocked','mapped-root-private-namespaces',1))
        self.assertLessEqual(len(result['diagnostic']),400)
        self.assertTrue(result['diagnostic'].startswith(reason))

    def test_socket_denial_is_distinct_from_unshare_failure(self):
        self.assertEqual(self.probe(rc=77,out='AF_UNIX 1\n'),
                         {'capability':'AF_UNIX','status':'blocked','errno':1})

    def test_ready_requires_success_and_exact_marker(self):
        ready=module.PREFLIGHT_READY+'\n'
        self.assertEqual(self.probe(out=ready)['status'],'ready')
        for rc,out in ((1,ready),(0,''),(0,ready+'spoof'),(77,'AF_UNIX xyz'),(77,'AF_UNIX 12345')):
            with self.subTest(rc=rc,out=out):self.assertEqual(self.probe(rc=rc,out=out)['status'],'blocked')

    def test_procfs_disappearance_during_group_cleanup_is_not_a_live_member(self):
        from unittest.mock import patch
        for error in (FileNotFoundError(2,'vanished'),ProcessLookupError(3,'vanished')):
            with self.subTest(error=type(error).__name__), \
                 patch.object(Path,'iterdir',return_value=[Path('/proc/12345')]), \
                 patch.object(Path,'read_text',side_effect=error):
                module._wait_owned_group_quiescent(12345,timeout=0)
        with patch.object(Path,'iterdir',return_value=[Path('/proc/12345')]), \
             patch.object(Path,'read_text',side_effect=PermissionError(13,'not a disappearance')), \
             self.assertRaises(PermissionError):
            module._wait_owned_group_quiescent(12345,timeout=0)

    def test_missing_command_and_timeout_do_not_start_cases(self):
        import subprocess
        for error in (FileNotFoundError(),subprocess.TimeoutExpired(['unshare'],5)):
            self.assertEqual(self.probe(error=error)['cause'],type(error).__name__)

    def cli(self, probe, case_results, scope='native-peer'):
        from contextlib import redirect_stdout
        import io
        import sys
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); binding=root/'binding.json'; evidence=root/'evidence'
            binding.write_text(json.dumps({'source_files':module.source_binding()}))
            with patch.object(sys,'argv',['qualify','--evidence-dir',str(evidence),'--binding',str(binding),'--scope',scope]), \
                 patch.object(module,'native_namespace_preflight',return_value=probe) as cap, \
                 patch.object(module,'run_case',side_effect=({'status':s} for s in case_results)) as cases, \
                 redirect_stdout(io.StringIO()):
                rc=module.main()
            report=json.loads((evidence/'integration.json').read_bytes())
            self.assertFalse(report['full_integration_qualified'])
            return rc,report,cap.call_count,[c.args[0] for c in cases.call_args_list],sorted(p.name for p in evidence.iterdir())

    def test_blocked_cli_is_nonzero_without_candidate_or_per_case_evidence(self):
        denied={'status':'blocked','capability':'AF_UNIX','errno':1}
        rc,report,cap,cases,files=self.cli(denied,[])
        self.assertEqual((rc,report['status'],report['preflight'],cap,cases,report['cases'],files),
                         (1,'blocked',denied,1,[],[],['integration.json']))
        self.assertIn('approved isolated Linux', report['reason'])

    def test_ready_still_runs_all_five_and_propagates_failed_case(self):
        for final,expected_rc in (('passed',0),('failed',1),('blocked',1)):
            with self.subTest(final=final):
                rc,report,cap,cases,files=self.cli({'status':'ready'},['passed']*4+[final])
                self.assertEqual((rc,report['status'],cap,cases),(expected_rc,final,1,list(module.CASES)))
                self.assertEqual(len(report['cases']),5)
                self.assertEqual(len(files),6)

    def test_docker_scope_remains_blocked_without_probe_or_cases(self):
        rc,report,cap,cases,_=self.cli({'status':'ready'},[],'docker-host')
        self.assertEqual((rc,report['status'],cap,cases),(1,'blocked',0,[]))
        self.assertNotIn('preflight',report)
