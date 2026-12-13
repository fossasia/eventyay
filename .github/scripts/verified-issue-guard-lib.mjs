// Closes pull requests that are linked to an issue without the "verified" label.
// The labels are set by .github/workflows/issue-verification.yml.

const VERIFIED_LABEL = 'verified';
const ALLOWED_PERMISSIONS = new Set(['admin', 'maintain', 'write']);

// Single left-to-right pass so delimiters inside code are not treated as HTML comments or nested fences.
const MASK_PATTERN = new RegExp(
  [
    '(?:^|\\n) {0,3}(`{3,})[^`\\n]*(?:\\n(?:[\\s\\S]*?\\n)? {0,3}\\1`*[ \\t]*(?=\\n|$)|\\n[\\s\\S]*$|$)',
    '(?:^|\\n) {0,3}(~{3,})[^\\n]*(?:\\n(?:[\\s\\S]*?\\n)? {0,3}\\2~*[ \\t]*(?=\\n|$)|\\n[\\s\\S]*$|$)',
    '(?:^|\\n[ \\t]*\\n)(?:(?: {4}|\\t)[^\\n]*)(?:\\n(?: {4}|\\t)[^\\n]*)*',
    '<!--[\\s\\S]*?(?:-->|$)',
    '(`+)(?!`)(?:[^\\n]|\\n(?![ \\t]*\\n))+?(?<!`)\\3(?!`)',
  ].join('|'),
  'g',
);

/**
 * Returns the numbers of this repository's issues that follow a GitHub closing
 * keyword in `body`. HTML comments and code are ignored.
 */
export function parseClosingReferences(body, { owner, repo }) {
  const text = (body ?? '').replace(/\r\n/g, '\n').replace(MASK_PATTERN, ' ');
  const pattern =
    /\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)(?:\s*:\s*|\s+)(?:https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/issues\/|([\w.-]+\/[\w.-]+)?#)(\d+)\b/gi;
  const thisRepo = `${owner}/${repo}`.toLowerCase();

  const numbers = [];
  for (const [, urlRepo, shortRepo, number] of text.matchAll(pattern)) {
    if ((urlRepo ?? shortRepo ?? thisRepo).toLowerCase() === thisRepo) {
      numbers.push(Number(number));
    }
  }
  return [...new Set(numbers)];
}

// Issues from the PR's Development section. GitHub only fills this from closing
// keywords for PRs against the default branch, so the body is parsed as well.
async function developmentReferences({ github, owner, repo, number }) {
  const thisRepo = `${owner}/${repo}`.toLowerCase();
  const numbers = [];
  let after = null;

  while (true) {
    const data = await github.graphql(
      `query ($owner: String!, $repo: String!, $number: Int!, $after: String) {
        repository(owner: $owner, name: $repo) {
          pullRequest(number: $number) {
            closingIssuesReferences(first: 50, after: $after) {
              pageInfo { hasNextPage endCursor }
              nodes { number repository { nameWithOwner } }
            }
          }
        }
      }`,
      { owner, repo, number, after },
    );
    const connection = data.repository.pullRequest.closingIssuesReferences;
    for (const node of connection.nodes) {
      if (node.repository.nameWithOwner.toLowerCase() === thisRepo) {
        numbers.push(node.number);
      }
    }
    if (!connection.pageInfo?.hasNextPage) break;
    after = connection.pageInfo.endCursor;
  }

  return numbers;
}

async function isUnverifiedIssue({ github, owner, repo, number }) {
  let issue;
  try {
    ({ data: issue } = await github.rest.issues.get({ owner, repo, issue_number: number }));
  } catch (err) {
    if (err?.status === 404 || err?.status === 410) return true;
    throw err;
  }
  if (issue.pull_request) return true;
  return !issue.labels.some((label) => label.name === VERIFIED_LABEL);
}

async function collectLinkedIssues({ github, owner, repo, body, number }) {
  return new Set([
    ...parseClosingReferences(body, { owner, repo }),
    ...(await developmentReferences({ github, owner, repo, number })),
  ]);
}

async function authorHasWriteAccess({ github, owner, repo, login }) {
  if (!login) return false;
  try {
    const { data } = await github.rest.repos.getCollaboratorPermissionLevel({ owner, repo, username: login });
    // role_name keeps "maintain"; the legacy permission field reports it as "write".
    return ALLOWED_PERMISSIONS.has(data.role_name) || ALLOWED_PERMISSIONS.has(data.permission);
  } catch (err) {
    if (err?.status === 404) return false;
    throw err;
  }
}

