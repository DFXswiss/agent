// The lozenge of a status (ADR-906 section 10, "Lozenges, icons, avatars"; work package WM-06): the status name on the
// colour of its category, built on the calm `StateLabel` (`fill`). The name is the own status's sealed name; a default
// status, a status whose profile is not read and every status for a reader without the organization key show the
// category in the client's own words (`statusLabel` of `core/work/naming.ts`, invariant 16). Colour is never the only
// signal: the lozenge always carries the words.
import type { StatusLabel } from '../../core/work/naming';
import { StateLabel } from '../calm/StateLabel';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/tickets';
import '../../core/i18n/lazy/work';

export function Lozenge({
  status,
  testId = 'work.lozenge',
  spoken = true,
}: {
  readonly status: StatusLabel;
  readonly testId?: string;
  /** Whether a screen reader hears "Status:" before the name (off where the place says it already). */
  readonly spoken?: boolean;
}) {
  const { t } = useI18n();
  const name = status.name ?? t(`tickets.status.${status.category}`);
  return (
    <StateLabel
      label={name}
      fill={status.category}
      code={status.category}
      testId={testId}
      {...(spoken && { spoken: t('work.status.spoken') })}
    />
  );
}
