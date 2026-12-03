// The texts of the area `modes` (the working modes of the composer and the task page): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `modes.*` text.
import { extendCatalogs } from '..';
import de from './modes.de.json';
import en from './modes.en.json';

extendCatalogs('modes', { de, en });
