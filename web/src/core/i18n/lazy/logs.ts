// The texts of the area `logs` (the log view of test runs): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `logs.*` text.
import { extendCatalogs } from '..';
import de from './logs.de.json';
import en from './logs.en.json';

extendCatalogs('logs', { de, en });
