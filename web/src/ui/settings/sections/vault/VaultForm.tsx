// The form of a vault item (ADR-101 decisions 1 and 5, ADR-904 stage S1e): "Add an item" in a collection the user writes
// (kind, name, purpose, tags, expiry and the kind's fields, `contracts/vault/<kind>.json`), and "Change" of an item -
// its rotation, as the agent tool's `vault rotate --merge [--expires]`: new values and the expiry; the stored fields are
// never read into the form, a field left empty keeps its stored value and a field filled in replaces it, sealed again
// as a new version (`updateItem`); name, purpose and tags stay as they were written. Single-line secrets (a password,
// a key, a seed) are typed in password fields; a key, a certificate or a note in a text area.
import { type FormEvent, useState } from 'react';
import { requestErrorCode } from '../../../../core/requests/client';
import {
  addItem,
  type Collection,
  expiryOf,
  FIELDS,
  fieldValue,
  isPurpose,
  isTags,
  isVaultName,
  MULTILINE,
  updateItem,
  FORM_KINDS,
  type VaultEntry,
  type VaultKind,
} from '../../../../core/vault/items';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { BUTTON, PRIMARY } from '../credentials/DevicePicker';
import { useReason } from '../github/reason';

/** Single-line fields typed in a password field. */
const SECRET = new Set(['password', 'key', 'imap_password', 'seed']);
const INPUT = 'min-h-11 rounded-[10px] border border-gray-300 bg-white px-4 text-sm';

/** The expiry of a date field: the end of that day (UTC), or null. */
export const expiryOfDate = (date: string): string | null => expiryOf(date === '' ? null : `${date}T23:59:59.000Z`);

/** The tags of their text: words separated by commas or spaces. */
export const tagsOf = (text: string): string[] => text.split(/[\s,]+/).filter((tag) => tag !== '');

