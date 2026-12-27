EN:
The overview of the repositories and the page of one repository show 10 entries each and one link with the hub's total to the page of the whole list, which keeps the filters.
The hub filters, orders and counts, so a page loads only what it shows.
The new list page of a repository's pull requests reads 50 at a time while scrolling.
The search of the overview opens the list page, because it looks through all repositories.

DE:
Die Übersicht der Repositories und die Seite eines Repositorys zeigen je 10 Einträge und einen Link mit der Gesamtzahl des Hubs zur Seite der ganzen Liste, der die Filter mitnimmt.
Der Hub filtert, ordnet und zählt, also lädt eine Seite nur, was sie zeigt.
Die neue Listenseite der Pull Requests eines Repositorys liest beim Scrollen je 50.
Die Suche der Übersicht öffnet die Listenseite, weil sie alle Repositories durchsucht.

## Production impact
- Running processes: the web client and the hub's list of page addresses - one address is added, no read route changes
- Customers and partners: both pages show 10 entries and a link in place of the whole list
- Data changes: none - no migration and no write
- Deploy concerns: none known - client and hub ship in one image
- Who has to act after the merge: nobody - the hub merges into develop by itself

## Depends on
- Companion PRs: https://github.com/DFXswiss/agent/pull/2819 (the shared list) and https://github.com/DFXswiss/agent/pull/2856 (the hub's answers)
- PRs touching the same files or functions: the web part of the pull request page adds an address in the same lists - to be checked again before this is opened
- Merge order: after DFXswiss/agent#2819 and DFXswiss/agent#2856

<details>

### Decisions

- **No hub part of its own.** #2856 answers what the pages need (`limit`, `show`, `sort`, `repos_total`, `total`), so the earlier hub draft of this part is dropped.
- **The page of one repository is a page of its own, not the list page.** The rule in 06-web.md section 5.5b asks for ten pull requests and a list page, so `/o/:org/repos/:owner/:name/pulls` is new.
- **The search of the overview opens the list page**, as on the workgroup's page of the pull requests. The hub takes no search text.
- **The author is typed by name.** Before, the page offered the authors of up to 1000 loaded pull requests. With ten loaded, such a choice would leave most of them out without saying so.
- **The filter of the counted pull requests stays.** `counted` goes to the hub with the other filters, and the rows of one filter never stand under another.
- **Above 1,000 the link says "more than 1,000"**, because the hub counts no further.
- **A live update reads the pages the list holds again**, so a reader further down keeps the place.
- **The list page of the repositories no longer repeats the note of the blocked ones**: each row names its red branch, and the filter shows them alone.

### Not run yet

- No test, lint, format or type check has run on this change.
- `GET /o/{org}/repos/{owner}/{name}/pulls` is not measured; its row in `docs/platform/measurements/response-times.csv` is entered by a real run before this is ready.

</details>
