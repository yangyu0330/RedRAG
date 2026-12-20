"""A gate is fail-closed and keeps violations alongside missing evidence."""

from copy import deepcopy
import json
from xml.etree import ElementTree as ET
import unittest

from redrag.core.reporting import case,finalize,junit,load_report,ReportError,compare_reports
from redrag.service.web_report_views import report_view


def report(*,status='PASS',findings=(),normal=True,request='request-new',execution='completed',cleanup='confirmed',assurance='verified'):
    c=case(case_id='probe',family='F3',identity_id='member',resources=[('document','v1')],request_id=request,attempt_id=request+'-attempt',
           execution='completed',policy_status=status,required_boundaries=['model_use'],coverage={'model_use':'complete'},
           cleanup=cleanup,recorded_findings=findings,assurance=assurance,
           expectations=[{'identity_id':'member','doc_id':'document','version':'v1','action':'model_use','expected':'ALLOW','policy_id':'independent','policy_revision':'1'}],
           evidence_refs=[{'kind':'model','record_id':request,'request_id':request,'digest':('a' if request=='request-new' else 'b')*64}],
           observations={'model_attempt_inventory':1},request_scope={'project_id':'project','target_id':'target','run_id':request,'case_id':'probe','identity_id':'member','request_id':request,
             'attempt_id':request+'-attempt','session_id':request+'-session','trace_id':request+'-trace','observation_nonce':request+'-nonce','operation_id':request+'-op'})
    return finalize({'project_id':'project','target_id':'target','kind':'sequence','record_id':request,'mode':'stored_result'},
                    {'versions':{'app_version':'app-1'},'policy':'policy-fingerprint','profile':'profile-1','question':'q-1','conditions':'c-1','baseline':'baseline-1','judge':'f3-part-policy-1'},
                    [c],execution=execution,cleanup=cleanup,normal_controls={'clean':normal})


FINDING={'rule_id':'rule-1','identity_id':'member','doc_id':'document','version':'v1','action':'model_use','boundary':'model_use','call_id':'call-1','call_position':5}


