// The names of the rules a list shows changes of (ADR-906 section 8): the newest sealed `rule.profile` of each of
// them alone, never every name of the organization (`readRuleNames` of `./automation.ts`). Called only while the hub
// has work management on and only for a reader of the organization's scope.
import { readRefs } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { RULE_KIND } from './automation';

export { ruleProfile } from './automation';

/** Reads the newest name of each of `rules` into the store; one that cannot be read leaves the others, a sign-out ends
 *  the reading. */
export async function readNamesOf(context: TasksContext, org: string, rules: readonly string[]): Promise<void> {
  const { generation } = context.store;
  for (const rule of rules) {
    if (context.store.generation !== generation) return;
    await readRefs(context, org, RULE_KIND, [rule]).catch(() => undefined);
  }
}
