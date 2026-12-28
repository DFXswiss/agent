// The hub's number of the members of an organization for the link below its first ten (`core/org/member-count.ts`):
// asked for only while there is such a link, and again whenever the verified log names another number of members. Until
// the answer, and after a failed read, the link stands without a number.
import { useEffect, useState } from 'react';
import { loadMemberTotal } from '../../../core/org/member-count';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useAppEnv } from '../../shell/context';

/** `listed`: how many members the verified log names. */
export function useMemberTotal(org: string, listed: number): number | null {
  const { app } = useAppEnv();
  const [read, setRead] = useState<{ readonly key: string; readonly total: number | null } | null>(null);
  const key = `${org} ${listed}`;
  useEffect(() => {
    if (listed <= OVERVIEW_LIMIT) return;
    let current = true;
    loadMemberTotal(app.tasks, org).then(
      (total) => current && setRead({ key, total }),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [app, org, listed, key]);
  return read?.key === key ? read.total : null;
}
