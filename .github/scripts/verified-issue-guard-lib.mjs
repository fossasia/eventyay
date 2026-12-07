// Closes pull requests that are linked to an issue without the "verified" label.
// The labels are set by .github/workflows/issue-verification.yml.

const VERIFIED_LABEL = 'verified';
const MAINTAINER_ASSOCIATIONS = ['OWNER', 'MEMBER', 'COLLABORATOR'];

/**
 * Returns the numbers of this repository's issues that follow a GitHub closing
 * keyword in `body`. HTML comments and code are ignored.
 */
export function parseClosingReferences(body, { owner, repo }) {
  const text = (body ?? '')
    .replace(/\r\n/g, '\n')
    .replace(/<!--[\s\S]*?(-->|$)/g, ' ')
    .replace(/(```|~~~)[\s\S]*?(\1|$)/g, ' ')
    .replace(/(?<=^|\n[ \t]*\n)(?:(?: {4}|\t).*(?:\n|$))+/g, ' ')
    .replace(/`[^`\n]*`/g, ' ');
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
  const data = await github.graphql(
    `query ($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          closingIssuesReferences(first: 50) {
            nodes { number repository { nameWithOwner } }
          }
        }
      }
    }`,
    { owner, repo, number },
  );
  const thisRepo = `${owner}/${repo}`.toLowerCase();
  return data.repository.pullRequest.closingIssuesReferences.nodes
    .filter((node) => node.repository.nameWithOwner.toLowerCase() === thisRepo)
    .map((node) => node.number);
}

async function isUnverifiedIssue({ github, owner, repo, number }) {
  let issue;
  try {
    ({ data: issue } = await github.rest.issues.get({ owner, repo, issue_number: number }));
  } catch (err) {
    if (err?.status === 404 || err?.status === 410) return false;
    throw err;
  }
  if (issue.pull_request) return false;
  return !issue.labels.some((label) => label.name === VERIFIED_LABEL);
}

export async function runVerifiedIssueGuard({ github, context, core, pr }) {
  const { owner, repo } = context.repo;
  const number = pr.number;

  if (pr.state !== 'open' || pr.user?.type === 'Bot' || MAINTAINER_ASSOCIATIONS.includes(pr.author_association)) {
    core.info(`#${number}: skipping (state=${pr.state}, author=${pr.user?.type}/${pr.author_association}).`);
    return;
  }

  const linked = new Set([
    ...parseClosingReferences(pr.body, { owner, repo }),
    ...(await developmentReferences({ github, owner, repo, number })),
  ]);

  const unverified = [];
  for (const issueNumber of linked) {
    if (await isUnverifiedIssue({ github, owner, repo, number: issueNumber })) {
      unverified.push(issueNumber);
    }
  }
  if (unverified.length === 0) {
    core.info(`#${number}: no unverified linked issue.`);
    return;
  }

  // The author may have fixed the link while the lookups ran. That edit has its own run.
  const { data: current } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  if (current.state !== 'open' || current.body !== pr.body) {
    core.info(`#${number}: changed during the check, leaving it to the next run.`);
    return;
  }

  const list = unverified.map((n) => `#${n}`).join(', ');
  await github.rest.issues.createComment({
    owner,
    repo,
    issue_number: number,
    body: [
      `Hi @${pr.user.login}, thanks for your contribution!`,
      '',
      `This pull request is linked to ${list}, which a maintainer has not verified yet, so we are closing it for now.`,
      '',
      `Once the issue has the **${VERIFIED_LABEL}** label, you are welcome to reopen this pull request. If you linked the wrong issue, fix the link in the description and then reopen.`,
    ].join('\n'),
  });
  await github.rest.pulls.update({ owner, repo, pull_number: number, state: 'closed' });
  core.info(`#${number}: closed, unverified linked issue(s) ${list}.`);
}