async function filterUnverified({ github, owner, repo, issueNumbers }) {
  const unverified = [];
  for (const issueNumber of issueNumbers) {
    if (await isUnverifiedIssue({ github, owner, repo, number: issueNumber })) {
      unverified.push(issueNumber);
    }
  }
  return unverified;
}

export async function runVerifiedIssueGuard({ github, context, core, pr, dryRun = false }) {
  const { owner, repo } = context.repo;
  const number = pr.number;

  if (pr.state !== 'open' || pr.user?.type === 'Bot') {
    core.info(`#${number}: skipping (state=${pr.state}, author=${pr.user?.type}/${pr.author_association}).`);
    return { closed: false, wouldClose: false };
  }

  if (await authorHasWriteAccess({ github, owner, repo, login: pr.user?.login })) {
    core.info(`#${number}: skipping, author has admin, maintain, or write access.`);
    return { closed: false, wouldClose: false };
  }

  const linked = await collectLinkedIssues({ github, owner, repo, body: pr.body, number });
  const unverified = await filterUnverified({ github, owner, repo, issueNumbers: linked });
  const noLink = linked.size === 0;
  if (!noLink && unverified.length === 0) {
    core.info(`#${number}: linked issue(s) are verified.`);
    return { closed: false, wouldClose: false };
  }

  // Revalidate PR state/body, Development links, and issue labels before acting.
  const { data: current } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  if (current.state !== 'open' || current.body !== pr.body) {
    core.info(`#${number}: changed during the check, leaving it to the next run.`);
    return { closed: false, wouldClose: false };
  }

  const currentLinked = await collectLinkedIssues({ github, owner, repo, body: current.body, number });
  const finalUnverified = await filterUnverified({
    github,
    owner,
    repo,
    issueNumbers: unverified.filter((issueNumber) => currentLinked.has(issueNumber)),
  });
  const finalNoLink = noLink && currentLinked.size === 0;
  if (finalUnverified.length === 0 && !finalNoLink) {
    core.info(`#${number}: the link changed or the issue was verified during the check.`);
    return { closed: false, wouldClose: false };
  }

  const list = finalUnverified.map((n) => `#${n}`).join(', ');
  const reason = finalNoLink ? 'no linked issue' : `unverified linked issue(s) ${list}`;
  if (dryRun) {
    core.info(`#${number}: [dry-run] would comment and close, ${reason}.`);
    return { closed: false, wouldClose: true };
  }

  const body = finalNoLink
    ? [
        `Hi @${pr.user.login}, thanks for your contribution!`,
        '',
        'This pull request is not linked to an issue, so we are closing it for now.',
      ].join('\n')
    : [
        `Hi @${pr.user.login}, thanks for your contribution!`,
        '',
        `This pull request is linked to ${list}, which a maintainer has not verified yet, so we are closing it for now.`,
        '',
        `Once the issue has the **${VERIFIED_LABEL}** label, you are welcome to reopen this pull request. If you linked the wrong issue, fix the link in the description and then reopen.`,
      ].join('\n');

  await github.rest.issues.createComment({ owner, repo, issue_number: number, body });

  const { data: beforeClose } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  if (beforeClose.state !== 'open' || beforeClose.body !== pr.body) {
    core.info(`#${number}: changed before close, leaving it open for the next run.`);
    return { closed: false, wouldClose: false };
  }

  await github.rest.pulls.update({ owner, repo, pull_number: number, state: 'closed' });
  core.info(`#${number}: closed, ${reason}.`);
  return { closed: true, wouldClose: true };
}

export async function runVerifiedIssueSweep({ github, context, core, dryRun = false }) {
  const { owner, repo } = context.repo;
  const prs = await github.paginate(github.rest.pulls.list, {
    owner,
    repo,
    state: 'open',
    per_page: 100,
  });

  let acted = 0;
  let failed = 0;
  for (const pr of prs) {
    try {
      const result = await runVerifiedIssueGuard({ github, context, core, pr, dryRun });
      if (result.wouldClose) acted += 1;
    } catch (err) {
      failed += 1;
      core.error(`#${pr.number}: ${err?.message ?? err}`);
    }
  }

  core.info(`Checked ${prs.length} open PR(s): ${dryRun ? 'would close' : 'closed'} ${acted}.`);
  if (failed > 0) {
    core.setFailed(`${failed} PR(s) failed during verified-issue sweep.`);
  }
}
