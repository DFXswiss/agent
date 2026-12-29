// The workgroup in which a page counts the pull requests of a chosen person (ADR-1516 section 14): the hub counts a person
// within one workgroup, the one the address names (`wg`, the default workgroup without it). The page names it in one
// sentence and leads to the same page of the others with the tabs of the workgroups. Without a person a page holds every
// repository of the setting and shows neither.
import '../../../core/i18n/lazy/pulls';
import { useLocation } from 'react-router-dom';
import { withAddress } from '../../../core/calm/query';
import { useI18n } from '../../i18n';
import { Levels, usePullsScope } from '../pulls/parts';
import { WG_KEY } from './onePage';

export function PersonWorkgroup({ wg }: { readonly wg: string }) {
  const { t } = useI18n();
  const location = useLocation();
  const found = usePullsScope(wg);
  if (found.kind !== 'ready') return null;
  const { scope } = found;
  const path = (id: string) => {
    const next = withAddress(location, { [WG_KEY]: id });
    return `${location.pathname}${next.search}${next.hash}`;
  };
  return (
    <>
      <Levels scope={{ ...scope, path }} />
      <p className="text-sm text-gray-700 [overflow-wrap:anywhere]" data-testid="pulls.open.wg" data-wg={scope.wg}>
        {t('pulls.every.wg', { wg: scope.wgName(scope.wg) })}
      </p>
    </>
  );
}
