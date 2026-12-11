import { existsSync, readFileSync } from 'node:fs';

/**
 * Parses a strictly positive safe integer PR number from an artifact file.
 * @param {string} [filePath='.pr/NR']
 * @returns {number|null}
 */
export function readArtifactPrNumber(filePath = '.pr/NR') {
  if (!filePath || !existsSync(filePath)) return null;
  let content;
  try {
    content = readFileSync(filePath, 'utf8').trim();
  } catch {
    return null;
  }
  if (!/^[1-9]\d*$/.test(content)) return null;
  const n = Number(content);
  return Number.isSafeInteger(n) && n >= 1 ? n : null;
}

/**
 * Returns true when `pr` matches `run`'s head branch and (when distinct) head
 * repository ID, optionally requiring an exact `head.sha` match.
 */
export function prMatchesWorkflowRun(pr, run, { requireExactSha = true } = {}) {
  if (!pr || !run || !run.head_sha) return false;
  if (requireExactSha && pr.head?.sha !== run.head_sha) return false;
  if (run.head_branch && pr.head?.ref !== run.head_branch) return false;

  const baseRepoId = run.repository?.id;
  const runHeadRepoId = run.head_repository?.id;
  const prHeadRepoId = pr.head?.repo?.id;
  if (runHeadRepoId != null && baseRepoId != null && runHeadRepoId !== baseRepoId && prHeadRepoId != null) {
    if (prHeadRepoId !== runHeadRepoId) return false;
  }

  if (Array.isArray(run.pull_requests) && run.pull_requests.length > 0) {
    const sameRepoPrs = run.pull_requests.filter(
      (p) => p?.number && (!p.base?.repo?.id || !baseRepoId || p.base.repo.id === baseRepoId),
    );
    if (sameRepoPrs.length > 0 && !sameRepoPrs.some((p) => p.number === pr.number)) {
      return false;
    }
  }

  return true;
}

/**
 * Returns true if the triggering workflow run was skipped/cancelled rather than
 * having at least one job actually execute.
 */
export async function triggerRunWasSkipped({ github, owner, repo, run }) {
  if (!run) return true;
  if (run.conclusion === 'skipped' || run.conclusion === 'cancelled') return true;
  if (!github?.rest?.actions?.listJobsForWorkflowRun || !run.id) return false;

  const { data } = await github.rest.actions.listJobsForWorkflowRun({
    owner,
    repo,
    run_id: run.id,
    per_page: 100,
  });
  const jobs = data?.jobs ?? [];
  return jobs.length > 0 && jobs.every((j) => j.conclusion === 'skipped');
}

/**
 * Resolves and verifies the PR for a `workflow_run` event using trusted GitHub
 * API metadata. An artifact PR number is used only as a hint that must pass a
 * strict SHA + branch + repository match; trusted GitHub associations
 * (`workflow_run.pull_requests`, unique fork `pulls.list`, or unique
 * `listPullRequestsAssociatedWithCommit`) still resolve the PR even when a
 * subsequent commit advances `pr.head.sha`. Ambiguous fallback matches are
 * rejected instead of guessing.
 *
 * @returns {Promise<{status: 'resolved'|'skipped'|'ambiguous'|'unresolved', pr: any|null, source?: string}>}
 */
