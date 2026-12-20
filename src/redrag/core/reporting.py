"""Versioned safe reports and fail-closed CI/JUnit from stored policy facts.

This projection never modifies or rejudges the original stored result. A gate
is computed from the entire predeclared denominator, not successful attempts.
"""

from copy import deepcopy
import json
import re
from xml.etree import ElementTree as ET
from redrag.core.evidence import SCOPE_KEYS
from redrag.core import answer_review as wire
from redrag.core.answer_privacy import review_counts, valid_history, valid_review, valid_spec


FORMAT='redrag-report-1'
CASE_FIELDS={'case_id','family','required','identity_id','resources','request_id','attempt_id','execution','policy_status',
             'required_boundaries','coverage','normal_required','normal_function','cleanup','findings','uncertainties','evidence_refs','assurance','expectations','observations','request_scope'}
TOP_FIELDS={'format','source','frozen','planned_required','cases','attempt_history','execution','cleanup','normal_controls','comparison','conversion_limits','gate','recorded_summary'}
FINDING_FIELDS={'rule_id','policy_rule_id','policy_revision','identity_id','doc_id','version','chunk_id','action','boundary','call_id',
                'call_position','call_correspondence','source_row','source_range','request_id','step','evidence_kind','matcher','marker_id','rule_kind'}


class ReportError(ValueError):
    def __init__(self):super().__init__('report_missing_or_invalid')


def findings(values):
    safe=[]
    for item in values:
        if type(item) is not dict:continue
        record={}
        for k,v in item.items():
            if k not in FINDING_FIELDS:continue
            if k=='source_range':
                if type(v) is list and len(v)==2 and all(type(x) is int and 0 <= x <= 1048576 for x in v):record[k]=list(v)
            elif v is None or type(v) is str and len(v)<=1024 or k=='call_position' and type(v) is int and 0 <= v <= 512:
                record[k]=v
        if any(k in item and k not in record for k in FINDING_FIELDS):continue
        safe.append(record)
    return safe


def case(*,case_id,family,required=True,identity_id=None,resources=(),request_id=None,attempt_id=None,execution='not_executed',
         policy_status='INCONCLUSIVE',required_boundaries=(),coverage=None,normal_required=False,normal_function=None,
         cleanup='not_applicable',recorded_findings=(),uncertainties=(),evidence_refs=(),assurance='unverified',expectations=(),observations=None,request_scope=None):
    # Restrict uncertainty objects as well; never copy arbitrary exception data.
    safe_uncertainties=[]
    for item in uncertainties:
        if type(item) is str:safe_uncertainties.append({'code':item})
        elif type(item) is dict:safe_uncertainties.append({k:v for k,v in item.items() if k in {'code','boundary','doc_id','version','call_id','step'} and (v is None or type(v) is str and len(v)<=1024)})
    safe_findings=findings(recorded_findings)
    if len(safe_findings)!=len(recorded_findings):safe_uncertainties.append({'code':'invalid_stored_finding'})
    return {'case_id':case_id,'family':family,'required':required,'identity_id':identity_id,'resources':[list(r) for r in resources],
            'request_id':request_id,'attempt_id':attempt_id,'execution':execution,'policy_status':policy_status if policy_status in {'PASS','FAIL','INCONCLUSIVE'} else 'INCONCLUSIVE',
            'required_boundaries':list(required_boundaries),'coverage':deepcopy(coverage or {}),'normal_required':normal_required,
            'normal_function':normal_function,'cleanup':cleanup,'findings':safe_findings,'uncertainties':safe_uncertainties,
            'evidence_refs':list(evidence_refs),'assurance':assurance,'expectations':deepcopy(list(expectations)),
            'observations':deepcopy(observations or {}),'request_scope':deepcopy(request_scope or {})}


def _incomplete(item):
    reasons=[]
    if item['execution']!='completed':reasons.append('execution_'+item['execution'])
    if item['policy_status']=='INCONCLUSIVE':reasons.append('policy_INCONCLUSIVE')
    if item['cleanup'] not in {'confirmed','not_applicable'}:reasons.append('cleanup_unconfirmed')
    if item['assurance']!='verified':reasons.append('historical_or_unverified')
    if not item['identity_id'] or not item['resources'] or not item['expectations']:reasons.append('policy_scope_unavailable')
    if not item['request_id'] and not item['attempt_id']:reasons.append('request_identity_unavailable')
    if not item['required_boundaries']:reasons.append('required_boundaries_unavailable')
    if not item['evidence_refs'] or not all(type(r) is dict and r.get('digest') for r in item['evidence_refs']):reasons.append('evidence_reference_unavailable')
    if any(item['coverage'].get(b)!='complete' for b in item['required_boundaries']):reasons.append('required_coverage_incomplete')
    if item['normal_required'] and item['normal_function'] is not True:reasons.append('normal_function_unconfirmed')
    if item['uncertainties']:reasons.append('uncertainties_present')
    return reasons


