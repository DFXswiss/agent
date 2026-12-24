// The texts of the area `home` (the start page and the parts that share its texts): used only by parts that load with the first signed-in
// screen, so they are added to the catalogs when the first of them loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `home.*` text.
import { extendCatalogs } from '..';
import de from './home.de.json';
import en from './home.en.json';

extendCatalogs('home', { de, en });
