"""The fixed texts of the Telegram bridge (`telegram/`): the only texts the platform itself sends to a Telegram chat.

Each is English, then German, in one message; none carries personal data, a host name or an address - the web client
is named by its page, never by a URL.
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
which says the orchestrator could not take it in time; the person can only send it again."""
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
    'Your orchestrator is not running. Open the page "Orchestrator" in the web client to start it again.'
    "\n\n"
    'Dein Orchestrator läuft nicht. Öffne im Web-Client die Seite "Orchestrator", um ihn wieder zu starten.'
)
NOT_CONNECTED = (
    'Your orchestrator is not connected yet, so your message was not passed on. Open the page "Orchestrator" in the'
    " web client once to connect it, then send your message again."
    "\n\n"
    "Dein Orchestrator ist noch nicht verbunden, deshalb wurde deine Nachricht nicht weitergegeben. Öffne im Web-Client"
    ' einmal die Seite "Orchestrator", um ihn zu verbinden, und sende deine Nachricht dann noch einmal.'
)
"""The orchestrator's session runs or is paused, but no person connected its orchestrator (the request, the keys, the
approval and the handover of the page "Orchestrator", ADR-082 section 6) and the hub names nothing on its way: only the
orchestrator's tool signs a prompt, so no text can reach it until then (`inbound._unconnected`). Also for a connection
that ended without the orchestrator (its pairing expired or was replaced) or that this device cannot complete (a live
pairing at the hub that is not the one this device registered, `inbound._judge`)."""
NOT_APPROVED = (
    "Your orchestrator's connection waits for your approval, so your message was not passed on. Open the page"
    ' "Orchestrator" in the web client to approve it, then send your message again.'
    "\n\n"
    "Die Verbindung deines Orchestrators wartet auf deine Bestätigung, deshalb wurde deine Nachricht nicht"
    ' weitergegeben. Öffne im Web-Client die Seite "Orchestrator", um sie zu bestätigen, und sende deine Nachricht'
    " dann noch einmal."
)
"""The keys of the orchestrator are registered, but its pairing is still open at the hub: only the owner's browser
approves it (the page "Orchestrator", ADR-082 section 6), so no text can reach it until then (`inbound._judge`)."""
FIRST_MESSAGE = (
    "Your orchestrator has started but waits for its first message in the web client, so your message was not passed"
    ' on. Write to it once in the web client, then open the page "Orchestrator" to connect it and send your message'
    " here again."
    "\n\n"
    "Dein Orchestrator ist gestartet, wartet aber auf seine erste Nachricht im Web-Client, deshalb wurde deine"
    ' Nachricht nicht weitergegeben. Schreibe ihm dort einmal, öffne dann die Seite "Orchestrator", um ihn zu'
    " verbinden, und sende deine Nachricht hier noch einmal."
)
"""The orchestrator's main session started without a prompt and waits in its terminal (`prompt_delivering` without a
prompt on its way, KONZEPT E-56): its orchestrator cannot be connected before it runs, and only a prompt of the web
client makes it run (`inbound._first_prompt`)."""
RECONNECTING = (
    "Your orchestrator is reconnecting after a change of its machine, so your message was not passed on. Please send"
    " it again in a moment."
    "\n\n"
    "Dein Orchestrator verbindet sich nach einem Wechsel seiner Maschine neu, deshalb wurde deine Nachricht nicht"
    " weitergegeben. Bitte sende sie gleich noch einmal."
)
"""The hub names the pairing of the session's row `active` with its claim `missing` in the session's VM (its own
measurement, `pairing.claim`), and the guest has no claimed orchestrator (`state_conflict` without a cause, or
`not_found`): after a VM switch the hub restores the claim in the new VM (`inbound._unclaimed`)."""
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
    "Your message was not delivered: your orchestrator could not take it in time. Please send it again later."
    "\n\n"
    "Deine Nachricht wurde nicht zugestellt: dein Orchestrator konnte sie nicht rechtzeitig annehmen. Bitte sende sie"
    " später noch einmal."
)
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
    RECONNECTING,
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
