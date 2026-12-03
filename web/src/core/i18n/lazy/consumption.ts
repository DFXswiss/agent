// The texts of the area `consumption` (ADR-477: the tab "Consumption" and the line of the tab "Details"): used only by
// the lazily loaded task page, so they are added to the catalogs when it loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `consumption.*` text.
import { extendCatalogs } from '..';
import de from './consumption.de.json';
import en from './consumption.en.json';

extendCatalogs('consumption', { de, en });
