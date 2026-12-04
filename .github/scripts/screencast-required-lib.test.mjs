import test from 'node:test';
import assert from 'node:assert/strict';
import {
  hasRequestCommentForCurrentLabelCycle,
  isEligibleForInitialScreencastRequest,
  runScreencastEnforce,
  runScreencastSync,
} from './screencast-required-lib.mjs';

function makeContext({ run } = {}) {
  return {
    repo: { owner: 'fossasia', repo: 'eventyay' },
    payload: { workflow_run: run },
  };
}

function makeFakeGithub({ pr, events = [], comments = [], openPrs = [] } = {}) {
  const createdComments = [];
  const addedLabels = [];
  const removedLabels = [];
  const closedPrs = [];

  return {
    createdComments,
    addedLabels,
    removedLabels,
    closedPrs,
    rest: {
      pulls: {
        get: async () => ({ data: pr }),
        list: async () => openPrs,
        update: async ({ pull_number, state }) => {
          closedPrs.push({ pull_number, state });
        },
      },
      issues: {
        listComments: async () => comments,
        listEventsForTimeline: async () => events,
        createComment: async ({ issue_number, body }) => {
          createdComments.push({ issue_number, body });
        },
        addLabels: async ({ issue_number, labels }) => {
          addedLabels.push({ issue_number, labels });
        },
        removeLabel: async ({ issue_number, name }) => {
          removedLabels.push({ issue_number, name });
        },
      },
    },
    paginate: async (fn, args) => fn(args),
  };
}

const silentCore = { info: () => {}, warning: () => {}, setFailed: () => {} };

test('relabel after an earlier request posts a new request even within 60 seconds', async () => {
  const events = [
    { event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T12:00:01Z' },
    { event: 'unlabeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T12:00:10Z' },
    { event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T12:00:30Z' },
  ];
  const comments = [
    {
      user: { login: 'github-actions[bot]', type: 'Bot' },
      created_at: '2026-12-03T12:00:00Z',
      body: 'Before we can review this PR, please add a **short screencast video** showing the change working.',
    },
  ];
  assert.equal(hasRequestCommentForCurrentLabelCycle({ events, comments }), false);

  const pr = {
    number: 10,
    state: 'open',
    draft: false,
    body: 'no video',
    user: { login: 'alice', type: 'User' },
    labels: [{ name: 'needs-screencast' }],
  };
  const github = makeFakeGithub({ pr, events, comments });
  await runScreencastSync({
    github,
    context: makeContext({ run: { created_at: '2026-12-03T12:00:35Z' } }),
    core: silentCore,
    currentPr: pr,
    isPrEvent: true,
  });

  assert.equal(github.createdComments.length, 1);
  assert.match(github.createdComments[0].body, /short screencast video/);
});

test('existing request for the current label cycle suppresses a duplicate', async () => {
  const events = [
    { event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T12:00:02Z' },
  ];
  const comments = [
    {
      user: { login: 'github-actions[bot]', type: 'Bot' },
      created_at: '2026-12-03T12:00:00Z',
      body: 'Before we can review this PR, please add a **short screencast video** showing the change working.',
    },
  ];
  assert.equal(hasRequestCommentForCurrentLabelCycle({ events, comments }), true);

  const pr = {
    number: 11,
    state: 'open',
    draft: false,
    body: 'no video',
    user: { login: 'alice', type: 'User' },
    labels: [{ name: 'needs-screencast' }],
  };
  const github = makeFakeGithub({ pr, events, comments });
  await runScreencastSync({
    github,
    context: makeContext({ run: { created_at: '2026-12-03T12:00:10Z' } }),
    core: silentCore,
    currentPr: pr,
    isPrEvent: true,
  });

  assert.equal(github.createdComments.length, 0);
});

test('unrelated label event on an older PR does not add needs-screencast or start countdown', async () => {
  const pr = {
    number: 12,
    state: 'open',
    draft: false,
    created_at: '2026-12-01T10:00:00Z',
    body: 'docs update',
    user: { login: 'alice', type: 'User' },
    labels: [{ name: 'documentation' }],
  };
  const run = { created_at: '2026-12-03T12:00:00Z' };
  const events = [{ event: 'labeled', label: { name: 'documentation' }, created_at: '2026-12-03T11:59:50Z' }];

  assert.equal(isEligibleForInitialScreencastRequest({ events, pr, run }), false);

  const github = makeFakeGithub({ pr, events, comments: [] });
  await runScreencastSync({
    github,
    context: makeContext({ run }),
    core: silentCore,
    currentPr: pr,
    isPrEvent: true,
  });

  assert.equal(github.createdComments.length, 0);
  assert.equal(github.addedLabels.length, 0);
});

test('genuine opened PR without video gets screencast request and label', async () => {
  const pr = {
    number: 13,
    state: 'open',
    draft: false,
    created_at: '2026-12-03T12:00:00Z',
    body: 'ui change',
    user: { login: 'alice', type: 'User' },
    labels: [],
  };
  const run = { created_at: '2026-12-03T12:00:15Z' };

  const github = makeFakeGithub({ pr, events: [], comments: [] });
  await runScreencastSync({
    github,
    context: makeContext({ run }),
    core: silentCore,
    currentPr: pr,
    isPrEvent: true,
  });

  assert.equal(github.createdComments.length, 1);
  assert.deepEqual(github.addedLabels, [{ issue_number: 13, labels: ['needs-screencast'] }]);
});

test('enforce reconciles recently opened PRs that missed opening trigger while respecting prior bypasses', async () => {
  const now = new Date('2026-12-03T15:00:00Z').getTime();
  const missedPr = {
    number: 20,
    draft: false,
    created_at: '2026-12-03T14:00:00Z',
    body: 'opened with conflict',
    user: { login: 'alice', type: 'User' },
    labels: [],
  };
  const bypassedPr = {
    number: 21,
    draft: false,
    created_at: '2026-12-03T14:00:00Z',
    body: 'maintainer bypassed',
    user: { login: 'bob', type: 'User' },
    labels: [],
  };

  const github = {
    createdComments: [],
    addedLabels: [],
    rest: {
      pulls: { list: async () => [missedPr, bypassedPr], get: async () => ({ data: missedPr }) },
      issues: {
        listComments: async () => [],
        listEventsForTimeline: async ({ issue_number }) =>
          issue_number === 21
            ? [{ event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T14:01:00Z' }]
            : [],
        createComment: async ({ issue_number, body }) => {
          github.createdComments.push({ issue_number, body });
        },
        addLabels: async ({ issue_number, labels }) => {
          github.addedLabels.push({ issue_number, labels });
        },
      },
    },
    paginate: async (fn, args) => fn(args),
  };

  await runScreencastEnforce({
    github,
    context: makeContext({}),
    core: silentCore,
    now,
  });

  assert.equal(github.createdComments.length, 1);
  assert.equal(github.createdComments[0].issue_number, 20);
  assert.deepEqual(github.addedLabels, [{ issue_number: 20, labels: ['needs-screencast'] }]);
});
