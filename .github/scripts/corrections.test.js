'use strict';

// Run with: node --test .github/scripts/corrections.test.js
const test = require('node:test');
const assert = require('node:assert');
const c = require('./corrections.js');

const BODY = [
  '### Language', '', 'es', '',
  '### Page', '', 'https://lumenary.academy/es/math/lessons/collections/', '',
  '### Passage', '', 'Amara tiene una caja', '',
  '### What is wrong', '', '$(rm -rf /) `whoami` should be "cesta"', '',
  '### Suggested correction', '', '_No response_', '',
].join('\n');

const EXPERTS = { version: 1, languages: { es: { experts: [{ github: 'Maria-R', review: ['language'], since: '2026-11-19' }] } } };

function fakeGithub() {
  const calls = [];
  const rec = (name) => async (args) => {
    calls.push([name, args]);
    if (name === 'removeLabel') {
      const e = new Error('Not Found');
      e.status = 404;
      throw e;
    }
    if (name === 'createLabel') {
      const e = new Error('exists');
      e.status = 422;
      throw e;
    }
    return {};
  };
  const issues = {};
  for (const n of ['createComment', 'addLabels', 'removeLabel', 'createLabel', 'update']) issues[n] = rec(n);
  return { github: { rest: { issues } }, calls };
}

function context(issue, comment) {
  return { repo: { owner: 'lumenary-academy', repo: 'lumenary-every-nation' }, payload: { issue, comment } };
}

test('parses issue forms', () => {
  const f = c.parseIssueForm(BODY);
  assert.strictEqual(f.language, 'es');
  assert.strictEqual(f.suggestion, '');
  assert.match(f.problem, /rm -rf/);
});

test('parses commands', () => {
  assert.deepStrictEqual(c.parseCommand('/accept'), { cmd: 'accept', note: '' });
  assert.deepStrictEqual(c.parseCommand('  /reject wrong register\nmore detail'), { cmd: 'reject', reason: 'wrong register\nmore detail' });
  assert.strictEqual(c.parseCommand('I think we should /accept'), null);
  assert.strictEqual(c.parseCommand('/acceptance'), null);
});

test('experts are matched case-insensitively and per language', () => {
  assert.ok(c.isExpert(EXPERTS, 'es', 'maria-r'));
  assert.ok(!c.isExpert(EXPERTS, 'ar', 'maria-r'));
  assert.ok(!c.isExpert(EXPERTS, 'es', 'mallory'));
});

test('a new correction is labelled and experts are mentioned', async () => {
  const { github, calls } = fakeGithub();
  await c.onIssueOpened({ github, context: context({ number: 3, body: BODY, labels: [{ name: 'correction' }] }), experts: EXPERTS });
  assert.deepStrictEqual(calls.find((x) => x[0] === 'addLabels')[1].labels, ['lang:es']);
  const comment = calls.find((x) => x[0] === 'createComment')[1].body;
  assert.match(comment, /@Maria-R/);
  assert.match(comment, /\/accept/);
});

test('a correction for a language without experts links the application form', async () => {
  const { github, calls } = fakeGithub();
  await c.onIssueOpened({ github, context: context({ number: 3, body: BODY.replace('\nes\n', '\nsw\n'), labels: [{ name: 'correction' }] }), experts: EXPERTS });
  const comment = calls.find((x) => x[0] === 'createComment')[1].body;
  assert.match(comment, /No language experts are listed/);
  assert.match(comment, /expert-application\.yml/);
});

test('a malformed language is not used as a label', async () => {
  const { github, calls } = fakeGithub();
  await c.onIssueOpened({ github, context: context({ number: 3, body: BODY.replace('\nes\n', '\nes"; echo pwned\n'), labels: [{ name: 'correction' }] }), experts: EXPERTS });
  assert.ok(!calls.some((x) => x[0] === 'addLabels'));
});

test('only listed experts can accept', async () => {
  const issue = { number: 3, body: BODY, labels: [{ name: 'correction' }, { name: 'lang:es' }] };
  let { github, calls } = fakeGithub();
  await c.onComment({ github, context: context(issue, { body: '/accept', user: { login: 'mallory' } }), experts: EXPERTS });
  assert.ok(!calls.some((x) => x[0] === 'addLabels'));
  assert.match(calls.find((x) => x[0] === 'createComment')[1].body, /only the language experts/);

  ({ github, calls } = fakeGithub());
  await c.onComment({ github, context: context(issue, { body: '/accept', user: { login: 'maria-r' } }), experts: EXPERTS });
  assert.deepStrictEqual(calls.find((x) => x[0] === 'addLabels')[1].labels, ['correction-accepted']);
});

test('reject needs a reason, then closes the issue', async () => {
  const issue = { number: 3, body: BODY, labels: [{ name: 'correction' }, { name: 'lang:es' }] };
  let { github, calls } = fakeGithub();
  await c.onComment({ github, context: context(issue, { body: '/reject', user: { login: 'Maria-R' } }), experts: EXPERTS });
  assert.ok(!calls.some((x) => x[0] === 'update'));
  ({ github, calls } = fakeGithub());
  await c.onComment({ github, context: context(issue, { body: '/reject "caja" is right in Spain', user: { login: 'Maria-R' } }), experts: EXPERTS });
  assert.deepStrictEqual(calls.find((x) => x[0] === 'update')[1].state, 'closed');
  assert.match(calls.filter((x) => x[0] === 'createComment').pop()[1].body, /> "caja" is right in Spain/);
});

test('comments on pull requests and ordinary comments are ignored', async () => {
  const { github, calls } = fakeGithub();
  await c.onComment({ github, context: context({ number: 3, pull_request: {}, labels: [{ name: 'correction' }] }, { body: '/accept', user: { login: 'Maria-R' } }), experts: EXPERTS });
  await c.onComment({ github, context: context({ number: 3, labels: [{ name: 'correction' }] }, { body: 'Thanks!', user: { login: 'Maria-R' } }), experts: EXPERTS });
  assert.strictEqual(calls.length, 0);
});
