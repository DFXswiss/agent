// The texts of the area `ci` (the task tab "CI" with the checks of the platform's own CI, ADR-691): added to the
// catalogs when the tab's module loads, not with the first load (06-web.md section 12.2). Import this module for its
// effect from every part that shows a `ci.*` text.
import { extendCatalogs } from '..';
import de from './ci.de.json';
import en from './ci.en.json';

extendCatalogs('ci', { de, en });
