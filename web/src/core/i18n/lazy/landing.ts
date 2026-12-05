// The texts of the area `landing` (the public landing page at `/`, KONZEPT E-42): used only by the landing page's own
// lazily loaded chunk, so they are added to the catalogs when it loads, not with the first load (06-web.md sections
// 2.4a and 12.2). Import this module for its effect from every part that shows a `landing.*` text.
import { extendCatalogs } from '..';
import de from './landing.de.json';
import en from './landing.en.json';

extendCatalogs('landing', { de, en });
