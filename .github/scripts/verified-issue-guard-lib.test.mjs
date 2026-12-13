import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  parseClosingReferences,
  runVerifiedIssueGuard,
  runVerifiedIssueSweep,
} from './verified-issue-guard-lib.mjs';

const repo = { owner: 'fossasia', repo: 'eventyay' };

function fakeGithub({
  issues = {},
  development = [],
  developmentPages,
  current,
  onPullGet,
  onCreateComment,
  permission = 'read',
  roleName = permission,
} = {}) {
  const calls = { comments: [], closed: [], updates: [] };
  const pages = developmentPages ?? [development];
  const github = {
    graphql: async (_query, { after } = {}) => {
      const pageIndex = after == null ? 0 : Number(after);
      const nodes = (pages[pageIndex] ?? []).map((number) => ({
        number,
        repository: { nameWithOwner: 'fossasia/eventyay' },
      }));
      const hasNextPage = pageIndex + 1 < pages.length;
      return {
        repository: {
          pullRequest: {
            closingIssuesReferences: {
              pageInfo: { hasNextPage, endCursor: hasNextPage ? String(pageIndex + 1) : null },
              nodes,
            },
          },
        },
      };
    },
    rest: {
      issues: {
        get: async ({ issue_number }) => {
          const entry = typeof issues === 'function' ? issues(issue_number) : issues[issue_number];
          if (!entry) throw Object.assign(new Error('Not Found'), { status: 404 });
          return { data: { ...entry, labels: entry.labels.map((name) => ({ name })) } };
        },
        createComment: async ({ body }) => {
          calls.comments.push(body);
          onCreateComment?.(body);
        },
      },
      repos: {
        getCollaboratorPermissionLevel: async () => ({ data: { permission, role_name: roleName } }),
      },
      pulls: {
        get: async () => ({ data: onPullGet ? onPullGet() : current }),
        update: async ({ pull_number, state }) => {
          calls.updates.push({ pull_number, state });
          if (state === 'closed') calls.closed.push(pull_number);
        },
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

test('ignores multi-backtick, multiline code spans and longer fences', () => {
  const body = [
    'Example: ``Fixes #100``',
    '```Fixes #101```',
    '`Fixes\n#102`',
    '``Fixes\n#103``',
    '````\n```\nFixes #104\n```\n````',
    '~~~~\n~~~\nFixes #105\n~~~\n~~~~',
  ].join('\n');
  assert.deepEqual(parseClosingReferences(body, repo), []);
});

test('preserves prose after comment-like text inside code while ignoring real HTML comments', () => {
  assert.deepEqual(parseClosingReferences('`<!--`\n\nFixes #1\n<!-- Fixes #2 -->', repo), [1]);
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

test('leaves a PR open when the only Development link is detached during validation', async () => {
  let graphqlCalls = 0;
  const pr = {
    number: 10,
    state: 'open',
    body: '',
    author_association: 'CONTRIBUTOR',
    user: { login: 'someone', type: 'User' },
  };
  const { github, calls } = fakeGithub({
    issues: { 2: { labels: ['not verified'] } },
    current: pr,
  });
  const baseGraphql = github.graphql;
  github.graphql = async (...args) => {
    graphqlCalls += 1;
    return graphqlCalls === 1
      ? {
          repository: {
            pullRequest: {
              closingIssuesReferences: {
                pageInfo: { hasNextPage: false, endCursor: null },
                nodes: [{ number: 2, repository: { nameWithOwner: 'fossasia/eventyay' } }],
              },
            },
          },
        }
      : baseGraphql(...args);
  };
  await runVerifiedIssueGuard({ github, context: { repo }, core: { info: () => {} }, pr });
  assert.deepEqual(calls.closed, []);
  assert.deepEqual(calls.comments, []);
});

test('leaves a PR open when its linked issue is verified during PR refresh', async () => {
  let issueGets = 0;
  const calls = await run({
    pr: { body: 'Fixes #1' },
    issues: () => {
      issueGets += 1;
      return { labels: issueGets === 1 ? ['not verified'] : ['verified'] };
    },
  });
  assert.deepEqual(calls.closed, []);
  assert.deepEqual(calls.comments, []);
});

test('leaves a PR open when its description changes while posting the comment', async () => {
  const pr = {
    number: 10,
    state: 'open',
    body: 'Fixes #1',
    author_association: 'CONTRIBUTOR',
    user: { login: 'someone', type: 'User' },
  };
  let pullState = { ...pr };
  const calls = await run({
    pr,
    issues: { 1: { labels: ['not verified'] } },
    onPullGet: () => pullState,
    onCreateComment: () => {
      pullState = { ...pr, body: 'Fixes #2' };
    },
  });
  assert.equal(calls.comments.length, 1);
  assert.deepEqual(calls.closed, []);
});

test('paginates Development references beyond the first page', async () => {
  const calls = await run({
    developmentPages: [[1], [2]],
    issues: { 1: { labels: ['verified'] }, 2: { labels: ['not verified'] } },
  });
  assert.deepEqual(calls.closed, [10]);
  assert.deepEqual(calls.updates, [{ pull_number: 10, state: 'closed' }]);
  assert.match(calls.comments[0], /linked to #2,/);
});

test('closes a PR without a linked issue', async () => {
  const calls = await run({ pr: { body: 'Related to #1' }, issues: { 1: { labels: ['not verified'] } } });
  assert.deepEqual(calls.closed, [10]);
  assert.equal(
    calls.comments[0],
    ['Hi @someone, thanks for your contribution!', '', 'This pull request is not linked to an issue, so we are closing it for now.'].join('\n'),
  );
});

test('leaves an unlinked PR open when its description changes before close', async () => {
  const pr = {
    number: 10,
    state: 'open',
    body: '',
    author_association: 'CONTRIBUTOR',
    user: { login: 'someone', type: 'User' },
  };
  let pullGets = 0;
  const calls = await run({
    pr,
    issues: { 1: { labels: ['verified'] } },
    onPullGet: () => {
      pullGets += 1;
      return pullGets === 1 ? pr : { ...pr, body: 'Fixes #1' };
    },
  });
  assert.match(calls.comments[0], /not linked to an issue/);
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
    assert.deepEqual(calls.updates, [{ pull_number: 10, state: 'closed' }]);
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
  assert.deepEqual(calls.updates, [{ pull_number: 10, state: 'closed' }]);
  assert.match(calls.comments[0], /linked to #2,/);
});

test('closes a PR that only references a pull request or a missing issue', async () => {
  const calls = await run({ pr: { body: 'Fixes #1, fixes #2' }, issues: { 1: { labels: [], pull_request: {} } } });
  assert.deepEqual(calls.closed, [10]);
});

  for (const roleName of ['admin', 'maintain', 'write']) {
    test(`leaves a PR open when the author has ${roleName} access`, async () => {
      const calls = await run({
        pr: { body: '' },
        permission: roleName === 'maintain' ? 'write' : roleName,
        roleName,
      });
      assert.deepEqual(calls.closed, []);
      assert.deepEqual(calls.comments, []);
    });
  }

  test('closes a PR by a MEMBER when linked to an unverified issue', async () => {
    const calls = await run({
      pr: { body: 'Fixes #1', author_association: 'MEMBER' },
      issues: { 1: { labels: ['not verified'] } },
    });
    assert.deepEqual(calls.closed, [10]);
    assert.deepEqual(calls.updates, [{ pull_number: 10, state: 'closed' }]);
  });

  for (const pr of [
    { user: { login: 'dependabot[bot]', type: 'Bot' } },
    { state: 'closed' },
  ]) {
    test(`skips ${JSON.stringify(pr)}`, async () => {
      const calls = await run({ pr: { body: 'Fixes #1', ...pr }, issues: { 1: { labels: [] } } });
      assert.deepEqual(calls.closed, []);
    });
  }

  test('dryRun logs without commenting or closing', async () => {
    const pr = {
      number: 10,
      state: 'open',
      body: 'Fixes #1',
      author_association: 'CONTRIBUTOR',
      user: { login: 'someone', type: 'User' },
    };
    const { github, calls } = fakeGithub({ issues: { 1: { labels: ['not verified'] } }, current: pr });
    const logs = [];
    const result = await runVerifiedIssueGuard({
      github,
      context: { repo },
      core: { info: (m) => logs.push(m) },
      pr,
      dryRun: true,
    });
    assert.deepEqual(result, { closed: false, wouldClose: true });
    assert.deepEqual(calls.comments, []);
    assert.deepEqual(calls.closed, []);
    assert.ok(logs.some((m) => m.includes('[dry-run] would comment and close')));
  });

  test('runVerifiedIssueSweep checks all open PRs and isolates failures', async () => {
    const prs = [
      { number: 1, state: 'open', body: 'Fixes #10', author_association: 'CONTRIBUTOR', user: { login: 'a', type: 'User' } },
      { number: 2, state: 'open', body: 'Fixes #11', author_association: 'CONTRIBUTOR', user: { login: 'b', type: 'User' } },
      { number: 3, state: 'open', body: 'Fixes #12', author_association: 'CONTRIBUTOR', user: { login: 'c', type: 'User' } },
    ];
    const { github, calls } = fakeGithub({
      issues: (n) => {
        if (n === 10) return { labels: ['verified'] };
        if (n === 11) throw Object.assign(new Error('boom'), { status: 500 });
        return { labels: ['not verified'] };
      },
      onPullGet: () => prs[2],
    });
    github.paginate = async () => prs;
    github.rest.pulls.list = () => {};

    const errors = [];
    const failed = [];
    await runVerifiedIssueSweep({
      github,
      context: { repo },
      core: { info: () => {}, error: (m) => errors.push(m), setFailed: (m) => failed.push(m) },
      dryRun: false,
    });
    assert.deepEqual(calls.closed, [3]);
    assert.equal(errors.length, 1);
    assert.equal(failed.length, 1);
  });
