# Agent – visuelles Handbuch

Die Handbuchbilder zeigen die Oberfläche mit synthetischen Testdaten. «Vorher» ist `develop` bei `446f5433`, «Nachher» der Stand von [PR #299](https://github.com/DFXswiss/agent/pull/299). Nachher trägt auf Desktop ein weisser, 64 Pixel hoher Balken über die ganze Fensterbreite das DFX-Logo und die Benachrichtigungen. Die Seiteninhalte beginnen darunter.

## Anmeldung

Über «Mit Passkey anmelden» öffnen Sie den Agenten. Bei einem verlorenen Passkey führt «Konto wiederherstellen» zur Wiederherstellung.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-login.png" width="460" alt="Anmeldung auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-login.png" width="460" alt="Anmeldung auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-login.png" width="220" alt="Anmeldung auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-login.png" width="220" alt="Anmeldung auf Telefon 390 × 844 nach PR 299"> |

## Start

Auf der Startseite starten Sie eine Aufgabe. Zehn Kacheln zählen die offenen Tasks nach ihrer Lage, von «Wartet auf Antwort» bis «Läuft», dazu «Heute fertig» für die seit Mitternacht geschlossenen. Sie zählen über die für Sie zugänglichen Organisationen und Workgroups. «Nach Lage» und «Nach Person» wechseln die Gruppierung der Liste darunter.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-home.png" width="460" alt="Startseite auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-home.png" width="460" alt="Startseite auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-home.png" width="220" alt="Startseite auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-home.png" width="220" alt="Startseite auf Telefon 390 × 844 nach PR 299"> |

## Tasks

«Liste» zeigt die Aufgaben mit «Suche», «Workgroup», «Status» und «Nur meine Tasks». Jede Zeile zeigt Titel, Workgroup, den bekannten Situationsstatus mit seinem Statusring – sonst die übergeordnete Stufe – und die letzte Aktivität als kurzen Satz wie «Wartet seit 6 Min» oder «Heute 09:18». Wählen Sie einen Titel, öffnet sich rechts die Vorschau mit Workgroup, Zuständigkeit, Aktivität und Erstellungszeit, dazu, soweit gesetzt, Agent, Ticketstatus, Dringlichkeit und die konkrete Rückfrage; «Vollständigen Task öffnen» führt zum Task. Bis 860 px öffnet sich die Vorschau als Dialog, unter 560 px als Bottom Sheet.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-tasks.png" width="460" alt="Tasks auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-tasks.png" width="460" alt="Tasks auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-tasks.png" width="220" alt="Tasks auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-tasks.png" width="220" alt="Tasks auf Telefon 390 × 844 nach PR 299"> |

### Board

«Board» ist neu und zeigt dieselben Aufgaben in den vier Spalten «Braucht eine Entscheidung», «Läuft», «Kein Agent» und «Geschlossen». Vorher gab es nur die Liste; sie steht deshalb in der linken Spalte. Ab 1181 px stehen vier Spalten nebeneinander, zwischen 861 und 1180 px zwei; auf dem Telefon wechseln Sie die Spalte über «Spalte». Der Titel einer Karte öffnet denselben Dialog, unter 560 px als Bottom Sheet. Der Statusfilter entfällt im Board, weil die Spalten selbst nach Status trennen.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-tasks.png" width="460" alt="Tasks-Liste auf Desktop 1440 × 900 vor PR 299, noch ohne Board"> | **Desktop · 1440 × 900**<br><img src="after/desktop-tasks-board.png" width="460" alt="Tasks-Board auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-tasks.png" width="220" alt="Tasks-Liste auf Telefon 390 × 844 vor PR 299, noch ohne Board"> | **Telefon · 390 × 844**<br><img src="after/phone-tasks-board.png" width="220" alt="Tasks-Board auf Telefon 390 × 844 nach PR 299"> |

## Mitglieder

Die Mitgliederseite zeigt Rollen und Zugriffe je Workgroup. Einladungen und die Aufnahme eines bestehenden Kontos beginnen über die Aktionen im Kopf der Seite.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-members.png" width="460" alt="Mitglieder auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-members.png" width="460" alt="Mitglieder auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-members.png" width="220" alt="Mitglieder auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-members.png" width="220" alt="Mitglieder auf Telefon 390 × 844 nach PR 299"> |

## Einstellungen

Unter «Konto» verwalten Sie Passkeys, die Wiederherstellung und die Anmeldung in diesem Browser.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-settings.png" width="460" alt="Einstellungen auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-settings.png" width="460" alt="Einstellungen auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-settings.png" width="220" alt="Einstellungen auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-settings.png" width="220" alt="Einstellungen auf Telefon 390 × 844 nach PR 299"> |

## Abonnements

«Meine Abos» zeigt die verbleibenden Kontingente, Rücksetzzeiten und Nutzungswerte. In der abgebildeten Ansicht ist noch kein Abo hinterlegt.

| Vorher | Nachher |
| --- | --- |
| **Desktop · 1440 × 900**<br><img src="before/desktop-subscriptions.png" width="460" alt="Abonnements auf Desktop 1440 × 900 vor PR 299"> | **Desktop · 1440 × 900**<br><img src="after/desktop-subscriptions.png" width="460" alt="Abonnements auf Desktop 1440 × 900 nach PR 299"> |
| **Telefon · 390 × 844**<br><img src="before/phone-subscriptions.png" width="220" alt="Abonnements auf Telefon 390 × 844 vor PR 299"> | **Telefon · 390 × 844**<br><img src="after/phone-subscriptions.png" width="220" alt="Abonnements auf Telefon 390 × 844 nach PR 299"> |

## Weitere Desktop-Ansichten

Die folgenden Ansichten zeigen jeweils den Einstieg auf Desktop bei 1440 × 900 Pixeln.

### Pull Requests

Unter «Pull Requests» sehen Sie die Pull Requests, die mit Aufgaben der gewählten Workgroup verknüpft sind, und verknüpfen weitere.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-pulls.png" width="460" alt="Pull Requests auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-pulls.png" width="460" alt="Pull Requests auf Desktop 1440 × 900 nach PR 299"> |

### Community

Die Community ist der Gruppenchat aller Nutzer von agent.dfx.swiss.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-community.png" width="460" alt="Community auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-community.png" width="460" alt="Community auf Desktop 1440 × 900 nach PR 299"> |

### Workgroups

Die Übersicht zeigt die Workgroups der gewählten Organisation.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-workgroups.png" width="460" alt="Workgroups auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-workgroups.png" width="460" alt="Workgroups auf Desktop 1440 × 900 nach PR 299"> |

### Geräte

Unter «Geräte» sehen Sie die Ausführungsgeräte der Organisation und die offenen Geräteeinladungen.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-devices.png" width="460" alt="Geräte auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-devices.png" width="460" alt="Geräte auf Desktop 1440 × 900 nach PR 299"> |

### GitHub

Hier verwalten Sie die GitHub-Firmenkonten der gewählten Organisation. In einer privaten Organisation nutzt jede GitHub-Aktion das eigene GitHub-Konto der Person, die die Anweisung gibt.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-github.png" width="460" alt="GitHub auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-github.png" width="460" alt="GitHub auf Desktop 1440 × 900 nach PR 299"> |

### Monitoring

Die Seite bündelt die Monitoring-Informationen der Ausführungsgeräte.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-monitoring.png" width="460" alt="Monitoring auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-monitoring.png" width="460" alt="Monitoring auf Desktop 1440 × 900 nach PR 299"> |

### Audit

Im Audit sehen Sie die protokollierten Vorgänge der Organisation.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-audit.png" width="460" alt="Audit auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-audit.png" width="460" alt="Audit auf Desktop 1440 × 900 nach PR 299"> |

### Benachrichtigungen

Hier lesen Sie Ihre Benachrichtigungen.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-notifications.png" width="460" alt="Benachrichtigungen auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-notifications.png" width="460" alt="Benachrichtigungen auf Desktop 1440 × 900 nach PR 299"> |

### Whiteboard

Hier sehen Sie das Whiteboard der Organisation.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-whiteboard.png" width="460" alt="Whiteboard auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-whiteboard.png" width="460" alt="Whiteboard auf Desktop 1440 × 900 nach PR 299"> |

### Orchestrator

Hier sehen Sie die Orchestrator-Übersicht.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-orchestrator.png" width="460" alt="Orchestrator auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-orchestrator.png" width="460" alt="Orchestrator auf Desktop 1440 × 900 nach PR 299"> |

### Einladung

Wenn Sie die Seite ohne Einladungslink öffnen, erscheint der Hinweis zum fehlenden Link.

| Vorher | Nachher |
| --- | --- |
| <img src="before/desktop-invite.png" width="460" alt="Einladung auf Desktop 1440 × 900 vor PR 299"> | <img src="after/desktop-invite.png" width="460" alt="Einladung auf Desktop 1440 × 900 nach PR 299"> |
