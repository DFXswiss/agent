// The model binding of a session (ADR-791): the hub reports on the `session_row` `binding` - the provider family that
// may serve the session (`claude`: Claude subscriptions and API keys; `openrouter`: DFX access over OpenRouter; `openai`
// and `google`: the subscriptions and API keys of the further agent programs, ADR-1027) and the model it was started on (null: the family's default model) - for the whole lifetime of the session. Older hubs and a
// session that has not reported its model access yet send none, so anything missing or malformed means "nothing to
// show".
import { isRecord } from '../registry';
import type { SessionEntry } from '../store/slices/tasks';

export type ModelFamily = 'claude' | 'openrouter' | 'openai' | 'google';

export interface Binding {
  /** The provider family that may serve the session. */
  readonly family: ModelFamily;
  /** The model the session runs on for its lifetime; null: the family's default model. */
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the row carries it (`labelledModel` checks it). */
  readonly label: unknown;
}

const FAMILIES: readonly ModelFamily[] = ['claude', 'openrouter', 'openai', 'google'];
const MODEL = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/;

const isFamily = (value: unknown): value is ModelFamily => FAMILIES.some((family) => family === value);

/** The binding a session row reports, or null when it reports none. */
export function binding(entry: SessionEntry | null | undefined): Binding | null {
  const raw: unknown = entry?.row;
  const found: unknown = isRecord(raw) ? raw.binding : null;
  if (!isRecord(found) || !isFamily(found.family)) return null;
  const model = found.model_id;
  if (model === null) return { family: found.family, modelId: null, label: null };
  if (typeof model !== 'string' || !MODEL.test(model)) return null;
  return { family: found.family, modelId: model, label: found.model_label };
}
