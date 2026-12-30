// What the hub knows about a read of GitHub it lacks (`auto_merge_read_detail`): for auto-merge a reason without facts
// of the head (ADR-1316 P5, `AutoMerge`), for the untold reason `reader` why the hub's reader does not keep the
// repository current (ADR-1316 P3 and section 4, `screens/home/PullLine`). Shown exactly as the hub answered it.
import { READ_DETAIL_CODES } from '../../core/pulls/autoMerge';
import type { AutoMergeDetail } from '../../core/store/slices/pulls';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';

const isReadCode = (code: string): code is (typeof READ_DETAIL_CODES)[number] =>
  (READ_DETAIL_CODES as readonly string[]).includes(code);

/**
 * The time the hub's reader reads again (in the user's zone, `useClock` of the release times), the period of its
 * reconciliation, whose read failed and what GitHub said - its code in words of the catalog (`READ_DETAIL_CODES`; the
 * code itself only on demand, as the title and `data-code` of the text, calm pages C8), the HTTP status, GitHub's own
 * message and the points left; the device's read without any cause says so. Nothing is computed; a detail without any
 * of them shows nothing.
 */
export function ReadDetailText({ detail, testId }: { readonly detail: AutoMergeDetail; readonly testId: string }) {
  const { t } = useI18n();
  const clock = useClock();
  const parts: string[] = [];
  if (detail.resetAt !== undefined) {
    parts.push(t('pulls.auto-merge.detail.until', { time: clock(Date.parse(detail.resetAt)) }));
  }
  if (detail.reconcileSeconds !== undefined) {
    parts.push(t('pulls.auto-merge.detail.within', { seconds: detail.reconcileSeconds }));
  }
  if (detail.source !== undefined) parts.push(t(`pulls.auto-merge.detail.source.${detail.source}`));
  const code = detail.code;
  const said = [
    code === undefined ? undefined : t(`pulls.auto-merge.detail.code.${isReadCode(code) ? code : 'other'}`),
    detail.status === undefined ? undefined : `HTTP ${detail.status}`,
    detail.message === undefined ? undefined : `"${detail.message}"`,
    detail.remaining === undefined ? undefined : t('pulls.auto-merge.detail.remaining', { count: detail.remaining }),
  ].filter((part): part is string => part !== undefined);
  if (said.length > 0) parts.push(t('pulls.auto-merge.detail.github', { said: said.join(', ') }));
  // a runner before ADR-1316 P5 reports no cause of its failed read
  else if (detail.source === 'device') parts.push(t('pulls.auto-merge.detail.no-cause'));
  if (parts.length === 0) return null;
  return (
    <span
      // GitHub's own message may hold a long word: it breaks inside its cell
      className="min-w-0 max-w-full text-gray-700 [overflow-wrap:anywhere]"
      data-testid={testId}
      {...(code !== undefined && { title: code, 'data-code': code })}
    >
      {parts.join(' · ')}
    </span>
  );
}
