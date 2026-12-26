// The texts of the area `github-owner` (the overview page of a GitHub owner, ADR-2895): used only by its lazily loaded
// screens, so they are added to the catalogs when one of them loads (06-web.md section 12.2).
import { extendCatalogs } from '..';
import de from './github-owner.de.json';
import en from './github-owner.en.json';

extendCatalogs('github-owner', { de, en });
