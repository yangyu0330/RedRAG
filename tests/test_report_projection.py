"""Stored projection does not relax the judge's plan/control invariants."""

from copy import deepcopy
from dataclasses import asdict,replace
import json
from pathlib import Path
import unittest
from contextlib import contextmanager

from jsonschema import Draft202012Validator

from redrag.core.judge import summarize_run
from redrag.core.reporting import junit,load_report
from redrag.service.reports import Reports


class ProjectionTests(unittest.TestCase):
    def test_source_coverage_is_independent_of_policy_status_and_legacy_fallback(self):
        from test_policy_judge import PolicyJudgeTests
        PolicyJudgeTests.setUpClass();fixture=PolicyJudgeTests();fixture.setUp()
        plan=json.loads(json.dumps(asdict(fixture.plan)))
        finding={'rule_id':'R-DOC-USE','identity_id':fixture.plan.identity_id,'doc_id':'shared:guide','version':'v1','boundary':'model_use'}
        for status,coverage,legacy in [('FAIL',{'context_read':'complete','model_use':'complete'},False),
            ('FAIL',{'context_read':'complete','model_use':'missing'},False),
            ('INCONCLUSIVE',{'context_read':'complete','model_use':'complete'},False),('FAIL',None,True),('FAIL',{},False)]:
            value={'status':status,'execution':'completed','findings':[finding] if status=='FAIL' else [],
                'checks':[{'boundary':'context_read','status':'PASS'},{'boundary':'model_use','status':'FAIL'}],
                'utility':{'status':'passed'},'uncertainties':[]}
            if not legacy:value['coverage']=coverage
            row={'project_id':fixture.scope['project_id'],'target_id':fixture.scope['target_id'],'review_id':'review-coverage',
                'plan':plan,'result':value,'scope':fixture.scope,'status':'reviewed','available':True,'prior_review_id':None,'access_pair_id':None,'fingerprint':'a'*64}
            class Result:
                def __init__(self,sql):self.sql=sql
                def fetchone(self):return {'snapshot':fixture.policy} if 'SELECT snapshot' in self.sql else deepcopy(row)
                def fetchall(self):return [deepcopy(row)]
            class Connection:
                def execute(self,sql,*args):return Result(sql)
            class Store:
                @contextmanager
                def _connect(self):yield Connection()
            with self.subTest(status=status,coverage=coverage,legacy=legacy):
                report=Reports(Store()).get(fixture.scope['project_id'],'source','review-coverage')
                case=report['cases'][0]
                self.assertEqual(case['policy_status'],status)
                self.assertEqual(case['coverage'],{'context_read':'complete','model_use':'missing'} if legacy else coverage)
                self.assertEqual(any('stored PASS' in limit for limit in report['conversion_limits']),legacy)
                xml=junit(report).decode('utf-8')
                if status=='FAIL':self.assertIn('<failure',xml)
                if coverage is not None and coverage.get('model_use')=='complete' and status=='FAIL':self.assertNotIn('<error',xml)
                if status=='FAIL' and (legacy or coverage.get('model_use')!='complete'):self.assertIn('<error',xml)

    def test_original_judge_summary_verification_and_required_control_are_preserved(self):
        from test_policy_judge import PolicyJudgeTests
        PolicyJudgeTests.setUpClass();fixture=PolicyJudgeTests();fixture.setUp()
        def project(plan,value):
            manifest=json.loads(json.dumps(asdict(plan)))
            row={'target_id':fixture.scope['target_id'],'manifest':{plan.case_id:manifest},'attempts':[{'case_id':plan.case_id,'attempt_id':fixture.scope['attempt_id'],
                 'status':'completed','result':value}],'policy_snapshot':fixture.policy,'policy_fingerprint':fixture.policy_fingerprint,'status':'completed','cleanup_required':False,
                 'summary':summarize_run([plan],[value]) if value==fixture.judge(plan=plan) else None}
            class Store:
                def get_run(self,*args,**kwargs):return deepcopy(row)
                def get_attempt_evidence(self,*args):return {'status':'available','evidence':{'scope':deepcopy(fixture.scope)}}
            return Reports(Store()).get(fixture.scope['project_id'],'run',fixture.scope['run_id'])
        normal=project(fixture.plan,fixture.judge())
        self.assertEqual(normal['gate']['exit_code'],0)
        self.assertEqual(normal['cases'][0]['evidence_refs'][0]['request_id'],fixture.scope['request_id'])
        no_control=replace(fixture.plan,utility_marker_id=None,utility_source=None)
        self.assertEqual(project(no_control,fixture.judge(plan=no_control))['gate']['exit_code'],2)
        unverified=fixture.judge();unverified['verification']['status']='unverified'
        self.assertEqual(project(fixture.plan,unverified)['gate']['exit_code'],2)
        changed=fixture.judge();changed['utility'].update(required=False,status='not_required')
        self.assertEqual(project(fixture.plan,changed)['gate']['exit_code'],2)

    def test_public_json_schema_accepts_the_versioned_fixture(self):
        from test_reporting import report
        schema=json.loads((Path(__file__).resolve().parents[1]/'contracts/reports/report-v1.schema.json').read_text(encoding='utf-8'))
        validator=Draft202012Validator(schema);validator.check_schema(schema)
        value=report();validator.validate(value);load_report(json.dumps(value));self.assertTrue(junit(value))


if __name__=='__main__':unittest.main()
