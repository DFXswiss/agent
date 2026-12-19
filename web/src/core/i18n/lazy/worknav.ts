// The texts of the area `worknav` (the navigation of work management: the topics, the shell of a topic's views, the
// header search and "Create"; ADR-906 section 10, WM-18): shown only while the hub has work management on, so they are
// added to the catalogs when the first part that shows one loads (06-web.md section 12.2). A later package that
// registers a view of a topic (`ui/work/topicViews.tsx`) adds the label of its view here, so the sidebar and the page
// bar name every view without waiting for its chunk. Import this module for its effect from every part that shows a
// `worknav.*` text.
import { extendCatalogs } from '..';
import de from './worknav.de.json';
import en from './worknav.en.json';

extendCatalogs('worknav', { de, en });
