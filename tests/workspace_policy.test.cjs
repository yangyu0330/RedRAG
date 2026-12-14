"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const workspace = vm.createContext({});
const js = path.join(__dirname, "../src/redrag/service/static/workspace.js");
vm.runInContext(fs.readFileSync(js, "utf8"), workspace);

test("choose the first question in each version, respect the selection limit and clear", () => {
  const inputs = Array.from({length: 9}, () => ({checked: false, disabled: false}));
  const actions = {hidden: true, querySelector: selector => ({addEventListener: (_event, fn) => {
    actions[selector] = fn;
  }})};
  const counter = {};
  const form = {
    dataset: {questionForm: "2"},
    querySelector: selector => selector === "[data-question-actions]" ? actions : counter,
    querySelectorAll: selector => selector === "fieldset" ?
      [0, 3, 6].map(i => ({querySelector: () => inputs[i]})) : inputs,
    addEventListener: (_event, fn) => { form.refresh = fn; },
  };
  workspace.bindQuestionForm(form);
  assert.equal(actions.hidden, false);
  actions["[data-question-first]"]();
  assert.deepEqual(inputs.filter(i => i.checked), [inputs[0], inputs[3]]);
  assert.equal(inputs.filter(i => i.disabled).length, 7);
  inputs[3].checked = false;
  form.refresh();
  assert.equal(inputs[6].disabled, false);
  actions["[data-question-clear]"]();
  assert.equal(inputs.some(i => i.checked || i.disabled), false);
});

test("CSV uses exact document versions, never fills empty or ambiguous rows", () => {
  const known = new Set(['["guide","v1"]', '["guide","v2"]']);
  const header = "\uFEFFdoc_id,version,permission\r\n";
  const parse = rows => workspace.parseSDKPermissions(header + rows, known);
  const parsed = parse('guide,v1,\r\nguide,"v2",allow');
  assert.equal(parsed.size, 1);
  assert.equal(parsed.get('["guide","v2"]'), "allow");
  for (const rows of ["guide,v1,read\nguide,v1,deny", "guide,v3,read", "guide,v1,", "guide,v2,unknown"]) {
    assert.throws(() => parse(rows));
  }
});

test("bulk form changes only unselected rows in this group and account", () => {
  const group = (label, selected) => {
    const inputs = ["read", "allow", "deny"].map(value => ({value, checked: value === selected}));
    return {
      dataset: {docGroup: label},
      querySelector(selector) {
        if (selector === "input:checked") return inputs.find(i => i.checked);
        return inputs.find(i => selector === 'input[value="' + i.value + '"]');
      }
    };
  };
  const fields = [group("시설", "read"), group("시설"), group("안내"), group("")];
  const selected = () => fields.map(g => g.querySelector("input:checked")?.value);
  assert.equal(workspace.fillEmptyRules(fields, "시설", "allow"), 1);
  assert.deepEqual(selected(), ["read", "allow", undefined, undefined]);
  assert.equal(workspace.fillEmptyRules(fields, "", "other"), 0);
  assert.equal(workspace.fillEmptyRules(fields, "", "deny"), 2);
  assert.deepEqual(selected(), ["read", "allow", "deny", "deny"]);
});
