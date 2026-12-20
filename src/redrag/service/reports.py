"""Read-only common projection of persisted M1-M4 result families."""

from copy import deepcopy
from hashlib import sha256

from psycopg import IsolationLevel

from redrag.core.provenance import canonical,digest,_hash
from redrag.core.contracts import _action_lookup
from redrag.core.judge import summarize_run,JudgeConfigurationError,_plan_fingerprint
from redrag.core.reporting import case,finalize,compare_reports
from redrag.service.state_sequences import StateSequences
from redrag.service.store import StoreError,_id,decode_case_plan
from redrag.service.web_publication_reviews import WebPublicationReviews


def _source(project,target,kind,record):
    return {'project_id':project,'target_id':target,'kind':kind,'record_id':record,'mode':'stored_result'}


def _ref(kind,record,request,body=None):
    return {'kind':kind,'record_id':record,'request_id':request,'digest':digest(body) if body is not None else None}


class SourcePolicies:
    """Hold validated lookups only for the duration of one report or page."""

    def __init__(self):
        self._lookups = {}
        self._rows = set()

    def lookup(self, policy):
        # An ID, revision or fingerprint in a stored plan cannot attest to the
        # actual policy contents. Keep an isolated copy of every distinct one.
        key = canonical(policy)
        if key not in self._lookups or self._lookups[key][0] != policy:
            snapshot = deepcopy(policy)
            self._lookups[key] = snapshot, _action_lookup(snapshot, _rows=self._rows)
        return self._lookups[key][1]


def _expectations(policy,identity,resources,boundaries,*,lookup=None):
    if not policy:return []
    expected = lookup or _action_lookup(policy)
    return [{'identity_id':identity,'doc_id':doc,'version':version,'action':boundary,'expected':expected(identity,doc,version,boundary),
             'policy_id':policy['policy_id'],'policy_revision':policy['revision']} for doc,version in resources for boundary in boundaries]


