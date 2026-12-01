// The texts of the area `operations` (the task's operations tab, the operation cards of the chat and the rename line
// of the task view): used only by lazily loaded parts, so they are added to the catalogs when the first of them loads,
// not with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows an
// `operations.*` text.
import { extendCatalogs } from '..';
import de from './operations.de.json';
import en from './operations.en.json';

extendCatalogs('operations', { de, en });
