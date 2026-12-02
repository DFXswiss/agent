// The texts of the area `ticketing` (ADR-455: the history tab, custom fields, labels, links, the table view and the
// saved views of the task dashboard): used only by lazily loaded screens, so they are added to the catalogs when the
// first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every
// part that shows a `ticketing.*` text.
import { extendCatalogs } from '..';
import de from './ticketing.de.json';
import en from './ticketing.en.json';

extendCatalogs('ticketing', { de, en });
