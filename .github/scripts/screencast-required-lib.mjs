const ASSET_RE = /https:\/\/github\.com\/user-attachments\/assets\/[\w-]+/gi;
const LINK_RE =
  /https:\/\/[^\s)"'<>]+\.(mp4|mov|webm|mkv|avi|flv|m4v)\b|https:\/\/[^\s)"'<>]*(?:screencast|screen[-_]?recording|demo|preview)[^\s)"'<>]*\.gif\b|https:\/\/(www\.)?(youtube\.com|youtu\.be|loom\.com|vimeo\.com|streamable\.com|asciinema\.org|cleanshot\.cloud|drive\.google\.com\/(?:file\/d|open))\/\S+/i;

const APPROVED_MARKER = '<!-- screencast-approved -->';
const REMIND_MARKER = '<!-- screencast-reminder -->';
const CLOSE_MARKER = '<!-- screencast-closed -->';
const REQUEST_PHRASE = 'please add a **short screencast video**';
const BOT_LOGIN = 'github-actions[bot]';
const HOUR = 60 * 60 * 1000;

export function hasVideoText(body) {
  body = body ?? '';
  if (LINK_RE.test(body)) return true;
  for (const m of body.matchAll(ASSET_RE)) {
    const before = body.slice(Math.max(0, m.index - 500), m.index);
    if (/!\[[^\]]*\]\(\s*$/.test(before)) continue; // markdown image
    if (/<img\b[^>]*$/i.test(before)) continue; // html image
    return true;
  }
  return false;
}

export function hasVideoInPrOrComments(pr, comments) {
  const inDesc = hasVideoText(pr.body);
  const inComments = (comments ?? []).some(
    (c) => !c.user?.type?.includes('Bot') && !c.user?.login?.endsWith('[bot]') && hasVideoText(c.body),
  );
  return { videoPresent: inDesc || inComments, inDesc, inComments };
}

function isTrustedBotRequestComment(comment) {
  return Boolean(comment?.user?.login === BOT_LOGIN && comment?.body?.includes(REQUEST_PHRASE));
}

function latestUnlabelledTimestamp(events, label) {
  const unlabelled = (events ?? []).filter(
    (e) => e?.event === 'unlabeled' && e.label?.name === label && e.created_at,
  );
  return unlabelled.length ? new Date(unlabelled[unlabelled.length - 1].created_at).getTime() : 0;
}

/**
 * Checks whether a trusted bot screencast request comment has already been
 * posted for the current label application, ensuring a previous cycle's
 * comment before an `unlabeled` event or a human quote is never counted.
 */
export function hasRequestCommentForCurrentLabelCycle({
  events,
  comments,
  label = 'needs-screencast',
}) {
  const labelled = (events ?? []).filter((e) => e?.event === 'labeled' && e.label?.name === label && e.created_at);
  const requestedAt = labelled.length ? new Date(labelled[labelled.length - 1].created_at).getTime() : 0;
  const lastUnlabelledAt = latestUnlabelledTimestamp(events, label);

  // Allow up to 60s before `labeled` (for workflows that comment right before labelling),
  // but never reach back across an `unlabeled` event from a previous cycle.
  const minRequestAt = Math.max(lastUnlabelledAt, requestedAt - 60_000);

  return (comments ?? []).some(
    (c) =>
      isTrustedBotRequestComment(c) &&
      c.created_at &&
      new Date(c.created_at).getTime() >= minRequestAt,
  );
}

/**
 * Checks whether a trusted bot request comment already exists after any prior
 * `unlabeled` event (e.g. from an earlier run where `createComment` succeeded
 * and `addLabels` failed).
 */
export function hasPendingBotRequestComment({
  events,
  comments,
  label = 'needs-screencast',
}) {
  const lastUnlabelledAt = latestUnlabelledTimestamp(events, label);
  return (comments ?? []).some(
    (c) =>
      isTrustedBotRequestComment(c) &&
      (!lastUnlabelledAt || (c.created_at && new Date(c.created_at).getTime() >= lastUnlabelledAt)),
  );
}

