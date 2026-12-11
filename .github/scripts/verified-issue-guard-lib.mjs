// Closes pull requests that are linked to an issue without the "verified" label.
// The labels are set by .github/workflows/issue-verification.yml.

const VERIFIED_LABEL = 'verified';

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

// "invalid" is a missing or deleted issue, or a pull request rather than an issue.
async function classifyIssue({ github, owner, repo, number }) {
  let issue;
  try {
    ({ data: issue } = await github.rest.issues.get({ owner, repo, issue_number: number }));
  } catch (err) {
    if (err?.status === 404 || err?.status === 410) return 'invalid';
    throw err;
  }
  if (issue.pull_request) return 'invalid';
  return issue.labels.some((label) => label.name === VERIFIED_LABEL) ? 'verified' : 'unverified';
}

async function collectLinkedIssues({ github, owner, repo, body, number }) {
  return new Set([
    ...parseClosingReferences(body, { owner, repo }),
    ...(await developmentReferences({ github, owner, repo, number })),
  ]);
}

async function partitionIssues({ github, owner, repo, issueNumbers }) {
  const unverified = [];
  const invalid = [];
  for (const issueNumber of issueNumbers) {
    const status = await classifyIssue({ github, owner, repo, number: issueNumber });
    if (status === 'unverified') unverified.push(issueNumber);
    else if (status === 'invalid') invalid.push(issueNumber);
  }
  return { unverified, invalid };
}

function formatIssueList(numbers) {
  return numbers.map((n) => `#${n}`).join(', ');
}

function closureComment({ login, unverified, invalid }) {
  const unverifiedList = formatIssueList(unverified);
  const invalidList = formatIssueList(invalid);
  let explanation;
  let howToReopen;
  if (invalid.length === 0) {
    explanation = `This pull request is linked to ${unverifiedList}, which a maintainer has not verified yet, so we are closing it for now.`;
    howToReopen = `Once the issue has the **${VERIFIED_LABEL}** label, you are welcome to reopen this pull request. If you linked the wrong issue, fix the link in the description and then reopen.`;
  } else if (unverified.length === 0) {
    explanation = `This pull request is linked to ${invalidList}, which does not point to an issue in this repository, so we are closing it for now.`;
    howToReopen = `Please link an issue that has the **${VERIFIED_LABEL}** label by adding "Fixes #<issue number>" to the description, and then reopen this pull request.`;
  } else {
    explanation = `This pull request is linked to ${unverifiedList}, which a maintainer has not verified yet, and to ${invalidList}, which does not point to an issue in this repository, so we are closing it for now.`;
    howToReopen = `Link an issue that has the **${VERIFIED_LABEL}** label. If a link does not point to an issue, fix it in the description, and then reopen this pull request.`;
  }
  return [`Hi @${login}, thanks for your contribution!`, '', explanation, '', howToReopen].join('\n');
}

export async function runVerifiedIssueGuard({ github, context, core, pr, dryRun = false }) {
  const { owner, repo } = context.repo;
  const number = pr.number;

  if (pr.state !== 'open' || pr.user?.type === 'Bot') {
    core.info(`#${number}: skipping (state=${pr.state}, author=${pr.user?.type}/${pr.author_association}).`);
    return { closed: false, wouldClose: false };
  }

  const linked = await collectLinkedIssues({ github, owner, repo, body: pr.body, number });
  const initial = await partitionIssues({ github, owner, repo, issueNumbers: linked });
  const noLink = linked.size === 0;
  if (!noLink && initial.unverified.length === 0 && initial.invalid.length === 0) {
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
  const flagged = [...initial.unverified, ...initial.invalid].filter((issueNumber) => currentLinked.has(issueNumber));
  const finalIssues = await partitionIssues({ github, owner, repo, issueNumbers: flagged });
  const finalNoLink = noLink && currentLinked.size === 0;
  if (finalIssues.unverified.length === 0 && finalIssues.invalid.length === 0 && !finalNoLink) {
    core.info(`#${number}: the link changed or the issue was verified during the check.`);
    return { closed: false, wouldClose: false };
  }

  const reasonParts = [];
  if (finalNoLink) reasonParts.push('no linked issue');
  if (finalIssues.unverified.length > 0) {
    reasonParts.push(`unverified linked issue(s) ${formatIssueList(finalIssues.unverified)}`);
  }
  if (finalIssues.invalid.length > 0) {
    reasonParts.push(`invalid reference(s) ${formatIssueList(finalIssues.invalid)}`);
  }
  const reason = reasonParts.join('; ');
  if (dryRun) {
    core.info(`#${number}: [dry-run] would ${finalNoLink ? 'close' : 'comment and close'}, ${reason}.`);
    return { closed: false, wouldClose: true };
  }

  if (!finalNoLink) {
    await github.rest.issues.createComment({
      owner,
      repo,
      issue_number: number,
      body: closureComment({ login: pr.user.login, ...finalIssues }),
    });
  }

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