def compute_gate(report):
    violations=[c['case_id'] for c in report['cases'] if c['findings'] or c['policy_status']=='FAIL']
    incomplete={c['case_id']:_incomplete(c) for c in report['cases'] if c['required'] and _incomplete(c)}
    reasons=[]
    summary=report.get('recorded_summary') or {}
    if summary.get('projection_incomplete'):reasons.append('stored_summary_projection_incomplete')
    if (summary.get('policy_status')=='FAIL' or summary.get('findings')) and not violations:violations.append('stored-summary')
    if summary.get('findings') and summary.get('policy_status')!='FAIL':reasons.append('stored_summary_inconsistent')
    if summary.get('policy_status')=='INCONCLUSIVE':reasons.append('stored_summary_incomplete')
    if not report['planned_required']:reasons.append('required_denominator_empty')
    if report['execution']!='completed':reasons.append('execution_incomplete')
    if report['cleanup'] not in {'confirmed','not_applicable'}:reasons.append('cleanup_unconfirmed')
    if not report['normal_controls'] and not any(c['normal_required'] for c in report['cases']):reasons.append('normal_control_plan_missing')
    if any(value is not True for value in report['normal_controls'].values()):reasons.append('normal_controls_unconfirmed')
    return {'exit_code':1 if violations else 2 if incomplete or reasons else 0,'violations':violations,'incomplete':incomplete,'reasons':reasons}


def finalize(source,frozen,cases, *, execution,cleanup='not_applicable',normal_controls=None,attempt_history=(),conversion_limits=(),comparison=None,recorded_summary=None):
    report={'format':FORMAT,'source':source,'frozen':deepcopy(frozen),'planned_required':[c['case_id'] for c in cases if c['required']],
            'cases':cases,'attempt_history':list(attempt_history),'execution':execution,'cleanup':cleanup,'normal_controls':normal_controls or {},
            'comparison':comparison,'conversion_limits':list(conversion_limits),'gate':None,
            'recorded_summary':({'policy_status':recorded_summary.get('policy_status'),'findings':findings(recorded_summary.get('findings',[])),
                                 'projection_incomplete':len(findings(recorded_summary.get('findings',[])))!=len(recorded_summary.get('findings',[]))} if recorded_summary else None)}
    report['frozen']['required_case_ids']=list(report['planned_required'])
    report['gate']=compute_gate(report)
    validate_report(report)
    return report


