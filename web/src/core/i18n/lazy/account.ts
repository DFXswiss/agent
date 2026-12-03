// The texts of the area `account` (the account section of the settings): used only by lazily loaded screens, so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `account.*` text.
import { extendCatalogs } from '..';
import de from './account.de.json';
import en from './account.en.json';

extendCatalogs('account', { de, en });
