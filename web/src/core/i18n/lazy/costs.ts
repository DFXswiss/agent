// The texts of the area `costs` (the cost monitoring of an organization, ADR-1010, 06-web.md section 9.3): used only by
// the lazily loaded cost screens, so they are added to the catalogs when the first of them loads, not with the first
// load (06-web.md section 12.2). Import this module for its effect from every part that shows a `costs.*` text; the
// label of the navigation entry, in the first load, is the area `costs-shell`.
import { extendCatalogs } from '..';
import de from './costs.de.json';
import en from './costs.en.json';

extendCatalogs('costs', { de, en });
