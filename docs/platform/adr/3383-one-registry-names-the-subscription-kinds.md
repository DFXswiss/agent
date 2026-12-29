# ADR-3383: One registry names the subscription kinds, and a check finds every place that treats one apart

Status: Accepted (2026-12-27).

- [KONZEPT](../KONZEPT.md): [E-100](../KONZEPT.md#e-100)
- Deviates from DESIGN.md: no
- Summary: `contracts/subscriptions/kinds.json` is the only place that names a kind of subscription, and hub, runner, agent tool and web read it.
  `scripts/subscription_kinds.py` finds every other place that names or singles out a kind and fails on one a branch adds; what is still to be repaired stands in an allow-list that only shrinks, and the subscription suites run for every registered kind.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Owner order of 2026-12-27 ([E-100](../KONZEPT.md#e-100)): the subscriptions of all agent programs are treated the same in every part of the platform.
  No path, right, limit, state, text or figure may exist for one and not the other, and a technical difference of a provider is hidden behind the same commands, routes, states and screens.
- [ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md) already said on 2026-12-14 that the second program runs exactly like the first.
  Nothing checked it: at the start of this change about 640 places in 138 files of the platform's code named or singled out a kind.
- Every feature was built for the first kind and the second was added later, each time by a new branch, a new query or a second test.

## Decision

1. **One registry.**
   `contracts/subscriptions/kinds.json` holds for each kind its record kind, provider family, agent program, agent name, API key kind and the two names a person reads: `name` for the subscription and `company` for the provider, by whose name its API keys go.
   The hub and the runner each ship a byte copy and the same reader (`agent_hub/subscription_kinds.py`, `agent_runner/subscription_kinds.py`), because neither may import the other; the agent tool uses the runner's.
   The web has a typed twin (`web/src/core/subscriptions/kinds.ts`) that a test compares with the contract.
   No reader exports a name for a single kind, so code can only treat all of them.
2. **Differences of a provider.**
   Code of one provider (an endpoint, a wire format) lives in a module that is found through the registry, by family or program, and answers the same calls as the module of every other provider.
   A table written by hand elsewhere, keyed by kind, stays a finding even when it is complete today: a third kind would be missing in it.
3. **The check.**
   `scripts/subscription_kinds.py` scans `src/agent_hub`, `src/agent_runner`, `src/agent_platform`, `src/agent_guest`, `web/src` and the schemas and lists of `contracts/`.
   It finds a kind in a string, in SQL text, in a catalog key or as an object key, and a kind put together from its parts, in an f-string or a template, with `+`, `+=`, `%` or `format`, also with a field, a conversion or a width (`{0.family}_subscription`, `{0:{1: >1}}_subscription`).
   Its ending may be a constant, also an imported one, and what stands inside a call, a list or another operator is judged by itself.
   It finds a constant or alias that holds some but not all kinds, through imports, and a lookup in a constant table with constant keys (`CREDENTIAL_KINDS[OPENAI]["subscription"]`); and a comparison with the family, program or agent name of some kinds.
   The ending counts as a whole word in each of these forms: `_subscriptions` is none.
   A constant joined with `+` stands for its whole text and for the texts of its parts, so `FAMILY + "/default"` still asks for one provider; of a whole SQL statement only the text counts.
   In Python a name is taken for the constant of the module unless the scan proves that it means something else.
   It is proven for a name that a function, a comprehension or the lines before in a class body bind to something that tells of no kind, no provider and no module, and for one a function imports itself.
   A `:=` in a default, a decorator, a base or an annotation binds its name around the function, class or lambda it belongs to; in a function such a name is uncertain and hides no constant.
   The parameters of a lambda and the `:=` in its body are names of that lambda alone, a class inside a class does not see the fields of the outer one, and `except ... as` takes its name away again behind the handler.
   **In doubt a place is a finding, and a repair of the check never takes one away.**
   Where a name, a sign or a text has several readings, the place is found when one of them makes it one, and a file that has one reading to its end is read.
   Two property tests hold the check to it with generated heads of loops, slashes and names bound again, and `kind_generated.json` keeps what two earlier versions of the script found.
   In every doubtful case the place is a finding and a person decides: a class field of the same name, a parameter with the constant as its default, a loop over the constant, a name that `global`, a loop or a branch binds again.
   The text of a name that is bound again is not certain either: it is unknown or what any of its bindings gives, so a kind may be put together from it.
   Every import that binds a name counts, and so does the constant of the module when a function binds the name it imports once more: together the readings may single out a kind that none of them does alone.
   A kind joined from constant texts is found wherever it is split, also inside the name of its provider, and also when its halves stand in two files.
   In a contract a description, a list of values, a constant value, a pattern, a default or a field name is a finding when it names some of the kinds and not all.
   A list that names every kind is none, also when the branches of a schema (`oneOf`, `anyOf`) share it out.
   `enum` and `const` side by side hold together, so a `const` for one kind is a finding beside an `enum` of all.
   A field that `required` names is a finding when it asks for some of the kinds, unless its declaration there is one already.
   The conditions of `allOf` all apply, so each is read by itself.
   In a script the expressions of a template (`${...}`) are read like any other code.
   One reader goes through each file of `web/src` once and keeps a stack of what is open, so it tells texts, nested templates, comments, regular expressions and the contents of elements apart.
   A file it cannot read to the end fails the check with the line and the reason, on every branch: nothing behind that place would be found.
   A `/` or a `<T> (` that has two readings is no reason to fail: the reader takes the usual one, and the other when the file has no end that way, however many such places there are.
   What a regular expression holds that may be a division is read as code as well.
   The table may be wrapped by `dict` or `MappingProxyType` or joined with `|` or `**`.
   It also finds the codes `first_program…`, `second_program…`, `program_record…` and `org_program…`, and the texts "first program", "second program" and "program record" in English and German.
   It finds the name of one provider as a fixed value as well: in a list of allowed values (`Literal`, a union of texts, the choices of a command), as a default (of an argument, a class field, an option, a lookup, `or`, a conditional expression) and, in the web, as a field (`provider: 'claude'`).
   An object of the web whose keys are all providers is a table of providers, with or without quotes; the colour `claude` of a theme is none.
   A constant, a list or a table keyed by provider names that holds every kind is no finding, and becomes one as soon as the registry grows.
   A condition joined from the conditions of every kind (`SERVING_KIND` of `agent_hub/subscriptions/shared.py`) holds every kind as well.
4. **Excluded by rule, never by an entry.**
   Applied SQL migrations, raise files and records of contract changes are immutable history; generated files follow their source, and the shipped copy of a contract follows the contract.
   Of `contracts/` the records of changes, the fixtures, the vectors, the examples and the registry are not read.
   A schema named after one kind (`contracts/credentials/<kind>.json`) belongs to its provider like the provider's module.
   Comments and docstrings decide nothing.
   The legacy packages know no subscription record, and `agent_doubles` imitates the providers.
5. **The allow-list only shrinks, and a repair never breaks the check.**
   `tests/platform/subscription_kinds/<owner>/` has one small file per source file with the reason and the number of places of each shape of a finding.
   The check fails only on what the branch itself added: more places of a shape in a file than its entry allows (none without an entry) and also more than the merge base with `origin/develop` has there.
   What stands above the list but not above the merge base is a hint with the file and the figures.
   The last line of the output counts these inherited places by the part whose entry names the file, and those of files without an entry apart, so they stay visible until they are repaired.
   The reason: develop moves every few minutes, and with the list alone two pull requests that pass one by one would turn develop, and with it every other branch, red as soon as one adds a place another one's list does not know.
   On develop itself the merge base is the head, so nothing of this fails there; the pull request that added a place failed before its merge.
   The base is read by the scan of the branch with the registry of the base, so a finer scan adds no finding of the branch, and a newly registered kind makes the lists that leave it out findings of the branch that registers it.
   A renamed file is compared with its old name, and its places count under the new one alone.
   In GitHub Actions the checkout is shallow, so the script fetches develop's history there first, without file contents, as `scripts/runner_raises.py` does.
   The base is always the remote-tracking reference (`refs/remotes/origin/develop`), never a branch or a tag of that name.
   Each git command that may fetch, the listing of files and the comparison of renamed files included, may take 60 s; the fetches, the listings and that comparison run up to three times, 5 s and then 15 s apart, and all repeats of one run take 140 s at most.
   A listing that fails is never taken for an empty one.
   When one still takes longer or fails, or no merge base can be found, the list alone decides and the output names the reason, with git's exit code and the end of its error output.
   It counts per file and shape and not per function or constant: with names in the key, a pull request of somebody else that moved or renamed a listed place turned develop red without a conflict and without a new difference.
   Fewer places than listed are no failure but a hint with the command that shortens the list (`--shrink`, which never adds a place): two pull requests that are each green would otherwise turn develop red together when one repairs a place the other lists.
   The price is that a new place in a file with a repaired one stays unseen until the list is shortened, and that a new place that replaces another of the same shape is not told apart; the review sees both.
   Every run also compares the list with the one of the merge base: no entry may be raised, so a new place cannot be made green by listing it in the same change.
   The lint goes on without a merge base and says so; `test_subscription_kinds_ceiling.py` holds the same rule in the heavy suite and fails then.
   One exception: a branch that changes the script itself may also list what the merge base holds already, because a check that finds more finds places nobody could list before.
   A place the branch adds is refused there as well.
   A file the base does not list takes only what other entries give up, so a renamed or split file keeps its places and anything beyond fails even though it is listed.
   A place that moves from one listed file to another listed one is refused as well, because the entry of the second one would have to rise.
   It is repaired with the move, or moves into a file that is not listed yet; the message says so.
   There is no total in the list, so two repairs of different files never change the same line.
   The order is carried out when the list is empty and the check on develop prints no hint.
   An empty list alone proves nothing: a place that reached develop without an entry is only a hint.
   From then on every new exception fails; only a base without the check, where the list begins, is not compared.
6. **It runs in `make platform-lint`.**
   The light consistency tests have no planned second left (`PLANNED_SECONDS` of `tests/platform/test_light_consistency.py`), and the lint runs beside the type check on every pull request, as the checks of migrations and Markdown do.
   The platform check `static` of `.agent/ci.json` starts for a change of any folder the script reads (`AREAS`), so also for one of `web/src` or `contracts` alone (`STATIC_PATHS` of `scripts/agent_ci_check.py`).
   A run takes about 19 s on one core, and about 5 s more when a place stands above the list or the branch changes the script, because only then the code of the merge base is read, once.
   Of the merge base it judges only the files the answer needs, and it parses a file again only when its text differs from the tree.
   The constants are still resolved across all files, so a constant that changes in an imported file counts.
7. **The suites run for every kind.**
   A test takes `subscription_kind` through `each_kind` of `tests/platform/kind_cases.py`.
   Where the code does not treat every kind alike yet, the other kinds are strict expected failures that name who repairs it; the repair makes them pass, which fails the run until the exception is deleted.
   Such a test names the exact outcome of a kind that is still treated apart (`outcome`), and only that one is expected: a broken fixture or another refusal fails the run.
   Nobody writes a second test for another kind.

## A third provider

1. Add its entry to `contracts/subscriptions/kinds.json`, copy the file to `src/agent_hub/subscription_kinds.json` and `src/agent_runner/subscription_kinds.json`, and add the entry to the typed twin of the web.
2. Add its contract schemas and the fixture `contracts/fixtures/credentials/<kind>/valid/oauth-login.json`, and extend the values of the database by a migration.
3. Add its provider module, which answers the calls of the others.

The check then covers its names, and every constant that listed all kinds by hand becomes a finding.
The parametrised suites run for it, and what does not serve it fails.
A test proves both with a made-up kind (`test_a_third_provider_in_the_registry_is_covered_without_further_work`).

`google_subscription` exists only as a record under the key of the executor and is no subscription a person or an organization holds here; it joins the registry when it becomes one.

## What a static check cannot find

The review looks for these:

- a difference behind a flag or a parameter (`program=True`), a value of a column that means one kind without its name (`source = 'program'`), or a missing value that means the first program;
- a kind joined by a call (`"_".join((family, "subscription"))`, in the web `family.concat('_subscription')`) or filled in whole (`"%s%s" % (family, ENDING)`);
- a kind whose ending the check does not follow: one in a local variable, a choice (`ENDING if new else ""`) or, in the web, behind a namespace (`names.ENDING`), and one cut elsewhere (`family + "_" + WORD`) in a file that shows no other word of the topic;
- a kind that `%` or `format` fills inside the name of its provider (`"%sude_subscription"`), and the exact number of kinds in a text with more than 256 readings, which the check still reports as a place;
- a name of the web that hides an imported constant: the check takes it for the constant;
- a kind held in an attribute of an object, read from the database or put together from parts that are not constants;
- a lookup by a call (`CREDENTIAL_KINDS.get(family)`), one in a table made of keywords or pairs (`dict(first=...)`) and one in a table of the web (`KINDS['claude']`);
- in the web a comparison through a local variable that holds the name of a provider, and a question to a set or a position (`NAMES.has(family)`, `NAMES.indexOf(family)`); `NAMES.includes(family)` is found;
- a constant made by a call (`FIRST_KINDS = tuple(CREDENTIAL.values())`): the check finds its declaration and not its uses;
- a constant that names every kind and still treats them differently (`OWN_RECORD` asks one kind alone for `is_primary`): the check finds the parts in its declaration and not its uses;
- a query without a condition on the kind that serves one kind only through its joins, and what applied migrations left in the database;
- a neutral name for one kind (`FIRST_PROGRAM_API = 6`), and an import re-exported under another name;
- the name of one provider that a constant only declares (`FIRST_FAMILY = 'claude'`): a provider's own module has to state its name, so the check finds the uses of the constant and not its declaration;
- such a name as a positional argument (`useState('claude')`), as a returned value, inside a longer text such as SQL or a command line, as an attribute of a web element (`look="claude"`), and in Python as a field or a keyword (`{"family": "openai"}`), which a provider's own module writes as well;
- a table with a key for one provider among other keys, and one that has every provider today beside the registry (`PROVIDERS` in `web/src/core/subscriptions/subscriptions.ts`), which the check finds only once a third provider is registered;
- a difference between two schemas in `contracts/` that names no kind, or between two provider modules that both answer the call;
- a single API key kind: the order is about subscriptions, so the scan leaves these alone.

## Consequences

- A sentence of an older decision record that gives one kind a path, right, limit, state, text or figure of its own is superseded; the change that repairs the place amends it.
- The hub and the runner accept the credential kinds of the registry (`crypto/credential.py`), so a registered kind can be sealed without a change of these lists.
- An entry of the allow-list names its owner: part A choosing, placing and running sessions, and quota; part B personal subscriptions, login, renewal and the shape of the API; part C the value overview, the hourly chart, the web texts and the audit; part D the records of an organization's subscriptions.
