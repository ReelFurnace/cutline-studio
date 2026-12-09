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