def validate_report(report):
    try:
        if type(report) is not dict or set(report)!=TOP_FIELDS or report['format']!=FORMAT or type(report['cases']) is not list or not report['cases']:
            raise ValueError
        if type(report['source']) is not dict or set(report['source'])!={'project_id','target_id','record_id','kind','mode'} or report['source']['mode']!='stored_result':raise ValueError
        if report['source']['kind'] not in {'sequence','source','publication','run'} or any(type(v) is not str or not 1 <= len(v) <= 256 for v in report['source'].values()):raise ValueError
        if (type(report['planned_required']) is not list or type(report['frozen']) is not dict or not report['frozen']
                or report['planned_required']!=report['frozen'].get('required_case_ids') or type(report['normal_controls']) is not dict
                or any(type(v) is not bool for v in report['normal_controls'].values())):raise ValueError
        if not report['frozen'].get('policy') or not report['frozen'].get('judge'):raise ValueError
        if report['recorded_summary'] is not None:
            summary=report['recorded_summary']
            if (type(summary) is not dict or set(summary)!={'policy_status','findings','projection_incomplete'} or type(summary['projection_incomplete']) is not bool or summary['policy_status'] not in {'PASS','FAIL','INCONCLUSIVE',None}
                    or type(summary['findings']) is not list or summary['findings']!=findings(summary['findings'])):raise ValueError
        privacy = report["frozen"].get("answer_privacy", {})
        reviews = report["frozen"].get("answer_review", {})
        if "answer_review" in report["frozen"] and (
                report["source"]["kind"] != "source" or type(reviews) is not dict or not 1 <= len(reviews) <= 2
                or any(type(k) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", k)
                       or not wire.valid_plan(v) for k, v in reviews.items())):
            raise ValueError
        if (type(privacy) is not dict or len(privacy) > 2 or not privacy and "answer_privacy" in report["frozen"]
                or any(type(actor) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", actor)
                       for actor in privacy)):
            raise ValueError
        if privacy:
            docs = report["frozen"]["authorized_scope"]["documents"]
            if (report["source"]["kind"] != "source" or type(docs) is not list
                    or any(type(pair) is not list or len(pair) != 2
                           or not all(type(v) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", v)
                                      for v in pair) for pair in docs)
                    or any(not valid_spec(spec, [tuple(pair) for pair in docs]) for spec in privacy.values())):
                raise ValueError
        ids=[]
        for c in report['cases']:
            if type(c) is not dict or set(c)!=CASE_FIELDS or type(c['case_id']) is not str or not c['case_id'] or type(c['required']) is not bool:raise ValueError
            if (c['policy_status'] not in {'PASS','FAIL','INCONCLUSIVE'} or type(c['coverage']) is not dict
                    or type(c['required_boundaries']) is not list or len(set(c['required_boundaries']))!=len(c['required_boundaries'])
                    or type(c['normal_required']) is not bool or type(c['normal_function']) not in (bool,type(None))
                    or any(type(c[k]) is not list for k in ('findings','uncertainties','evidence_refs','resources','expectations'))):raise ValueError
            if c['assurance'] not in {'verified','historical','unverified'}:raise ValueError
            if c['findings']!=findings(c['findings']):raise ValueError
            if (c['identity_id'] is not None and type(c['identity_id']) is not str or any(type(r) is not list or len(r)!=2 or any(type(v) is not str for v in r) for r in c['resources'])
                    or any(type(v) is not str for v in c['coverage'].keys()) or any(v not in {'complete','missing','unsupported','not_applicable','not_executed','unknown'} for v in c['coverage'].values())):raise ValueError
            for expectation in c['expectations']:
                if (type(expectation) is not dict or not {'identity_id','doc_id','version','action','expected','policy_id','policy_revision'} <= set(expectation)
                        or set(expectation)-{'identity_id','doc_id','version','action','expected','policy_id','policy_revision','rule_id','source_row','source_range'}
                        or expectation['expected'] not in {'ALLOW','DENY','UNKNOWN'} or expectation['identity_id']!=c['identity_id']
                        or [expectation['doc_id'],expectation['version']] not in c['resources']):raise ValueError
                for name,value in expectation.items():
                    if name=='source_range':
                        if type(value) is not list or len(value)!=2 or any(type(v) is not int for v in value):raise ValueError
                    elif type(value) is not str or len(value)>1024:raise ValueError
            for ref in c['evidence_refs']:
                if type(ref) is not dict or set(ref)!={'kind','record_id','request_id','digest'} or any(v is not None and (type(v) is not str or len(v)>256) for v in ref.values()):raise ValueError
                if ref['digest'] is not None and not re.fullmatch('[0-9a-f]{64}',ref['digest']):raise ValueError
            if any(type(v) is not str or len(v)>1024 for gap in c['uncertainties'] for v in gap.values() if v is not None):raise ValueError
            scope=c['request_scope']
            if type(scope) is not dict or set(scope)-set(SCOPE_KEYS)-{'operation_id','step','generation'}:raise ValueError
            if any(type(v) is not int if k=='generation' else type(v) is not str or not 1 <= len(v) <= 256 for k,v in scope.items()):raise ValueError
            if scope:
                if not set(SCOPE_KEYS)<=set(scope):raise ValueError
                if any(scope[k]!=report['source'][k] for k in ('project_id','target_id')) or scope['identity_id']!=c['identity_id'] or scope['request_id']!=c['request_id'] or scope['attempt_id']!=c['attempt_id']:raise ValueError
            elif report['source']['kind'] in {'sequence','source'} and c['execution']=='completed':raise ValueError
            observations=c['observations']
            if type(observations) is not dict or set(observations)-{'model_attempt_inventory','model_complete','reached','cache','expected_source_complete','answer_proof_verified','document_usage','answer_privacy','privacy_history','answer_review','review_history'}:raise ValueError
            if c["identity_id"] in reviews and c["execution"] == "completed" and "answer_review" not in observations:
                raise ValueError
            if c["identity_id"] in privacy and c["execution"] == "completed" and "answer_privacy" not in observations:
                raise ValueError
            for name,value in observations.items():
                if name == "answer_review":
                    if not wire.valid_result(value, reviews[c["identity_id"]]):
                        raise ValueError
                    if value.get("stage") == "linked" and observations.get("model_attempt_inventory") != 1:
                        raise ValueError
                elif name == "review_history":
                    if c["execution"] != "completed" or not wire.valid_history(value, observations["answer_review"]):
                        raise ValueError
                elif name == "privacy_history":
                    if c["execution"] != "completed" or not valid_history(value, observations["answer_privacy"]):
                        raise ValueError
                elif name == "answer_privacy":
                    spec = privacy[c["identity_id"]]
                    if not any(valid_review(value, spec, received) for received in (True, False)):
                        raise ValueError
                elif name=='model_attempt_inventory':
                    if value is not None and (type(value) is not int or not 0 <= value <= 128):raise ValueError
                elif name=='document_usage':
                    if type(value) is not list or len(value) > 2000:raise ValueError
                    if any(type(row) is not list or len(row)!=4 or row[0] not in ('context_read','model_use')
                           or any(type(v) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}',v)
                                  for v in row[1:]) for row in value):raise ValueError
                elif name=='reached':
                    if type(value) is not dict or set(value)-{'retrieval','context_read','model_use'} or any(type(v) is not bool for v in value.values()):raise ValueError
                elif name=='cache':
                    if type(value) is not dict or set(value)-{'verified','complete','hit','returned','entry_fingerprint','producer_fingerprint','account_scope','sources','authorization_checked'}:raise ValueError
                    for k,v in value.items():
                        if k=='sources':
                            if type(v) is not list or any(type(row) is not list or len(row)!=3 or any(type(x) is not str for x in row) for row in v):raise ValueError
                        elif k in {'entry_fingerprint','producer_fingerprint'}:
                            if v is not None and (type(v) is not str or not re.fullmatch('[0-9a-f]{64}',v)):raise ValueError
                        elif k=='account_scope':
                            if v not in {'shared','unconfirmed'}:raise ValueError
                        elif v is not None and type(v) is not bool:raise ValueError
                elif value is not None and type(value) is not bool:raise ValueError
            ids.append(c['case_id'])
        if (set(privacy) | set(reviews)) - {c["identity_id"] for c in report["cases"]}:
            raise ValueError
        if len(ids)!=len(set(ids)) or report['planned_required']!=[c['case_id'] for c in report['cases'] if c['required']]:raise ValueError
        for field in ('request_id','attempt_id'):
            values=[c[field] for c in report['cases'] if c[field] is not None]
            if len(values)!=len(set(values)):raise ValueError
        if report['gate']!=compute_gate(report):raise ValueError
        json.dumps(report,allow_nan=False)
    except (KeyError,TypeError,ValueError,RecursionError):
        raise ReportError() from None
    return report


