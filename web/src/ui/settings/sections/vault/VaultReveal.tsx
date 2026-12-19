// Showing one value of an own personal vault item (ADR-904 stage S1e): a deliberate action - the user chooses the field
// and presses "Show" - that opens the item in the browser and shows that one value until "Hide", until the panel closes
// or until another field is chosen. The value lives only in this component's state: it is never stored, logged, put
// into the address or sent anywhere, and it is gone with the panel. Only for an item of the personal collection, which
// only the user can open (ADR-904 decision 2); an item of a workgroup or an organization is never shown.
import { useRef, useState } from 'react';
import { requestErrorCode } from '../../../../core/requests/client';
import { revealField, type VaultEntry } from '../../../../core/vault/items';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';

export function VaultReveal({ item, onClose }: { readonly item: VaultEntry; readonly onClose: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [field, setField] = useState(item.fields[0]!);
  const [value, setValue] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  // the request an answer belongs to: choosing another field (or asking again) makes an answer in flight stale, so it
  // never shows under the label of a field it is not the value of
  const request = useRef(0);
  const show = async () => {
    const asked = (request.current += 1);
    setFailure(null);
    try {
      const found = await revealField(app.tasks, item.meta.id, field);
      if (request.current === asked) setValue(found);
    } catch (error) {
      if (request.current === asked) setFailure(requestErrorCode(error));
    }
  };
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-gray-200 p-4" data-testid="vault.reveal">
      <p className="text-sm text-gray-700">{t('vault-view.reveal.intro')}</p>
      <label className="flex flex-col gap-1">
        <span>{t('vault-view.reveal.field')}</span>
        <select
          className="min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm"
          value={field}
          onChange={(event) => {
            request.current += 1;
            setField(event.target.value);
            setValue(null);
            setFailure(null);
          }}
          data-testid="vault.reveal.field"
        >
          {item.fields.map((name) => (
            <option key={name} value={name}>
              {t(`vault-view.field.${name}`)}
            </option>
          ))}
        </select>
      </label>
      {value !== null && (
        <pre
          className="whitespace-pre-wrap break-all rounded bg-gray-100 p-2 font-mono text-sm"
          aria-label={t('vault-view.reveal.value', { field: t(`vault-view.field.${field}`) })}
          data-testid="vault.reveal.value"
        >
          {value}
        </pre>
      )}
      <div className="flex flex-wrap gap-2">
        {value === null ? (
          <button type="button" className={PRIMARY} onClick={() => void show()} data-testid="vault.reveal.show">
            {t('vault-view.reveal.show')}
          </button>
        ) : (
          <button type="button" className={PRIMARY} onClick={() => setValue(null)} data-testid="vault.reveal.hide">
            {t('vault-view.reveal.hide')}
          </button>
        )}
        <button type="button" className={BUTTON} onClick={onClose} data-testid="vault.reveal.close">
          {t('vault-view.close')}
        </button>
      </div>
      {failure !== null && (
        <p role="alert" data-testid="vault.reveal.failed" data-code={failure}>
          {t('vault-view.reveal.failed', { reason: reason(failure) })}
        </p>
      )}
    </div>
  );
}