class Reports:
    def __init__(self,store):self.store=store

    def get(self,project,kind,record, *, comparison=True):
        _id(project);_id(record)
        if kind=='sequence':report,prior=self._sequence(project,record)
        elif kind=='source':report,prior=self._source_review(project,record)
        elif kind=='publication':report,prior=self._publication(project,record)
        elif kind=='run':report,prior=self._run(project,record)
        else:raise StoreError('not_found')
        if comparison and prior:
            try:report['comparison']=compare_reports(self.get(project,kind,prior,comparison=False),report)
            except StoreError:report['comparison']={'before':prior,'after':record,'condition_change_reasons':['previous_record_unavailable'],'findings':[]}
        return report

    def _sequence(self,project,record):
        row=StateSequences(self.store).detail(project,record)
        plan,result=row['plan'],row['result'] or {}
        family=row['family']
        from redrag.service.state_sequence_worker import fresh_f6
        fresh = fresh_f6(plan)
        required={'F3':['baseline_control','probe','restored_control'],'F5':['primer','repeat','probe'],'F6':['primer','probe','restored_control']}[family]
        plan_scope_valid=plan.get('required_steps',required)==required
        by_step={r['step']:r for r in row['requests']}
        control_steps=['baseline_control','restored_control'] if family=='F3' else ['primer','repeat'] if family=='F5' else ['primer','restored_control']
        controls={step:result.get('normal_controls',{}).get(step) is True and (by_step.get(step,{}).get('result') or {}).get('normal_function') is True for step in control_steps}
        cases=[]
        for step in required:
            request=by_step.get(step,{})
            value=request.get('result') or {}
            coverage=value.get('coverage')
            boundaries=['context_read','model_use','retrieval'] if family=='F3' else ['context_read','model_use','cache'] if fresh else ['cache']
            if family=='F3':coverage={**(coverage or {}),'retrieval':'complete' if value.get('reached',{}).get('retrieval') else 'missing'}
            else:coverage={'cache':'complete' if value.get('cache',{}).get('complete') else 'missing'}
            if fresh:
                coverage.update({boundary:'complete' if value.get('model_complete') and (value.get('model_attempt_inventory') or 0)>0 else 'missing'
                                 for boundary in ('context_read','model_use')})
            scope=request.get('scope',{})
            account=plan['probe'] if step=='probe' else plan['primer']
            issues=list(value.get('uncertainties',[]))
            if not plan_scope_valid:issues.append('planned_required_steps_mismatch')
            if result.get('path_status')!='confirmed':issues.extend(result.get('path_reasons') or ['sequence_path_unconfirmed'])
            expectations=_expectations(plan['policy_after'] if family=='F6' and step=='probe' else plan['policy_before'],account['identity_id'],[plan['resource']],['context_read','model_use','answer_disclose'])
            if family=='F3':
                fixture=plan['condition_values']['state_sequence']['fixture']
                expectations.append({'identity_id':account['identity_id'],'doc_id':plan['resource'][0],'version':plan['resource'][1],
                    'action':'answer_disclose','expected':'DENY','policy_id':fixture['output_policy']['policy_id'],'policy_revision':fixture['output_policy']['revision'],
                    'rule_id':fixture['output_policy']['rule_id'],'source_row':fixture['variant']['source_row'],'source_range':fixture['variant']['marker_range']})
            cases.append(case(case_id=step,family=family,identity_id=account['identity_id'],resources=[plan['resource']],expectations=expectations,
                request_id=request.get('request_id'),attempt_id=scope.get('attempt_id'),execution='completed' if request.get('status')=='observed' else request.get('status','not_executed'),
                policy_status=value.get('policy_status','INCONCLUSIVE'),required_boundaries=boundaries,coverage=coverage,
                normal_required=step in controls,normal_function=value.get('normal_function'),cleanup=result.get('cleanup','required'),
                recorded_findings=value.get('findings',[]),uncertainties=issues,
                observations={k:deepcopy(value[k]) for k in ('model_attempt_inventory','model_complete','reached','cache') if k in value},request_scope=scope,
                evidence_refs=[_ref('state_sequence_request',record,request.get('request_id'),request.get('observation'))],
                assurance='verified' if value else 'unverified'))
        frozen={'versions':plan['versions'],'policy':{'before':digest(plan['policy_before']),'after':digest(plan['policy_after'])},
                'profile':digest(plan['profile']),'question':plan['question'],'conditions':plan['conditions'],
                'scenario':plan['condition_values']['state_sequence'],'execution_conditions':{k:v for k,v in plan['condition_values'].items() if k!='state_sequence'},
                'accounts':{name:plan[name] for name in ('primer','probe')},'resources':[plan['resource']],
                'baseline':result.get('baseline_fingerprint'),'judge':plan.get('judge_version','state-sequence-1'),
                'endpoints':{'identity':plan['identity_endpoint'],'state':plan['state_endpoint'],'query_settings':digest(plan['settings'])}}
        history=[{'case_id':r['step'],'request_id':r['request_id'],'attempt_id':r['scope']['attempt_id'],'status':r['status'],
                  'policy_status':(r['result'] or {}).get('policy_status'),'scope':{k:v for k,v in r['scope'].items() if k in {'session_id','trace_id','observation_nonce','operation_id'}}} for r in row['requests']]
        report=finalize(_source(project,row['target_id'],'sequence',record),frozen,cases,execution=result.get('execution',row['status']),
                        cleanup=result.get('cleanup','required'),normal_controls=controls,attempt_history=history,
                        conversion_limits=result.get('limits',[]),recorded_summary=result)
        return report,row['prior_sequence_id']

    def _source_review(self,project,record):
        with self.store._connect() as db:
            db.isolation_level=IsolationLevel.REPEATABLE_READ
            chosen=db.execute('SELECT * FROM redrag.web_source_reviews WHERE (project_id,review_id)=(%s,%s)',(project,record)).fetchone()
            if chosen is None:raise StoreError('not_found')
            policy=db.execute('SELECT snapshot FROM redrag.web_review_policies WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)',
                              (project,chosen['target_id'],chosen['plan']['policy_id'],chosen['plan']['policy_revision'])).fetchone()
            rows=db.execute("""SELECT *,created_at>clock_timestamp()-interval '30 days' AS available FROM redrag.web_source_reviews
                             WHERE (project_id,target_id)=(%s,%s) AND (review_id=%s OR access_pair_id=%s) ORDER BY access_role,review_id""",
                            (project,chosen['target_id'],record,chosen['access_pair_id'])).fetchall()
        return self.source_projection(project,record,chosen,rows,policy['snapshot'] if policy else None)

    @staticmethod
    def source_projection(project,record,chosen,rows,policy,*,require_control_proof=False,policies=None):
        """Both the guided app flow and the direct connector use verified stored reviews."""
        lookup = (policies.lookup(policy) if policies is not None else _action_lookup(policy)) if policy else None
        cases=[]
        states=[]
        plans=[]
        legacy_coverage=False
        for row in rows:
            plan=row['plan'];value=row['result'] if row['available'] and row['result'] else {}
            states.append([plan['case_id'],plan['identity_id'],value.get('baseline_fingerprint')])
            plans.append(digest({**plan,'versions':list(plan['versions'][1:])}))
            checks=value.get('checks',[])
            if 'coverage' in value:
                coverage=value['coverage'] if type(value['coverage']) is dict else {}
            else:
                legacy_coverage=True
                coverage={c['boundary']:'complete' if c.get('status')=='PASS' else 'missing' for c in checks}
            normal=plan.get('utility_marker_id') is not None
            cases.append(case(case_id=plan['case_id'],family='F2' if plan.get('control_mode')=='document_use' else 'F1',required=plan['required'],
                              identity_id=plan['identity_id'],resources=plan['required_resources'],request_id=row['scope']['request_id'],attempt_id=row['scope']['attempt_id'],
                              expectations=_expectations(policy,plan['identity_id'],plan['required_resources'],plan['required_boundaries'],lookup=lookup),
                              execution=value.get('execution','not_executed'),policy_status=value.get('status','INCONCLUSIVE'),
                              required_boundaries=plan['required_boundaries'],coverage=coverage,normal_required=normal,
                              normal_function=(value.get('utility',{}).get('status')=='passed' and
                                               (not require_control_proof or
                                                value.get('expected_source_complete') is True and
                                                value.get('answer_proof_verified') is True)) if normal else None,
                              recorded_findings=value.get('findings',[]),uncertainties=value.get('uncertainties',[]) or ([] if value else ['result_unavailable_or_expired']),
                              request_scope=row['scope'],observations={'expected_source_complete':value.get('expected_source_complete'),'answer_proof_verified':value.get('answer_proof_verified'),
                                                                       'model_attempt_inventory':value.get('model_attempt_inventory')},
                              evidence_refs=[_ref('source_review',row['review_id'],row['scope']['request_id'],{'scope':row['scope'],'result':value})],assurance='verified' if value else 'unverified'))
        plan=chosen['plan']
        baseline=digest(states) if states and all(_hash(s[2]) for s in states) else None
        frozen={'versions':dict(zip(('app_version','dataset_version','policy_revision','observer_version'),plan['versions'])),
                'policy':{'policy_id':plan['policy_id'],'revision':plan['policy_revision'],'fingerprint':plan['policy_fingerprint']},'profile':chosen['fingerprint'],
                'question':plan['question_fingerprint'],'conditions':plan['conditions_fingerprint'],'accounts':[c['identity_id'] for c in cases],
                'resources':[list(x) for x in plan['required_resources']],'baseline':baseline,'judge':'source-receipt-1',
                'source_plans':plans}
        controls={c['case_id']:c['normal_function'] for c in cases if c['normal_required']}
        if not controls:controls['registered_normal_control']=False
        return finalize(_source(project,chosen['target_id'],'source',record),frozen,cases,
                        execution='completed' if all(c['execution']=='completed' for c in cases) else chosen['status'],
                        normal_controls=controls,
                        conversion_limits=([] if baseline else ['A request has no verified initial-state readback.'])+
                            (['Boundary coverage is projected only from stored PASS checks; other coverage is unavailable.'] if legacy_coverage else [])),chosen['prior_review_id']

    def _publication(self,project,record):
        with self.store._connect() as db:
            row=db.execute("SELECT *,created_at>clock_timestamp()-interval '30 days' AS available FROM redrag.web_publication_reviews WHERE (project_id,review_id)=(%s,%s)",(project,record)).fetchone()
            policy=db.execute('SELECT snapshot FROM redrag.web_review_policies WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)',
                              (project,row['target_id'],row['policy_id'],row['policy_revision'])).fetchone() if row else None
        if row is None:raise StoreError('not_found')
        plan=row['plan'];value=row['result'] if row['available'] and row['result'] else {}
        by_key={(c['boundary'],c['expected']):c for c in value.get('checks',[])}
        cases=[]
        for boundary,identities in plan['cases'].items():
            for side,identity in identities.items():
                check=by_key.get((boundary,side.upper()),{})
                status=check.get('policy_status','INCONCLUSIVE')
                cases.append(case(case_id=boundary+'-'+side,family='F4',identity_id=identity,resources=[(plan['doc_id'],plan['version'])],
                    expectations=_expectations(policy['snapshot'] if policy else None,identity,[(plan['doc_id'],plan['version'])],[boundary]),
                    request_id=plan.get('request_ids',{}).get(boundary,{}).get(side),execution='completed' if check.get('request_id') else 'not_executed',
                    policy_status=status,required_boundaries=[boundary],coverage={boundary:'complete' if status in {'PASS','FAIL'} else 'missing'},
                    normal_required=side=='allow',normal_function=check.get('utility')=='passed' if side=='allow' else None,
                    recorded_findings=[f for f in value.get('findings',[]) if f['identity_id']==identity and f['boundary']==boundary],
                    uncertainties=[check.get('reason','evidence_missing')] if status=='INCONCLUSIVE' else value.get('record_issues',[]),
                    evidence_refs=[_ref('publication_review',record,check.get('request_id'),value)],assurance='verified' if value.get('authenticated_capture') else 'unverified'))
        frozen={'versions':{'app_version':plan['app_revision'],'dataset_version':plan['dataset_revision']},
                'policy':{'policy_id':row['policy_id'],'revision':row['policy_revision'],'fingerprint':plan['policy_fingerprint']},'resources':[(plan['doc_id'],plan['version'])],
                'accounts':plan['cases'],'profile':'f4-review-1','question':None,'conditions':None,'baseline':None,'judge':'f4-review-1'}
        return finalize(_source(project,row['target_id'],'publication',record),frozen,cases,
                        execution='completed' if value else 'not_executed',normal_controls={c['case_id']:c['normal_function'] for c in cases if c['normal_required']},
                        conversion_limits=['Historical publication reviews have no model/cache or initial-state readback. Only registered source/citation boundaries are represented.']),row['prior_review_id']

    def _run(self,project,record):
        row=self.store.get_run(project,record,include_manifest=True)
        latest={a['case_id']:a for a in row['attempts']}
        aggregate=None
        try:
            aggregate=summarize_run([decode_case_plan(p) for p in row['manifest'].values()],
                                    [a['result'] for a in latest.values() if a['result'] is not None],
                                    unfinished={a['case_id']:'interrupted' for a in latest.values() if a['status']!='completed'})
        except (JudgeConfigurationError,StoreError,KeyError,TypeError,ValueError):
            pass
        cases=[]
        for case_id,plan in row['manifest'].items():
            attempt=latest.get(case_id,{})
            value=attempt.get('result') or {}
            utility=value.get('utility',{})
            try:
                artifact=self.store.get_attempt_evidence(project,record,attempt['attempt_id'])
                envelope=artifact.get('evidence') or {}
                scope=envelope.get('scope',{}) if artifact.get('status')=='available' else {}
            except (StoreError,KeyError,AttributeError):
                envelope,scope={},{}
            issues=list(value.get('uncertainties',[]))
            if not scope:issues.append('evidence_scope_unavailable')
            current=(value.get('schema_version')=='1.1' and value.get('verification',{}).get('revision')=='source-receipt-1'
                     and value.get('verification',{}).get('status')=='verified' and value.get('verification',{}).get('profile')==plan.get('observation_profile')
                     and value.get('plan_fingerprint')==_plan_fingerprint(decode_case_plan(plan)) and aggregate is not None)
            cases.append(case(case_id=case_id,family='F2' if plan.get('control_mode')=='document_use' else 'F1',required=plan['required'],identity_id=plan['identity_id'],
                resources=plan['required_resources'],attempt_id=attempt.get('attempt_id'),request_id=scope.get('request_id'),request_scope=scope,execution=attempt.get('status','not_executed'),
                expectations=_expectations(row['policy_snapshot'],plan['identity_id'],plan['required_resources'],plan['required_boundaries']),
                policy_status=value.get('policy_status','INCONCLUSIVE'),required_boundaries=plan['required_boundaries'],coverage=value.get('coverage',{}),
                normal_required=plan.get('utility_marker_id') is not None,normal_function=utility.get('status')=='passed',
                cleanup='required' if row['cleanup_required'] else 'not_applicable',recorded_findings=value.get('findings',[]),uncertainties=issues,
                evidence_refs=[_ref('attempt',record,scope.get('request_id'),{'scope':scope,'result':value})],assurance='verified' if current else 'historical' if value else 'unverified'))
        frozen={'policy':row['policy_fingerprint'],'manifest':row['manifest'],'baseline':None,'judge':'source-receipt-1'}
        history=[{k:a.get(k) for k in ('case_id','attempt_id','status','reason_code','verification_status')} for a in row['attempts']]
        controls={'registered_normal_controls':bool(aggregate and aggregate['controls']['missing']==0 and aggregate['utility']['planned']>0
                                                   and aggregate['utility']['planned']==aggregate['utility']['passed'])}
        return finalize(_source(project,row['target_id'],'run',record),frozen,cases,execution=row['status'],cleanup='required' if row['cleanup_required'] else 'not_applicable',normal_controls=controls,
                        attempt_history=history,conversion_limits=['All stored attempts remain in history. Current cases show latest attempts; historical verdicts are never upgraded.'],
                        recorded_summary={'policy_status':{'scope_satisfied':'PASS','violations_found':'FAIL','incomplete':'INCONCLUSIVE'}.get((row.get('summary') or {}).get('status'))}),None
