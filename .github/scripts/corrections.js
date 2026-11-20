'use strict';

/**
 * Routing for correction reports, run by .github/workflows/route-corrections.yml through
 * actions/github-script. Issue and comment text is untrusted: it is only parsed as data here
 * and passed to the GitHub API as strings. It never reaches a shell.
 */

const LOCALE_RE = /^[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?$/;
const LOGIN_RE = /^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$/;
const REPO_URL = 'https://github.com/lumenary-academy/lumenary-every-nation';
const APPLY_URL = `${REPO_URL}/issues/new?template=expert-application.yml`;

// Issue-form labels (.github/ISSUE_TEMPLATE/correction.yml) -> field ids.
const FORM_LABELS = {
  language: 'language',
  page: 'page',
  passage: 'passage',
  'what is wrong': 'problem',
  'suggested correction': 'suggestion',
};

function parseIssueForm(body) {
  const out = {};
  const parts = String(body || '').split(/^###[ \t]+(.+?)[ \t]*$/m);
  for (let i = 1; i + 1 < parts.length; i += 2) {
    const key = FORM_LABELS[parts[i].trim().toLowerCase()];
    let value = parts[i + 1].trim();
    if (value === '_No response_') value = '';
    if (key && !(key in out)) out[key] = value;
  }
  return out;
}

function expertsFor(experts, locale) {
  const entry = ((experts && experts.languages) || {})[locale];
  const list = entry && Array.isArray(entry.experts) ? entry.experts : [];
  return list.filter((e) => e && typeof e.github === 'string' && LOGIN_RE.test(e.github));
}

function isExpert(experts, locale, login) {
  const who = String(login || '').toLowerCase();
  return expertsFor(experts, locale).some((e) => e.github.toLowerCase() === who);
}

/** `/accept` or `/reject <reason>` on the first line of a comment; anything else is null. */
function parseCommand(text) {
  const first = String(text || '').trim().split(/\r?\n/)[0].trim();
  let m = first.match(/^\/accept\b\s*(.*)$/i);
  if (m) return { cmd: 'accept', note: m[1].trim() };
  m = first.match(/^\/reject\b\s*(.*)$/i);
  if (m) {
    const rest = String(text || '').trim().split(/\r?\n/).slice(1).join('\n').trim();
    return { cmd: 'reject', reason: [m[1].trim(), rest].filter(Boolean).join('\n') };
  }
  return null;
}

function labelNames(issue) {
  return (issue.labels || []).map((l) => (typeof l === 'string' ? l : l.name));
}

function localeOf(issue) {
  const label = labelNames(issue).find((n) => n && n.startsWith('lang:'));
  const tag = label ? label.slice(5) : (parseIssueForm(issue.body).language || '').trim();
  return LOCALE_RE.test(tag) && tag !== 'en' ? tag : null;
}

function quote(text) {
  return String(text).split(/\r?\n/).map((l) => `> ${l}`).join('\n');
}

async function ensureLabel(github, repo, name, color, description) {
  try {
    await github.rest.issues.createLabel({ ...repo, name, color, description });
  } catch (e) {
    if (e.status !== 422) throw e; // 422: it already exists
  }
}

async function onIssueOpened({ github, context, experts }) {
  const issue = context.payload.issue;
  const repo = context.repo;
  if (!labelNames(issue).includes('correction')) return;
  const raw = (parseIssueForm(issue.body).language || '').trim();
  if (!LOCALE_RE.test(raw) || raw === 'en') {
    await github.rest.issues.createComment({
      ...repo,
      issue_number: issue.number,
      body:
        'Thank you for the report. We could not read a language tag in the **Language** field ' +
        '(it should look like `es`, `ar`, `hi`, `zh-Hans` or `sw`). Please edit the issue and correct it; ' +
        'a maintainer will route it. If the problem is in the English original, please report it in ' +
        'https://github.com/lumenary-academy/lumenary-scientia/issues instead.',
    });
    return;
  }
  const locale = raw;
  await ensureLabel(github, repo, `lang:${locale}`, 'c5def5', `Language: ${locale}`);
  await github.rest.issues.addLabels({ ...repo, issue_number: issue.number, labels: [`lang:${locale}`] });
  const list = expertsFor(experts, locale);
  let body;
  if (list.length) {
    body =
      `Thank you for the report. Language experts for \`${locale}\`: ${list.map((e) => '@' + e.github).join(' ')}. ` +
      'Could one of you check it against the English original?\n\n' +
      'A listed expert can reply `/accept` if the translation should be corrected (volunteers running ' +
      '`every-nation revise` will then turn it into a pull request, or you can fix it yourself), or ' +
      '`/reject <reason>` if it should not.';
  } else {
    body =
      `Thank you for the report. No language experts are listed for \`${locale}\` yet, so this report will ` +
      'wait until someone who knows the language can check it.\n\n' +
      `If you speak this language well, please consider [applying to be a language expert](${APPLY_URL}).`;
  }
  await github.rest.issues.createComment({ ...repo, issue_number: issue.number, body });
}

async function onComment({ github, context, experts }) {
  const { issue, comment } = context.payload;
  const repo = context.repo;
  if (issue.pull_request) return;
  const command = parseCommand(comment.body);
  if (!command) return;
  if (!labelNames(issue).includes('correction')) return;
  const locale = localeOf(issue);
  const login = comment.user && comment.user.login;
  if (!locale || !isExpert(experts, locale, login)) {
    await github.rest.issues.createComment({
      ...repo,
      issue_number: issue.number,
      body:
        `@${login} only the language experts listed in [experts.json](${REPO_URL}/blob/main/experts.json) ` +
        `for \`${locale || 'this language'}\` can accept or reject corrections. ` +
        `If you would like to become one, please [apply](${APPLY_URL}).`,
    });
    return;
  }
  if (command.cmd === 'accept') {
    await ensureLabel(github, repo, 'correction-accepted', '0e8a16', 'Accepted by a language expert; ready for a revise job');
    await github.rest.issues.addLabels({ ...repo, issue_number: issue.number, labels: ['correction-accepted'] });
    try {
      await github.rest.issues.removeLabel({ ...repo, issue_number: issue.number, name: 'correction-rejected' });
    } catch (e) {
      if (e.status !== 404) throw e;
    }
    await github.rest.issues.createComment({
      ...repo,
      issue_number: issue.number,
      body:
        `Accepted by @${login}. This is now a job for volunteers (\`every-nation revise\`), who will open a ` +
        'pull request in lumenary-academy/lumenary-scientia that closes this issue. An expert can also fix it directly in a ' +
        `pull request whose description says \`Fixes lumenary-academy/lumenary-every-nation#${issue.number}\`.`,
    });
    return;
  }
  if (!command.reason) {
    await github.rest.issues.createComment({
      ...repo,
      issue_number: issue.number,
      body: `@${login} please give a reason: \`/reject <reason>\`, so that the reporter learns why.`,
    });
    return;
  }
  await ensureLabel(github, repo, 'correction-rejected', 'e4e669', 'Rejected by a language expert');
  await github.rest.issues.addLabels({ ...repo, issue_number: issue.number, labels: ['correction-rejected'] });
  try {
    await github.rest.issues.removeLabel({ ...repo, issue_number: issue.number, name: 'correction-accepted' });
  } catch (e) {
    if (e.status !== 404) throw e;
  }
  await github.rest.issues.createComment({
    ...repo,
    issue_number: issue.number,
    body: `Not accepted by @${login}, a language expert for \`${locale}\`:\n\n${quote(command.reason)}\n\nThank you for taking the time to report it.`,
  });
  await github.rest.issues.update({ ...repo, issue_number: issue.number, state: 'closed', state_reason: 'not_planned' });
}

module.exports = { parseIssueForm, parseCommand, expertsFor, isExpert, localeOf, onIssueOpened, onComment, LOCALE_RE };
