// The fixed orders of the two reviews of a release (docs/a38.md, "Stage 3: release `staging` -> `main`"), which the
// buttons "Release-Review" and "Security-Review" of a release pull request send as the first prompt of an ordinary task
// (`reviewStart.ts`). Pure functions of the pull request and the commits the hub names: the same facts give the same
// text. English, the language of the platform's agents, like the canary's instruction (`canary.ts`).
import type { ReleaseType } from '../records/model';

/** What an order names: the pull request, the reviewed range and, for a security review, the earlier run it adds to. */
export interface OrderFacts {
  readonly repo: string;
  readonly number: number;
  readonly baseSha: string;
  readonly headSha: string;
  /** The head of the earlier run: only the commits after it are new (null: the full range). */
  readonly fromSha: string | null;
  readonly buildsOn: { readonly taskId: string; readonly headSha: string } | null;
}

const TITLES: Readonly<Record<ReleaseType, string>> = {
  release_review: 'Release review',
  security_review: 'Security review',
};

/** The title of the review's task. */
export const reviewTitle = (type: ReleaseType, facts: OrderFacts): string =>
  `${TITLES[type]}: ${facts.repo}#${facts.number} at ${facts.headSha.slice(0, 12)}`;

const RELEASE_WORK = [
  '## Work',
  '- Follow stage 3, item 3 ("Release review") of docs/a38.md at the head commit.',
  '- Do one review run over the diff between the base commit and the head commit.',
  '- Let review subagents do it (profile `review`), each with a fresh context. None of them wrote any of the changes.',
  '- Conformity: check CONTRIBUTING.md and REVIEW.md. Check one line per feature switch and environment. Check that staging equals production.',
  '- Logic: check correctness, the migrations on the live database and the locks they take, the interplay of the pull requests, older runners against the new hub, the way back to the previous release, and the rule that every call and every database statement stays within 100 ms.',
  '- For each feature switch this release turns on in production, judge the feature code that production then starts to run, also when that code is older than the diff.',
  '- Check every reported finding yourself against the code before you count it.',
  '- The outcome is `pass` only when no merge blocker is open. `findings` is the number of merge blockers.',
];

const SECURITY_WORK = [
  '## Work',
  '- Follow stage 3, item 4 and "The Cloudflare security review" of docs/a38.md at the head commit.',
  "- First read the organization's internal security-audit procedure. It lies in the repository that CONTRIBUTING.md names in its section on internal content. Follow it as it stands now.",
  '- Use the tool commit that procedure pins at this moment. This order names none on purpose.',
  '- Use the profile `deep` and do all six phases.',
  '- Let subagents do the work. They only read. Check each candidate with a fresh agent, and verify each finding again with another fresh agent.',
  '- Review the source only. Never test against a running system.',
  '- Run both validators. File the artifacts as the procedure says.',
  '- Enter each finding of the kinds `needs_validation`, `low` and `informational` in the list of security findings, with an owner.',
  '- The outcome is `pass` only as docs/a38.md defines it. `findings` is the number of findings that block by that definition.',
];

const EARLIER = (from: string, on: NonNullable<OrderFacts['buildsOn']>): string[] => [
  '',
  '## The earlier run',
  `- This run adds to an earlier security review: task ${on.taskId}, head ${on.headSha}.`,
  `- First check that ${from} is an ancestor of the head commit. If it is not, review the full range and say so in the report.`,
  `- If it is, review only the added commits: ${from}..head.`,
  '- Check again every blocking finding the earlier run left open. One that is still open counts in this run too.',
];

const RULES = [
  '',
  '## Rules',
  '- Judge exactly the head commit named above. When the pull request gets a newer head, finish the review of the named head and record the result for that head. The platform accepts it and shows it as outdated.',
  '- Change nothing in the reviewed repository. Do not merge, do not set the pull request to Ready and start no heavy test suite.',
  '- Ask nobody. Decide open points yourself and name them in the report.',
  '- Never report a pass that the work does not carry.',
  '- Never put a detail of a vulnerability in a public place. The pull request and its comments are public.',
];

const result = (type: ReleaseType, { repo, number, headSha }: OrderFacts): string[] => [
  '',
  '## Result',
  `- Record the result exactly once, from the main session of this task: \`github.comment\` on ${repo}#${number} with the parameter \`release_record\`.`,
  '- Its shape is `params_github_comment` in contracts/ops/objects.json.',
  `- Set \`head_sha\` to \`${headSha}\`, \`type\` to \`${type}\`, \`outcome\` to \`pass\` or \`fail\`, and \`findings\` to the number of blocking findings. A pass has 0.`,
  '- The platform stores the record and posts nothing on GitHub.',
  '- The body follows the comment rules of the repository. It names no detail of a vulnerability.',
  '- When a report is filed on GitHub, the body holds one line of its own: `Report: <https URL>`.',
  '- When the platform refuses the record, say so in your last answer with its reason. Never post the result another way.',
  '- Then end the task with `task.complete`.',
  '- A run that cannot finish records nothing. Say in your last answer why it could not finish.',
];

/** The whole order of a review of `type` (module comment). Only a security review adds to an earlier run: a release
 *  review always judges the whole diff. */
export function reviewOrder(type: ReleaseType, facts: OrderFacts): string {
  const { repo, number, baseSha, headSha, fromSha, buildsOn } = facts;
  const security = type === 'security_review';
  return [
    `${security ? 'Do the security review' : 'Do the release review'} of the release pull request ${repo}#${number} (\`staging\` -> \`main\`).`,
    '',
    `- Repository: ${repo}`,
    `- Pull request: #${number}`,
    `- Base commit (\`main\`): ${baseSha}`,
    `- Head commit (\`staging\`): ${headSha}`,
    '',
    ...(security ? SECURITY_WORK : RELEASE_WORK),
    ...(security && fromSha !== null && buildsOn !== null ? EARLIER(fromSha, buildsOn) : []),
    ...RULES,
    ...result(type, facts),
  ].join('\n');
}