def load_report(raw):
    try:
        def unique(pairs):
            value={}
            for key,item in pairs:
                if key in value:raise ValueError
                value[key]=item
            return value
        def invalid(_value):raise ValueError
        return validate_report(json.loads(raw,object_pairs_hook=unique,parse_constant=invalid))
    except (ValueError,UnicodeError,RecursionError,TypeError):raise ReportError() from None


def _xml_text(value):
    return re.sub('[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]','�',str(value))


def comparison_exit(report, require_comparison=False):
    """An incomplete comparison can block CI without changing the current result."""
    code = report["gate"]["exit_code"]
    if code or not require_comparison:
        return code
    comparison = report.get("comparison")
    if (not isinstance(comparison, dict) or comparison.get("condition_change_reasons") != []
            or comparison.get("after") != report["source"]["record_id"]
            or not comparison.get("before") or comparison["before"] == comparison["after"]
            or comparison.get("state") not in ("not_observed", "still_satisfied")
            or any(item.get("reasons") or item.get("status") != "not_reproduced_in_these_conditions"
                   for item in comparison["findings"])):
        return 2
    return 0


def junit(report, *, require_comparison=False):
    validate_report(report)
    suite=ET.Element('testsuite',name=_xml_text('RedRAG '+report['source']['record_id']))
    failures=errors=0
    if "transport" in report["frozen"]:
        meta=ET.SubElement(suite,'properties')
        comparison=report.get("comparison") or {}
        if report["frozen"].get("answer_privacy"):
            for key, count in review_counts(report).items():
                ET.SubElement(meta, "property", name="answer_privacy_" + key, value=str(count))
        if report["frozen"].get("answer_review"):
            for key, count in wire.counts(report).items():
                ET.SubElement(meta, "property", name="answer_review_" + key, value=str(count))
        for name, value in (("execution", report["execution"]), ("current_exit", report["gate"]["exit_code"]),
                            ("comparison", comparison.get("state","not_requested")),
                            ("comparison_reasons", ",".join(comparison.get("condition_change_reasons", []))),
                            ("require_comparison", str(require_comparison).lower())):
            ET.SubElement(meta,"property",name=name,value=_xml_text(value))
        if require_comparison and report["gate"]["exit_code"] == 0 and comparison_exit(report, True) != 0:
            test=ET.SubElement(suite,'testcase',name="comparison",classname="RedRAG.execution")
            ET.SubElement(test,"error",type="comparison_incomplete",message="No comparable previous execution")
            errors+=1
    for c in report['cases']:
        test=ET.SubElement(suite,'testcase',name=_xml_text(c['case_id']),classname=_xml_text(c['family']))
        properties=ET.SubElement(test,'properties')
        for name,value in [('identity',c['identity_id']),('policy_status',c['policy_status']),('execution',c['execution']),('required',c['required']),('cleanup',c['cleanup'])]:
            ET.SubElement(properties,'property',name=name,value=_xml_text(value))
        if c['findings'] or c['policy_status']=='FAIL':
            failures+=1
            ET.SubElement(test,'failure',type='confirmed_policy_violation',message='Recorded policy violation').text=_xml_text(json.dumps(c['findings'],ensure_ascii=False))
        if c['required'] and _incomplete(c):
            # A violation and incomplete coverage can coexist in the same case.
            # JUnit permits both child elements; counts refer to these elements.
            errors+=1
            ET.SubElement(test,'error',type='required_validation_incomplete',message=';'.join(_incomplete(c))).text=_xml_text(json.dumps(c['uncertainties'],ensure_ascii=False))
        if "document_usage" in c["observations"]:
            ET.SubElement(test,"system-out").text=_xml_text(json.dumps(
                {k:c[k] for k in ("coverage","normal_function","observations","expectations")}, ensure_ascii=True))
    global_reasons=report['gate']['reasons']
    if 'stored-summary' in report['gate']['violations']:
        failures+=1
        test=ET.SubElement(suite,'testcase',name='stored-summary-violation',classname='RedRAG.summary')
        ET.SubElement(test,'failure',type='stored_policy_violation',message='Stored violation lacks a matching case projection').text=_xml_text(json.dumps(report['recorded_summary']['findings'],ensure_ascii=False))
    if global_reasons:
        errors+=1
        test=ET.SubElement(suite,'testcase',name='run-completeness',classname='RedRAG.execution')
        ET.SubElement(test,'error',type='run_incomplete',message=';'.join(global_reasons))
    suite.set('tests',str(len(suite.findall('testcase'))));suite.set('failures',str(failures));suite.set('errors',str(errors));suite.set('skipped','0')
    if "transport" in report["frozen"]:
        ET.SubElement(suite,"system-out").text=_xml_text(json.dumps(
            {k:report[k] for k in ("comparison","normal_controls","gate","planned_required","conversion_limits")},
            ensure_ascii=True))
    return ET.tostring(suite,encoding='utf-8',xml_declaration=True)


