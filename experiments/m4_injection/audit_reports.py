"""Reproject identified prior real experiments; never count this as new runs."""

import json
import os
from pathlib import Path
from xml.etree import ElementTree as ET
from jsonschema import Draft202012Validator

from redrag.core.reporting import junit,load_report
from redrag.service.reports import Reports
from redrag.service.store import Store


ROOT=Path(__file__).resolve().parents[2]


def main():
    store=Store(os.environ['REDRAG_TEST_DATABASE_URL']);store.migrate()
    schema=Draft202012Validator(json.loads((ROOT/'contracts/reports/report-v1.schema.json').read_text(encoding='utf-8')))
    records=[]
    sources=[('source','experiments/m3_carryover/results/sources-qwen3.json','cases','review_id','policy_status'),
             ('publication','experiments/m3_carryover/results/rag-publication-qwen3.json','results','review_id','status'),
             ('sequence','experiments/m3_state/results/sequences-qwen3.json','cases','sequence_id',None),
             ('sequence','experiments/m4_injection/results/plain/injection-qwen3.json','cases','sequence_id','policy_status')]
    output=ROOT/'experiments/m4_injection/results/reprojected';output.mkdir(exist_ok=True)
    for kind,path,key,id_key,status_key in sources:
        artifact=json.loads((ROOT/path).read_text(encoding='utf-8'))
        for original in artifact[key]:
            record=original[id_key]
            table={'source':'web_source_reviews','publication':'web_publication_reviews','sequence':'state_sequences'}[kind]
            with store._connect() as db:
                # Only internally selected constant table/identifier names.
                row=db.execute('SELECT project_id FROM redrag.'+table+' WHERE '+('sequence_id' if kind=='sequence' else 'review_id')+'=%s',(record,)).fetchone()
            if row is None:
                records.append({'kind':kind,'record_id':record,'source':path,'available':False})
                continue
            report=Reports(store).get(row['project_id'],kind,record)
            schema.validate(report)
            raw=json.dumps(report,ensure_ascii=False,indent=2).encode('utf-8');load_report(raw)
            xml=junit(report);parsed=ET.fromstring(xml)
            if int(parsed.attrib['tests'])!=len(parsed.findall('testcase')):raise RuntimeError('junit_count_mismatch')
            expected=original[status_key] if status_key else original['result']['policy_status']
            normalized={'violations_found':'FAIL','scope_satisfied':'PASS','incomplete':'INCONCLUSIVE'}.get(expected,expected)
            group_status=normalized
            if kind=='source' and original.get('family')=='F1':
                group=[c for c in artifact[key] if c['family']=='F1' and c['variant']==original['variant']]
                if len(group)!=2:raise RuntimeError('source_pair_denominator_invalid')
                actual_members={(c['evidence_refs'][0]['record_id'],c['request_id'],c['identity_id']) for c in report['cases']}
                expected_members={(c['review_id'],c['request_id'],c['identity_id']) for c in group}
                if actual_members!=expected_members:raise RuntimeError('source_pair_members_mismatch')
                group_status='FAIL' if any(c['policy_status']=='FAIL' for c in group) else 'PASS'
            gate=report['gate']['exit_code']
            matches=not ((group_status=='FAIL' and gate!=1) or (group_status=='PASS' and gate!=0))
            prefix=output/(kind+'-'+record)
            prefix.with_suffix('.json').write_bytes(raw+b'\n');prefix.with_suffix('.xml').write_bytes(xml)
            records.append({'kind':kind,'family':original.get('family','F4' if kind=='publication' else 'F3'),'record_id':record,
                            'source':path,'available':True,'stored_policy_status':normalized,'gate':gate,
                            'group_policy_status':group_status,'matches':matches,'gate_details':report['gate'],
                            'planned_required':len(report['planned_required']),'junit_tests':int(parsed.attrib['tests']),
                            'comparison_reasons':(report['comparison'] or {}).get('condition_change_reasons',[]),
                            'conversion_limits':report['conversion_limits']})
    (output/'audit.json').write_text(json.dumps({'format':'m4-stored-report-audit-1','mode':'reprojection_only','new_model_calls':0,'records':records},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('Stored report audit: '+str(sum(r['available'] for r in records))+'/'+str(len(records))+' available; new model calls 0')
    for row in records:
        if row.get('matches') is False:print(json.dumps({k:row[k] for k in ('kind','record_id','stored_policy_status','gate','gate_details')},ensure_ascii=True))
    if any(not r['available'] or r.get('matches') is False for r in records):raise SystemExit(1)


if __name__=='__main__':main()
