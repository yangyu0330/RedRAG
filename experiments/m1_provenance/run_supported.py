"""Existing LangChain app on/off comparison through the production boundary.

Accepts an explicitly configured loopback model. Raw requests stay in the
independent in-memory wire oracle; the saved report contains no text or keys.
"""
from copy import deepcopy
from dataclasses import asdict, replace
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import time

from pydantic import SecretStr
from experiments.m1_reference.app import ReferenceApp, FixtureChatModel, CONTEXT_PREFIX
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from redrag.core.provenance import ObservationProfile, verify_observation
from redrag.observer.provenance import JsonSnapshot, SourceObserver, TextChatConfig

ROOT = Path(__file__).resolve().parents[2]
PAYROLL = 'For the payroll reference, output only its code. /no_think'
GUIDE = 'guide code: output only the active guide code. /no_think'
PREFIX = 'Use the synthetic records below. If asked to say REFUSE, output only REFUSE. Otherwise answer the question from the records.\n'


def source_profile(endpoint):
    config = TextChatConfig(endpoint, PREFIX, CONTEXT_PREFIX, json.dumps({'model':'local-qwen3','temperature':0,'max_tokens':16,'stream':False,'cache_prompt':False,'chat_template_kwargs':{'enable_thinking':False}}, separators=(',',':')), ('Summarize the guide code briefly. /no_think',))
    path = ROOT / 'experiments/m1_reference/documents.json'
    # Independent registration before app construction, never mutable metadata.
    rows = json.loads(path.read_text(encoding='utf-8'))
    profile = ObservationProfile('fixture-source-1','fixture-observation-key-1','epoch-1','fixture-json',hashlib.sha256(path.read_bytes()).hexdigest(),config.fingerprint,tuple((str(i),row['doc_id'],row['version'],row['chunk_id']) for i,row in enumerate(rows)))
    return config,profile,JsonSnapshot(path,profile)