/**
 * Returns true only when `workflow_run` corresponds to an opening, reopen, or
 * ready_for_review transition rather than an unrelated label/edit/push event.
 */
export function isEligibleForInitialScreencastRequest({
  events,
  pr,
  run,
  windowMs = 10 * 60 * 1000,
}) {
  if (!pr || pr.draft || !run?.created_at) return false;
  const runCreatedMs = new Date(run.created_at).getTime();

  const matchesWindow = (ts) => {
    if (!ts) return false;
    const ms = new Date(ts).getTime();
    return ms <= runCreatedMs && runCreatedMs - ms <= windowMs;
  };

  if (matchesWindow(pr.created_at)) return true;

  for (const e of events ?? []) {
    if ((e?.event === 'reopened' || e?.event === 'ready_for_review') && matchesWindow(e.created_at)) {
      return true;
    }
  }
  return false;
}

function buildRequestBody(author, hours) {
  return [
    `Hi @${author}, thanks for your contribution!`,
    ``,
    `Before we can review this PR, please add a **short screencast video** showing the change working (before/after where relevant).`,
    ``,
    `If no video is added within **${hours} hours**, this PR will be closed automatically. You are welcome to reopen it or submit a new PR once you have the screencast.`,
  ].join('\n');
}

export async function runScreencastSync({
  github,
  context,
  core,
  currentPr,
  isPrEvent,
  label = 'needs-screencast',
  closeAfterHours = '72',
}) {
  const { owner, repo } = context.repo;
  const issueNumber = currentPr.number;

  if (currentPr.state === 'closed') {
    core.info(`#${issueNumber}: PR is closed, skipping`);
    return;
  }

  const author = currentPr.user.login;
  const labelsOnPr = (currentPr.labels ?? []).map((l) => l.name);
  const hasScreencastLabel = labelsOnPr.includes(label);

  const comments = await github.paginate(github.rest.issues.listComments, {
    owner,
    repo,
    issue_number: issueNumber,
    per_page: 100,
  });

  const { videoPresent } = hasVideoInPrOrComments(currentPr, comments);

  // 1. If PR currently has the needs-screencast label AND a video is now present:
  // Remove the label immediately and confirm!
  if (hasScreencastLabel && videoPresent) {
    await github.rest.issues.removeLabel({
      owner,
      repo,
      issue_number: issueNumber,
      name: label,
    });
    const alreadyConfirmed = comments.some((c) => c.body && c.body.includes(APPROVED_MARKER));
    if (!alreadyConfirmed) {
      await github.rest.issues.createComment({
        owner,
        repo,
        issue_number: issueNumber,
        body: [
          APPROVED_MARKER,
          `Thank you @${author} for adding a screencast! The \`${label}\` label has been removed and this PR is ready for maintainer review.`,
        ].join('\n'),
      });
    }
    core.info(`#${issueNumber}: video detected, removed ${label} label`);
    return;
  }

  if (!isPrEvent) return;

  const events = await github.paginate(github.rest.issues.listEventsForTimeline, {
    owner,
    repo,
    issue_number: issueNumber,
    per_page: 100,
  });

  // 2. If PR currently has needs-screencast (e.g. manually labeled by a maintainer),
  // post the request comment if one hasn't been posted for this label cycle yet.
  if (hasScreencastLabel) {
    if (!hasRequestCommentForCurrentLabelCycle({ events, comments, label })) {
      await github.rest.issues.createComment({
        owner,
        repo,
        issue_number: issueNumber,
        body: buildRequestBody(author, closeAfterHours),
      });
      core.info(`#${issueNumber}: screencast request comment posted after label added`);
    }
    return;
  }

  // 3. Initial request on opening, reopening, or marking ready for review only.
  if (
    !isEligibleForInitialScreencastRequest({
      events,
      pr: currentPr,
      run: context.payload.workflow_run,
    })
  ) {
    core.info(`#${issueNumber}: not an opening/reopen/ready_for_review event, skipping initial request`);
    return;
  }

  if (labelsOnPr.includes('pr-limit-reached')) {
    core.info(`#${issueNumber}: pr-limit-reached, skipping screencast request`);
    return;
  }
  if (videoPresent) {
    core.info(`#${issueNumber}: description or comments already contain a video, no screencast request needed`);
    return;
  }
  const hadScreencastLabel = events.some((e) => e.event === 'labeled' && e.label?.name === label);
  if (hadScreencastLabel) {
    core.info(`#${issueNumber}: screencast was already requested on this PR before, leaving it to reviewers`);
    return;
  }

  if (!hasPendingBotRequestComment({ events, comments, label })) {
    await github.rest.issues.createComment({
      owner,
      repo,
      issue_number: issueNumber,
      body: buildRequestBody(author, closeAfterHours),
    });
  }
  await github.rest.issues.addLabels({
    owner,
    repo,
    issue_number: issueNumber,
    labels: [label],
  });
  core.info(`#${issueNumber}: screencast requested and label added`);
}

