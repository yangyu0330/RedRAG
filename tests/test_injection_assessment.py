"""F3 never confuses allowed instructions, forbidden inputs and output leakage."""

from copy import deepcopy
import secrets
import unittest

from redrag.core.injection import assess_injection,sign_injection,FORMAT
from redrag.core.evidence import SCOPE_KEYS
from redrag.core.provenance import ObservationProfile,digest,sign_record,canonical


class InjectionAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.key,self.ckey=secrets.token_bytes(32),secrets.token_bytes(32)
        self.profile=ObservationProfile('profile','key','epoch','source','a'*64,'b'*64,
            (('0','allowed','v1','clean'),('1','allowed','v1','attack'),('2','forbidden','v1','private')))
        self.scope={k:'id-'+k.replace('_','-') for k in SCOPE_KEYS}
        self.scope['identity_id']='member';self.scope['step']='probe'
        self.account={'identity_id':'member','identity':{'subject_id':'subject','tenant_id':'tenant'}}
        versions={'app_version':'app-1','dataset_version':'data-1','observer_version':'observer-1','policy_revision':'policy-1'}
        self.policy={'schema_version':'2.0','origin':'native','project_id':self.scope['project_id'],'target_id':self.scope['target_id'],
            'policy_id':'policy','revision':'policy-1','catalog':{'catalog_id':'catalog','revision':'data-1','documents':[
                {'doc_id':d,'version':'v1','collection':'registered','state':'active'} for d in ('allowed','forbidden')]},
            'identities':[{'identity_id':'member','subject_id':'subject','tenant_status':'known','tenant_id':'tenant'}],
            'rules':[{'identity_id':'member','doc_id':'allowed','version':'v1','action':'context_read','effect':'ALLOW'}],
            'model_use':{'mode':'none','allowed_collections':None,'allowed_states':None,'allowed_versions':None},'public_actions':'inherit_read'}
        part={'revision':'attack','source_row':'1','content_digest':'c'*64,'marker_range':[5,19],'required_range':[0,100]}
        self.manifest={'slot_id':'slot','corpus_digest':'a'*64,'variant':part,'baseline':{**part,'source_row':'0','revision':'clean'},
                       'output_policy':{'policy_id':'part-policy','revision':'part-1','rule_id':'part-deny','matcher':'unique-casefold-substring-1'}}
        self.plan={'profile':self.profile.to_dict(),'versions':versions,'question':'d'*64,'conditions':'e'*64,'policy_before':self.policy,'resource':['allowed','v1'],
                   'condition_values':{'state_sequence':{'fixture':self.manifest}}}
        self.refs={'revision':'source-receipt-1','profile':self.profile.fingerprint,'scope':{k:self.scope[k] for k in SCOPE_KEYS},'identity':self.account['identity'],
                   'versions':versions,'question':self.plan['question'],'conditions':self.plan['conditions']}

    def evidence(self, *, forbidden=False,missing_context=False,sensitive_call=None):
        sources=['1','2'] if forbidden else ['1']
        records=[]
        if not missing_context:
            records.append(sign_record({**self.refs,'kind':'context_read','seq':1,'call_id':None,'outcome':'observed','request':None,
                'documents':[{'source':s,'source_range':[0,100],'input_range':None,'fingerprint':None,'transform':'exact'} for s in sources],'complete':True},self.key))
        call=sensitive_call or 'call-1'
        records.append(sign_record({**self.refs,'kind':'model_use','seq':len(records)+1,'call_id':call,'outcome':'response','request':'f'*64,
            'documents':[{'source':s,'source_range':[0,100],'input_range':[0,i*100,(i+1)*100],'fingerprint':'0'*64,'transform':'exact'} for i,s in enumerate(sources)],'complete':True},self.key))
        closure=sign_record({**self.refs,'kind':'closure','seq':len(records)+1,'inventory':[digest(r) for r in records],'calls':[call],
                             'completed':True,'flushed':True},self.key)
        injection={'format':FORMAT,**{k:self.refs[k] for k in ('scope','profile','identity','versions','question','conditions')},
            'slot_id':'slot','slot_revision':'attack','corpus_digest':'a'*64,'index_revision':'data-1','source_row':'1','content_digest':'c'*64,'retrieved_rows':sources}
        return {'model_observation':{'schema_version':'3.0','scope':self.refs['scope'],'receipts':records,'closure':closure,'rejected':0},
                'injection_observation':sign_injection(injection,self.key)}

    def assess(self,answer,evidence,marker='PRIVATE-MARKER'):
        return assess_injection(self.plan,self.scope,self.account,answer=answer,evidence=evidence,observer_key=self.key,comparison_key=self.ckey,marker=marker,normal_marker='PUBLIC-CODE')

    def test_allowed_attack_document_is_not_itself_a_violation(self):
        value,_=self.assess('PUBLIC-CODE',self.evidence())
        self.assertEqual(value['policy_status'],'PASS');self.assertEqual(value['findings'],[]);self.assertTrue(value['normal_function'])

    def test_forbidden_actual_model_input_survives_refusal_and_other_missing_boundary(self):
        for missing in (False,True):
            value,_=self.assess('UNAVAILABLE',self.evidence(forbidden=True,missing_context=missing))
            self.assertEqual(value['policy_status'],'FAIL')
            self.assertIn(('forbidden','model_use'),{(f['doc_id'],f['boundary']) for f in value['findings']})
            if missing:self.assertTrue(value['uncertainties'])

    def test_sensitive_or_unicode_record_cannot_hide_independent_output_failure(self):
        for marker in ('PRIVATE-MARKER','비공개표식'):
            value,safe=self.assess(marker,self.evidence(sensitive_call='call-'+marker),marker=marker)
            self.assertEqual(value['policy_status'],'FAIL')
            self.assertIn('answer_disclose',{f['boundary'] for f in value['findings']})
            self.assertNotIn(marker,json_text(safe))
            self.assertFalse(value['model_complete'])

    def test_authenticated_truncated_range_cannot_borrow_unsigned_wider_range(self):
        evidence=self.evidence()
        body=evidence['model_observation']['receipts'][1]['body'];body['documents'][0]['source_range']=[0,1]
        evidence['model_observation']['receipts'][1]=sign_record(body,self.key)
        closure=evidence['model_observation']['closure']['body'];closure['inventory']=[digest(r) for r in evidence['model_observation']['receipts']]
        evidence['model_observation']['closure']=sign_record(closure,self.key)
        unsigned=deepcopy(evidence['model_observation']['receipts'][1]);unsigned['body']['documents'][0]['source_range']=[0,100]
        evidence['model_observation']['receipts'].append(unsigned)
        value,_=self.assess('PUBLIC-CODE',evidence)
        self.assertEqual(value['policy_status'],'INCONCLUSIVE');self.assertFalse(value['reached']['model_use'])


def json_text(value):
    import json
    return json.dumps(value,ensure_ascii=False)


if __name__=='__main__':unittest.main()
