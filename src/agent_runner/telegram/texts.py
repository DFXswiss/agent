"""The fixed texts of the Telegram bridge (`telegram/`): the only texts the platform itself sends to a Telegram chat.

Each is English, then German, in one message; none carries personal data, a host name or an address - the web client
is named by its page, never by a URL.
"""

from __future__ import annotations

TEXT_ONLY = (
    "Only text messages you write reach your orchestrator. Voice messages, pictures, files, forwarded and edited"
    " messages are not passed on."
    "\n\n"
    "Nur Textnachrichten, die du schreibst, erreichen deinen Orchestrator. Sprachnachrichten, Bilder, Dateien,"
    " weitergeleitete und bearbeitete Nachrichten werden nicht weitergegeben."
)
NOT_RUNNING = (
    'Your orchestrator is not running. Open the page "Orchestrator" in the web client to start it again.'
    "\n\n"
    'Dein Orchestrator läuft nicht. Öffne im Web-Client die Seite "Orchestrator", um ihn wieder zu starten.'
)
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
ALL = (TEXT_ONLY, NOT_RUNNING, NOTICE, MAY_NOT_HAVE_ARRIVED, NOT_DELIVERED, GAP, LINK_FAILED)
