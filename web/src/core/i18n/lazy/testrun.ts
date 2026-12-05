// The texts of the area `testrun` (the test runs of a session: chat item, operation card, work VM panel): used only
// by lazily loaded parts, so they are added to the catalogs when the first of them loads, not with the first load
// (06-web.md section 12.2). Import this module for its effect from every part that shows a `testrun.*` text.
import { extendCatalogs } from '..';
import de from './testrun.de.json';
import en from './testrun.en.json';

extendCatalogs('testrun', { de, en });
