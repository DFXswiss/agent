// The texts of the area `repos` (the repository overview, ADR-1035): used only by its lazily loaded screens, so they
// are added to the catalogs when one of them loads (06-web.md section 12.2). The navigation label of the first load
// is `shell.page.repos`.
import { extendCatalogs } from '..';
import de from './repos.de.json';
import en from './repos.en.json';

extendCatalogs('repos', { de, en });
