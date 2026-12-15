// The texts of the area `github` (the settings section "GitHub", the company accounts, the identity of a task, the
// waiting cards of the chat and the hint of the composer): used only by lazily loaded parts, so they are added to the
// catalogs when the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its
// effect from every part that shows a `github.*` text; the navigation label of the first load is the area `githubnav`.
import { extendCatalogs } from '..';
import de from './github.de.json';
import en from './github.en.json';

extendCatalogs('github', { de, en });
