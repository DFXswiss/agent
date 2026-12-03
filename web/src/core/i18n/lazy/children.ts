// The texts of the area `children` (the subagents tab of a session): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `children.*` text.
import { extendCatalogs } from '..';
import de from './children.de.json';
import en from './children.en.json';

extendCatalogs('children', { de, en });
