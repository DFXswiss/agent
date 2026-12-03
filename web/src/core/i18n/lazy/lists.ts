// The texts of the area `lists` (the windowed lists and pickers): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `lists.*` text.
import { extendCatalogs } from '..';
import de from './lists.de.json';
import en from './lists.en.json';

extendCatalogs('lists', { de, en });
