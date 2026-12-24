"""The fixed texts of the Telegram bridge (`telegram/`): the only texts the platform itself sends to a Telegram chat.

Each is English, then German, in one message; none carries personal data. The constants name the web client by its page;
the texts that send the owner to a page (`LINKS`) are sent with that page's link at the hub's address (`with_page`), the
only address a text carries.
"""

from __future__ import annotations

TEXT_ONLY = (
    "Only text and voice messages, pictures and files you send, and the text of messages you forward, reach your"
    " orchestrator. Videos, stickers and edited messages are not passed on."
    "\n\n"
    "Nur Text- und Sprachnachrichten, Bilder und Dateien, die du sendest, und der Text weitergeleiteter Nachrichten"
    " erreichen deinen Orchestrator. Videos, Sticker und bearbeitete Nachrichten werden nicht weitergegeben."
)
FILES_NOT_YET = (
    "Files and pictures are not accepted yet. Please describe what you need as a text or voice message."
    "\n\n"
    "Dateien und Bilder werden noch nicht angenommen. Bitte beschreibe, was du brauchst, als Text- oder"
    " Sprachnachricht."
)
FILE_TOO_LARGE = (
    "Your voice message is too large: Telegram lets the bot download at most 20 MB."
    "\n\n"
    "Deine Sprachnachricht ist zu gross: Telegram lässt den Bot höchstens 20 MB herunterladen."
)
VOICE_TOO_LONG = (
    "Your voice message is too long: at most 10 minutes are transcribed. Please split it or write it as text."
    "\n\n"
    "Deine Sprachnachricht ist zu lang: höchstens 10 Minuten werden transkribiert. Bitte teile sie auf oder schreibe"
    " sie als Text."
)
UNTRANSCRIBABLE = (
    "Your voice message could not be transcribed. Please send it again or write it as text."
    "\n\n"
    "Deine Sprachnachricht konnte nicht transkribiert werden. Bitte sende sie noch einmal oder schreibe sie als Text."
)
NOT_FETCHED = (
    "Your voice message could not be fetched from Telegram. Please send it again."
    "\n\n"
    "Deine Sprachnachricht konnte nicht von Telegram geholt werden. Bitte sende sie noch einmal."
)
"""Telegram will not give the voice message's file: a `400` (other than "file is too big") or a `404` of `getFile` or
of the download - an unknown or expired `file_id`, a path it no longer serves (`inbound._audio`). Not `NOT_DELIVERED`,
which says the orchestrator cannot process it; the person can only send it again."""
ATTACHMENT_TOO_LARGE = (
    "Your file is too large: Telegram lets the bot download at most 20 MB. Please send a smaller file."
    "\n\n"
    "Deine Datei ist zu gross: Telegram lässt den Bot höchstens 20 MB herunterladen. Bitte sende eine kleinere Datei."
)
ATTACHMENT_NOT_FETCHED = (
    "Your file could not be fetched from Telegram. Please send it again."
    "\n\n"
    "Deine Datei konnte nicht von Telegram geholt werden. Bitte sende sie noch einmal."
)
"""`NOT_FETCHED` for a picture or a file (ADR-908): Telegram will not give its file."""
ATTACHMENT_REFUSED = (
    "Your file could not be passed on to your orchestrator. Please send it again, or upload it in the web client."
    "\n\n"
    "Deine Datei konnte nicht an deinen Orchestrator weitergegeben werden. Bitte sende sie noch einmal oder lade sie"
    " im Web-Client hoch."
)
"""The guest refused a picture or a file (`request_invalid`: the tool would not attach it, nothing was sent)."""
NOT_RUNNING = (
    "Your orchestrator is not running. What you write here is kept for up to 23 hours and passed on by itself once it"
    ' runs again. Open the page "Orchestrator" to start it.'
    "\n\n"
    "Dein Orchestrator läuft nicht. Was du hier schreibst, wird bis zu 23 Stunden aufbewahrt und von selbst"
    ' weitergegeben, sobald er wieder läuft. Öffne die Seite "Orchestrator", um ihn zu starten.'
)
"""The orchestrator's session ended (stopped, failed, stopping, no longer known here) or the hub names no running one:
like the next three texts the answer to a message that is kept (`inbound._park`) and to `/status`, with the page's
link on its last line (`VISIT`)."""
NOT_CONNECTED = (
    "Your orchestrator is not connected: it never was, or its connection has ended. What you write here is kept for up"
    ' to 23 hours and passed on by itself once it is connected. Open the page "Orchestrator" once to connect it.'
    "\n\n"
    "Dein Orchestrator ist nicht verbunden: Er war es noch nie, oder seine Verbindung wurde beendet. Was du hier"
    " schreibst, wird bis zu 23 Stunden aufbewahrt und von selbst weitergegeben, sobald er verbunden ist. Öffne einmal"
    ' die Seite "Orchestrator", um ihn zu verbinden.'
)
"""The orchestrator's session runs or is paused, but no person connected its orchestrator (the request, the keys, the
approval and the handover of the page "Orchestrator", ADR-082 section 6) and the hub names nothing on its way: only the
orchestrator's tool signs a prompt, so no text can reach it until then (`inbound._unconnected`). Also for a connection
that ended without the orchestrator (its pairing expired, was revoked or replaced) or that this device cannot complete
(a live pairing at the hub that is not the one this device registered, `inbound._judge`)."""
NOT_APPROVED = (
    "Your orchestrator's connection waits for your approval. What you write here is kept for up to 23 hours and passed"
    ' on by itself once you approve it. Open the page "Orchestrator" to approve it.'
    "\n\n"
    "Die Verbindung deines Orchestrators wartet auf deine Bestätigung. Was du hier schreibst, wird bis zu 23 Stunden"
    ' aufbewahrt und von selbst weitergegeben, sobald du sie bestätigst. Öffne die Seite "Orchestrator", um sie zu'
    " bestätigen."
)
"""The keys of the orchestrator are registered, but its pairing is still open at the hub: only the owner's browser
approves it (the page "Orchestrator", ADR-082 section 6), so no text can reach it until then (`inbound._judge`)."""
FIRST_MESSAGE = (
    "Your orchestrator has started but waits for its first message in the web client. What you write here is kept for"
    ' up to 23 hours and passed on by itself once it is connected. Open the page "Orchestrator" and write to it there'
    " once."
    "\n\n"
    "Dein Orchestrator ist gestartet, wartet aber auf seine erste Nachricht im Web-Client. Was du hier schreibst, wird"
    " bis zu 23 Stunden aufbewahrt und von selbst weitergegeben, sobald er verbunden ist. Öffne die Seite"
    ' "Orchestrator" und schreibe ihm dort einmal.'
)
"""The orchestrator's main session started without a prompt and waits in its terminal (`prompt_delivering` without a
prompt on its way, KONZEPT E-56): its orchestrator cannot be connected before it runs, and only a prompt of the web
client makes it run (`inbound._first_prompt`)."""
NO_CREDIT = (
    "Your orchestrator is paused: the credit of your private organization is used up. What you write here is kept for"
    ' up to 23 hours and passed on by itself once credit is added. The page "Billing" shows the credit: choose your'
    " private organization there."
    "\n\n"
    "Dein Orchestrator ist pausiert: Das Guthaben deiner privaten Organisation ist aufgebraucht. Was du hier schreibst,"
    " wird bis zu 23 Stunden aufbewahrt und von selbst weitergegeben, sobald wieder Guthaben da ist. Die Seite"
    ' "Abrechnung" zeigt das Guthaben: Wähle dort deine private Organisation.'
)
"""The orchestrator's session is paused and may not be resumed, because the credit of its organization is used up
(`billing.pause.no_credit`): only new credit helps, so it goes with the link of the page "Billing" (`BILLING`)."""
RECONNECTING = (
    "Your orchestrator is reconnecting after a change of its machine. Your message is kept and passed on by itself in a"
    " moment."
    "\n\n"
    "Dein Orchestrator verbindet sich nach einem Wechsel seiner Maschine neu. Deine Nachricht ist aufbewahrt und wird"
    " gleich von selbst weitergegeben."
)
"""The hub names the pairing of the session's row `active` with its claim `missing` in the session's VM (its own
measurement, `pairing.claim`), and the guest has no claimed orchestrator (`state_conflict` without a cause, or
`not_found`): after a VM switch the hub restores the claim in the new VM (`inbound._unclaimed`)."""
KEPT = (
    "Your orchestrator cannot take your message right now. It is kept for up to 23 hours and passed on by itself as"
    " soon as possible."
    "\n\n"
    "Dein Orchestrator kann deine Nachricht gerade nicht annehmen. Sie wird bis zu 23 Stunden aufbewahrt und so bald"
    " wie möglich von selbst weitergegeben."
)
"""A message that waited its short holds (`inbound.MAX_HOLDS`), or one behind a kept message, without a reason a
visit of the owner could remove."""
KEPT_LAST = (
    "Your message is kept for up to 23 hours and passed on by itself as soon as your orchestrator can take it. What you"
    " write after it is kept as well, but gets no answer here until then."
    "\n\n"
    "Deine Nachricht wird bis zu 23 Stunden aufbewahrt und von selbst weitergegeben, sobald dein Orchestrator sie"
    " annehmen kann. Was du danach schreibst, wird auch aufbewahrt, bekommt hier bis dahin aber keine Antwort."
)
"""`KEPT` for the last message the bridge sees while one is kept (`client.UPDATE_LIMIT` in all): Telegram holds the
later ones, and the bridge reads them once the first ones are passed on."""
NOT_KEPT = (
    "Your message was not passed on: your orchestrator could not take it within 23 hours, and Telegram keeps it no"
    ' longer. The page "Orchestrator" shows what your orchestrator needs.'
    "\n\n"
    "Deine Nachricht wurde nicht weitergegeben: Dein Orchestrator konnte sie nicht innerhalb von 23 Stunden annehmen,"
    ' und Telegram bewahrt sie nicht länger auf. Die Seite "Orchestrator" zeigt, was dein Orchestrator braucht.'
)
"""A kept message reached its age bound (`inbound.KEPT_MAX_S`): the only end of a message the orchestrator did not
take ("may not have arrived" after a hand-over with an unknown outcome)."""
NOTICE = (
    "This chat is linked to your orchestrator. Telegram bot chats are not end-to-end encrypted: do not send"
    " confidential content here."
    "\n\n"
    "Dieser Chat ist mit deinem Orchestrator verbunden. Chats mit Telegram-Bots sind nicht Ende-zu-Ende-verschlüsselt:"
    " sende hier keine vertraulichen Inhalte."
)
MAY_NOT_HAVE_ARRIVED = (
    "Your message may not have arrived. Check the conversation in the web client before you send it again."
    "\n\n"
    "Deine Nachricht ist vielleicht nicht angekommen. Prüfe das Gespräch im Web-Client, bevor du sie noch einmal"
    " sendest."
)
NOT_DELIVERED = (
    "Your message was not passed on: your orchestrator cannot process it in this form. Please write it as a new text"
    " message."
    "\n\n"
    "Deine Nachricht wurde nicht weitergegeben: Dein Orchestrator kann sie in dieser Form nicht verarbeiten. Bitte"
    " schreibe sie als neue Textnachricht."
)
"""The message itself cannot be handed over, however long it waits: the guest refuses its text, its transcription fails
again and again (`inbound.MAX_UNAVAILABLE_HOLDS`), or the device stops at each try (`inbound.MAX_VOICE_HOLDS`). A
message the orchestrator only cannot take now is kept instead (`KEPT`)."""
GAP = (
    "Some answers of your orchestrator could not be delivered here. You find them in the conversation in the web"
    " client."
    "\n\n"
    "Einige Antworten deines Orchestrators konnten hier nicht zugestellt werden. Du findest sie im Gespräch im"
    " Web-Client."
)
LINK_FAILED = (
    "The link failed. Request a new code in the web client and send it again."
    "\n\n"
    "Die Verknüpfung ist fehlgeschlagen. Fordere im Web-Client einen neuen Code an und sende ihn noch einmal."
)
HELP = (
    "Write or speak to your orchestrator here as in the web chat: it is the same conversation. Commands: /status shows"
    " whether your orchestrator is working, /help shows this text. Linking and unlinking a chat, and starting your"
    " orchestrator, happen in the web client."
    "\n\n"
    "Schreibe oder sprich hier mit deinem Orchestrator wie im Web-Chat: Es ist dasselbe Gespräch. Befehle: /status"
    " zeigt, ob dein Orchestrator arbeitet, /help zeigt diesen Text. Einen Chat verknüpfen oder lösen und deinen"
    " Orchestrator starten kannst du im Web-Client."
)
STATUS_WORKING = "Your orchestrator is working on a turn.\n\nDein Orchestrator arbeitet gerade."
STATUS_WAITING = (
    "Your orchestrator is running and waits for your message."
    "\n\n"
    "Dein Orchestrator läuft und wartet auf deine Nachricht."
)
STATUS_PAUSED = (
    "Your orchestrator is paused. A message wakes it when it can be resumed; the web client shows why it is paused."
    "\n\n"
    "Dein Orchestrator ist pausiert. Eine Nachricht weckt ihn, sobald er fortgesetzt werden kann; der Web-Client zeigt,"
    " warum er pausiert ist."
)
STATUS_STARTING = "Your orchestrator is starting.\n\nDein Orchestrator startet."
QUESTION_CLOSED = (
    "This question is closed: it was answered already, or it is no longer known here. Write your answer as a message."
    "\n\n"
    "Diese Frage ist geschlossen: Sie wurde schon beantwortet oder ist hier nicht mehr bekannt. Schreibe deine Antwort"
    " als Nachricht."
)
"""A vote or a press on a question of the orchestrator that is no longer open (`questions.CLOSED`, ADR-993)."""
COMMANDS = {
    None: (("status", "Is my orchestrator working?"), ("help", "How this chat works")),
    "de": (("status", "Arbeitet mein Orchestrator?"), ("help", "So funktioniert dieser Chat")),
}
"""The bot's command menu (`setMyCommands`): the default for every language, and German. A `/start` is not listed:
it carries the link code from the web client."""
ALL = (
    HELP,
    STATUS_WORKING,
    STATUS_WAITING,
    STATUS_PAUSED,
    STATUS_STARTING,
    TEXT_ONLY,
    NOT_RUNNING,
    NOT_CONNECTED,
    NOT_APPROVED,
    FIRST_MESSAGE,
    NO_CREDIT,
    RECONNECTING,
    KEPT,
    KEPT_LAST,
    NOT_KEPT,
    NOTICE,
    MAY_NOT_HAVE_ARRIVED,
    NOT_DELIVERED,
    GAP,
    LINK_FAILED,
    FILES_NOT_YET,
    FILE_TOO_LARGE,
    VOICE_TOO_LONG,
    UNTRANSCRIBABLE,
    NOT_FETCHED,
    ATTACHMENT_TOO_LARGE,
    ATTACHMENT_NOT_FETCHED,
    ATTACHMENT_REFUSED,
    QUESTION_CLOSED,
)
VISIT = frozenset({NOT_RUNNING, NOT_CONNECTED, NOT_APPROVED, FIRST_MESSAGE, NOT_KEPT})
"""The texts that send the owner to the page "Orchestrator": they go with its link on a last line of its own."""
PAGE = "/orchestrator"
"""The path of that page at the hub's address."""
BILLING = "/settings#billing"
"""The address of the page "Billing" without the ID of an organization, which leads to it
(`web/src/ui/settings/pages.ts` `formerTarget`): no ID goes to Telegram."""
LINKS = {**dict.fromkeys(VISIT, PAGE), NO_CREDIT: BILLING}
"""The page whose link each text carries."""


def with_page(text: str, address: str | None) -> str:
    """`text` as it is sent: a text of `LINKS` with the link of its page at the hub's `address` on its last line (the
    text alone while the device knows no address)."""
    return f"{text}\n\n{address}{LINKS[text]}" if text in LINKS and address is not None else text


def fixed(text: object) -> bool:
    """Whether `text` is one of the bridge's own fixed texts as it was sent (`with_page`)."""
    if not isinstance(text, str):
        return False
    alone, _, link = text.rpartition("\n\n")
    return text in ALL or (alone in LINKS and link.endswith(LINKS[alone]))
