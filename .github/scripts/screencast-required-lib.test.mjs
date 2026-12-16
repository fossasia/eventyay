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

test('non-bot comment quoting request phrase does not suppress bot notice', () => {
  const events = [
    { event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-12-03T12:00:00Z' },
  ];
  const comments = [
    {
      user: { login: 'reviewer', type: 'User' },
      created_at: '2026-12-03T12:00:05Z',
      body: '> please add a **short screencast video**\nplease check this!',
    },
  ];
  assert.equal(hasRequestCommentForCurrentLabelCycle({ events, comments }), false);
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

test('enforce reconciles recent openings and older ready_for_review drafts while skipping drafts and failed-label duplicates', async () => {
  const now = new Date('2026-12-03T15:00:00Z').getTime();
  const missedPr = {
    number: 20,
    state: 'open',
    draft: false,
    created_at: '2026-12-03T14:00:00Z',
    updated_at: '2026-12-03T14:00:00Z',
    body: 'opened with conflict',
    user: { login: 'alice', type: 'User' },
    labels: [],
  };
  const bypassedPr = {
    number: 21,
    state: 'open',
    draft: false,
    created_at: '2026-12-03T14:00:00Z',
    updated_at: '2026-12-03T14:00:00Z',
    body: 'maintainer bypassed',
    user: { login: 'bob', type: 'User' },
    labels: [],
  };
  const olderDraftReadyPr = {
    number: 22,
    state: 'open',
    draft: false,
    created_at: '2026-11-25T10:00:00Z',
    updated_at: '2026-12-03T14:30:00Z',
    body: 'week-old draft marked ready with conflict',
    user: { login: 'carol', type: 'User' },
    labels: [],
  };
  const retryLabelPr = {
    number: 23,
    state: 'open',
    draft: false,
    created_at: '2026-12-03T14:10:00Z',
    updated_at: '2026-12-03T14:10:00Z',
    body: 'addLabels failed earlier',
    user: { login: 'dave', type: 'User' },
    labels: [],
  };
  const labelledDraftPr = {
    number: 24,
    state: 'open',
    draft: true,
    created_at: '2026-11-20T10:00:00Z',
    updated_at: '2026-12-03T14:00:00Z',
    body: 'converted back to draft',
    user: { login: 'erin', type: 'User' },
    labels: [{ name: 'needs-screencast' }],
  };

  const prsByNum = {
    20: missedPr,
    21: bypassedPr,
    22: olderDraftReadyPr,
    23: retryLabelPr,
    24: labelledDraftPr,
  };

  const github = {
    createdComments: [],
    addedLabels: [],
    closedPrs: [],
    rest: {
      pulls: {
        list: async () => [missedPr, bypassedPr, olderDraftReadyPr, retryLabelPr, labelledDraftPr],
        get: async ({ pull_number }) => ({ data: prsByNum[pull_number] }),
        update: async ({ pull_number, state }) => {
          github.closedPrs.push({ pull_number, state });
        },
      },
      issues: {
        listComments: async ({ issue_number }) =>
          issue_number === 23
            ? [
                {
                  user: { login: 'github-actions[bot]', type: 'Bot' },
                  created_at: '2026-12-03T14:11:00Z',
                  body: 'Before we can review this PR, please add a **short screencast video** showing the change working.',
                },
              ]
            : [],
        listEventsForTimeline: async ({ issue_number }) => {
          if (issue_number === 21 || issue_number === 24) {
            return [{ event: 'labeled', label: { name: 'needs-screencast' }, created_at: '2026-11-21T14:01:00Z' }];
          }
          if (issue_number === 22) {
            return [{ event: 'ready_for_review', created_at: '2026-12-03T14:30:00Z' }];
          }
          return [];
        },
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

  // 20 and 22 get comment + label; 23 gets only the missing label (no duplicate comment); 21 bypassed; 24 draft skipped.
  assert.deepEqual(
    github.createdComments.map((c) => c.issue_number),
    [20, 22],
  );
  assert.deepEqual(github.addedLabels, [
    { issue_number: 20, labels: ['needs-screencast'] },
    { issue_number: 22, labels: ['needs-screencast'] },
    { issue_number: 23, labels: ['needs-screencast'] },
  ]);
  assert.equal(github.closedPrs.length, 0);
});
