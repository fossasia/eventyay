import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  isTrustedReadyForReview,
  prMatchesWorkflowRun,
  readArtifactPrNumber,
  resolveWorkflowRunPr,
} from './workflow-run-pr.mjs';

function makeContext({ run }) {
  return {
    eventName: 'workflow_run',
    repo: { owner: 'fossasia', repo: 'eventyay' },
    payload: { workflow_run: run },
  };
}

function makeFakeGithub({ jobs = [{ conclusion: 'success' }], prs = {}, listed = [], commitPrs = [] } = {}) {
  return {
    rest: {
      actions: {
        listJobsForWorkflowRun: async () => ({ data: { jobs } }),
      },
      pulls: {
        get: async ({ pull_number }) => {
          const pr = prs[pull_number];
          if (!pr) {
            const err = new Error('Not Found');
            err.status = 404;
            throw err;
          }
          return { data: pr };
        },
        list: async () => listed,
      },
      repos: {
        listPullRequestsAssociatedWithCommit: async () => ({ data: commitPrs }),
      },
    },
    paginate: async (fn, args) => fn(args),
  };
}

test('readArtifactPrNumber accepts strictly positive safe integers only', () => {
  const dir = mkdtempSync(join(tmpdir(), 'wf-pr-'));
  try {
    const file = join(dir, 'NR');
    assert.equal(readArtifactPrNumber(file), null);

    for (const bad of ['0', '-5', '1.5', '9007199254740992', 'abc', '12\nextra', '']) {
      writeFileSync(file, bad);
      assert.equal(readArtifactPrNumber(file), null, `expected null for ${JSON.stringify(bad)}`);
    }

    writeFileSync(file, '42\n');
    assert.equal(readArtifactPrNumber(file), 42);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('prMatchesWorkflowRun rejects branch-only matches when SHA or fork repo differs', () => {
  const run = {
    head_sha: 'aaaa1111',
    head_branch: 'fix',
    repository: { id: 1 },
    head_repository: { id: 200 },
    pull_requests: [],
  };

  assert.equal(
    prMatchesWorkflowRun({ number: 42, head: { sha: 'bbbb2222', ref: 'fix', repo: { id: 200 } } }, run),
    false,
  );
  assert.equal(
    prMatchesWorkflowRun({ number: 42, head: { sha: 'aaaa1111', ref: 'fix', repo: { id: 999 } } }, run),
    false,
  );
  assert.equal(
    prMatchesWorkflowRun({ number: 42, head: { sha: 'aaaa1111', ref: 'other', repo: { id: 200 } } }, run),
    false,
  );
  assert.equal(
    prMatchesWorkflowRun({ number: 42, head: { sha: 'aaaa1111', ref: 'fix', repo: { id: 200 } } }, run),
    true,
  );
});

test('resolveWorkflowRunPr returns skipped when trigger jobs were all skipped', async () => {
  const github = makeFakeGithub({
    jobs: [{ conclusion: 'skipped' }],
    prs: { 10: { number: 10, head: { sha: 'abc', ref: 'main', repo: { id: 1 } } } },
  });
  const res = await resolveWorkflowRunPr({
    github,
    context: makeContext({
      run: {
        id: 500,
        conclusion: 'success',
        head_sha: 'abc',
        head_branch: 'main',
        repository: { id: 1 },
        head_repository: { id: 1 },
        pull_requests: [{ number: 10, base: { repo: { id: 1 } } }],
      },
    }),
    prFile: '/nonexistent/NR',
  });
  assert.equal(res.status, 'skipped');
  assert.equal(res.pr, null);
});

test('resolveWorkflowRunPr rejects spoofed artifact PR sharing a branch name and falls back to real PR', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wf-pr-'));
  try {
    const file = join(dir, 'NR');
    writeFileSync(file, '42\n');

    const victimPr = { number: 42, head: { sha: 'victimsha', ref: 'fix', repo: { id: 300 } } };
    const attackerPr = { number: 99, head: { sha: 'attackersha', ref: 'fix', repo: { id: 200 } } };
    const warnings = [];
    const github = makeFakeGithub({
      prs: { 42: victimPr, 99: attackerPr },
      listed: [attackerPr],
    });
    const res = await resolveWorkflowRunPr({
      github,
      context: makeContext({
        run: {
          id: 501,
          conclusion: 'success',
          head_sha: 'attackersha',
          head_branch: 'fix',
          repository: { id: 1 },
          head_repository: { id: 200, owner: { login: 'attacker' } },
          pull_requests: [],
        },
      }),
      core: { warning: (m) => warnings.push(m), info: () => {} },
      prFile: file,
    });

    assert.equal(res.status, 'resolved');
    assert.equal(res.pr.number, 99);
    assert.equal(res.source, 'pulls.list');
    assert.equal(warnings.length, 1);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('resolveWorkflowRunPr keeps unique trusted PR association when head advances', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wf-pr-'));
  try {
    const file = join(dir, 'NR');
    writeFileSync(file, '55\n');

    const advancedSameRepoPr = {
      number: 55,
      state: 'open',
      head: { sha: 'newer-sha', ref: 'feat', repo: { id: 1 } },
    };
    const sameRepoGithub = makeFakeGithub({ prs: { 55: advancedSameRepoPr } });
    const sameRepoRes = await resolveWorkflowRunPr({
      github: sameRepoGithub,
      context: makeContext({
        run: {
          id: 505,
          conclusion: 'success',
          head_sha: 'initial-sha',
          head_branch: 'feat',
          repository: { id: 1 },
          head_repository: { id: 1 },
          pull_requests: [{ number: 55, base: { repo: { id: 1 } }, head: { sha: 'initial-sha', ref: 'feat' } }],
        },
      }),
      core: { warning: () => {}, info: () => {} },
      prFile: file,
    });
    assert.equal(sameRepoRes.status, 'resolved');
    assert.equal(sameRepoRes.pr.number, 55);
    assert.equal(sameRepoRes.source, 'workflow_run.pull_requests');

    const advancedForkPr = {
      number: 56,
      state: 'open',
      head: { sha: 'newer-fork-sha', ref: 'feat', repo: { id: 200 } },
    };
    writeFileSync(file, '56\n');
    const forkGithub = makeFakeGithub({
      prs: { 56: advancedForkPr },
      listed: [advancedForkPr],
    });
    const forkRes = await resolveWorkflowRunPr({
      github: forkGithub,
      context: makeContext({
        run: {
          id: 506,
          conclusion: 'success',
          head_sha: 'initial-fork-sha',
          head_branch: 'feat',
          repository: { id: 1 },
          head_repository: { id: 200, owner: { login: 'contributor' } },
          pull_requests: [],
        },
      }),
      core: { warning: () => {}, info: () => {} },
      prFile: file,
    });
    assert.equal(forkRes.status, 'resolved');
    assert.equal(forkRes.pr.number, 56);
    assert.equal(forkRes.source, 'pulls.list');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('resolveWorkflowRunPr refuses ambiguous fallback when multiple PRs share the same head', async () => {
  const prMain = { number: 11, base: { ref: 'main' }, head: { sha: 'sharedsha', ref: 'fix', repo: { id: 200 } } };
  const prDev = { number: 12, base: { ref: 'dev' }, head: { sha: 'sharedsha', ref: 'fix', repo: { id: 200 } } };
  const warnings = [];
  const github = makeFakeGithub({
    prs: { 11: prMain, 12: prDev },
    listed: [prDev, prMain],
  });
  const res = await resolveWorkflowRunPr({
    github,
    context: makeContext({
      run: {
        id: 504,
        conclusion: 'failure',
        head_sha: 'sharedsha',
        head_branch: 'fix',
        repository: { id: 1 },
        head_repository: { id: 200, owner: { login: 'forkuser' } },
        pull_requests: [],
      },
    }),
    core: { warning: (m) => warnings.push(m), info: () => {} },
    prFile: '/nonexistent/NR',
  });
  assert.equal(res.status, 'ambiguous');
  assert.equal(res.pr, null);
  assert.equal(warnings.length, 1);
});

test('resolveWorkflowRunPr recovers missing artifact via commit lookup for fork PRs', async () => {
  const forkPr = { number: 77, merged: true, head: { sha: 'mergedsha', ref: 'patch-1', repo: { id: 400 } } };
  const github = makeFakeGithub({
    prs: { 77: forkPr },
    commitPrs: [forkPr],
  });
  const res = await resolveWorkflowRunPr({
    github,
    context: makeContext({
      run: {
        id: 502,
        conclusion: 'failure',
        head_sha: 'mergedsha',
        head_branch: 'patch-1',
        repository: { id: 1 },
        head_repository: { id: 1 },
        pull_requests: [],
      },
    }),
    prFile: '/nonexistent/NR',
  });
  assert.equal(res.status, 'resolved');
  assert.equal(res.pr.number, 77);
  assert.equal(res.source, 'commit_prs');
});

test('resolveWorkflowRunPr returns unresolved when no matching PR exists', async () => {
  const github = makeFakeGithub({ prs: {}, listed: [], commitPrs: [] });
  const res = await resolveWorkflowRunPr({
    github,
    context: makeContext({
      run: {
        id: 503,
        conclusion: 'failure',
        head_sha: 'missing',
        head_branch: 'fix',
        repository: { id: 1 },
        head_repository: { id: 200, owner: { login: 'someone' } },
        pull_requests: [],
      },
    }),
    prFile: '/nonexistent/NR',
  });
  assert.equal(res.status, 'unresolved');
  assert.equal(res.pr, null);
});

test('isTrustedReadyForReview matches per-run transitions without misclassifying quick drafts or reopenings', () => {
  const basePr = {
    draft: false,
    created_at: '2026-12-03T10:00:00Z',
    labels: [{ name: 'new-contributor' }],
  };

  // 1. Opened as draft at 12:00:00 (run at 12:00:02) and marked ready shortly after at 12:00:05:
  //    the opened run (12:00:02) MUST NOT be exempted.
  assert.equal(
    isTrustedReadyForReview({
      events: [{ event: 'ready_for_review', created_at: '2026-12-03T12:00:05Z' }],
      pr: { ...basePr, created_at: '2026-12-03T12:00:00Z' },
      run: { created_at: '2026-12-03T12:00:02Z' },
    }),
    false,
  );
  //    and the ready_for_review run (12:00:07) IS exempted.
  assert.equal(
    isTrustedReadyForReview({
      events: [{ event: 'ready_for_review', created_at: '2026-12-03T12:00:05Z' }],
      pr: { ...basePr, created_at: '2026-12-03T12:00:00Z' },
      run: { created_at: '2026-12-03T12:00:07Z' },
    }),
    true,
  );

  // 2. First ready_for_review at 12:00:00 (run at 12:00:05) still exempts even when handler
  //    sees a later convert_to_draft (12:01:00) and second ready_for_review (12:03:00).
  assert.equal(
    isTrustedReadyForReview({
      events: [
        { event: 'ready_for_review', created_at: '2026-12-03T12:00:00Z' },
        { event: 'convert_to_draft', created_at: '2026-12-03T12:01:00Z' },
        { event: 'ready_for_review', created_at: '2026-12-03T12:03:00Z' },
      ],
      pr: basePr,
      run: { created_at: '2026-12-03T12:00:05Z' },
    }),
    true,
  );

  // 3. Failed earlier opened run left PR without new-contributor label; genuine ready_for_review still exempts.
  assert.equal(
    isTrustedReadyForReview({
      events: [{ event: 'ready_for_review', created_at: '2026-12-03T12:00:30Z' }],
      pr: { ...basePr, labels: [] },
      run: { created_at: '2026-12-03T12:01:00Z' },
    }),
    true,
  );

  // 4. Reopened at 12:00:00 after ready_for_review at 11:59:00 is NOT exempted (and without reopen it passes).
  assert.equal(
    isTrustedReadyForReview({
      events: [{ event: 'ready_for_review', created_at: '2026-12-03T11:59:00Z' }],
      pr: basePr,
      run: { created_at: '2026-12-03T12:00:05Z' },
    }),
    true,
  );
  assert.equal(
    isTrustedReadyForReview({
      events: [
        { event: 'ready_for_review', created_at: '2026-12-03T11:59:00Z' },
        { event: 'reopened', created_at: '2026-12-03T12:00:00Z' },
      ],
      pr: basePr,
      run: { created_at: '2026-12-03T12:00:05Z' },
    }),
    false,
  );
});
