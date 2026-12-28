"""ADR-3826: the hub's copy of DFXswiss/backend's `scripts/db-schema/pr-check.js`.

Every case of that repository's `pr-check.test.js` stands here as a row of a table, in the order of its file, with the
name of its `describe` and `test`; then the workflow's treatment of a cut list and of another base (`judge`), the
lifecycle without the judged workflow (`lifted`), and a text of 64 KiB built against each scan that the JavaScript
writes as a regular expression.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge.rules import database_notice
from agent_hub.automerge.rules.database_notice import MARKER, evaluate, judge, lifted

ENTITY = "src/subdomains/core/payment/entities/buy-crypto.entity.ts"
REPOSITORY = "src/subdomains/core/payment/repositories/buy-crypto.repository.ts"
SERVICE = "src/subdomains/core/payment/services/buy-crypto.service.ts"
SPEC = "src/subdomains/core/payment/services/buy-crypto.service.spec.ts"
MIGRATION = "migration/1710000000000-add-column.js"
TRUNCATED = "src/(file list truncated by the GitHub API).ts"
BARE = MARKER.replace("\ufe0f", "")
NO_PATCH = object()


def changed(filename: str, patch: Any = NO_PATCH) -> dict[str, Any]:
    file: dict[str, Any] = {"filename": filename, "status": "modified"}
    if patch is not NO_PATCH:
        file["patch"] = patch
    return file


def added(line: str) -> str:
    return f"+{line}\n"


def triggered(filename: str, patch: Any = NO_PATCH) -> tuple[str, Any, Any, tuple[bool, bool, tuple[str, ...]]]:
    return ("", [changed(filename, patch)], None, (True, False, (filename,)))


def quiet(filename: str, patch: Any = NO_PATCH) -> tuple[str, Any, Any, tuple[bool, bool, tuple[str, ...]]]:
    return ("", [changed(filename, patch)], None, (False, True, ()))


ENTITY_FILE = changed(MIGRATION, "")
HUNK_FILE = changed(MIGRATION, "@@ -1 +1 @@\n+x")
PLAIN = changed(SERVICE, added('const label = "buy";'))
REQUIRED_OK = (True, True, (MIGRATION,))
REQUIRED_HELD = (True, False, (MIGRATION,))
QUIET = (False, True, ())


def needs(body: str, ok: bool, file: dict[str, Any] = HUNK_FILE) -> tuple[str, Any, Any, Any]:
    """A row that compares only `ok`, as the JavaScript test does with `.ok`."""
    return (body, [file], ok, None)


def full(body: str, result: tuple[bool, bool, tuple[str, ...]], file: dict[str, Any] = ENTITY_FILE) -> Any:
    return (body, [file], None, result)


REALUNIT = "src/subdomains/supporting/realunit/realunit.service.ts"
REALUNIT_CONTENT = "\n".join(
    [
        "import { EntityManager, In, IsNull, Raw } from 'typeorm'",
        "import { RealUnitTransferRequestRepository } from './repositories/realunit-transfer-request.repository'",
    ]
)
REALUNIT_PATCH = "\n".join(
    [
        "@@ -166,6 +166,7 @@",
        " import { KycLevelRequiredException, RegistrationRequiredException } from './exceptions/buy-exceptions';",
        " import { AktionariatRegistration } from './entities/aktionariat-registration.entity';",
        " import { PriceSourceUnavailableException } from './exceptions/price-source-unavailable.exception';",
        "+import { RecipientNotRegisteredException } from './exceptions/realunit-transfer-recipient.exception';",
        " import { AccountSnapshot, RealUnitAccountCache, RealUnitSwrCache } from './realunit-account.cache';",
        " import { RealUnitDevService } from './realunit-dev.service';",
        " import { evaluateRealUnitOnboarding } from './realunit-geo-filter';",
        "@@ -3532,4 +3533,4 @@",
        "     // Recipient must be a registered RealUnit shareholder (global by wallet address; fail closed)",
        "     if (!(await this.isRegisteredShareholderAddress(toAddress))) {",
        "-      throw new BadRequestException('Recipient is not a registered RealUnit shareholder');",
        "+      throw new RecipientNotRegisteredException();",
        "     }",
        "@@ -3642,5 +3643,5 @@",
        "     // 7. Recipient must still be a registered RealUnit shareholder (re-check stored toAddress so a",
        "     // deactivation between prepare and confirm cannot be paid). Status stays CREATED if this throws.",
        "     if (!(await this.isRegisteredShareholderAddress(transferRequest.toAddress))) {",
        "-      throw new BadRequestException('Recipient is not a registered RealUnit shareholder');",
        "+      throw new RecipientNotRegisteredException();",
        "     }",
    ]
)


def with_content(filename: str, patch: str, content: str) -> dict[str, Any]:
    return {"filename": filename, "status": "modified", "patch": patch, "content": content}


def plain_content(filename: str, content: str) -> dict[str, Any]:
    return with_content(filename, added('  const label = "x";'), content)


SERVICE_LINES = [
    'dataSource.createQueryBuilder(User, "u")',
    "connection.getRepository(User)",
    "@InjectRepository(User)",
    'legacy.query("select 1")',
]
RECEIVER_LINES = [
    "this.buyCryptoRepo.findOneBy({ id })",
    "this.buyCryptoRepo.find({ where: { id } })",
    "userRepository.save(row)",
    "userRepository.insert(row)",
    "userRepository.update(id, row)",
    'userRepository.upsert(row, ["id"])',
    "userRepository.delete(id)",
    "userRepository.softDelete(id)",
    "userRepository.restore(id)",
    "userRepository.remove(row)",
    'userRepository.increment({ id }, "rev", 1)',
    'userRepository.decrement({ id }, "rev", 1)',
    "userRepository.count()",
    "userRepository.countBy({ id })",
    "userRepository.existsBy({ id })",
    'userRepository.sum("amount")',
    'userRepository.average("amount")',
    'userRepository.minimum("amount")',
    'userRepository.maximum("amount")',
    'userRepository.createQueryBuilder("buy")',
    'userRepository.query("select 1")',
    "manager.save(row)",
    "entityManager.updateOne(id, row)",
    "queryRunner.manager.save(row)",
    'queryRunner.sum("amount")',
    'QueryRunner.average("amount")',
    "foo.repo.find()",
    "foo.repository.insert(row)",
    "manager.transaction(async () => {})",
    "const rows = await em.find(User)",
    "userRepository?.save(row)",
    "userRepository!.save(row)",
    "userRepository.recover(row)",
    "userRepository.clear()",
    "userRepository.softRemove(row)",
    "queryRunner.startTransaction()",
    "queryRunner.commitTransaction()",
    "queryRunner.rollbackTransaction()",
    "manager.createQueryRunner()",
]
OTHER_CALLS = [
    "map.delete(id)",
    "map.update(id, value)",
    'cacheManager.get("x")',
    "items.clear()",
    "cache.recover(x)",
    "items.filter((row) => row.id)",
]
WARNING = "\u26a0\ufe0f"


def _cases() -> list[Any]:  # noqa: PLR0915 - one table in the order of `pr-check.test.js`
    rows: list[Any] = []

    def add(name: str, *found: Any) -> None:
        rows.extend(pytest.param(*row, id=f"{name}-{index}") for index, row in enumerate(found))

    # describe('filename triggers')
    add(
        "a migration script triggers, including one named seed.js",
        *(triggered(name, "") for name in ("migration/1710000000000-add-column.js", "migration/seed.js")),
    )
    add(
        "entities, repositories, docs, seed scripts and specs are not migrations",
        *(
            quiet(name, "")
            for name in (
                ENTITY,
                "src/buy-crypto.entity.ts",
                REPOSITORY,
                "src/buy-crypto.repository.ts",
                "docs/database/README.md",
                "docs/database/tables/buy_crypto.md",
                "migration/seed/001-init.js",
                "migration/seed/fiat/banks.js",
                "migration/1710000000000-add-column.ts",
                "migrations/1710000000000-add-column.js",
                "docs/database-notes/README.md",
                "lib/buy-crypto.entity.ts",
                SPEC,
                "src/buy-crypto.entity.spec.ts",
                "src/buy-crypto.repository.spec.ts",
                SERVICE,
            )
        ),
    )
    once = [
        changed(MIGRATION, ""),
        changed("migration/seed/001-init.js", added("manager.save({});")),
        changed(SERVICE, added("connection.getRepository(User);")),
        changed(MIGRATION, ""),
        changed(ENTITY, ""),
        changed("docs/database/tables/asset.md", ""),
    ]
    add("only the migration is reported, once", ("", once, None, REQUIRED_HELD))

    # describe('service patches are not migrations')
    add(
        "literal database access on a service line is not a migration",
        *(
            row
            for line in SERVICE_LINES
            for row in (quiet(SERVICE, added(f"  {line};")), quiet(SERVICE, f"-{line};\n"))
        ),
    )
    add(
        "calls on a repository-like receiver are not a migration",
        *(quiet(SERVICE, added(f"  {line};")) for line in RECEIVER_LINES),
    )
    add(
        "map.delete and other non-database calls do not trigger",
        *(quiet(SERVICE, added(f"  {line};")) for line in OTHER_CALLS),
    )
    spec = changed(
        SPEC,
        "\n".join(
            ["+this.buyCryptoRepo.findOneBy({ id });", "+connection.getRepository(User);", '+legacy.query("select 1");']
        ),
    )
    context = changed(
        SERVICE,
        "\n".join(
            [
                "diff --git a/src/buy-crypto.service.ts b/src/buy-crypto.service.ts",
                "--- a/src/buy-crypto.service.ts",
                "+++ b/src/buy-crypto.service.ts",
                "@@ -1,3 +1,3 @@",
                " context manager.save(row);",
                '+const label = "buy";',
            ]
        ),
    )
    add(
        "a spec and a hunk with database context are not migrations",
        ("", [spec], None, QUIET),
        ("", [spec, context], None, QUIET),
    )
    add(
        "an absent patch on a service is not a migration",
        quiet(SERVICE),
        ("", [changed(SERVICE, None)], None, QUIET),
        quiet(SPEC),
        quiet(SERVICE, ""),
    )
    add(
        "a non-TypeScript file is not scanned for database access",
        quiet("scripts/db-schema/generate.js", added("manager.save(row);")),
    )

    # describe('marker')
    add(
        "a visible marker satisfies a required check, including the selector-less line",
        *(
            full(body, REQUIRED_OK)
            for body in (MARKER, f"  {MARKER}  ", BARE, f"intro\n{MARKER}\r\n", f"{MARKER}\nmore")
        ),
    )
    add(
        "no triggers is ok with or without the marker",
        ("", [PLAIN], None, QUIET),
        (MARKER, [PLAIN], None, QUIET),
        (None, [], None, QUIET),
    )
    add(
        "a marker that is not the whole line does not count",
        *(full(body, REQUIRED_HELD) for body in (f"Note: {MARKER}", f"{MARKER} thanks", f"**{MARKER}**")),
    )
    rest = MARKER[len(WARNING) + 1 :]
    add(
        "a code span between the two notice icons does not count",
        full(f"{WARNING} `not the notice`{rest}", REQUIRED_HELD),
    )
    add("a trailing code span after the exact marker still counts", full(f"{MARKER}`not the notice`", REQUIRED_OK))
    add(
        "a marker only inside details, a fence or a comment is hidden",
        *(
            full(body, REQUIRED_HELD)
            for body in (
                f"<details>\n{MARKER}\n</details>",
                f"<DETAILS open>\n{MARKER}\n</DETAILS>",
                f"<Details>\n  <DETAILS>\n{MARKER}\n  </details>\n</DETAILS>",
                f"<details><details>{MARKER}</details></details>",
                "```\n" + MARKER + "\n```",
                "```md\n" + MARKER + "\n```",
                "~~~\n" + MARKER + "\n~~~",
                f"   ```\n{MARKER}\n   ```",
                f"<!-- {MARKER} -->",
                f"<!--\n{MARKER}\n-->",
                f"<!-- <details>\n{MARKER}\n</details> -->",
            )
        ),
    )
    copies = "\n".join(
        [
            "<details>",
            "<details>",
            MARKER,
            "</details>",
            "</details>",
            "```",
            MARKER,
            "```",
            f"<!-- {MARKER} -->",
            MARKER,
        ]
    )
    add("a visible marker still counts when another copy is hidden", full(copies, REQUIRED_OK))
    add(
        "text around a disclosure stays visible and a hidden marker does not leak",
        needs(f"<details>\nbefore {MARKER}\n</details>", False, ENTITY_FILE),
        needs("\n".join(["before", "<details>", MARKER, "</details>", "after"]), False, ENTITY_FILE),
        needs("\n".join(["<details>", "secret", "</details>", MARKER]), True, ENTITY_FILE),
    )
    add(
        "a closing tag inside an inline code span does not end the disclosure",
        full(f"<details>\n`</details>`\n\n{MARKER}\n\n</details>", REQUIRED_HELD),
    )
    add(
        "a double-backtick span hides a closing tag the same way",
        full(f"<details>\n``</details>``\n\n{MARKER}\n\n</details>", REQUIRED_HELD),
    )
    add(
        "an indented code block hides a closing tag",
        full(f"<details>\n\n    </details>\n\n{MARKER}\n\n</details>", REQUIRED_HELD),
    )
    add(
        "a tab-indented code block hides a closing tag",
        full(f"<details>\n\n\t</details>\n\n{MARKER}\n\n</details>", REQUIRED_HELD),
    )
    add("a visible marker still counts beside an inline code span", full(f"text `code` here\n{MARKER}", REQUIRED_OK))
    add("a marker on a lazy continuation line stays visible", full(f"intro\n    {MARKER}", REQUIRED_OK))
    add(
        "an indented marker after a heading is code and does not count",
        *(
            needs(body, False, ENTITY_FILE)
            for body in (f"# Notice\n    {MARKER}", f"# Notice\n\t{MARKER}", f"### Notice\n    {MARKER}")
        ),
    )
    add(
        "an indented marker after a thematic break is code and does not count",
        *(
            needs(body, False, ENTITY_FILE)
            for body in (f"---\n    {MARKER}", f"***\n    {MARKER}", f"- - -\n\t{MARKER}", f"Notice\n---\n    {MARKER}")
        ),
    )
    add("a marker on its own line after a thematic break stays visible", needs(f"---\n{MARKER}", True, ENTITY_FILE))
    add(
        "an indented marker after a setext underline is code and does not count",
        *(
            needs(body, False, ENTITY_FILE)
            for body in (
                f"Notice\n=\n    {MARKER}",
                f"Notice\n===\n    {MARKER}",
                f"Notice\n-\n    {MARKER}",
                f"Notice\n--\n\t{MARKER}",
                f"Notice\n ===\n    {MARKER}",
            )
        ),
    )
    add(
        "an underline with no paragraph above it leaves the indented marker visible",
        *(
            needs(body, True, ENTITY_FILE)
            for body in (f"===\n    {MARKER}", f"--\n    {MARKER}", f"=\n\t{MARKER}", f"Notice\n\n===\n    {MARKER}")
        ),
    )
    add(
        "a marker on its own line after a setext underline stays visible",
        needs(f"Notice\n===\n{MARKER}", True, ENTITY_FILE),
    )
    add("a marker on its own line after a heading stays visible", needs(f"# Notice\n{MARKER}", True, ENTITY_FILE))

    # describe('edits inside an existing database call are not migrations')
    add(
        "an edited where line in a query builder chain is not a migration",
        quiet(
            "src/subdomains/x/y.service.ts",
            "@@ -10,5 +10,5 @@\n     const rows = await this.repo\n       .createQueryBuilder('b')\n"
            "-      .where('b.id = :id', { id })\n+      .where('b.uid = :id', { id })\n       .getMany();",
        ),
    )
    add(
        "a find option on its own is not a migration",
        *(
            quiet(SERVICE, added(line))
            for line in (
                "  where: { id },",
                '  order: { id: "ASC" },',
                '  select: ["id"],',
                '  lock: { mode: "pessimistic_write" },',
            )
        ),
    )
    add(
        "an option name inside a longer word does not trigger",
        *(
            quiet(SERVICE, added(line))
            for line in (
                "  // sent anywhere: the note",
                "  unlock: true,",
                "  reorder: rows,",
                "  preselect: true,",
                "  Unlike(rows)",
            )
        ),
    )
    add(
        "an edited option inside repo.find is not a migration",
        quiet(
            "src/subdomains/x/y.service.ts",
            "@@ -10,7 +10,7 @@\n     return this.repo.find({\n       where: {\n         user: { id },\n"
            "-        status: 'A',\n+        status: 'B',\n       },\n     });",
        ),
    )
    add(
        "an edited line next to non-database context does not trigger",
        quiet(
            "src/subdomains/x/y.service.ts",
            "@@ -1,3 +1,3 @@\n const a = 1;\n-const b = 2;\n+const b = 3;\n const c = map.delete(a);",
        ),
    )
    add(
        "database access in another hunk of the same file is not a migration",
        quiet(
            "src/subdomains/x/y.service.ts",
            "@@ -1,2 +1,2 @@\n const rows = await this.repo.find();\n const x = 1;\n"
            "@@ -40,2 +40,2 @@\n const a = 1;\n-const b = 2;\n+const b = 3;",
        ),
    )

    # describe('renamed files')
    moved = {
        "filename": "scripts/old-migration.js",
        "previous_filename": "migration/1-add.js",
        "status": "renamed",
        "patch": "",
    }
    add(
        "a migration renamed out of migration/ still triggers",
        ("", [moved], None, (True, False, ("scripts/old-migration.js",))),
    )
    entity_moved = {
        "filename": "src/x/a.ts",
        "previous_filename": "src/x/a.entity.ts",
        "status": "renamed",
        "patch": "",
    }
    add("an entity renamed away from entity.ts does not trigger", ("", [entity_moved], None, QUIET))
    add("a truncated file list requires the notice", triggered(TRUNCATED))

    # describe('unclosed hide regions')
    add("a marker after an unclosed <details> is not visible", needs(f"x\n<details>\n\n{MARKER}\n", False))
    add("a marker after an unclosed HTML comment is not visible", needs(f"x\n<!--\n\n{MARKER}\n", False))

    # describe('more database access forms are not migrations')
    add(
        "is not a migration",
        *(
            quiet("src/subdomains/x/y.service.ts", added(line))
            for line in (
                "await this.dataSource.transaction(async (m) => m.save(row));",
                "const runner = this.dataSource.createQueryRunner();",
                "return qb.getMany();",
                "const [rows, count] = await query.getManyAndCount();",
                '.andWhere("b.status = :s", { s })',
                '.leftJoinAndSelect("b.user", "u")',
                "return this.userRepository",
                'connection.query("select 1")',
            )
        ),
    )

    # describe('details tag without a closing angle bracket')
    add("a bare <details at the end of a line hides the marker", needs(f"<details\n{MARKER}\n</details>", False))
    add("a marker before such a block stays visible", needs(f"{MARKER}\n\n<details\nhidden\n</details>", True))

    # describe('round six detection cases')
    add(
        "a removed line starting with -- after the hunk header is a change",
        quiet("src/subdomains/x/y.service.ts", "@@ -1,3 +1,2 @@\n await this.repo.query(`\n--- SELECT 1\n `);"),
    )
    service_moved = {
        "filename": "docs/old-service.md",
        "previous_filename": "src/x/y.service.ts",
        "status": "renamed",
        "patch": "@@ -1 +1 @@\n-  await this.repo.save(row);\n+  text",
    }
    add(
        "a renamed service is not a migration",
        ("", [service_moved], None, QUIET),
        ("", [{**service_moved, "patch": None}], None, QUIET),
    )
    add(
        "a changed query-builder or receiver line is not a migration",
        *(
            quiet("src/subdomains/x/y.service.ts", added(f"      {line}"))
            for line in (
                '.where("b.id = :id", { id })',
                '.orderBy("b.id", "DESC")',
                ".take(10)",
                '.from("user")',
                ".execute()",
                '.select("u.id")',
                ".limit(10)",
                "this.connection",
                "em",
            )
        ),
    )
    add("cache managers are not databases", quiet(SERVICE, added("  await this.cacheManager.save(key, value);")))

    # describe('names shared with ordinary JavaScript')
    add(
        "Buffer.from is not database access",
        quiet(
            "src/integration/lightning/lightning-client.ts",
            added("dest: Buffer.from(publicKey, 'hex').toString('base64'),"),
        ),
    )
    add(
        "a contract execute is not database access",
        quiet(
            "src/integration/blockchain/arbitrum/arbitrum-client.ts",
            added("await l2ToL1Messages[0].execute(this.provider);"),
        ),
    )
    add(
        "a query builder name on its own is not database access",
        quiet(SERVICE, added("return qb.from(User);")),
        quiet(SERVICE, added("page.limit(10);")),
        quiet(SERVICE, added("rows.select(column);")),
    )
    add(
        "the same calls on a database receiver are not a migration",
        quiet(SERVICE, added("await em.from('user');")),
        quiet(SERVICE, added("await this.userRepository.execute();")),
    )

    # describe('a fence inside a hidden region')
    add("a fence opened inside an HTML comment does not hide the notice", needs(f"<!--\n```\n-->\n{MARKER}", True))
    add(
        "a comment that closes on a fence line leaves the following notice visible",
        needs(f"<!--\n``` -->\n{MARKER}", True),
    )
    add("a notice before that closer stays hidden", needs(f"<!--\n{MARKER}\n``` -->", False))
    add(
        "a fence opened inside a disclosure does not hide the notice after it",
        needs(f"<details>\n```\n</details>\n{MARKER}", True),
    )
    add(
        "a disclosure that closes on a fence line leaves the following notice visible",
        needs(f"<details>\n```</details>\n{MARKER}", True),
    )
    add(
        "a comment that closes on a fence line inside a disclosure leaves the notice visible",
        needs(f"<details>\n<!--\n``` -->\n</details>\n{MARKER}", True),
    )
    add(
        "a notice before a closer on a fence line inside a disclosure stays hidden",
        needs(f"<details>\n{MARKER}\n```</details>", False),
    )
    add(
        "a fence after the blank line that ends the html block hides the notice",
        needs(f"<details>\n\n```\n</details>\n{MARKER}", False),
    )
    add(
        "a notice after a closed fence and the real disclosure end is visible",
        needs(f"<details>\n\n```\ncode\n```\n</details>\n{MARKER}", True),
    )
    add(
        "an unclosed comment inside a fence does not hide the notice after the fence",
        needs(f"```\n<!--\n```\n{MARKER}", True),
    )
    add(
        "a backtick fence whose info contains a backtick does not hide the notice",
        needs(f"``` `not a fence`\n{MARKER}", True),
    )
    add(
        "a real fence after that line still hides the notice inside it",
        needs(f"``` `not a fence`\n```\n{MARKER}\n```", False),
    )
    add(
        "a tilde fence may carry a backtick in its info and still hides the notice",
        needs(f"~~~ `info`\n{MARKER}\n~~~", False),
    )

    # describe('find options are not migrations')
    add(
        "an edited relations line inside repo.find is not a migration",
        quiet(
            "src/subdomains/core/accounting/services/ledger-cutover.service.ts",
            "@@ -314,7 +314,7 @@\n     // comment\n     // comment\n     // comment\n"
            "-      relations: { cryptoInput: true },\n"
            "+      relations: { cryptoInput: { paymentLinkPayment: true } },\n"
            "     });\n     this.liability(rows);",
        ),
    )
    add(
        "a changed TypeORM operator is not a migration",
        quiet(SERVICE, added("      status: In([Status.A, Status.B]),")),
    )

    # describe('schema decorators and container fences')
    add(
        "a changed @Column in a shared base class is not a migration",
        quiet("src/shared/models/blockchain-address.ts", added("  @Column({ length: 256, nullable: true })")),
        quiet("src/shared/models/blockchain-address.ts", added("  @DeleteDateColumn()")),
    )
    add(
        "a marker inside a fence in a list item is hidden",
        needs(f"- example:\n  ```text\n  {MARKER}\n  ```", False),
        needs(f"> ```\n> {MARKER}\n> ```", False),
    )
    add("a marker after a closed list fence is visible", needs(f"- example:\n  ```text\n  x\n  ```\n\n{MARKER}", True))

    # describe('file text does not require the notice')
    add(
        "file text does not require the notice",
        ("", [plain_content(SERVICE, "import { Repository } from 'typeorm';\nexport class S {}")], None, QUIET),
        ("", [plain_content(SERVICE, "import { getRepository } from 'typeorm';\nexport class S {}")], None, QUIET),
        ("", [plain_content("src/config/config.ts", "import { LoggerOptions } from 'typeorm';")], None, QUIET),
        ("", [with_content(REALUNIT, REALUNIT_PATCH, REALUNIT_CONTENT)], None, QUIET),
        (
            "",
            [
                with_content(
                    REALUNIT,
                    "\n".join([REALUNIT_PATCH, "@@ -1,0 +1,1 @@", "+import { In } from 'typeorm'"]),
                    REALUNIT_CONTENT,
                )
            ],
            None,
            QUIET,
        ),
        (
            "",
            [
                with_content(
                    REALUNIT,
                    "\n".join([REALUNIT_PATCH, "@@ -20,0 +20,1 @@", '+      .andWhere("b.status = :s", { s })']),
                    REALUNIT_CONTENT,
                )
            ],
            None,
            QUIET,
        ),
        quiet(SERVICE, "\n".join(["@@ -1,0 +1,3 @@", "+import {", "+  In,", "+} from 'typeorm'"])),
        quiet(SERVICE, "\n".join(["@@ -1,3 +1,0 @@", "-import {", "-  In,", "-} from 'typeorm'"])),
        quiet(SERVICE, added("    private readonly repos: RepositoryFactory,")),
        (
            "",
            [
                with_content(
                    SERVICE,
                    "\n".join(
                        ["@@ -1,3 +1,3 @@", " import { In } from 'typeorm'", '-const label = "a"', '+const label = "x"']
                    ),
                    REALUNIT_CONTENT,
                )
            ],
            None,
            QUIET,
        ),
        (
            "",
            [
                plain_content(
                    SERVICE,
                    "import { RealUnitTransferRequestRepository } "
                    "from './repositories/realunit-transfer-request.repository'",
                )
            ],
            None,
            QUIET,
        ),
    )

    # describe('code spans across lines')
    add("a marker inside a code span over two lines is hidden", needs(f"text `start\n{MARKER}\nend` text", False))
    add("a blank line ends an unclosed backtick", needs(f"a stray ` here\n\n{MARKER}", True))

    # describe('input edges')
    add("a file without a name is ignored", ("", [{}, {"filename": ""}], None, QUIET))
    add("a missing file list is treated as empty", ("x", None, None, QUIET))
    add("a shorter backtick run inside a code span does not close it", needs(f"``a ` b\n{MARKER}\n``", False))

    # describe('markers inside HTML tags')
    add("a marker inside a multi-line tag attribute is hidden", needs(f'<div title="\n{MARKER}\n">text</div>', False))
    add("a marker wrapped in a formatting tag stays visible", needs(f"<b>{MARKER}</b>", True))

    # describe('quoted attributes and images')
    add("a > inside a quoted attribute does not end the tag", needs(f'<div title=">\n{MARKER}\n"></div>', False))
    add(
        "a marker in a multi-line image alt text is hidden", needs(f"![\n{MARKER}\n](https://example.com/x.png)", False)
    )
    return rows


@pytest.mark.parametrize(("body", "files", "ok", "result"), _cases())
def test_the_cases_of_the_repository_agree(body: Any, files: Any, ok: bool | None, result: Any) -> None:
    found = evaluate(body, files)
    if result is not None:
        assert found == result
    else:
        assert found[1] is ok


def test_every_case_of_the_repository_stands_in_the_table() -> None:
    """One row for each assertion of `evaluate` that the JavaScript file makes, its loops unrolled: 220."""
    assert len(_cases()) == 220


def test_the_marker_keeps_its_variation_selectors() -> None:
    assert BARE != MARKER


@pytest.mark.parametrize(
    ("base", "files", "body", "ok", "triggers"),
    [
        ("develop", [{"filename": MIGRATION}], "", False, (MIGRATION,)),
        ("develop", [{"filename": MIGRATION}], f"Summary\n\n{MARKER}\n", True, (MIGRATION,)),
        ("develop", None, "", False, (TRUNCATED,)),
        ("develop", None, MARKER, True, (TRUNCATED,)),
        ("develop", [{"filename": "migration/seed/x.js"}], None, True, ()),
        ("develop", [{"filename": "src/x.ts", "previous_filename": MIGRATION}], "", False, ("src/x.ts",)),
        ("staging", [{"filename": MIGRATION}], "", True, ()),
        ("staging", None, "", True, ()),
    ],
    ids=[
        "migration",
        "migration with the line",
        "cut list",
        "cut list with the line",
        "seed",
        "renamed out",
        "staging",
        "staging cut",
    ],
)
def test_the_hub_judges_as_the_workflow(
    base: str, files: list[dict[str, Any]] | None, body: str | None, ok: bool, triggers: tuple[str, ...]
) -> None:
    found = judge("DFXswiss/backend", base_ref=base, body=body, files=files)
    assert found is not None
    assert found.check == database_notice.CHECKS["dfxswiss/backend"]
    assert (found.ok, found.triggers, found.required) == (ok, triggers, bool(triggers))


def test_another_repository_has_no_judgement() -> None:
    assert judge("DFXswiss/agent", base_ref="develop", body="", files=[{"filename": MIGRATION}]) is None
    assert judge("21gifts/api", base_ref="develop", body="", files=None) is None


def test_the_lifecycle_without_the_judged_workflow() -> None:
    path = database_notice.CHECKS["dfxswiss/backend"].path
    config: dict[str, Any] = {
        "repo": "DFXswiss/backend",
        "lifecycle": {
            "required_workflows": [".github/workflows/api-pr.yaml", path],
            "conditional_workflows": [
                {"workflow": path, "paths": ["migration/**"]},
                {"workflow": "x.yaml", "paths": ["a"]},
            ],
            "required_checks": {path: ["Database change notice"], ".github/workflows/api-pr.yaml": ["build"]},
        },
    }
    kept = lifted(config, path)
    assert kept["repo"] == "DFXswiss/backend"
    assert kept["lifecycle"] == {
        "required_workflows": [".github/workflows/api-pr.yaml"],
        "conditional_workflows": [{"workflow": "x.yaml", "paths": ["a"]}],
        "required_checks": {".github/workflows/api-pr.yaml": ["build"]},
    }
    assert config["lifecycle"]["required_workflows"] == [".github/workflows/api-pr.yaml", path]  # unchanged
    assert lifted({"lifecycle": None}, path) == {"lifecycle": None}


SIZE = 64 * 1024


@pytest.mark.parametrize(
    "body",
    [
        "<details " * (SIZE // 9),
        "</details " * (SIZE // 10),
        "`" + "a`" * (SIZE // 2),
        "``a`" * (SIZE // 4),
        "``` " + "`" * SIZE,
        "- " * (SIZE // 2) + "```",
        "1. > " * (SIZE // 5) + "x",
        " " * SIZE + "```",
        '<a "' * (SIZE // 4),
        "<a '" * (SIZE // 4),
        "<a" + '"x"' * (SIZE // 3),
        "![" * (SIZE // 2),
        "![x](" * (SIZE // 5),
        "<!--" * (SIZE // 4),
        "<details>\n" * (SIZE // 10),
        "a`\n" * (SIZE // 3),
        "    x\n" * (SIZE // 6),
        "<details x" + ">" * SIZE,
    ],
    ids=lambda body: repr(body[:12]),
)
def test_a_text_of_64_kib_is_judged(body: str) -> None:
    """Each text reads a scan of the copy where the JavaScript's expression would backtrack over the whole text; the
    test asserts the answer only, no time, and finishes because every scan is linear."""
    required, ok, triggers = evaluate(body + "\n" + MARKER, [{"filename": MIGRATION}])
    assert required is True
    assert triggers == (MIGRATION,)
    assert isinstance(ok, bool)
