// The texts of the area `release` (the card "Production release" and the inline enrollment of the release approval
// keys): used only by lazily loaded parts, so they are added to the catalogs when the first of them loads, not with the
// first load (06-web.md section 12.2).
import { extendCatalogs } from '..';
import de from './release.de.json';
import en from './release.en.json';

extendCatalogs('release', { de, en });