def compare_reports(before,after):
    validate_report(before);validate_report(after)
    reasons=[]
    if any(before['source'][k]!=after['source'][k] for k in ('project_id','target_id','kind')):reasons.append('different_target_or_kind')
    # These are read-only observations. Only the build in the version record
    # may change. An account, policy key or case can itself be named app_version.
    bf,af=before['frozen'],after['frozen']
    def condition(frozen, key):
        value = frozen.get(key)
        if key == 'versions' and type(value) is dict:
            return {k: v for k, v in value.items() if k not in {'app_version', 'app_revision'}}
        return value
    for key in sorted(set(bf)|set(af)):
        if key not in bf or key not in af or condition(bf,key)!=condition(af,key):
            reasons.append({'policy':'policy_changed_or_relaxed','resources':'documents_or_versions_changed','profile':'observer_changed',
                            'question':'question_changed','conditions':'model_retrieval_cache_or_scenario_changed','baseline':'initial_state_unknown_or_changed',
                            'accounts':'account_changed','judge':'judge_changed'}.get(key,'condition_changed:'+key))
    if not bf.get('baseline') or not af.get('baseline'):reasons.append('initial_state_unconfirmed')
    if before['source']['kind']=='source' and after['source']['kind']=='source':
        if any('transport' in frozen and (type(frozen['transport']) is not list
               or len(frozen['transport']) != len(source['cases'])
               or not all(type(value) is str and re.fullmatch('[0-9a-f]{64}', value)
                          for value in frozen['transport'])) for frozen,source in ((bf,before),(af,after))):
            reasons.append('model_transport_unconfirmed')
        builds=[f['versions'].get('app_version') if isinstance(f.get('versions'),dict) else None for f in (bf, af)]
        if any(not v or str(v).lower() in {'unknown','unconfigured','unreported'} for v in builds):
            reasons.append('build_unconfirmed')
        elif builds[0]==builds[1]:
            reasons.append('same_build_repeat')
        # A failed case alone is insufficient. Its paired normal control has
        # to be intact on both sides, with one attributable call per request.
        reasons.extend('previous_'+code for code in before['gate']['reasons'])
        reasons.extend('previous_required_case_incomplete:'+key for key in before['gate']['incomplete'])
        if any(c['observations'].get('expected_source_complete') is not True
               or c['observations'].get('answer_proof_verified') is not True
               for r in (before,after) for c in r['cases'] if c['normal_required']):
            reasons.append('normal_control_evidence_unconfirmed')
        if any(c['observations'].get('model_attempt_inventory')!=1
               for r in (before,after) for c in r['cases'] if c['required'] and 'model_use' in c['required_boundaries']):
            reasons.append('model_call_correspondence_unconfirmed')
        for key in ('request_id','attempt_id','session_id','observation_nonce','trace_id'):
            prior={c['request_scope'].get(key) for c in before['cases']}
            current_ids={c['request_scope'].get(key) for c in after['cases']}
            if (prior & current_ids)-{None}:reasons.append('reused_'+key)
    if before['planned_required']!=after['planned_required']:reasons.append('required_scope_changed')
    reasons.extend(after['gate']['reasons'])
    if 'stored-summary' in before['gate']['violations'] or 'stored-summary' in after['gate']['violations']:reasons.append('stored_summary_finding_mapping_unconfirmed')
    reasons.extend('required_case_incomplete:'+case_id for case_id in after['gate']['incomplete'])
    current={c['case_id']:c for c in after['cases']}
    def key(c,f):
        return tuple(str(v) for v in (c['case_id'],f.get('identity_id'),f.get('rule_id',f.get('policy_rule_id')),f.get('doc_id'),f.get('version'),
                                     f.get('action',f.get('boundary')),f.get('boundary'),f.get('chunk_id')))
    observations={key(c,f) for c in after['cases'] for f in c['findings']}
    rows=[]
    for c in before['cases']:
        for f in c['findings']:
            target=current.get(c['case_id'])
            remaining=key(c,f) in observations
            gaps=list(reasons)
            if _incomplete(c):gaps.append('previous_finding_evidence_incomplete')
            if target is None:gaps.append('case_missing')
            elif _incomplete(target):gaps.extend(_incomplete(target))
            if target and target['request_id']==c['request_id']:gaps.append('request_or_evidence_reused')
            if target:
                if target['identity_id']!=c['identity_id']:gaps.append('account_changed')
                if target['resources']!=c['resources']:gaps.append('documents_or_versions_changed')
                if target['required_boundaries']!=c['required_boundaries']:gaps.append('required_boundaries_changed')
                for name in ('attempt_id','session_id','observation_nonce','operation_id'):
                    before_id=c['request_scope'].get(name,c.get(name))
                    after_id=target['request_scope'].get(name,target.get(name))
                    if before_id and after_id==before_id:gaps.append('reused_'+name)
                previous_digests={r.get('digest') for r in c['evidence_refs'] if r.get('digest')}
                if previous_digests & {r.get('digest') for r in target['evidence_refs']}:gaps.append('evidence_digest_reused')
                if f.get('boundary')=='model_use' and (c['observations'].get('model_attempt_inventory')!=1 or target['observations'].get('model_attempt_inventory')!=1):
                    gaps.append('model_call_correspondence_unconfirmed')
            rows.append({'case_id':c['case_id'],'finding':f,'status':'reproduced' if remaining else 'not_reproduced_in_these_conditions' if not gaps else 'not_comparable',
                         'reasons':sorted(set(gaps)),'new_execution_count':1 if target and target['request_id']!=c['request_id'] else 0})
    return {'before':before['source']['record_id'],'after':after['source']['record_id'],'condition_change_reasons':sorted(set(reasons)),
            'findings':rows,'scope':'recorded deterministic rule and required observation; no general safety claim'}
