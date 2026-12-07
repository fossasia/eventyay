import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseClosingReferences, runVerifiedIssueGuard } from './verified-issue-guard-lib.mjs';

const repo = { owner: 'fossasia', repo: 'eventyay' };

function fakeGithub({ issues = {}, development = [], current } = {}) {
  const calls = { comments: [], closed: [] };
  const github = {
    graphql: async () => ({
      repository: {
        pullRequest: {
          closingIssuesReferences: {
            nodes: development.map((number) => ({
              number,
              repository: { nameWithOwner: 'fossasia/eventyay' },
            })),
          },
        },
      },
    }),
    rest: {
      issues: {
        get: async ({ issue_number }) => {
          const issue = issues[issue_number];
          if (!issue) throw Object.assign(new Error('Not Found'), { status: 404 });
          return { data: { ...issue, labels: issue.labels.map((name) => ({ name })) } };
        },
        createComment: async ({ body }) => calls.comments.push(body),
      },
      pulls: {
        get: async () => ({ data: current }),
        update: async ({ pull_number }) => calls.closed.push(pull_number),
      },
    },
  };
  return { github, calls };
}

async function run({ pr: overrides = {}, editedBody, ...data }) {
  const pr = {
    number: 10,
    state: 'open',
    body: '',
    author_association: 'CONTRIBUTOR',
    user: { login: 'someone', type: 'User' },
    ...overrides,
  };
  const current = { ...pr, body: editedBody ?? pr.body };
  const { github, calls } = fakeGithub({ ...data, current });
  await runVerifiedIssueGuard({ github, context: { repo }, core: { info: () => {} }, pr });
  return calls;
}

test('parses closing keywords in every reference form', () => {
  const body = [
    'Fixes #1, closes: #2 and RESOLVED fossasia/eventyay#3',
    'fix https://github.com/fossasia/eventyay/issues/4',
  ].join('\n');
  assert.deepEqual(parseClosingReferences(body, repo), [1, 2, 3, 4]);
});

test('ignores mentions, other repositories, comments and code', () => {
  const body = [
    'See #1. Prefixes #2. Fixes fossasia/eventyay-stripe#3',
    '<!-- Fixes #4 -->',
    '`Closes #5`',
    '```\nFixes #6\n```',
  ].join('\n');
  assert.deepEqual(parseClosingReferences(body, repo), []);
});

test('ignores indented code blocks but not indented list text', () => {
  assert.deepEqual(parseClosingReferences('    Fixes #1\r\n\r\n\tFixes #2\r\n', repo), []);
  assert.deepEqual(parseClosingReferences('- item\n    Fixes #3', repo), [3]);
});

test('leaves a PR open when its description changed during the check', async () => {
  const calls = await run({ pr: { body: 'Fixes #1' }, editedBody: 'Fixes #2', issues: { 1: { labels: [] } } });
  assert.deepEqual(calls.closed, []);
  assert.deepEqual(calls.comments, []);
});

test('leaves a PR without a linked issue open', async () => {
  const calls = await run({ pr: { body: 'Related to #1' }, issues: { 1: { labels: ['not verified'] } } });
  assert.deepEqual(calls.closed, []);
});

test('leaves a PR linked to a verified issue open', async () => {
  const calls = await run({ pr: { body: 'Fixes #1' }, issues: { 1: { labels: ['verified'] } } });
  assert.deepEqual(calls.closed, []);
});

for (const labels of [['not verified'], []]) {
  test(`closes a PR whose linked issue has labels [${labels}]`, async () => {
    const calls = await run({ pr: { body: 'Fixes #1' }, issues: { 1: { labels } } });
    assert.deepEqual(calls.closed, [10]);
    assert.match(calls.comments[0], /linked to #1,/);
  });
}

test('closes when only the Development link points at an unverified issue', async () => {
  const calls = await run({
    development: [2],
    pr: { body: 'Fixes #1' },
    issues: { 1: { labels: ['verified'] }, 2: { labels: ['not verified'] } },
  });
  assert.deepEqual(calls.closed, [10]);
  assert.match(calls.comments[0], /linked to #2,/);
});

test('ignores references to pull requests and missing issues', async () => {
  const calls = await run({ pr: { body: 'Fixes #1, fixes #2' }, issues: { 1: { labels: [], pull_request: {} } } });
  assert.deepEqual(calls.closed, []);
});

for (const pr of [
  { author_association: 'MEMBER' },
  { user: { login: 'dependabot[bot]', type: 'Bot' } },
  { state: 'closed' },
]) {
  test(`skips ${JSON.stringify(pr)}`, async () => {
    const calls = await run({ pr: { body: 'Fixes #1', ...pr }, issues: { 1: { labels: [] } } });
    assert.deepEqual(calls.closed, []);
  });
}