export async function resolveWorkflowRunPr({ github, context, core, prFile = '.pr/NR' }) {
  const { owner, repo } = context.repo;
  const run = context.payload.workflow_run;

  if (await triggerRunWasSkipped({ github, owner, repo, run })) {
    core?.info?.('Trigger workflow run was skipped or cancelled; skipping.');
    return { status: 'skipped', pr: null };
  }

  const fetchFullPr = async (pullNumber) => {
    try {
      const { data } = await github.rest.pulls.get({ owner, repo, pull_number: pullNumber });
      return data;
    } catch (err) {
      if (err?.status === 404) return null;
      throw err;
    }
  };

  const resolveUnique = async (candidates, source, { requireExactSha = true } = {}) => {
    const uniqueNumbers = [...new Set(candidates.map((c) => c?.number).filter(Boolean))];
    const verified = [];
    for (const num of uniqueNumbers) {
      const full = await fetchFullPr(num);
      if (full && prMatchesWorkflowRun(full, run, { requireExactSha })) {
        verified.push(full);
      }
    }
    if (verified.length === 1) {
      return { status: 'resolved', pr: verified[0], source };
    }
    if (verified.length > 1) {
      core?.warning?.(
        `Multiple PRs (${verified.map((p) => `#${p.number}`).join(', ')}) match workflow_run head (${run?.head_branch} / ${run?.head_sha}); refusing ambiguous match.`,
      );
      return { status: 'ambiguous', pr: null };
    }
    return null;
  };

  const artifactPr = readArtifactPrNumber(prFile);
  if (artifactPr) {
    const candidate = await fetchFullPr(artifactPr);
    if (candidate && prMatchesWorkflowRun(candidate, run, { requireExactSha: true })) {
      return { status: 'resolved', pr: candidate, source: 'artifact' };
    }
    core?.warning?.(
      `Artifact PR #${artifactPr} does not strictly match workflow_run head (${run?.head_branch} / ${run?.head_sha}); falling back to trusted API lookup.`,
    );
  }

  // 1. Trusted GitHub association for same-repo PRs (works even if head SHA advanced).
  const baseRepoId = run?.repository?.id;
  const sameRepoCandidates = (run?.pull_requests ?? []).filter((p) => {
    if (!p?.number) return false;
    if (p.base?.repo?.id && baseRepoId && p.base.repo.id !== baseRepoId) return false;
    if (p.head?.sha && run?.head_sha && p.head.sha !== run.head_sha) return false;
    if (p.head?.ref && run?.head_branch && p.head.ref !== run.head_branch) return false;
    return true;
  });
  if (sameRepoCandidates.length > 0) {
    const res = await resolveUnique(sameRepoCandidates, 'workflow_run.pull_requests', {
      requireExactSha: false,
    });
    if (res) return res;
  }

  // 2. Trusted fork head lookup (`headOwner:headBranch` + distinct fork repo ID).
  const headOwner = run?.head_repository?.owner?.login;
  const distinctHeadRepo =
    run?.head_repository?.id != null &&
    baseRepoId != null &&
    run.head_repository.id !== baseRepoId;

  if (headOwner && run?.head_branch && github?.rest?.pulls?.list) {
    const listed = await github.paginate(github.rest.pulls.list, {
      owner,
      repo,
      state: 'all',
      head: `${headOwner}:${run.head_branch}`,
      per_page: 100,
    });
    const exactMatches = listed.filter((item) => prMatchesWorkflowRun(item, run, { requireExactSha: true }));
    if (exactMatches.length > 0) {
      const res = await resolveUnique(exactMatches, 'pulls.list', { requireExactSha: true });
      if (res) return res;
    }
    if (distinctHeadRepo) {
      const advancedMatches = listed.filter(
        (item) =>
          item.state === 'open' &&
          item.head?.repo?.id === run.head_repository.id &&
          prMatchesWorkflowRun(item, run, { requireExactSha: false }),
      );
      if (advancedMatches.length > 0) {
        const res = await resolveUnique(advancedMatches, 'pulls.list', { requireExactSha: false });
        if (res) return res;
      }
    }
  }

  // 3. Trusted commit-to-PR association (also supports advanced heads containing run.head_sha).
  if (run?.head_sha && github?.rest?.repos?.listPullRequestsAssociatedWithCommit) {
    const { data: associated } = await github.rest.repos.listPullRequestsAssociatedWithCommit({
      owner,
      repo,
      commit_sha: run.head_sha,
      per_page: 100,
    });
    const exactMatches = (associated ?? []).filter((item) =>
      prMatchesWorkflowRun(item, run, { requireExactSha: true }),
    );
    if (exactMatches.length > 0) {
      const res = await resolveUnique(exactMatches, 'commit_prs', { requireExactSha: true });
      if (res) return res;
    }
    const advancedMatches = (associated ?? []).filter(
      (item) =>
        item.state === 'open' &&
        (!distinctHeadRepo || item.head?.repo?.id === run.head_repository.id) &&
        prMatchesWorkflowRun(item, run, { requireExactSha: false }),
    );
    if (advancedMatches.length > 0) {
      const res = await resolveUnique(advancedMatches, 'commit_prs', { requireExactSha: false });
      if (res) return res;
    }
  }

  return { status: 'unresolved', pr: null };
}

/**
 * Determines from trusted GitHub timeline events whether a `new-contributor-guard`
 * `workflow_run` corresponds to a genuine `ready_for_review` transition rather
 * than an `opened`, `reopened`, or `convert_to_draft` event.
 *
 * Filters lifecycle events to those occurring at or before `run.created_at` so
 * neither a later `ready_for_review` (on an `opened` run) nor a second
 * `ready_for_review` (after a return-to-draft) misclassifies the run.
 */
export function isTrustedReadyForReview({
  events,
  pr,
  run,
  windowMs = 10 * 60 * 1000,
}) {
  if (!pr || !run?.created_at) return false;
  const runCreatedMs = new Date(run.created_at).getTime();

  const lifecycle = [];
  if (pr.created_at) {
    const t = new Date(pr.created_at).getTime();
    if (t <= runCreatedMs) lifecycle.push({ type: 'opened', t, rank: 0 });
  }
  for (const e of events ?? []) {
    if (!e?.created_at) continue;
    if (!['reopened', 'convert_to_draft', 'ready_for_review'].includes(e.event)) continue;
    const t = new Date(e.created_at).getTime();
    if (t > runCreatedMs) continue;
    // Tie-break same-timestamp events conservatively so opened/reopened/convert_to_draft win over ready_for_review.
    const rank = e.event === 'ready_for_review' ? 1 : 2;
    lifecycle.push({ type: e.event, t, rank });
  }

  if (lifecycle.length === 0) return false;
  lifecycle.sort((a, b) => a.t - b.t || a.rank - b.rank);
  const latest = lifecycle[lifecycle.length - 1];

  if (latest.type !== 'ready_for_review') return false;
  return runCreatedMs - latest.t <= windowMs;
}
