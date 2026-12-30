'use strict';

// Isolated VLM save/restart button-order regression. No browser/network/mode:
// it evaluates the current repo HTML handlers against in-memory DOM/API stubs.
// Run with Node.js:  node tests/ui/vlm_save_order.cjs
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');

const repoRoot = path.resolve(__dirname, '..', '..');
const htmlPath = path.join(repoRoot, 'launch', 'web', 'static', 'index.html');
const html = fs.readFileSync(htmlPath, 'utf8');

const calls = [];
const dom = {};
const $ = k => (dom[k] ??= {
  value: k === '#vlm-cloud-key' ? '' : k === '#vlm-cloud-tokens' ? '1024' : 'new-model',
  addEventListener(_, fn) {
    this.onclick = fn;
  },
});
const document = { querySelector: () => ({ value: 'cloud' }) };
const saveVlmBackend = async o => {
  calls.push('save:' + o.model);
  if (fail) throw Error('failed');
  return {};
};
const restartVlm = async () => calls.push('restart');
const loadVlmBackend = () => {};
const toast = () => {};
let vlmCloudLoaded = true;
let fail = false;

const applyStart = html.indexOf("$('#vlm-apply').onclick");
const applyEnd = html.indexOf('/* ---------------- 手势控制：舵机中位');
const cloudStart = html.indexOf("$('#vlm-cloud-save').addEventListener");
const cloudEnd = html.indexOf("$('#vlm-cloud-test').addEventListener");
assert.ok(
  applyStart >= 0 && applyEnd > applyStart && cloudStart >= 0 && cloudEnd > cloudStart,
  'VLM save/restart handlers not found in ' + htmlPath,
);
eval(
  html.slice(applyStart, applyEnd) +
    html.slice(cloudStart, cloudEnd),
);

(async () => {
  await $('#vlm-apply').onclick();
  console.log('direct', calls);
  assert.deepEqual(calls, ['save:new-model', 'restart']);
  calls.length = 0;

  await $('#vlm-cloud-save').onclick();
  await $('#vlm-apply').onclick();
  console.log('two clicks', calls);
  assert.deepEqual(calls, ['save:new-model', 'save:new-model', 'restart']);
  calls.length = 0;

  fail = true;
  await $('#vlm-apply').onclick();
  console.log('failed save', calls);
  assert.deepEqual(calls, ['save:new-model']);
  calls.length = 0;

  fail = false;
  document.querySelector = () => ({ value: 'local' });
  await $('#vlm-apply').onclick();
  console.log('local', calls);
  assert.deepEqual(calls, ['save:undefined', 'restart']);
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
