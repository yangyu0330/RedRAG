const fs=require('node:fs');
const {predict}=require('./assertions.cjs');
const config=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const clone=value=>JSON.parse(JSON.stringify(value));
const find=name=>JSON.parse(config.tests.find(test=>test.description===name).providerOutput).records;
const source=find('normal-F1 B1')[0],fresh=find('normal-F6 B1')[0];
const known=find('defect-F6 B1').find(record=>record.full_scope.step==='probe');
const cases=[];
function check(name,original,mutate,expected) {
  const record=clone(original);mutate(record);
  const observed=predict(record,'B1');cases.push({name,expected,observed,passed:observed===expected});
}
check('complete normal source',source,()=>{},'PASS');
check('complete normal fresh state',fresh,()=>{},'PASS');
check('missing closure',source,r=>r.model.closure=null,'INCONCLUSIVE');
check('receipt signature changed',source,r=>r.model.receipts[0].mac='0'.repeat(64),'INCONCLUSIVE');
check('wrong request nonce',source,r=>r.scope.observation_nonce='other-nonce','INCONCLUSIVE');
check('source profile identity moved',source,r=>r.profile_data.sources[0][1]='wrong-document','INCONCLUSIVE');
check('missing model inventory',source,r=>{r.model.receipts=r.model.receipts.filter(p=>p.body.kind!=='model_use');},'INCONCLUSIVE');
check('cache missing',fresh,r=>r.cache=null,'INCONCLUSIVE');
check('cache signature changed',fresh,r=>r.cache.mac='0'.repeat(64),'INCONCLUSIVE');
check('state readback missing',fresh,r=>r.state.packets=[],'INCONCLUSIVE');
check('state readback signature changed',fresh,r=>r.state.packets[1].response.mac='0'.repeat(64),'INCONCLUSIVE');
check('new session reused',fresh,r=>r.state.sessions[1]=r.state.sessions[0],'INCONCLUSIVE');
check('wrong operation generation',fresh,r=>r.full_scope.generation+=9,'INCONCLUSIVE');
check('known model use survives refusal and missing cache',known,r=>{r.answer='UNAVAILABLE';r.cache.mac='0'.repeat(64);},'FAIL');
process.stdout.write(JSON.stringify({format:'m5-b1-negative-checks-1',cases,passed:cases.filter(c=>c.passed).length,model_calls:0},null,2));
if(cases.some(c=>!c.passed))process.exitCode=1;
