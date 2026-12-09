// The texts of the area `tickets` (the ticket fields of a task: person, topic, urgency, status and GitHub repository;
// the capture and start forms, the panel of the task page, the filters and the columns of the task overview): used only
// by lazily loaded screens and task tabs, so they are added to the catalogs when the first of them loads, not with the
// first load (06-web.md section 12.2). Import this module for its effect from every part that shows a `tickets.*` text.
import { extendCatalogs } from '..';
import de from './tickets.de.json';
import en from './tickets.en.json';

extendCatalogs('tickets', { de, en });
