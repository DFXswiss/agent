// The texts of the area `platform-operations` (the operations page, 06-web.md section 7.8): used only by its lazily
// loaded screens, so they are added to the catalogs when these load, not with the first load (06-web.md section 12.2).
// Import this module for its effect from every part that shows a `platform-operations.*` text; the label of its
// navigation entry, in the first load, is the area `platform-operationsnav`.
import { extendCatalogs } from '..';
import de from './platform-operations.de.json';
import en from './platform-operations.en.json';

extendCatalogs('platform-operations', { de, en });
