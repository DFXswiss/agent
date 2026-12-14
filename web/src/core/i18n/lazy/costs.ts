// The texts of the area `costs` (the cost monitoring, ADR-1010): used only by its lazily loaded screens, so they are
// added to the catalogs when one of them loads (06-web.md section 12.2). The navigation label of the first load is
// `shell.page.costs`.
import { extendCatalogs } from '..';
import de from './costs.de.json';
import en from './costs.en.json';

extendCatalogs('costs', { de, en });
