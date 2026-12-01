// Deterministic browser event checks; no network, real credentials or model.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const script = fs.readFileSync(process.argv[2], 'utf8');
let passed = 0;
function fixture() {
  const listeners = () => ({ handlers: {}, addEventListener(name, callback) { this.handlers[name] = callback; } });
  const credential = { ...listeners(), value: 'previous-value', validity: '', setCustomValidity(value) { this.validity = value; } };
  const submit = { disabled: false };
  const status = { textContent: '' };
  const form = { ...listeners(), elements: { namedItem: () => credential }, querySelector: s => s.startsWith('button') ? submit : status };
  const picker = { ...listeners(), files: [], value: '', closest: () => form };
  vm.runInNewContext(script, { document: { querySelectorAll: () => [picker] } });
  return { credential, submit, status, form, picker,
    load(raw, options = {}) { picker.files = [{ size: options.size ?? Buffer.byteLength(raw), text: options.text ?? (() => Promise.resolve(raw)) }]; return picker.handlers.change(); } };
}
async function rejected(raw, options) {
  const f = fixture(); await f.load(raw, options);
  assert.equal(f.credential.value, ''); assert.ok(f.credential.validity); assert.equal(f.submit.disabled, false); passed++;
}
(async () => {
  for (const raw of ['SYNTHETIC-TOKEN', '\r\n SYNTHETIC-TOKEN\t\n', 'x'.repeat(4096)]) {
    const f = fixture(); await f.load(raw); assert.ok(f.credential.value); assert.equal(f.credential.validity, '');
    assert.equal(f.picker.value, ''); assert.equal(f.submit.disabled, false); assert.ok(!f.status.textContent.includes('SYNTHETIC-TOKEN')); passed++;
  }
  await rejected(''); await rejected('x'.repeat(4097)); await rejected('A B'); await rejected('\u00a0TOKEN'); await rejected('TOKEN\u00e9');
  let read = false; await rejected('x', { size: 8193, text: () => { read = true; return Promise.resolve('x'); } }); assert.equal(read, false);
  await rejected('x', { text: () => Promise.reject(new Error('untrusted filename or token must never be displayed')) });
  {
    const f = fixture(); let resolve; const wait = new Promise(r => { resolve = r; }); const pending = f.load('old', { text: () => wait });
    let prevented = false; f.form.handlers.submit({ preventDefault() { prevented = true; } }); assert.ok(prevented);
    f.credential.value = 'MANUAL'; f.credential.handlers.input(); resolve('OLD-FILE'); await pending;
    assert.equal(f.credential.value, 'MANUAL'); assert.equal(f.credential.validity, ''); assert.equal(f.submit.disabled, false); assert.equal(f.picker.value, ''); passed++;
  }
  {
    const f = fixture(); let resolve; const wait = new Promise(r => { resolve = r; }); const first = f.load('old', { text: () => wait });
    await f.load('NEW-FILE'); resolve('OLD-FILE'); await first; assert.equal(f.credential.value, 'NEW-FILE'); passed++;
  }
  {
    const f = fixture(); let resolve; const wait = new Promise(r => { resolve = r; }); const pending = f.load('old', { text: () => wait });
    f.form.handlers.reset(); f.credential.value = ''; resolve('OLD-FILE'); await pending;
    assert.equal(f.credential.value, ''); assert.equal(f.submit.disabled, false); passed++;
  }
  console.log(JSON.stringify({ format: 'm5-credential-file-events-1', passed, failed: 0, network_requests: 0, model_sends: 0 }));
})().catch(() => { console.error('Credential file event checks failed'); process.exitCode = 1; });