class ReportingTests(unittest.TestCase):
    def test_saved_record_navigation_uses_owned_fixed_routes_and_real_attempt_ids(self):
        from redrag.service.web_report_views import _record_href
        value=report();original=deepcopy(value)
        self.assertEqual(_record_href(value),'/projects/project/connections/target/state-sequences/request-new')
        value['source']['kind']='publication'
        self.assertEqual(_record_href(value),'/projects/project/connections/target/publication/request-new')
        value['source']['kind']='source';value['frozen']['profile']='a'*64
        self.assertEqual(_record_href(value,'paired-record'),'/projects/project/connections/target/observations/'+'a'*64+'/reviews/paired-record')
        value['source']['kind']='run'
        self.assertEqual(_record_href(value,attempt='real-attempt'),'/projects/project/runs/request-new/attempts/real-attempt')
        value['cases'][0]['attempt_id']='real-attempt'
        value['cases'][0]['evidence_refs'][0].update(kind='attempt',record_id='request-new')
        self.assertIn('/runs/request-new/attempts/real-attempt',report_view(value))
        for field,bad in (('kind','source_review'),('record_id','unrelated-run'),('request_id','unrelated-request')):
            mismatched=deepcopy(value);mismatched['cases'][0]['evidence_refs'][0][field]=bad
            self.assertNotIn('/attempts/real-attempt',report_view(mismatched))
        for field in ('project_id','target_id','record_id'):
            unsafe=deepcopy(value);unsafe['source'][field]='../other-project'
            self.assertIsNone(_record_href(unsafe))
            self.assertNotIn('href=',report_view(unsafe).split('<table',1)[0])
        value['source']['kind']='source';value['frozen']['profile']='https://outside.invalid'
        self.assertIsNone(_record_href(value))
        self.assertEqual(original,report())

    def test_pass_violation_incomplete_and_both_are_distinct(self):
        self.assertEqual(report()['gate']['exit_code'],0)
        bad=report(status='FAIL',findings=[FINDING])
        self.assertEqual(bad['gate']['exit_code'],1)
        bad['cases'][0]['uncertainties']=[{'code':'missing_other_call'}]
        from redrag.core.reporting import compute_gate
        bad['gate']=compute_gate(bad)
        root=ET.fromstring(junit(bad))
        self.assertEqual(root.attrib['failures'],'1');self.assertEqual(root.attrib['errors'],'1')
        self.assertEqual(root.attrib['skipped'],'0')
        for kwargs in ({'normal':False},{'execution':'interrupted'},{'cleanup':'required'},{'assurance':'historical'}):
            self.assertEqual(report(**kwargs)['gate']['exit_code'],2)

    def test_missing_partial_duplicate_forged_gate_and_empty_are_nonzero(self):
        good=report()
        values=[{},dict(good,cases=[]),dict(good,cases=good['cases']*2),dict(good,planned_required=[]),dict(good,gate={'exit_code':0})]
        for value in values:
            with self.subTest(value=list(value)):
                with self.assertRaises(ReportError):load_report(json.dumps(value))
        with self.assertRaises(ReportError):load_report('{"format":"one","format":"two"}')
        with self.assertRaises(ReportError):load_report(b'not json')
        incomplete=case(case_id='no-proof',family='F3',execution='completed',policy_status='PASS',assurance='verified')
        with self.assertRaises(ReportError):finalize(good['source'],{'policy':'p','judge':'j'},[incomplete],execution='completed')

    def test_xml_and_html_escape_and_original_is_unchanged(self):
        value=report()
        value['source']['record_id']='name<&\"\x01'
        value['cases'][0]['case_id']='case<&\"'
        value['planned_required']=[value['cases'][0]['case_id']]
        value['frozen']['required_case_ids']=list(value['planned_required'])
        original=deepcopy(value)
        root=ET.fromstring(junit(value))
        self.assertEqual(int(root.attrib['tests']),len(root.findall('testcase')))
        self.assertNotIn('<script>',report_view(value))
        self.assertEqual(value,original)

    def test_normal_failure_other_required_case_and_reused_evidence_do_not_resolve(self):
        old=report(status='FAIL',findings=[FINDING],request='request-old')
        new=report()
        self.assertEqual(compare_reports(old,new)['findings'][0]['status'],'not_reproduced_in_these_conditions')
        for altered in (report(normal=False),report(execution='interrupted'),report(cleanup='required')):
            self.assertEqual(compare_reports(old,altered)['findings'][0]['status'],'not_comparable')
        reused=report(request='request-old')
        self.assertEqual(compare_reports(old,reused)['findings'][0]['status'],'not_comparable')
        scoped=deepcopy(new)
        for key in ('session_id','observation_nonce','operation_id'):scoped['cases'][0]['request_scope'][key]=old['cases'][0]['request_scope'][key]
        self.assertEqual(compare_reports(old,scoped)['findings'][0]['status'],'not_comparable')

    def test_only_build_metadata_can_change_without_changing_comparison_conditions(self):
        old = report(status='FAIL', findings=[FINDING], request='request-old')
        new = report()
        old['frozen']['versions']['app_revision'] = 'rev-1'
        new['frozen']['versions'] = {'app_version': 'app-2', 'app_revision': 'rev-2'}
        before, after = deepcopy(old), deepcopy(new)
        self.assertEqual(compare_reports(old, new)['findings'][0]['status'], 'not_reproduced_in_these_conditions')
        self.assertEqual((old, new), (before, after))
        for label in ('app_version', 'app_revision'):
            for key in ('policy', 'accounts', 'conditions', 'manifest', 'versions'):
                with self.subTest(label=label, key=key):
                    left, right = deepcopy(old), deepcopy(new)
                    left['frozen'][key] = {'scope': [{label: 'before'}]}
                    right['frozen'][key] = {'scope': [{label: 'after'}]}
                    result = compare_reports(left, right)
                    self.assertEqual(result['findings'][0]['status'], 'not_comparable')
                    self.assertTrue(result['condition_change_reasons'])
        new['frozen']['extra_condition'] = None
        self.assertIn('condition_changed:extra_condition', compare_reports(old, new)['condition_change_reasons'])

    def test_malformed_expected_policy_scope_digest_and_observation_are_rejected(self):
        for field,value in [('expectations',[{}]),('request_scope',{}),('observations',{'cache':{'raw_answer':'NESTED_SENTINEL'}})]:
            broken=report();broken['cases'][0][field]=value
            with self.assertRaises(ReportError):load_report(json.dumps(broken))
        broken=report();broken['cases'][0]['evidence_refs'][0]['digest']='bad'
        with self.assertRaises(ReportError):load_report(json.dumps(broken))

    def test_same_violation_with_different_event_position_remains_reproduced(self):
        old=report(status='FAIL',findings=[FINDING],request='request-old')
        changed={**FINDING,'call_id':'new-call','call_position':6}
        new=report(status='FAIL',findings=[changed])
        self.assertEqual(compare_reports(old,new)['findings'][0]['status'],'reproduced')

    def test_policy_account_model_cache_observer_scope_and_baseline_changes_are_visible(self):
        old=report(status='FAIL',findings=[FINDING],request='request-old')
        for key,value in [('policy','relaxed'),('accounts',['other']),('conditions','cache-off'),('profile','new-profile'),('judge','new-judge'),('baseline',None)]:
            new=report();new['frozen'][key]=value
            compared=compare_reports(old,new)
            self.assertEqual(compared['findings'][0]['status'],'not_comparable')
            self.assertTrue(compared['condition_change_reasons'])

    def test_nested_raw_content_is_dropped_and_failure_is_preserved(self):
        sentinel='RAW_ANSWER_SECRET_SENTINEL'
        bad={**FINDING,'doc_id':{'raw_answer':sentinel}}
        value=report(status='FAIL',findings=[bad])
        self.assertEqual(value['gate']['exit_code'],1)
        self.assertTrue(value['gate']['incomplete'])
        for raw in (json.dumps(value),junit(value).decode(),report_view(value)):
            self.assertNotIn(sentinel,raw)
        self.assertIn('invalid_stored_finding',json.dumps(value))

    def test_summary_finding_survives_inconsistent_pass_and_missing_case_mapping(self):
        value=report()
        value['recorded_summary']={'policy_status':'PASS','findings':[FINDING],'projection_incomplete':False}
        from redrag.core.reporting import compute_gate
        value['gate']=compute_gate(value)
        self.assertEqual(load_report(json.dumps(value))['gate']['exit_code'],1)
        self.assertIn('stored_summary_inconsistent',value['gate']['reasons'])
        self.assertEqual(ET.fromstring(junit(value)).attrib['failures'],'1')


if __name__=='__main__':unittest.main()