export function VaultForm({
  collection,
  item,
  onSaved,
  onClose,
}: {
  /** The collection of a new item (`item` null). */
  readonly collection: Collection | null;
  /** The item to change, or null for a new one. */
  readonly item: VaultEntry | null;
  readonly onSaved: () => void;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [kind, setKind] = useState<VaultKind>(item?.meta.kind ?? 'login');
  const [name, setName] = useState('');
  const [purpose, setPurpose] = useState('');
  const [tags, setTags] = useState('');
  const [expires, setExpires] = useState(item?.meta.expiresAt?.slice(0, 10) ?? '');
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({});
  const [state, setState] = useState<{ kind: 'idle' | 'saving' } | { kind: 'error'; code: string }>({ kind: 'idle' });
  const { required, optional } = FIELDS[kind];
  const given = Object.fromEntries(
    Object.entries(fields)
      .filter(([field, value]) => value !== '' && [...required, ...optional].includes(field))
      .map(([field, value]) => [field, fieldValue(field, value)]),
  );
  // a change sets new values and the expiry; name, purpose and tags are written once (as `vault rotate` of the tool)
  const ready =
    item !== null ||
    (isVaultName(name) &&
      (purpose === '' || isPurpose(purpose)) &&
      isTags(tagsOf(tags)) &&
      required.every((field) => Object.hasOwn(given, field)));
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setState({ kind: 'saving' });
    try {
      if (item === null) {
        const shared = { name, purpose: purpose === '' ? null : purpose, tags: tagsOf(tags) };
        await addItem(app.tasks, collection!, { kind, ...shared, expiresAt: expiryOfDate(expires), fields: given });
      } else {
        // an emptied or unchanged date keeps the stored expiry (as `vault rotate` of the tool, which cannot remove it)
        const unchanged = expires === '' || item.meta.expiresAt?.slice(0, 10) === expires;
        await updateItem(app.tasks, item.meta.id, {
          fields: given,
          ...(!unchanged && { expiresAt: expiryOfDate(expires)! }),
        });
      }
      setFields({});
      onSaved();
    } catch (error) {
      setState({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  const field = (id: string, mandatory: boolean) => {
    const label = t(`vault-view.field.${id}`);
    const control = {
      id: `vault-field-${id}`,
      value: fields[id] ?? '',
      onChange: (event: { target: { value: string } }) => setFields({ ...fields, [id]: event.target.value }),
      'data-testid': `vault.form.field.${id}`,
      'aria-describedby': item === null ? undefined : 'vault-form-keep',
      autoComplete: 'off',
      spellCheck: false,
    };
    return (
      <div key={id} className={`flex min-w-0 flex-col gap-1 ${MULTILINE.has(id) ? 'md:col-span-2' : ''}`}>
        <label htmlFor={control.id} className="text-xs text-gray-500">
          {mandatory && item === null ? t('vault-view.required', { label }) : label}
        </label>
        {MULTILINE.has(id) ? (
          <textarea {...control} className={`${INPUT} min-h-24 py-2 font-mono text-sm`} />
        ) : (
          <input {...control} type={SECRET.has(id) ? 'password' : 'text'} className={INPUT} />
        )}
      </div>
    );
  };
  return (
    <form
      // the design's compact form: two fields side by side from `md`, the labels small above them
      className={`grid min-w-0 grid-cols-1 gap-x-4 gap-y-2 md:grid-cols-2 ${item === null ? '' : 'rounded-lg border border-gray-200 p-4'}`}
      onSubmit={(event) => void save(event)}
      aria-label={t(item === null ? 'vault-view.form.add' : 'vault-view.form.change')}
      data-testid="vault.form"
    >
      {item === null && (
        <>
          <label className="flex min-w-0 flex-col gap-1">
            <span className="text-xs text-gray-500">{t('vault-view.form.kind')}</span>
            <select
              className={INPUT}
              value={kind}
              onChange={(event) => setKind(event.target.value as VaultKind)}
              data-testid="vault.form.kind"
            >
              {FORM_KINDS.map((option) => (
                <option key={option} value={option}>
                  {t(`vault-view.kind.${option}`)}
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-w-0 flex-col gap-1">
            <span className="text-xs text-gray-500">{t('vault-view.form.name')}</span>
            <input
              className={INPUT}
              value={name}
              onChange={(event) => setName(event.target.value)}
              data-testid="vault.form.name"
            />
          </label>
          <label className="flex min-w-0 flex-col gap-1">
            <span className="text-xs text-gray-500">{t('vault-view.form.purpose')}</span>
            <input
              className={INPUT}
              value={purpose}
              onChange={(event) => setPurpose(event.target.value)}
              data-testid="vault.form.purpose"
            />
          </label>
          <label className="flex min-w-0 flex-col gap-1">
            <span className="text-xs text-gray-500">{t('vault-view.form.tags')}</span>
            <input
              className={INPUT}
              value={tags}
              onChange={(event) => setTags(event.target.value)}
              data-testid="vault.form.tags"
            />
          </label>
        </>
      )}
      <label className="flex min-w-0 flex-col gap-1">
        <span className="text-xs text-gray-500">{t('vault-view.form.expires')}</span>
        <input
          type="date"
          className={INPUT}
          value={expires}
          onChange={(event) => setExpires(event.target.value)}
          aria-describedby={item === null ? undefined : 'vault-form-expiry-keep'}
          data-testid="vault.form.expires"
        />
        {item !== null && (
          <span id="vault-form-expiry-keep" className="text-sm text-gray-600" data-testid="vault.form.expires.keep">
            {t('vault-view.form.expires.keep')}
          </span>
        )}
      </label>
      <fieldset className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-2 md:col-span-2 md:grid-cols-2">
        <legend className="mb-2 text-sm font-semibold text-gray-900">{t('vault-view.form.fields')}</legend>
        {item !== null && (
          <p id="vault-form-keep" className="text-sm text-gray-600 md:col-span-2">
            {t('vault-view.form.keep')}
          </p>
        )}
        {required.map((id) => field(id, true))}
        {optional.map((id) => field(id, false))}
      </fieldset>
      <div className="flex flex-wrap gap-2 md:col-span-2">
        <button
          type="submit"
          className={PRIMARY}
          disabled={!ready || state.kind === 'saving'}
          data-testid="vault.form.save"
        >
          {t('vault-view.save')}
        </button>
        <button type="button" className={BUTTON} onClick={onClose} data-testid="vault.form.cancel">
          {t('vault-view.cancel')}
        </button>
      </div>
      {state.kind === 'error' && (
        <p role="alert" className="md:col-span-2" data-testid="vault.form.failed" data-code={state.code}>
          {t('vault-view.save-failed', { reason: reason(state.code) })}
        </p>
      )}
    </form>
  );
}
