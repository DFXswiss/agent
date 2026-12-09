// The texts of the area `security` (the anonymous security page, 06-web.md section 10.5): used only by its lazily loaded
// screen, so they are added to the catalogs when it loads, not with the first load (06-web.md section 12.2). Import this
// module for its effect from every part that shows a `security.*` text; the label of its link in the footer and the
// "More" sheet, in the first load, is the area `securitynav`.
import { extendCatalogs } from '..';
import de from './security.de.json';
import en from './security.en.json';

extendCatalogs('security', { de, en });