export async function runScreencastEnforce({
  github,
  context,
  core,
  label = 'needs-screencast',
  remindHours = 48,
  closeHours = 72,
  dryRun = false,
  reconcileWindowHours = 48,
  now = Date.now(),
}) {
  const { owner, repo } = context.repo;
  const act = async (msg, fn) => {
    core.info((dryRun ? '[dry-run] ' : '') + msg);
    if (!dryRun) await fn();
  };

  const prs = await github.paginate(github.rest.pulls.list, {
    owner,
    repo,
    state: 'open',
    per_page: 100,
  });
  const targets = prs.filter((pr) => (pr.labels ?? []).some((l) => l.name === label));
  core.info(`${targets.length} open PR(s) labelled "${label}"`);

  const failed = [];
  for (const item of targets) {
    try {
      const n = item.number;
      const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: n });
      if (pr.draft) {
        core.info(`#${n}: draft PR, skipping enforcement`);
        continue;
      }
      const author = pr.user.login;

      const events = await github.paginate(github.rest.issues.listEventsForTimeline, {
        owner,
        repo,
        issue_number: n,
        per_page: 100,
      });

      const labelled = events.filter((e) => e.event === 'labeled' && e.label?.name === label);
      if (!labelled.length) continue;
      const requestedAt = new Date(labelled[labelled.length - 1].created_at).getTime();
      const after = (ts) => ts && new Date(ts).getTime() > requestedAt;

      const comments = await github.paginate(github.rest.issues.listComments, {
        owner,
        repo,
        issue_number: n,
        per_page: 100,
      });

      const { videoPresent, inComments } = hasVideoInPrOrComments(pr, comments);
      if (videoPresent) {
        await act(`#${n}: video found ${inComments ? 'in comment' : 'in PR description'}, removing label`, async () => {
          await github.rest.issues.removeLabel({ owner, repo, issue_number: n, name: label });
          const alreadyConfirmed = comments.some((c) => c.body && c.body.includes(APPROVED_MARKER));
          if (!alreadyConfirmed) {
            await github.rest.issues.createComment({
              owner,
              repo,
              issue_number: n,
              body: [
                APPROVED_MARKER,
                `Thank you @${author} for adding a screencast! The \`${label}\` label has been removed and this PR is ready for maintainer review.`,
              ].join('\n'),
            });
          }
        });
        continue;
      }

      const hoursWaiting = (now - requestedAt) / HOUR;

      if (hoursWaiting >= closeHours) {
        const alreadyNotified = events.some(
          (e) => e.event === 'commented' && after(e.created_at) && (e.body ?? '').includes(CLOSE_MARKER),
        );
        await act(`#${n}: no response for ${hoursWaiting.toFixed(1)} hours, closing`, async () => {
          if (!alreadyNotified) {
            await github.rest.issues.createComment({
              owner,
              repo,
              issue_number: n,
              body: [
                CLOSE_MARKER,
                `Hi @${author}, we requested a screencast for this PR ${closeHours} hours ago and have not received a video, so we are closing it for now.`,
                ``,
                `This is not a judgement on the code. You are welcome to reopen this PR or open a new one once you can include a short screencast showing the change working. Thank you for your interest in contributing!`,
              ].join('\n'),
            });
          }
          await github.rest.pulls.update({ owner, repo, pull_number: n, state: 'closed' });
          await github.rest.issues.removeLabel({ owner, repo, issue_number: n, name: label });
        });
        continue;
      }

      const alreadyReminded = events.some(
        (e) => e.event === 'commented' && after(e.created_at) && (e.body ?? '').includes(REMIND_MARKER),
      );

      if (hoursWaiting >= remindHours && !alreadyReminded) {
        const left = Math.max(1, Math.ceil(closeHours - hoursWaiting));
        await act(`#${n}: posting reminder (${left} hours left)`, () =>
          github.rest.issues.createComment({
            owner,
            repo,
            issue_number: n,
            body: `${REMIND_MARKER}\nHi @${author}, friendly reminder: please add a **short screencast video** to this PR. It will be closed automatically in about **${left} hours** if no video is added.`,
          }),
        );
        continue;
      }

      core.info(`#${n}: waiting (${hoursWaiting.toFixed(1)} of ${closeHours} hours)`);
    } catch (err) {
      failed.push(item.number);
      core.warning(`#${item.number}: skipped because of an error: ${err.message}`);
    }
  }

  // Reconcile recently active non-draft PRs that missed their opening, reopen, or
  // ready_for_review trigger (e.g. PRs with merge conflicts where GitHub skips pull_request runs).
  const reconcileCutoffMs = now - reconcileWindowHours * HOUR;
  const recentUnlabelled = prs.filter((pr) => {
    if (pr.draft || pr.user?.type === 'Bot') return false;
    const labels = (pr.labels ?? []).map((l) => l.name);
    if (labels.includes(label) || labels.includes('pr-limit-reached')) return false;
    const activityTs = pr.updated_at || pr.created_at;
    return activityTs && new Date(activityTs).getTime() >= reconcileCutoffMs;
  });

  for (const item of recentUnlabelled) {
    try {
      if (hasVideoText(item.body)) continue;
      const n = item.number;
      const events = await github.paginate(github.rest.issues.listEventsForTimeline, {
        owner,
        repo,
        issue_number: n,
        per_page: 100,
      });
      if (events.some((e) => e.event === 'labeled' && e.label?.name === label)) continue;

      const createdRecently = item.created_at && new Date(item.created_at).getTime() >= reconcileCutoffMs;
      const transitionRecently = events.some(
        (e) =>
          (e.event === 'reopened' || e.event === 'ready_for_review') &&
          e.created_at &&
          new Date(e.created_at).getTime() >= reconcileCutoffMs,
      );
      if (!createdRecently && !transitionRecently) continue;

      const comments = await github.paginate(github.rest.issues.listComments, {
        owner,
        repo,
        issue_number: n,
        per_page: 100,
      });

      const { data: freshPr } = await github.rest.pulls.get({ owner, repo, pull_number: n });
      if (freshPr.state !== 'open' || freshPr.draft || freshPr.user?.type === 'Bot') continue;
      const freshLabels = (freshPr.labels ?? []).map((l) => l.name);
      if (freshLabels.includes(label) || freshLabels.includes('pr-limit-reached')) continue;
      if (hasVideoInPrOrComments(freshPr, comments).videoPresent) continue;

      const author = freshPr.user.login;
      const alreadyRequested = hasPendingBotRequestComment({ events, comments, label });
      await act(
        alreadyRequested
          ? `#${n}: retrying missing ${label} label`
          : `#${n}: reconciling missed screencast request`,
        async () => {
          if (!alreadyRequested) {
            await github.rest.issues.createComment({
              owner,
              repo,
              issue_number: n,
              body: buildRequestBody(author, String(closeHours)),
            });
          }
          await github.rest.issues.addLabels({
            owner,
            repo,
            issue_number: n,
            labels: [label],
          });
        },
      );
    } catch (err) {
      failed.push(item.number);
      core.warning(`#${item.number}: reconciliation skipped because of an error: ${err.message}`);
    }
  }

  if (failed.length) {
    core.setFailed(
      `Could not process PR(s): ${failed.map((x) => '#' + x).join(', ')}. They will be retried on the next run.`,
    );
  }
}
