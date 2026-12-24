// The texts of the area `topicconfig` (a topic's settings, ADR-906 sections 1, 2 and 10; work package WM-19b): used
// only by the lazily loaded view of a topic's settings and the full list of its types, so they are added to the
// catalogs when the first of them loads (06-web.md section 12.2). Import this module for its effect from every part
// that shows a `topicconfig.*` text.
import { extendCatalogs } from '..';
import de from './topicconfig.de.json';
import en from './topicconfig.en.json';

extendCatalogs('topicconfig', { de, en });
