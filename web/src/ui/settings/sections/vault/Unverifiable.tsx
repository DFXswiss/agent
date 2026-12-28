// That an item of the agent vault does not open: "not verifiable" with its code and the error catalog's text of it
// (06-web.md section 8.5, ADR-082 section 9.14), on the item's card and on the list page of its workgroups.
import '../../../../core/i18n/lazy/vault-view';
import { useI18n } from '../../../i18n';
import { useReason } from '../github/reason';

export function Unverifiable({ code }: { readonly code: string }) {
  const { t, error } = useI18n();
  const reason = useReason();
  return (
    <p
      role="alert"
      className="col-span-full text-sm text-red-800"
      data-testid="vault.item.unverifiable"
      data-code={code}
    >
      {t('vault-view.unverifiable', { reason: reason(code) })} {error(code).body} {error(code).action}
    </p>
  );
}
