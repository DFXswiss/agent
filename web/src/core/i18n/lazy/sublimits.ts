// The texts of the area `sublimits` (the page "Refusals and limits" of one subscription of "My subscriptions",
// SUB-LIMITS): used only by that lazily loaded page and the link to it, so they are added to the catalogs when it loads
// (06-web.md section 12.2). Import this module for its effect from every part that shows a `sublimits.*` text.
import { extendCatalogs } from '..';
import de from './sublimits.de.json';
import en from './sublimits.en.json';

extendCatalogs('sublimits', { de, en });
