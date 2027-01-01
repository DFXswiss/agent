// The texts of the area `platform-alerts` (the alert rules of the platform, 06-web.md section 7.6a): used only by its
// lazily loaded screen, so they are added to the catalogs when it loads, not with the first load (06-web.md section
// 12.2). The label of its navigation entry, in the first load, is the area `platform-alertsnav`. The names of the rules
// (`rule.<id>`) are those of the hub's catalogue (`agent_hub.alerts.rules`, compared by
// `tests/platform/hub/alerts/test_catalogue.py`).
import { extendCatalogs } from '..';
import de from './platform-alerts.de.json';
import en from './platform-alerts.en.json';

extendCatalogs('platform-alerts', { de, en });

/** Whether the texts name the rule; a rule of a newer hub they do not know is shown by the hub's own title. */
export const hasRuleName = (rule: string): boolean => Object.hasOwn(en, `rule.${rule}`);
/** The rules the texts name. */
export const RULE_IDS: readonly string[] = Object.keys(en).flatMap((key) =>
  key.startsWith('rule.') ? [key.slice('rule.'.length)] : [],
);
