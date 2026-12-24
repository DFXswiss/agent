// The texts of the area `confirmations` (the settings section of the step confirmations): used only by parts that load with the first signed-in
// screen, so they are added to the catalogs when the first of them loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `confirmations.*` text.
import { extendCatalogs } from '..';
import de from './confirmations.de.json';
import en from './confirmations.en.json';

extendCatalogs('confirmations', { de, en });
