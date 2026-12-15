// The texts of the area `value` (the AI value overview, ADR-1164): used only by its lazily loaded screens, so they are
// added to the catalogs when one of them loads (06-web.md section 12.2). The navigation label of the first load is
// `shell.page.ai-value`.
import { extendCatalogs } from '..';
import de from './value.de.json';
import en from './value.en.json';

extendCatalogs('value', { de, en });