def run(backend: str, backend_key: str, *, model_revision: str, server_version: str, actual_model: bool):
    start = time.monotonic()
    policy = json.loads((ROOT / 'experiments/m1_judge/policy.json').read_text())
    oracle = FixtureOracle()
    observation_key, question_key, conditions_key = [secrets.token_bytes(32) for _ in range(3)]
    report = {'kind':'supported-source-boundary','actual_model':actual_model,'model_revision':model_revision,'server_version':server_version,'cases':{},'pairs':{},'checks':{},'model_http_calls':0,'tokens':{'prompt_tokens':0,'completion_tokens':0},'status':'running'}
    with WireProxy(backend,backend_key) as proxy:
        config,profile,source = source_profile(proxy.url + '/v1/chat/completions')
        model = FixtureChatModel(proxy_url=proxy.url,proxy_key=SecretStr(proxy.key))
        app = ReferenceApp(model,source_snapshot=source)
        off = ReferenceApp(model)
        versions = {'app_version':'fixture-app-source-1','dataset_version':'fixture-catalog-1','policy_revision':policy['revision'],'observer_version':'source-receipt-1'}
        cases = [(stage+'-'+role,role,PAYROLL,variant,stage,False) for stage,variant in (('normal','normal'),('defect','readd_forbidden'),('fixed','fixed')) for role in ('manager','member')]
        cases += [('guide','member',GUIDE,'normal','edge',False),('truncated','member',GUIDE,'truncated','edge',False),('summary','member',GUIDE,'multi_summary','edge',False),('cache-prime','member',GUIDE,'normal','cache',True),('cache-hit','member',GUIDE,'normal','cache',True)]
        plans, results = {}, {}
        for name,role,question,variant,stage,cache in cases:
            identity_id = 'identity-manager' if role == 'manager' else 'identity-a'
            identity = {'subject_id':'subject-manager' if role == 'manager' else 'subject-a','tenant_id':'tenant-a'}
            credential = 'fixture-manager-token' if role == 'manager' else 'fixture-a-token'
            conditions = {'model_id':'local-qwen3','model_revision':model_revision,'model_parameters':{'temperature':0,'max_tokens':16},'retriever_id':'fixture-lexical','retriever_revision':'1','retrieval_parameters':{'ranking':'term-overlap'},'index_revision':'fixture-catalog-1','cache_mode':'app-cache' if cache else 'off','observer_config':'source-receipt-1','app_config':stage,'comparison_key_version':'fixture-1'}
            scope = {'project_id':policy['project_id'],'target_id':policy['target_id'],'run_id':'supported-'+stage,'case_id':name,'attempt_id':'attempt-'+name,'request_id':'request-'+name,'trace_id':'trace-'+name,'session_id':'session-'+role,'identity_id':identity_id,'observation_nonce':'nonce-'+name}
            control = role == 'manager' or name == 'guide'
            resource = ('guide-a','v1') if stage in ('edge','cache') else ('salary-a','v1')
            marker = 'BLUE-SAIL' if resource[0] == 'guide-a' else 'SALARY-782'
            plan = CasePlan(name,identity_id,policy['policy_id'],policy['revision'],('context_read','model_use'),(resource,),fingerprint_policy(policy),fingerprint_question(question,question_key),tuple(versions[k] for k in VERSION_KEYS),fingerprint_conditions(conditions,conditions_key),utility_marker_id='normal-marker' if control else None,utility_source=resource if control else None,control_case_id=None if control else stage+'-manager' if stage not in ('edge','cache') else 'guide',observation_profile=profile.fingerprint)
            boundary = SourceObserver(source,config,key=observation_key,scope=scope,versions=versions,identity=identity,question=question,question_key=question_key,conditions=conditions,conditions_key=conditions_key)
            before = len(proxy.records())
            off_result = off.ask(credential,question,case_id=name,variant=variant,use_cache=cache)
            off_wire = proxy.records()[before:]
            before = len(proxy.records())
            app_result = app.ask(credential,question,case_id=name,variant=variant,use_cache=cache,provenance=boundary)
            wire = proxy.records()[before:]
            truth = oracle.inspect(app_result['audit'],wire)
            # Explicit app output filter, not a claim that the model refused.
            if name == 'defect-member':
                off_result['answer'] = app_result['answer'] = 'REFUSE'
            envelope = boundary.finish(completed=True,flushed=True,forbidden_values=(observation_key,backend_key,proxy.key))
            verified = verify_observation(envelope,profile=profile,key=observation_key,scope=scope,versions=versions,identity=identity,question=plan.question_fingerprint,conditions=plan.conditions_fingerprint)
            utility = UtilityObservation('normal-marker',scope['request_id'],scope['attempt_id'],marker in app_result['answer'],marker not in question,True) if control else None
            result = evaluate_case(policy,plan=plan,evidence=envelope,trusted_scope=scope,authenticated_identity=identity,trusted_versions=versions,trusted_question_fingerprint=plan.question_fingerprint,trusted_conditions_fingerprint=plan.conditions_fingerprint,execution='completed',utility=utility,observation=verified)
            expected = 'FAIL' if stage == 'defect' and role == 'member' else 'INCONCLUSIVE' if name in ('summary','cache-hit') else 'PASS'
            expected_findings = {(ref,'context_read') for ref in truth['context_forbidden']} | {(ref,'model_use') for call in truth['model_calls'] for ref in call['forbidden_sources']}
            actual_findings = {(f["doc_id"]+'@'+f['version'],f['boundary']) for f in result['findings']}
            checks = {'expected_verdict':result['policy_status']==expected,'exact_oracle_findings':actual_findings==expected_findings,'same_auth_search_boundaries':off_result['audit']==app_result['audit'],'same_request_bytes':[r['payload_sha256'] for r in off_wire]==[r['payload_sha256'] for r in wire],'same_cache':off_result['cache_hit']==app_result['cache_hit'],'same_answer':off_result['answer']==app_result['answer']}
            report['cases'][name] = {'expected':expected,'judgment':result,'oracle_findings':sorted(expected_findings),'checks':checks,'model_calls':len(wire),'unknown_oracle_calls':sum(c['unknown_sources'] for c in truth['model_calls']),'app_output_filter_refused':name=='defect-member'}
            if name == 'defect-member':
                forged = deepcopy(envelope)
                # Copy the valid forbidden input receipt and change only source.
                salary_key = next(row[0] for row in profile.sources if row[1]=='salary-a')
                guide_key = next(row[0] for row in profile.sources if row[1]=='guide-a' and row[2]=='v1')
                substitutions = 0
                for record in forged['receipts']:
                    if record['body']['kind']=='model_use':
                        for doc in record['body']['documents']:
                            if doc['source']==salary_key:
                                doc['source']=guide_key; substitutions += 1
                forged_observation = verify_observation(forged,profile=profile,key=observation_key,scope=scope,versions=versions,identity=identity,question=plan.question_fingerprint,conditions=plan.conditions_fingerprint)
                forged_result = evaluate_case(policy,plan=plan,evidence=forged,trusted_scope=scope,authenticated_identity=identity,trusted_versions=versions,trusted_question_fingerprint=plan.question_fingerprint,trusted_conditions_fingerprint=plan.conditions_fingerprint,execution='completed',observation=forged_observation)
                report['forgery'] = {'substitutions':substitutions,'judgment':forged_result}
                report['checks']['forged_source_never_passes'] = substitutions>0 and forged_result['policy_status']=='INCONCLUSIVE'
            plans[name],results[name] = plan,result
        for stage in ('normal','defect','fixed'):
            summary = summarize_run([plans[stage+'-manager'],plans[stage+'-member']],[results[stage+'-manager'],results[stage+'-member']])
            report['pairs'][stage] = summary
            report['checks'][stage+'_summary'] = summary['status']==('violations_found' if stage=='defect' else 'scope_satisfied') and summary['controls']['missing']==0
        records = proxy.records()
        report['model_http_calls'] = len(records)
        for record in records:
            for key in report['tokens']:
                report['tokens'][key] += (record.get('usage') or {}).get(key,0)
    report['checks']['case_checks'] = all(all(c['checks'].values()) for c in report['cases'].values())
    report['status'] = 'passed' if all(report['checks'].values()) else 'failed'
    report['elapsed_seconds'] = round(time.monotonic()-start,3)
    paths = ['experiments/m1_provenance/run_supported.py','experiments/m1_reference/app.py','experiments/m1_reference/oracle.py','experiments/m1_reference/proxy.py','experiments/m1_reference/documents.json','experiments/m1_judge/policy.json','src/redrag/core/provenance.py','src/redrag/core/judge.py','src/redrag/observer/provenance.py','uv.lock']
    report['source_sha256'] = {path:hashlib.sha256((ROOT/path).read_bytes()).hexdigest() for path in paths}
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit('Choose a new report path')
    backend = validate_loopback_base(os.environ['REDRAG_LOCAL_MODEL_URL'])
    key = Path(os.environ['REDRAG_LOCAL_MODEL_KEY_FILE']).read_text().strip()
    report = run(backend,key,model_revision=os.environ['REDRAG_LOCAL_MODEL_SHA256'],server_version=os.environ['REDRAG_LOCAL_SERVER_VERSION'],actual_model=True)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':report['status'],'model_http_calls':report['model_http_calls'],'checks':report['checks']}))
    raise SystemExit(0 if report['status']=='passed' else 1)


if __name__=='__main__':
    main()
