// The texts of the area `deploy` (the approval page of a production deploy request, ADR-849 section 7): used only by
// the lazily loaded page, so they are added to the catalogs when it loads, not with the first load (06-web.md section
// 12.2).
import { extendCatalogs } from '..';
import de from './deploy.de.json';
import en from './deploy.en.json';

extendCatalogs('deploy', { de, en });
