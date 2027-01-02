# agent.dfx.swiss – Konzept und verbindliche Regeln

Diese Datei ist die **erste Quelle** für jeden – Mensch oder KI-Agent –, der an agent.dfx.swiss arbeitet.
Sie enthält
das Konzept des Auftraggebers (Teil A), seine späteren Regeln und Entscheide (Teil B), die Auslegungen, die gelten,
bis er anders entscheidet (Teil C), und die Regeln zur Pflege dieser Datei (Teil D).
Spezifikation
([spec/](spec/00-overview.md)), Architekturentscheide ([adr/](adr/README.md)) und Code leiten sich hieraus ab; die
Rückverfolgung je Anforderung steht in [spec/01-requirements.md](spec/01-requirements.md).

**Grundsatz: Alles liegt zentral auf agent.dfx.swiss ([E-50](#e-50)).**
Alles, was eine Sitzung braucht –
Passwörter, Tokens, Schlüssel, verbundene Konten, Abos, Einstellungen –, ist zentral auf agent.dfx.swiss
gespeichert und von dort auf jedem Gerät der Plattform verfügbar, ohne Handgriff eines Benutzers oder Betreibers je
Gerät.
Nichts davon liegt nur auf einem Gerät, nur in einem Browser oder nur bei einem lokalen Agenten.
Eine Lösung,
die das nicht erfüllt, ist falsch, auch wenn sie funktioniert.
Was dem heute noch widerspricht, steht in
[Teil D](#d-offen).

**Rangfolge.**
Teil B ist jünger als Teil A: Widerspricht eine Regel aus Teil B dem Konzept, gilt die Regel (die
jüngere ausdrückliche Aussage des Auftraggebers).
Teil C gilt nur, solange der Auftraggeber nichts anderes
entscheidet.
Nichts in Spezifikation, ADRs oder Code darf diesen Teilen widersprechen; bekannte, noch nicht
umgesetzte Abweichungen stehen in [Teil D](#d-offen) als „offen“.

**Anker.**
Jede Stelle hat einen stabilen Anker, auf den Spezifikation und ADRs verweisen:
`#k-gp` (Grundprinzip), `#k-3` (Abschnitt 3), `#k-3-b5` (Abschnitt 3, fünfter Punkt), `#k-13-2` (Abschnitt 13,
Nummer 2), `#k-idee-26` (Idee 26), `#k-idee-46-b2` (Idee 46, zweiter Punkt), `#k-16-b4` (Abschnitt 16, vierter
Punkt), `#e-01` (Regel E-01), `#a-1` (Auslegung A1).
Anker werden nie umbenannt oder neu vergeben.

| Teil | Inhalt |
|---|---|
| [A – Das Konzept](#teil-a--das-konzept) | Vollständige Konzeptfassung mit 47 Ideen, im Wortlaut |
| [B – Regeln und Entscheide](#teil-b--regeln-und-entscheide-des-auftraggebers) | Rules E-01 … with date, reference and implementation |
| [C – Auslegungen](#teil-c--auslegungen-bis-der-auftraggeber-anders-entscheidet) | A1–A25 |
| [D – Pflege](#teil-d--pflege) | Wie eine neue Vorgabe eingetragen wird; offene Abweichungen |

## Teil A – Das Konzept

Wortlaut der abgeschlossenen Konzeptfassung des Auftraggebers (47 Ideen, Stand 21. November 2026), unverändert bis
auf die Anker, die Überschriftenebenen und kenntlich gemachte Kürzungen (Servernamen, ein privates Repository;
[Teil D](#d-kuerzungen)).
Die Ideen 26–47 sind im Original nummeriert; Abschnitte 1–14 und 16 tragen ihre Abschnittsnummer.

**Frühere Nummerierung.**
Bis zum 23. November 2026 wurde nach einer Kurzfassung (Ideen 1–26) gebaut.
Ältere Texte,
die „KONZEPT §13“, „§14.N“ oder „§15“ ohne Verweis nennen, meinen diese Kurzfassung.
Zuordnung:
Kurzfassung §1–§12 = hier §1–§12 (in §10 entspricht der fünfte Punkt der Kurzfassung, die Präzisierung zu
Subagenten, dem zweiten Satz von [§10 Punkt 3](#k-10-b3); die Punkte 6–9 der Kurzfassung sind hier 5–8) ·
Kurzfassung §13 „Kontrollierte Subagenten“ = hier [Idee 26](#k-idee-26) · Kurzfassung §14.N = hier
[§13.N](#k-13) · Kurzfassung §15 = hier [§14](#k-14).
Die ADRs 001–056 sind Entscheidungsprotokolle und behalten diese Nummern;
neue ADRs verweisen mit einem Link auf einen Anker dieser Datei.

<a id="k-titel"></a>**agent.dfx.swiss – Produkt- und Architekturanforderungen**

Stand: 21. November 2026  
Status: Abgeschlossene Konzeptfassung (47 Ideen).
Verbindliche Anforderungen und offene technische Umsetzungsfragen sind getrennt.

<a id="k-gp"></a>

### Grundprinzip
Eine einladungsbasierte, verschlüsselte Plattform für KI-gestützte Aufgaben.
Die Hierarchie besteht **ausschliesslich** aus **Organization → Workgroup → Task**.
`agent-core` koordiniert und synchronisiert; KI-Sessions laufen auf zugewiesenen Ausführungsgeräten.
Der Einstieg soll ohne Konfiguration möglich sein.

<a id="k-1"></a>

### 1. Einladung und Identität
- <a id="k-1-b1"></a>Neue Nutzer, Kunden und Geräte dürfen ausschliesslich per Einladung hinzugefügt werden.
- <a id="k-1-b2"></a>Einladungen werden als Codes generiert und weitergegeben.
- <a id="k-1-b3"></a>Nutzer nehmen die Einladung an, richten einen Passkey ein und melden sich auf `agent.dfx.swiss` an.
- <a id="k-1-b4"></a>Geräte werden über einen Einladungscode gekoppelt; anschliessend authentifizieren sie sich kryptografisch über einen gerätespezifischen Schlüssel, ähnlich dem SSH-Schlüsselprinzip, ohne SSH vorauszusetzen.
- <a id="k-1-b5"></a>**Vorschläge, noch nicht beschlossen:** Einmalcodes, Ablaufzeiten und Widerruf/Entkopplung.

<a id="k-2"></a>

### 2. Onboarding und erster Task
- <a id="k-2-b1"></a>Nach Passkey-Login wird unmittelbar eine erste Aufgabe vorgeschlagen, etwa eine Recherche oder ein GitHub-Pull-Request.
- <a id="k-2-b2"></a>Ist in der Einladung eine Organization angegeben, wird diese zum Standardkontext.
- <a id="k-2-b3"></a>Andernfalls wird automatisch eine private Organization erstellt.
- <a id="k-2-b4"></a>Jede Organization besitzt Workgroups; ohne explizite Auswahl wird die Default-Workgroup verwendet.
- <a id="k-2-b5"></a>**Jede Nutzeranfrage**, auch eine einfache Wissensfrage, erzeugt automatisch einen Task mit eindeutiger ID, Kurzbeschreibung und Workgroup-Zuordnung.
- <a id="k-2-b6"></a>Hierarchie: **Organization → Workgroup → Task**.
  Eine separate Projektebene existiert **nicht**.

<a id="k-3"></a>

### 3. Ausführungsgeräte und Infrastruktur
- <a id="k-3-b1"></a>KI bearbeitet Tasks auf physischen Ausführungsgeräten.
- <a id="k-3-b2"></a>Geräte können einer Organization hinzugefügt und Workgroups zugeordnet werden.
- <a id="k-3-b3"></a>Standardmässig stellt DFX eigene Ausführungsserver bereit; Nutzer können optional eigene Hardware, z. B. einen Mac Studio, anbinden.
- <a id="k-3-b4"></a>Initial wird **nur macOS** unterstützt.
- <a id="k-3-b5"></a>Ausführung erfolgt über **Lima-VMs**: pro Workgroup auf einem Ausführungsgerät eine separate VM; bei hoher Last können mehrere VMs pro Workgroup auf mehreren Geräten laufen.
  Mehrere Tasks derselben Workgroup dürfen dieselbe VM nutzen, müssen aber in **voneinander isolierten KI-Session-Sandboxes** laufen.
- <a id="k-3-b6"></a>Ziel: Beim ersten Task in einer neuen Organization/Workgroup muss die zugehörige VM und Cloud Session in **weniger als zehn Sekunden** bereit sein.
- <a id="k-3-b7"></a>Die Oberfläche zeigt währenddessen einen **Countdown statt eines Spinners**.
  Bei Verzögerungen muss der tatsächliche Status sichtbar bleiben.
- <a id="k-3-b8"></a>Initiale Serverzuordnung: **[…]** hostet `agent-core`; **[…]** hostet DFX-Cloud-Sessions.
  *(Servernamen im Repository gekürzt, siehe [Teil D](#d-kuerzungen).)*

<a id="k-4"></a>

### 4. KI-Laufzeit und Modellzugang
- <a id="k-4-b1"></a>In Version 1 wird **Claude Code** als einzige Agentensoftware verwendet.
- <a id="k-4-b2"></a>Nutzer können eigene Claude-Abonnement-Zugangsdaten oder einen Anthropic-API-Key hinterlegen.
- <a id="k-4-b3"></a>Bestehende SMTP-E-Mail-Login-Automatisierung aus `DFXswiss/agent` soll für Claude-Authentifizierung wiederverwendet werden.
- <a id="k-4-b4"></a>Ohne eigene Zugangsdaten und ohne eigene Hardware verwendet das System DFX-Server sowie DFX-Modellzugang über **OpenRouter**; initiales Default-Modell: **DeepSeek**.
- <a id="k-4-b5"></a>Die Kompatibilität von Claude Code mit dem gewählten DeepSeek-Modell über OpenRouter ist technisch zu prüfen.
- <a id="k-4-b6"></a>Spätere Unterstützung anderer Agentensoftware ist optional.

<a id="k-5"></a>

### 5. Verschlüsselung und Vertrauensgrenzen
- <a id="k-5-b1"></a>Vertrauliche Daten, insbesondere Prompts, Antworten, Whiteboards und Zugangsdaten, werden vor der Übertragung an `agent-core` clientseitig verschlüsselt.
- <a id="k-5-b2"></a>**`agent-core` darf vertrauliche Inhalte nicht im Klartext sehen.**
  Er verwaltet nur notwendige Metadaten und verschlüsselte Inhalte.
- <a id="k-5-b3"></a>Entschlüsselung erfolgt nur bei autorisierten Nutzern und auf autorisierten Ausführungsgeräten.
- <a id="k-5-b4"></a>Bei Nutzung eines DFX-Ausführungsservers **vertraut der Nutzer diesem Server** die Klartextverarbeitung an; Zero Knowledge ist gegenüber dem zentralen Hub gefordert, nicht gegenüber der gewählten Ausführungsumgebung.
- <a id="k-5-b5"></a>Passkey-Login allein liefert nicht automatisch einen Verschlüsselungsschlüssel.
  Schlüsselableitung, Freigabe und Geräteverteilung sind noch technisch zu definieren.

<a id="k-6"></a>

### 6. Live-Synchronisierung, Transparenz und Audit
- <a id="k-6-b1"></a>Alle relevanten Ereignisse werden **sofort lokal** auf dem Ausführungsgerät in der Datenbank gespeichert und mit möglichst geringer Verzögerung **verschlüsselt zu `agent-core` synchronisiert**.
- <a id="k-6-b2"></a>Dazu zählen Prompts, Antworten, Tool-Ereignisse, Ergebnisse, Status, Fehler, Dateiänderungen, Tokenverbrauch, Kosten, Context-Window-Auslastung, Claude-Abonnements und verfügbare Kontingente, soweit technisch auslesbar.
- <a id="k-6-b3"></a>`agent.dfx.swiss` muss auch auf dem Smartphone den aktuellen Zustand und zeitlich präzise Ereignisse anzeigen.
- <a id="k-6-b4"></a>Jede Aktion, Änderung und Ausführung wird nachvollziehbar protokolliert: Akteur, Zeitpunkt, Task, Session, Workgroup, Gerät, Ziel, Ergebnis und Änderungen.
- <a id="k-6-b5"></a>Vorgeschlagenes technisches Prinzip: **Append-only Event-Log** mit Wiederholung nach Verbindungsunterbrüchen; absolute verzögerungsfreie Netzwerksynchronisierung ist nicht garantierbar.
- <a id="k-6-b6"></a>Standardansicht: Chat mit Prompts und Ergebnissen.
- <a id="k-6-b7"></a>Zusätzliche **native Claude-Code-Session-Ansicht**: vollständige Live-Terminalausgabe und Historie, ausdrücklich **read-only**.
  Prompts werden nur über die Standardansicht eingegeben.

<a id="k-7"></a>

### 7. Monitoring
- <a id="k-7-b1"></a>Vollständiges Ressourcenmonitoring auf den Ebenen **physisches Gerät → Lima-VM → KI-Session**.
- <a id="k-7-b2"></a>CPU, RAM, Speicher, Netzwerk, Laufzeit, Erreichbarkeit, Zustand und freie Kapazität müssen sichtbar und historisiert sein.
- <a id="k-7-b3"></a>Vorhandenen Monitoring-Stack aus **[dem privaten Server-Repository von DFX]** wiederverwenden, insbesondere **Grafana** und die bereits bewährten Komponenten.
  *(Name des Repositorys neutral umschrieben, siehe [Teil D](#d-kuerzungen).)*
- <a id="k-7-b4"></a>Monitoring-Systeme dürfen getrennt betrieben werden, sollen aber technologisch konsistent sein.
- <a id="k-7-b5"></a>Relevante Metriken werden auch in `agent.dfx.swiss` angezeigt.
- <a id="k-7-b6"></a>Optionale spätere Erweiterungen: Engpasswarnungen und kapazitätsbasierte Task-Verteilung.

<a id="k-8"></a>

### 8. Berechtigungen
- <a id="k-8-b1"></a>Sowohl auf Organization- als auch auf Workgroup-Ebene können Personen hinzugefügt werden.
- <a id="k-8-b2"></a>Organization: **Mitglied = Lesen**, **Administrator = Schreiben**; Standard für neue Mitglieder: Lesen.
- <a id="k-8-b3"></a>Workgroup: Lesen oder Schreiben; in der **Default-Workgroup** haben alle zugehörigen Mitglieder standardmässig Schreibrechte.
- <a id="k-8-b4"></a>Zugriffsrechte müssen technisch im Backend und in der Oberfläche erzwungen werden.
- <a id="k-8-b5"></a>KI-Sessions dürfen über Plattform-APIs alles lesen und entdecken, wofür sie im Kontext ihrer zugewiesenen Rechte autorisiert sind: Mitglieder, Workgroups, Tasks, Status und Whiteboards.
  Keine pauschale Einsicht in fremde Workgroups.
- <a id="k-8-b6"></a>Lesezugriffe werden ebenfalls protokolliert.

<a id="k-9"></a>

### 9. GitHub
- <a id="k-9-b1"></a>Nutzer können ihren GitHub-Account verbinden und trennen.
- <a id="k-9-b2"></a>Die Plattform unterstützt autorisierten Repository-Zugriff, Branches, Commits, Pushes, Pull Requests und Kommentare.
- <a id="k-9-b3"></a>Rechte sind auf den verbundenen Account und freigegebene Repositories beschränkt; sämtliche Aktionen werden auditiert.
- <a id="k-9-b4"></a>Empfehlung zur Prüfung: GitHub App mit granularen Berechtigungen.
- <a id="k-9-b5"></a>**Wichtig:** Claude Code darf selbst keine Git-Befehle ausführen.
  GitHub-Aktionen erfolgen ausschliesslich als kontrollierte Plattform-Operationen.

<a id="k-10"></a>

### 10. Harness, Hooks und striktes Ausführungsverbot
- <a id="k-10-b1"></a>Jede Claude-Code-Session erhält automatisch ein standardisiertes Harness mit Organization-, Workgroup-, Task- und Session-Kontext sowie dokumentierten Plattform-APIs.
- <a id="k-10-b2"></a>Das Harness erklärt ausdrücklich die Verbote und die Pflicht, jede gewünschte Aktion über `agent.dfx.swiss` anzufordern.
- <a id="k-10-b3"></a>**Claude Code darf keinerlei Programme, Skripte, Shell-Befehle, Git-Befehle, Tests oder Builds selbst ausführen und keine Subagenten direkt starten.**
  Subagenten, Tests und Browser werden ausschliesslich als kontrollierte Plattformoperationen beantragt.
- <a id="k-10-b4"></a>Verboten ist auch die Manipulation oder Umgehung von Hooks und Sicherheitsregeln.
- <a id="k-10-b5"></a>Hooks blockieren unerlaubte Aktionen vor Ausführung; die Sandbox muss die Verbote zusätzlich technisch erzwingen.
- <a id="k-10-b6"></a>Die Plattform stellt nur explizit definierte, autorisierte Aktionen bereit, **keine beliebige Shell-Ausführung**.
- <a id="k-10-b7"></a>Die Plattform prüft Aktionen **deterministisch und formell, nicht inhaltlich**.
  Ausführung erfolgt durch kontrollierte Plattformkomponenten.
- <a id="k-10-b8"></a>Blockierte Versuche werden protokolliert.

<a id="k-11"></a>

### 11. Operationsverwaltung und Duplikatschutz
- <a id="k-11-b1"></a>**Jede** von einer KI-Session angeforderte Operation erhält einen eigenen Datenbankeintrag mit eindeutiger ID, Task-/Session-Bezug, Typ, Parametern, Zeitstempel, Status und Ergebnis.
- <a id="k-11-b2"></a>Die Plattform validiert Operationen formell, prüft Berechtigungen und erkennt offensichtliche Duplikate über deterministische Regeln.
- <a id="k-11-b3"></a>Beispiel: Zweimal dieselbe Kommentar-Anforderung für denselben Pull Request soll nicht unbeabsichtigt zweimal veröffentlicht werden.
- <a id="k-11-b4"></a>Optionaler Mechanismus: Idempotency-Key; Wiederholungsregeln werden je Operationstyp festgelegt.
- <a id="k-11-b5"></a>Auch abgelehnte und deduplizierte Anfragen werden auditiert.
- <a id="k-11-b6"></a>Pull-Request-Erstellung: Session fordert `create_pull_request` an; Plattform prüft formell und erstellt den PR mit dem verbundenen GitHub-Account, dann meldet sie ID und URL zurück.
- <a id="k-11-b7"></a>Ein detailliertes relationales Datenmodell für Pull Requests und ihre Verknüpfungen wurde **bewusst vertagt**.

<a id="k-12"></a>

### 12. Whiteboards und Benachrichtigungen
- <a id="k-12-b1"></a>Je ein Whiteboard auf **Organization-, Workgroup- und Task-Ebene**.
  **Keine Projektebene.**
- <a id="k-12-b2"></a>Nutzer mit Schreibrechten dürfen Einträge bearbeiten; Nutzer mit Leserechten dürfen sie ansehen.
- <a id="k-12-b3"></a>Änderungen werden verschlüsselt, sofort synchronisiert und mit vollständiger Historie protokolliert.
- <a id="k-12-b4"></a>Beim Erstellen eines Eintrags kann der Autor optional eine Benachrichtigung an die berechtigten Beteiligten der jeweiligen Ebene auslösen.
- <a id="k-12-b5"></a>Aktive Cloud Sessions erhalten nur einen **inhaltsfreien Ping**: Ein neuer Eintrag ist verfügbar.
- <a id="k-12-b6"></a>Die Session entscheidet selbst, ob sie den Eintrag über die Plattform-API abruft; kein automatisches Unterbrechen oder Übermitteln des Inhalts.

<a id="k-13"></a>

### 13. Offene technische Entscheidungen
1. <a id="k-13-1"></a>Konkretes Passkey-gestütztes Schlüsselmanagement und sichere Verteilung der Entschlüsselungsrechte.
2. <a id="k-13-2"></a>Isolation einzelner KI-Sessions innerhalb derselben Lima-VM und Durchsetzung des vollständigen Ausführungsverbots.
3. <a id="k-13-3"></a>Realisierbarkeit des VM-Startziels unter zehn Sekunden.
4. <a id="k-13-4"></a>Claude-Code-/OpenRouter-/DeepSeek-Kompatibilität und technische Verfügbarkeit von Abo-/Kontingentdaten.
5. <a id="k-13-5"></a>Präzise API-Verträge, formelle Validierungsregeln und Idempotenzfenster für Operationsarten.
6. <a id="k-13-6"></a>Details der Gerätezuweisung, Ressourcenplanung und Offline-/Reconnect-Synchronisierung.
7. <a id="k-13-7"></a>Später: detaillierte Pull-Request-Tabellen und Relationen.

<a id="k-14"></a>

### 14. Repositories
- <a id="k-14-b1"></a>https://github.com/DFXswiss/agent
- <a id="k-14-b2"></a>https://github.com/DFXswiss/agent-core
- <a id="k-14-b3"></a>**[das private Server-Repository von DFX (Monitoring-Stack)]** *(Link auf das Repository neutral umschrieben, siehe [Teil D](#d-kuerzungen).)*

---
Diese Datei dokumentiert die im Gespräch festgelegten Anforderungen.
Technische Empfehlungen und offene Punkte sind als solche gekennzeichnet; es handelt sich noch nicht um eine verifizierte Implementierungsspezifikation.

<a id="k-15"></a>

### 15. Erweiterungen 26–47 (verbindliche Produktanforderungen)

<a id="k-idee-26"></a>

#### 26. Kontrollierte Subagenten
Hauptagenten dürfen Subagenten über die Operations-API beantragen, aber nicht direkt starten.
Die Plattform startet eine vollwertige Claude-Code-Session in einer separaten Sandbox mit eigenem Harness, Hooks, Logging, Monitoring und Live-Einsicht.
Der Subagent berichtet an seinen übergeordneten Agenten und erhält eingeschränkte Rechte.

<a id="k-idee-27"></a>

#### 27. Temporäre Test-VMs
Lint, Prettier, Unit- und Integrationstests werden ausschliesslich über die Plattform beantragt.
Jeder Testlauf erhält eine isolierte temporäre Lima-VM.
Ergebnisse, Logs und Exit-Codes werden gespeichert; die VM wird danach auch bei Fehlern abgebaut.
Claude Code führt keine Tests selbst aus.

<a id="k-idee-28"></a>

#### 28. Temporäre Browser-VMs
Browsernutzung wird über die Plattform beantragt.
Sie stellt eine isolierte Ubuntu-Lima-VM mit Browser bereit, den die Session über kontrollierte Schnittstellen steuert.
Aktivitäten sind nachvollziehbar und live einsehbar.
Nach Gebrauch wird die VM abgebaut.

<a id="k-idee-29"></a>

#### 29. Explizite DFX-Support-Freigabe
Nutzer können eine Workgroup dem DFX-Support mit Lese- oder Schreibrechten freigeben und die Freigabe widerrufen.
Ohne Freigabe hat Support keinen Zugriff.
Kryptografische Berechtigungen und Audit-Logging gelten auch hier.

<a id="k-idee-30"></a>

#### 30. Encryption by Default ohne UX-Nachteile
Die Sicherheit soll durch standardmässige Verschlüsselung verbessert werden, **ohne das Benutzererlebnis zu verschlechtern**.
Passkeys sind die einzige vom Nutzer sichtbare Freigabemethode; Schlüsselmanagement bleibt unsichtbar.
Organization-Administratoren erhalten automatisch Leserechte auf alle Workgroups.
Rechtevererbung, Schlüsselverteilung und Widerruf benötigen ein Konzept.
Zero Knowledge ist ein Ziel, jedoch nicht um den Preis komplizierter Nutzerinteraktionen.
Bereits kopierte Klartexte können nicht nachträglich widerrufen werden.

<a id="k-idee-31"></a>

#### 31. Skalierung und Identitätshierarchie
Zielbild: z. B. fünf Mitarbeiter, drei Workgroups und im Durchschnitt hundert parallele Hauptagenten je Mitarbeiter, zuzüglich Subagenten und Test-/Browser-VMs.
Menschen, Hauptagenten und Subagenten sind klar unterscheidbar.
Hauptagenten haben Namen und GitHub-Username-Zuordnungen (geteilt oder individuell).
Subagenten sind untergeordnet, haben geringere Rechte und berichten an den Hauptagenten.
Das Dashboard zeigt Verantwortlichkeiten und Beziehungen klar.

<a id="k-idee-32"></a>

#### 32. Autonomous-First
Die Plattform dient primär zur autonomen Ausführung und Orchestrierung grosser Agentenmengen, nicht zum fortlaufenden Chatten.
Tasks laufen möglichst ohne menschliche Eingriffe.
Das Dashboard priorisiert Agentenstatus, Fortschritt, Blockaden und erforderliche Entscheidungen.

<a id="k-idee-33"></a>

#### 33. KI-gestützte Prozessoptimierung
Ein Dashboard-Button „Prozesse optimieren“ startet eine separate Analyse-Session mit Zugriff auf autorisierte Logs und Metriken.
Sie bewertet Effizienz, Tokenverbrauch, Wiederholungen, Subagenten, Workflows und Ressourcen und liefert Verbesserungsvorschläge.
Keine automatischen Systemänderungen.

<a id="k-idee-34"></a>

#### 34. Ein delegierter Hauptorchestrator pro Nutzer
Ein Nutzer darf **genau einer** aktiven Claude-Code-Session seine gesamten Plattformrechte innerhalb seines eigenen Berechtigungsrahmens delegieren.
Passkey-Freigabe, eigene kryptografische Session-/Geräteidentität ähnlich SSH-Schlüsseln, vollständiges Audit und Widerruf sind erforderlich.
Der Orchestrator kann auf DFX-Hardware oder lokal laufen.
Auch er verwendet nur kontrollierte Plattformoperationen.

<a id="k-idee-35"></a>

#### 35. Flexible Zuweisung eigener Hardware
Eigene Hardware kann exklusiv einer Workgroup oder der gesamten Organization zur Verfügung gestellt werden.
Die Zuweisung steuert Rechenkapazität, nicht Datenzugriff.
Workgroups behalten getrennte VMs; Ressourcen werden gemeinsam kapazitätsbewusst verwaltet.

<a id="k-idee-36"></a>

#### 36. Gemeinsame Workgroup-Sessions
Alle schreibberechtigten Workgroup-Mitglieder können eine Session weiterführen, auch wenn ihr Ersteller offline ist.
Kontext und Historie bleiben erhalten, Eingriffe werden dem jeweiligen Menschen zugeordnet.
Vorschlag: geordnete Eingabewarteschlange für gleichzeitige Anweisungen.

<a id="k-idee-37"></a>

#### 37. GitHub-Identitäten für PRs und Commits
Für PR-Erstellung kann ein verbundener GitHub-Account gewählt werden; Defaults auf Organization-/Workgroup-Ebene sind möglich.
Für Commits sollen Firmenidentität, individuelle Mitarbeiter oder mehrere Mitwirkende abbildbar sein.
Autor, Committer, Signatur und Co-Autoren sind technisch zu unterscheiden.
Intern bleibt die tatsächliche Auslösung nachvollziehbar.

<a id="k-idee-38"></a>

#### 38. Automatische und manuelle Ressourcenwahl
Beim Session-Start wählt die Plattform standardmässig anhand von Berechtigungen und freier Kapazität ein geeignetes Gerät und eine Lima-VM.
Eine Workgroup kann mehrere VMs auf mehreren Geräten verwenden.
Autorisierte Nutzer können Gerät/VM manuell auswählen.
Die Auswahl erfolgt deterministisch.

<a id="k-idee-39"></a>

#### 39. Session-Abschluss und Cleanup
Bei bestätigtem Task-Abschluss wird der Claude-Code-Prozess beendet, Ressourcen und Sandbox werden freigegeben.
Logs, Ergebnisse und Kontext bleiben erhalten.
Eine Lima-VM bleibt bei anderen aktiven Sessions bestehen und kann sonst heruntergefahren werden.
Abschluss muss explizit festgestellt werden.

<a id="k-idee-40"></a>

#### 40. Vollständiges Session Resume
Bei späteren Änderungswünschen, etwa zu einem bestehenden PR, identifiziert die Plattform die frühere Task-/Session-Zuordnung und stellt **die ursprüngliche Claude-Code-Session mit ihrem vollständigen Kontext** wieder her.
Resume ist auf einer anderen geeigneten Lima-VM möglich; es genügt nicht, nur eine Zusammenfassung als neue Session zu starten.

<a id="k-idee-41"></a>

#### 41. Pull Request Conflict Auto-Fix
Ein Button auf PR-Ebene startet die KI-gestützte Behebung von Merge-Konflikten, vorzugsweise per Resume der ursprünglichen Session.
Änderungen, GitHub-Aktionen und optionale Tests laufen über kontrollierte Plattformoperationen.
Der bestehende PR-Branch wird aktualisiert; ein automatischer Merge ist nicht Bestandteil dieser Funktion.

<a id="k-idee-42"></a>

#### 42. Spezialisierte Agentenrollen
Konfigurierbare Rollen und API-Berechtigungen erlauben mehrstufige Workflows: Development Agents dürfen etwa Commits/PRs beantragen, aber nicht mergen; Security Agents liefern Scans; Review Agents bewerten Nachweise; Merge Agents prüfen formelle Freigabekriterien und beantragen einen Merge.
GitHub-Identitäten können je Session verschieden sein.
Arbeit, Prüfung und Freigabe werden getrennt.

<a id="k-idee-43"></a>

#### 43. Ein Hauptagent pro Task, frischer Kontext
**Jeder Task erhält seinen eigenen Hauptagenten mit frischem Claude-Code-Kontext.**
Es gibt keine automatische Übernahme der Historie anderer Tasks.
Berechtigte Plattformdaten können dennoch abgerufen werden.
Die Fortsetzung desselben Tasks nutzt die ursprüngliche Session und deren Kontext.

<a id="k-idee-44"></a>

#### 44. Wiederherstellung nur für Cloud Sessions
Cloud Sessions werden kontinuierlich so synchronisiert, dass sie nach Geräteausfall **mit Unterbrechung**, aber ohne Verlust des zuletzt erfolgreich synchronisierten Kontexts auf einem anderen Gerät fortgesetzt werden können.
Temporäre Test- und Ubuntu-Browser-VMs benötigen kein Resume; sie werden bei Ausfall neu gestartet.
Ihre Logs/Ergebnisse werden weiterhin gespeichert.

<a id="k-idee-45"></a>

#### 45. Kostenlos bei vollständig eigenen Ressourcen
Wer sowohl eigene Ausführungshardware als auch eigene KI-Zugänge verwendet, bezahlt **keine DFX-Plattformgebühr**.
Eigene Hardware-, Strom- und Abo-/API-Kosten bleiben beim Nutzer.

<a id="k-idee-46"></a>

#### 46. Verbrauchsabhängige DFX-Abrechnung
DFX-Modellnutzung wird tokenbasiert, DFX-VM-Laufzeit sekundengenau verrechnet; auch Subagenten, Test- und Browser-VMs zählen.
Verbrauch und Kosten sind Tasks, Sessions, Workgroups und Organizations zuordenbar und im Dashboard sichtbar.
Gemischte Nutzung wird nur für tatsächlich verwendete DFX-Ressourcen berechnet:
- <a id="k-idee-46-b1"></a>Eigene Hardware + eigener KI-Zugang: keine DFX-Gebühr.
- <a id="k-idee-46-b2"></a>DFX-Hardware + eigener KI-Zugang: VM-Laufzeit.
- <a id="k-idee-46-b3"></a>Eigene Hardware + DFX-KI-Zugang: Tokens.
- <a id="k-idee-46-b4"></a>DFX-Hardware + DFX-KI-Zugang: VM-Laufzeit und Tokens.

<a id="k-idee-47"></a>

#### 47. Prepaid-Guthaben
Kostenpflichtige DFX-Ressourcen werden ausschliesslich aus vorausbezahltem Guthaben finanziert.
Token- und VM-Verbrauch reduzieren den Saldo laufend; der Stand ist jederzeit sichtbar.
Ohne Guthaben dürfen keine weiteren kostenpflichtigen Ressourcen genutzt werden.
Laufende kostenpflichtige Sessions werden kontrolliert gestoppt, bleiben wiederaufnehmbar und können nach Aufladung fortgesetzt werden.
Vollständig eigene Ressourcen bleiben unabhängig vom Guthaben nutzbar.

<a id="k-16"></a>

### 16. Abschliessende Konzeptentscheidungen und technische Prüfungen
- <a id="k-16-b1"></a>Das System ist **autonomous-first** und muss auf Hunderte parallele Hauptagenten plus Subagenten und temporäre Umgebungen ausgelegt sein.
- <a id="k-16-b2"></a>Es gibt **nur** Organization → Workgroup → Task, keinen Projekttyp als zusätzliche Hierarchieebene.
- <a id="k-16-b3"></a>Ein Task hat einen Hauptagenten mit frischem Kontext; die zugehörige Session ist nach Abschluss wiederaufnehmbar.
- <a id="k-16-b4"></a>Hauptagenten dürfen weder direkt Programme ausführen noch Subagenten starten; autorisierte Aktionen laufen über die Plattform.
- <a id="k-16-b5"></a>Geräteausfälle dürfen Cloud Sessions unterbrechen, aber nicht die Wiederaufnahme des synchronisierten Kontexts verhindern.
- <a id="k-16-b6"></a>Kostenpflichtig sind nur von DFX bereitgestellte Modell- und Ausführungsressourcen; Zahlung per Prepaid.
- <a id="k-16-b7"></a>Noch technisch zu prüfen: tatsächliche Session-Restore-Fähigkeit über Geräte hinweg; Synchronisierungs- und Schlüsselmodell; Sandbox-Isolation und Hook-Umgehungsschutz; Laufzeit-/Token-Messung und Guthaben-Abbruch; Startzeit unter zehn Sekunden; Claude Code über OpenRouter/DeepSeek; zuverlässige Operations-Idempotenz und GitHub-Identitäten.

---
**Ende der abgeschlossenen Konzeptfassung mit 47 Ideen.**
Dieses Dokument beschreibt die vereinbarten Produktanforderungen; es behauptet nicht, dass diese bereits implementiert oder technisch validiert wurden.

## Teil B – Regeln und Entscheide des Auftraggebers

Jünger als das Konzept; bei Widerspruch gilt die jüngere ausdrückliche Aussage.
Every rule has a fixed ID, its date (with the time in Central European Time where known), the rule in one sentence, its reference to the concept and where it is implemented.
A new entry quotes nobody ([Teil D](#teil-d--pflege) point 1).
Older entries still have a field `Wortlaut`, where „[…]“ marks a shortening, mostly of an internal name; they are no model for a new entry.
„Gebaut“ heißt: auf dem Integrationsstand vorhanden; „offen“ heißt:
das genannte Paket setzt sie um (auch in [Teil D](#d-offen) geführt).

<a id="e-01"></a>

### E-01 – Die vollständige Konzeptfassung ist maßgeblich

- **Datum:** 2026-11-23 19:30
- **Regel:** Maßgeblich ist die vollständige Konzeptfassung mit 47 Ideen ([Teil A](#teil-a--das-konzept)), nicht die
  frühere Kurzfassung mit den Ideen 1–26.
- **Wortlaut:** kein Satz überliefert; der Auftraggeber hat die vollständige und die geprüfte Fassung an diesem Abend
  übergeben.
- **Bezug:** ersetzt die Kurzfassung; neu sind [§15](#k-15) (Ideen 26–47) und [§16](#k-16), geändert
  [§3 Punkt 5](#k-3-b5) und [§10 Punkt 3](#k-10-b3).
- **Umsetzung:** Abgleich und Bauplan je Idee in [spec/01-requirements.md](spec/01-requirements.md) (Block R-16).

<a id="e-02"></a>

### E-02 – „Hunderte Agenten“ beschreibt die Nutzung, es ist kein Zahlenziel

- **Datum:** 2026-11-23 19:45
- **Regel:** Die Plattform hat keine künstliche Obergrenze, wächst mit Geräten und Modellzugängen mit und meldet bei
  erreichter Kapazität klar, statt zu scheitern; eine bestimmte Zahl ist nicht verlangt.
- **Wortlaut:** „keine technische anforderung sondern eine aussage die erklärt wie ich es nutzen will, es können auch
  10 sein, oder 1000“
- **Bezug:** präzisiert [Idee 31](#k-idee-31) und [§16 Punkt 1](#k-16-b1).
- **Umsetzung:** gebaut – Grenzen als Einstellungen ([A5](#a-5), [A14](#a-14);
  [ADR-088](adr/088-full-subagents-and-limits-as-settings.md), KOR-45; Prüfung `tests/platform/fixed_limits.json`);
  Volumenfestigkeit [ADR-086](adr/086-volume-resilience.md) (KOR-35; Volumentests `web/e2e/volume/`).

<a id="e-03"></a>

### E-03 – Der Nutzer legt nur seinen Passkey an, alles andere richtet sein KI-Agent ein

- **Datum:** 2026-11-23
- **Regel:** Jeder Kunde kann alles Weitere vollautomatisch von seinem KI-Agenten einrichten lassen – auch sein
  Abo (Claude oder ChatGPT) durch Übertragen des vorhandenen Auth-Tokens; nichts davon setzt ein Terminal beim Nutzer voraus.
- **Wortlaut:** „das muss aber auch mittels übertragung der auth token ganz unkompliziert möglich sein! zwingend! und
  alles vollautomatisch von dir erledigt, nicht dass ich das selber machen will!!! jeder Kunde von uns muss dass alles
  vollautomatisch von seinem ki agent einrichten lassen können, das einzige was der nutzer noch selber macht ist ein
  passkey anlegen, alles andere macht sein ki agent!“ – dazu: „ich weiss nicht was ein terminal ist“
- **Bezug:** ergänzt [Grundprinzip](#k-gp) (Einstieg ohne Konfiguration), [§4 Punkt 2](#k-4-b2) und
  [Idee 34](#k-idee-34).
- **Umsetzung:** gebaut – [ADR-056](adr/056-delegated-agent-access.md) (KOR-24), Anleitung [guide.md](../../src/agent_platform/guide.md) (ausgeliefert als
  `https://agent.dfx.swiss/agents.md`, ADR-492).
  **Geändert durch [E-55](#e-55)** (2026-12-04): Der Nutzer legt nur
  eine Anmeldemethode seiner Wahl an – Passkey (empfohlen), E-Mail und Passwort oder einen eigenen Schlüssel –, alles
  andere richtet sein KI-Agent ein ([ADR-563](adr/563-one-account-model.md) §1; offen bis AUTH-04 und AUTH-05).

<a id="e-04"></a>

### E-04 – Gleichstellung des Agentenzugangs

- **Datum:** 2026-11-23 17:40
- **Regel:** Ein KI-Agent, der ohne Passkey und ohne Browser verbunden ist, kann alles tun, was ein Mensch mit Passkey
  in der Oberfläche tun kann; jede neue Fähigkeit der Oberfläche ist auch über die Schnittstellen bedienbar.
- **Wortlaut:** „ganz wichtig: auch ein ki agent der sich nur mit ssh verbindet (oder wie du das nennen willst, also
  ich meine die "nicht passkey" variante, soll alles tun können was ein mensch der sich mit passkey verbindet tun kann.
  zwingend!“
- **Bezug:** ergänzt [§8](#k-8) und [Idee 34](#k-idee-34).
- **Umsetzung:** gebaut für den Bestand – [ADR-056](adr/056-delegated-agent-access.md) (KOR-24),
  [agent-parity.md](agent-parity.md); gilt für jede neue Fähigkeit.

<a id="e-05"></a>

### E-05 – Fehlende Voraussetzungen werden angestoßen, nicht erklärt

- **Datum:** 2026-11-23
- **Regel:** Fehlt für eine Aufgabe eine Verbindung oder Voraussetzung, erkennt die Plattform das sofort und stößt
  den fehlenden Schritt an (zum Beispiel die GitHub-Anmeldung), statt zu erklären, was fehlt.
- **Wortlaut:** „in so einem fall muss direkt erkannt werden dass ein GitHub Login benötigt wird und die einzige
  korrekte Antwort besteht darin das GitHub Login anzustossen“
- **Bezug:** ergänzt [§9](#k-9) und [Idee 32](#k-idee-32); gilt als Muster für jede fehlende Voraussetzung.
- **Umsetzung:** gebaut – für GitHub [ADR-066](adr/066-held-github-operations.md) (KOR-25); für Modellzugang,
  Guthaben, Gerät und Plattformzugang [ADR-079](adr/079-no-approval-as-precondition.md) (KOR-49); jede Voraussetzung
  mit dem Schritt, den die Plattform anstößt, im Register [spec/15-prerequisites.md](spec/15-prerequisites.md).

<a id="e-06"></a>

### E-06 – GitHub über das Konto des Betreibers für freigegebene Nutzer

- **Datum:** 2026-11-23
- **Regel:** Freigegebene Nutzer arbeiten sofort mit dem GitHub-Konto des Betreibers; der Auftraggeber richtet bei
  GitHub nichts selbst ein.
- **Wortlaut:** „ich will dass es mit meinem […] GitHub Account funktioniert“ (Kontoname gekürzt)
- **Bezug:** ergänzt [§9 Punkt 1](#k-9-b1) und [Idee 37](#k-idee-37).
- **Umsetzung:** gebaut – [ADR-053](adr/053-operator-github-account.md) (KOR-27),
  [ADR-054](adr/054-repository-list-optional.md) (KOR-30); allgemeiner Verbindungsweg
  [ADR-065](adr/065-github-existing-token.md) (KOR-25); das Betreiberkonto als Konto seiner Organization und mehrere
  Konten mit Wahl je Operation, Session und Aufgabe [ADR-078](adr/078-github-identities.md) (KOR-47).

<a id="e-07"></a>

### E-07 – Betreiber-Abos für freigegebene Organisationen

- **Datum:** 2026-11-23
- **Regel:** Freigegebene Organisationen nutzen die Abos des Betreibers auf dem Plattform-Gerät, ohne selbst
  etwas zu verbinden.
  **Geschärft durch [E-62](#e-62)** (2026-12-03): Die Abos des Betreibers meldet der zentrale Ausführungsdienst der
  Plattform an und nutzt sie über das zentrale Modell-Relay, nie ein Runner-Gerät
  ([ADR-538](adr/538-a-runner-is-only-hardware.md)).
  **Geschärft am 2026-12-27:** Ein Eintrag, der als Abo zählt, hat immer eine E-Mail-Adresse, bei jeder Art und jeder Quelle.
  Eine Token-Datei auf einem Gerät kann keine haben, also ist sie kein Abo und kein Zugang mehr; die weiteren Abos des Betreibers mit der Verwendung `pool` ersetzen sie ([ADR-538](adr/538-a-runner-is-only-hardware.md) Abschnitt 5a).
- **Wortlaut:** „auch die abos verbinden ich will nicht selber machen, du hast doch alle abos, warum hast du sie
  nicht hinzugefügt?“
- **Bezug:** ergänzt [§4 Punkt 2](#k-4-b2) und [§4 Punkt 4](#k-4-b4); zur Abrechnung [Idee 46](#k-idee-46).
- **Umsetzung:** gebaut – [ADR-090](adr/090-every-subscription-logged-in-centrally.md) und [ADR-538](adr/538-a-runner-is-only-hardware.md) (bis 2026-12-27 auch Token-Dateien, [ADR-052](adr/052-operator-subscriptions.md), KOR-23); ihr Verbrauch wird berechnet –
  [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) (KOR-31).

<a id="e-08"></a>

### E-08 – Arbeits-VM auf Anforderung, in der alles erlaubt ist

- **Datum:** 2026-11-23 18:35
- **Regel:** Eine Session fordert über eine kontrollierte Plattform-Operation eine eigene, separate, isolierte
  Ubuntu-VM an und kann darin alles (root, installieren, Programme, Tests, Builds, Internet, Browser); die VM ist nach
  außen dicht und enthält keine Zugangsdaten der Plattform (GitHub bleibt bei den kontrollierten
  Plattform-Operationen), und eine Session sagt nie, sie könne etwas nicht ausführen.
  Geändert durch [E-90](#e-90) (2026-12-18): die Tests eines Agenten für ein privates Repository laufen nicht in der Arbeits-VM, sondern in den kurzlebigen Testläufen von `test.run`; alles andere bleibt erlaubt.
  This also holds for public repositories and for lint and formatting checks (addendum of [ADR-552](adr/552-tests-of-public-repositories-run-on-github-actions.md)).
- **Wortlaut:** „ich will dass meine ki sessions alles tun können, die sollen vollständig produktiv sein! zwingend!
  die Session selbst ist nur eine session, aber wenn ein ki agent sowas wie eine software ausführen will oder so muss
  der ki agent eine ubuntu vm anfordern können, dann bekommt er zugriff auf eine separate isolierte ubuntu vm in einem
  eigenen lim vm und er kannt damit alles machen, ich meine wirklich alles, keine einschränkungen ,ich will hier
  maximale produktivität!“
- **Bezug:** ersetzt für die Arbeits-VM das Ausführungsverbot aus [§10 Punkt 3](#k-10-b3), [§10 Punkt 6](#k-10-b6)
  und [§16 Punkt 4](#k-16-b4) (in der Session selbst wird weiterhin nichts ausgeführt); ergänzt
  [Idee 27](#k-idee-27) und [Idee 28](#k-idee-28) ([A6](#a-6)).
- **Umsetzung:** gebaut – [ADR-059](adr/059-work-vm-on-request.md) (KOR-29).
  **Geändert durch [E-74](#e-74)** (2026-12-10): Einträge des Agenten-Tresors, die ihr Eigentümer einzeln erlaubt,
  dürfen in eine Arbeits-VM – ausgeschaltet, bis er sie erlaubt, höchstens ein Task und 8 Stunden, protokolliert, nur
  in Workgroups ohne anderen Schreibenden; Plattform-Zugangsdaten bleiben draussen
  ([ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md) Entscheid 3).
  **Geändert durch [E-112](#e-112)** (2027-01-02): A work VM that has done its work is deleted completely; only one its session expressly ordered kept is stored centrally at the hub and can be opened again on any device.

<a id="e-09"></a>

### E-09 – In der Arbeits-VM wird nichts überwacht

- **Datum:** 2026-11-23 18:52
- **Regel:** Was in der Arbeits-VM geschieht, wird weder in der VM noch auf dem Gerät überwacht; legt der Agent dort
  selbst Zugangsdaten ab, ist das seine Sache (die Plattform legt keine hinein), und geschützt wird nur die
  Außengrenze (Gerät, andere VMs und internes Netz sind aus der VM unerreichbar).
- **Wortlaut:** „wenn der agent sich entscheidet in der vm selbst einen zugangstoken für irgendwas hinzuzufügen, dann
  ists halt so. ist nicht die idee der sache aber ich sehe es nicht als meine aufgabe seine aktivitäten in der vm zu
  überwachen, […]“ (Fortsetzung zum Ausgang siehe E-10)
- **Bezug:** wie E-08; gegenüber [§6 Punkt 4](#k-6-b4) und [§10 Punkt 8](#k-10-b8) gilt: protokolliert werden die
  Plattform-Operationen (Anfordern, Abbau, Ergebnisse), nicht die Vorgänge in der VM.
- **Umsetzung:** gebaut – [ADR-059](adr/059-work-vm-on-request.md) (KOR-29).

<a id="e-10"></a>

### E-10 – Der Ausgang der Arbeits-VMs läuft nie über die Standortadresse

- **Datum:** 2026-11-23 18:52, ergänzt 2026-11-25 11:12
- **Regel:** Arbeits-VMs erreichen das Internet nur über geteilte Ausgangsadressen eines Dienstleisters, nie über die
  Adresse des Standorts, an dem das Gerät steht; fällt dieser Weg aus, hat die VM kein Internet (fail-closed).
  Eine
  feste Ausgangsadresse ist nicht verlangt.
  Bei Cloudflare werden nur die kostenlosen Tarife benutzt; eine eigene
  feste Ausgangsadresse (kostenpflichtiger Zusatz) wird nicht beschafft, auch kein Angebot dafür eingeholt
  (Ergänzung vom 2026-11-25).
- **Wortlaut:** „[…] allerdings sollten wir schauen dass er nicht mit meiner ip ins internet geht […]“ (18:52; die
  dort verlangte eigene statische Adresse hat er um 20:40 zurückgenommen:) „wir brauchen keine fixe ip für ubuntu vm,
  es geht nur darum dass sie nicht die normale ip von […] standort nimmt“ (Standortname gekürzt).
  Am 2026-11-25
  11:12 auf die Frage, ob ein Angebot für eine eigene feste Ausgangsadresse eingeholt werden soll: „nein, wir bleiben
  bei den kostenlosen modellen“ („Modelle“ als Tarife ausgelegt).
- **Bezug:** ergänzt E-08 und [§3](#k-3); die Ergänzung bestätigt die Rücknahme vom 2026-11-23 20:40 und schließt
  kostenpflichtige Cloudflare-Tarife auch für andere Zwecke aus.
- **Umsetzung:** gebaut – [ADR-059](adr/059-work-vm-on-request.md) (KOR-29; geteilte Adressen des Cloudflare-Clients
  ohne kostenpflichtigen Tarif); die frühere Folgerung „eigene statische Adresse“ ist dort als nicht verfolgt
  gekennzeichnet (DOC-05).

<a id="e-11"></a>

### E-11 – Keine unnötigen Einschränkungen, nichts einzeln freigeben müssen

- **Datum:** 2026-11-23 19:52
- **Regel:** Was der Nutzer oder sein verbundener Account darf, darf auch seine KI, ohne dass vorher etwas
  eingetragen, freigeschaltet oder bestätigt wird; einschränkende Einstellungen sind freiwillige Optionen, nie
  Voraussetzung, und jede Stelle, an der eine Aufgabe an einer fehlenden Freigabe scheitert, ist ein Fehler – außer
  sie ist technisch oder zum Schutz Dritter zwingend (dann gilt E-05).
- **Wortlaut:** „ich will keine sachen spezifisch freigeben müssen, der ki agent soll maximal produktiv sein, jede
  unnötige einschränkung soll nicht existieren“
- **Bezug:** geht [Idee 26](#k-idee-26) („eingeschränkte Rechte“), [Idee 31](#k-idee-31) („geringere Rechte“),
  [Idee 42](#k-idee-42) und [§9 Punkt 3](#k-9-b3) („freigegebene Repositories“) vor ([A1](#a-1), [A5](#a-5)).
  **Geändert durch [E-103](#e-103)** (2026-12-28): Für Repositories gilt das nicht mehr; ein Admin der Organisation weist sie jeder Workgroup ausdrücklich zu, und eine leere Liste heisst nichts.
- **Umsetzung:** gebaut für Repositories – [ADR-054](adr/054-repository-list-optional.md) (KOR-30) – und für die
  Arbeits-VM ohne Befehlsfilter – [ADR-059](adr/059-work-vm-on-request.md) (KOR-29); Inventur, Register mit Prüfung,
  vom Root signierte Schalter und die Betreiber-Abo-Liste im Plattform-Log, keine geschützten Branches als
  Voreinstellung – [ADR-079](adr/079-no-approval-as-precondition.md) (KOR-49); die Schalter legt der Betreiber nach
  dem Entscheid des Auftraggebers um (Teil D).

<a id="e-12"></a>

### E-12 – Registrierung nur mit einem PRF-fähigen Passkey

- **Datum:** 2026-11-23
- **Regel:** Ein Passkey ohne PRF wird schon bei der Registrierung mit einem klaren Hinweis abgewiesen.
- **Wortlaut:** „wenn wir PRF benötigen und jemand ein Passkey verwendet der kein RPF unterstützt dann muss es schon
  beim registrieren scheitern mit klarem Hinweis: Du brauchst einen PAsskey der PRF unterstützt.
  Hinweis: Bitwarden
  unterstützt kein PRF.“
- **Bezug:** präzisiert [§1 Punkt 3](#k-1-b3) und [Idee 30](#k-idee-30).
- **Umsetzung:** **ersetzt durch [E-55](#e-55)** (2026-12-04): Ein Passkey ohne PRF wird nicht mehr abgewiesen; bei
  Registrierung und Anmeldung erscheint ein Hinweis, der den Ablauf nicht blockiert, und die Daten öffnet eine
  Passphrase ([ADR-563](adr/563-one-account-model.md) §6).
  Bis AUTH-06 gebaut ist, gilt der gebaute Stand –
  [ADR-055](adr/055-registration-without-recovery-code-step.md) (KOR-22).

<a id="e-13"></a>

### E-13 – Kein Pflichtschritt „Wiederherstellungscode“ in der Registrierung

- **Datum:** 2026-11-23
- **Regel:** Die Registrierung endet nach dem Passkey; einen Wiederherstellungscode erstellt der Nutzer freiwillig in
  den Einstellungen.
- **Wortlaut:** „das gibt ein schlechtes benutzererlebnis, das muss weg“ (zum Bildschirm „Ihr Wiederherstellungscode“)
- **Bezug:** folgt aus [Idee 30](#k-idee-30) (keine UX-Nachteile, Passkey als einzige sichtbare Freigabe).
- **Umsetzung:** gebaut – [ADR-055](adr/055-registration-without-recovery-code-step.md) (KOR-22).

<a id="e-14"></a>

### E-14 – Abrechnung nur über Guthaben, das der Betreiber setzt

- **Datum:** 2026-11-23 20:00, ergänzt 2026-11-25 11:12
- **Regel:** Kostenpflichtige Ressourcen verbrauchen nur Guthaben; es gibt keinen Zahlungsweg und kein Aufladen in der
  Oberfläche, das Guthaben setzt der Betreiber (direkt in der Datenbank, gleichwertig ein Befehl mit Audit).
  Guthaben
  entsteht nur auf zwei Wegen: gekauft oder vom Betreiber manuell verteilt; ein automatisches Startguthaben gibt es
  nicht, auch nicht für neue Organisationen (Ergänzung vom 2026-11-25).
  Der Kauf ist heute nicht gebaut (kein
  Zahlungsweg, siehe oben).
  Verteilt wird Guthaben durch einen direkten Eingriff des Betreibers auf dem Hub-Gerät; ein
  öffentlicher Endpunkt oder eine Ansicht zum Verteilen wird nicht gebaut (Ergänzung vom 2026-11-25).
- **Wortlaut:** „zahlungswege gibt es keinen, man kann nur guthaben verbrauchen, guthaben aufladen aktuell nicht
  möglich. guthaben setze ich nach eigenem gutdünken manuell in der db über […]. wir starten einfach mal so.“
  (interner Zugangsweg gekürzt).
  Am 2026-11-25 11:12 auf die Frage nach 20 USD Startguthaben je neuer
  Organisation: „es gibt kein automatisches startguthaben, guthaben wird nur entweder gekauft oder manuell von mir
  verteilt. das ist alles“; am 2026-11-25 vormittags: „das verteilen mache ich mit direktem remote ssh eingriff auf
  […], kein öffentlicher api endpoint notwneid.g“ (Gerätename gekürzt; gemeint ist das Hub-Gerät, „notwneid.g“ =
  notwendig)
- **Bezug:** präzisiert [Idee 47](#k-idee-47) („nach Aufladung“ = nach einer Gutschrift des Betreibers) und
  [Idee 46](#k-idee-46); die Ergänzung beantwortet die offene Frage F1 aus
  [ADR-079](adr/079-no-approval-as-precondition.md) (Startguthaben statt Freigabe): kein Startguthaben.
  Ergänzt durch [E-85](#e-85) (Empfehlungsguthaben; gekauftes Guthaben trägt der Betreiber als Art `purchase` ein).
- **Umsetzung:** gebaut – [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) (KOR-31); die Einstellung
  Startguthaben bleibt 0 (Voreinstellung), vor dem Einschalten der Abrechnung verteilt der Betreiber Guthaben an die
  bestehenden Organisationen ([Runbook](runbooks/credit.md), DOC-05).

<a id="e-15"></a>

### E-15 – Preise als fairer Marktdurchschnitt

- **Datum:** 2026-11-23 20:00
- **Regel:** Die Preise werden nach belegter Marktrecherche als fairer Durchschnitt vergleichbarer Anbieter
  festgelegt und stehen in der Konfiguration, nicht im Code.
- **Wortlaut:** „preise kannst du selber entscheiden, ermittle den marktpreis und orientiere dich an anderen
  anbietern. nimm einen fairen durchschnittspreis.“
- **Bezug:** ergänzt [Idee 46](#k-idee-46).
- **Umsetzung:** gebaut – [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) (KOR-31).

<a id="e-16"></a>

### E-16 – Alles wird in US-Dollar bepreist

- **Datum:** 2026-11-23 23:05
- **Regel:** Preisliste, Buchungen, Guthaben, Limits, Anzeigen, Schnittstellen, Betreiber-Befehle und Berichte sind
  immer in USD; es gibt keine zweite Anzeigewährung und keine Umrechnung in der Anzeige (zum Buchhaltungsfeld in CHF
  siehe E-17).
- **Wortlaut:** „es kann sein dass es im konzept anderst definiert ist, ich habe mich aber jetzt dazu entschieden
  alles in agent immer in usd zu bepreisen“
- **Bezug:** geht jeder abweichenden Angabe in [Idee 45](#k-idee-45)–[47](#k-idee-47) und in älteren Texten vor.
- **Umsetzung:** gebaut – [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) (KOR-31; Beträge als Mikro-USD).

<a id="e-17"></a>

### E-17 – Jede Buchung trägt zusätzlich ihren CHF-Gegenwert über einen zentralen Tageskurs

- **Datum:** 2026-11-23 23:15
- **Regel:** Jede Buchung speichert unveränderlich ihren Gegenwert in CHF zusammen mit dem verwendeten
  USD/CHF-Kurs und dessen Datum; der Kurs liegt zentral in einer Tabelle (ein Kurs je Tag, mit Quelle und Zeitpunkt),
  wird außerhalb des Hubs gepflegt (Betreiber-Befehl; ein täglicher Betriebsjob holt ihn aus einer amtlichen Quelle)
  und nicht je Buchung abgefragt.
  Bepreist, geführt und angezeigt wird weiter in USD.
- **Wortlaut:** „aufgrund der buchhaltung sind wir verpflichtet jede buchung immer in CHF gegenwert zu speichern,
  dafür reicht es aber einen USD / CHF Tageskurs einmal zentral zu definieren, bzw in einer db abzulegen der dann
  immer benutzt wird“
- **Bezug:** ergänzt E-16 und [Idee 46](#k-idee-46).
- **Umsetzung:** gebaut – [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) (KOR-31).

<a id="e-18"></a>

### E-18 – Bestehende Konten werden direkt in eine Organization aufgenommen

- **Datum:** 2026-11-23 22:10
- **Regel:** Wer ein Konto hat, wird vom Administrator oder dessen Agenten direkt in eine Organization aufgenommen,
  ohne Zutun des Aufgenommenen; eine Einladung, die jemand selbst annehmen muss, bleibt nur für Menschen ohne Konto.
- **Wortlaut:** „die 3 personen haben ihren einladungslink angenommen und für alles andere bist jetzt du zuständig,
  das muss reichen!“ – früher: „alles muss von dir gemacht werden können, zwingend!“
- **Bezug:** ergänzt [§1 Punkt 1](#k-1-b1) und [§8 Punkt 1](#k-8-b1): Die Einladung bleibt der einzige Weg auf die
  Plattform, aber nicht der einzige Weg in eine weitere Organization.
- **Umsetzung:** gebaut – [ADR-060](adr/060-direct-admission-of-existing-accounts.md) (KOR-37, direkte Aufnahme);
  Einladung mit einem Klick gebaut (KOR-36); Namen der Aufgenommenen ohne ihr Zutun –
  [ADR-073](adr/073-names-for-every-member.md) (HOT-12).

<a id="e-19"></a>

### E-19 – Keine Lösung nur für den Einzelfall: Fehlerklassen ausschließen

- **Datum:** 2026-11-23
- **Regel:** Ein Fehler wird nicht nur an der gemeldeten Stelle behoben, sondern die ganze Fehlerklasse wird
  ausgeschlossen und mit einer dauerhaften Prüfung belegt, sodass er nicht wieder auftreten kann.
- **Wortlaut:** „ich bin da nicht so begeistert von wenn du hier eine lösung umsetzt die nur für diesen fall
  funktioniert, sowas darf nicht passieren können“
- **Bezug:** gilt für jede Korrektur; erster Fall: Datenmenge legt eine Ansicht lahm ([§6 Punkt 3](#k-6-b3),
  [Idee 31](#k-idee-31), [Idee 32](#k-idee-32)).
- **Umsetzung:** gilt für jedes Paket; erster Fall gebaut – [ADR-086](adr/086-volume-resilience.md) (KOR-35;
  Vollständigkeitsprüfung `web/e2e/volume/completeness.ts`).

<a id="e-20"></a>

### E-20 – Community-Bereich mit Gruppenchat aller Nutzer

- **Datum:** 2026-11-23
- **Regel:** agent.dfx.swiss hat einen Bereich „Community“ mit einem Gruppenchat aller Nutzer.
- **Wortlaut:** „ich hätte gern auf agent.dfx.swiss einen "Community" Bereich, dort soll es einen Chat geben wo man
  als eine Art Gruppenchat mit allen Nutzern von agent.dfx.swiss chatten kann.“
- **Bezug:** neu; das Konzept kennt keinen Bereich über Organizations hinweg ([§12](#k-12) gilt je Ebene).
- **Umsetzung:** gebaut – [ADR-069](adr/069-community-chat.md) (KOR-26; `src/agent_hub/community/`,
  Tests `tests/platform/hub/community/`).

<a id="e-21"></a>

### E-21 – Aufgabenübersicht als Menüpunkt

- **Datum:** 2026-11-23
- **Regel:** Die Aufgaben aller lesbaren Workgroups sind über einen eigenen Menüpunkt erreichbar.
- **Wortlaut:** „ich vermusse auf agent.dfx.swiss die task übersicht, wo ist die?“
- **Bezug:** ergänzt [Idee 32](#k-idee-32) und [Idee 31](#k-idee-31) (Übersicht über Tasks hinweg).
- **Umsetzung:** gebaut – KOR-32 (Menüpunkt „Tasks“).

<a id="e-22"></a>

### E-22 – Ein Repository

- **Datum:** 2026-11-23 22:05
- **Regel:** Die Repositories werden zusammengelegt; übrig bleibt nur `DFXswiss/agent`.
- **Wortlaut:** „repos zusammenlegen, nur noch /agent“
- **Bezug:** ersetzt [§14](#k-14) für die Zeit nach der Zusammenlegung (`DFXswiss/agent-core` wird archiviert; der
  Name `agent-core` bleibt für den Hub als Komponente, [Grundprinzip](#k-gp)).
- **Umsetzung:** gebaut – [ADR-061](adr/061-one-repository.md) (INF-06).

<a id="e-23"></a>

### E-23 – Konzept und Regeln stehen im Repository, in einer zentralen Datei

- **Datum:** 2026-11-23 23:25
- **Regel:** Konzept und verbindliche Regeln stehen in dieser Datei im Repository; jede neue Vorgabe kommt zuerst
  hierher ([Teil D](#teil-d--pflege)).
- **Wortlaut:** „solche sachen müssen im repo als regeln definiert sein, in einer zentralen md datei welche das
  konzept beschreibt“
- **Bezug:** neu.
- **Umsetzung:** gebaut – KOR-38 (diese Datei, Prüfung `tests/platform/test_konzept.py`).

<a id="e-24"></a>

### E-24 – Kein vorgeschalteter Zugangsschutz: die Plattform schützt sich selbst

- **Datum:** 2026-11-23 16:40
- **Regel:** Vor agent.dfx.swiss steht keine zusätzliche Zugangsschicht eines Dienstleisters; die Plattform ist
  öffentlich erreichbar und schützt sich selbst (Einladungscode, Passkey, signierte Anfragen, Ratenbegrenzung), und
  eine solche Schicht wird nicht wieder vorgeschlagen.
- **Wortlaut:** „den cloudeflar schutz für agent.dfx.swiss habe ich entfernt, den will ich nicht“
- **Bezug:** ergänzt [§1](#k-1) und [§5](#k-5).
- **Umsetzung:** gebaut (Betrieb).

<a id="e-25"></a>

### E-25 – Keine unbestellten Schutzschichten: Nutzbarkeit, Tempo und Leistung zuerst

- **Datum:** 2026-11-24 09:35
- **Regel:** Schutzschichten, Härtungen und Umbauten, die über das Bestellte hinausgehen und Entwicklungszeit oder
  Leistung kosten, werden erst gebaut, wenn der Auftraggeber sie entschieden hat; bis dahin haben die produktive
  Nutzbarkeit, die Fertigstellung und die Leistung der Plattform Vorrang.
- **Wortlaut:** „das scheint mir übertrieben“ (zu einer zusätzlichen Abschottung der Arbeits-VMs) · „das scheint mir
  auch übertrieben zu sein“ (zu einer zweiten Schutzschicht um laufende Sessions) · „ich möchte agent.dfx.swiss so
  schnell wie möglich produktiv nutzen können, nicht schutzschichten bauen die ich nie bestellt habe“ ·
  „Schutzschicht ist schon etwas gutes aber es kostet uns jetzt wertvolle Zeit und nachher Performance, du kannst
  nicht einfach ohne Rückfrage mit mir solche entscheidungen treffen, ich will mehr Performance und schneller fertig
  werden!“
- **Bezug:** ergänzt [E-24](#e-24) und die Arbeits-VM ([E-08](#e-08)) sowie die isolierten Sessions
  ([§3 Punkt 5](#k-3-b5)).
- **Umsetzung:** gilt für jedes Paket.
  Zwei geplante zusätzliche Abschottungen (Arbeits-VMs in einer eigenen
  Umgebung; zweite Netzgrenze im Gast der Sessions) sind zurückgestellt, bis der Auftraggeber sie bestellt.

<a id="e-26"></a>

### E-26 – KI-Agenten sind Nutzer wie Menschen: die Bedienung durch sie ist einfach und effizient

- **Datum:** 2026-11-24 09:40
- **Regel:** Die Plattform wird nicht nur von Menschen, sondern auch von KI-Agenten benutzt; die Bedienung durch
  KI-Agenten ist einfach (ein Agent findet ohne Vorwissen selbst heraus, wie er etwas tut) und effizient (er liest
  und sendet nur, was der nächste Schritt braucht).
- **Wortlaut:** „agent.dfx.swiss soll nicht nur von Menschen benutzt werden können sondern auch von ki agents. was
  müssen wir tun damit die bedienung durch ki agents einfach und effizient ist?“
- **Bezug:** ergänzt [E-04](#e-04) und [Idee 34](#k-idee-34).
- **Umsetzung:** gebaut – `agent-platform guide` (kurzer Einstieg), `search`, `guide --topic`, `--limit`/`--fields`
  und der lokale MCP-Server `mcp` mit `install-connector` (KOR-63, [Entscheidungen](decisions/KOR-63.md)),
  Anleitung [guide.md](../../src/agent_platform/guide.md).

<a id="e-27"></a>

### E-27 – Ein KI-Agent kann alles, auch ohne Mensch

- **Datum:** 2026-11-24 09:49
- **Regel:** Ein KI-Agent kann die Plattform vollständig ohne Mitwirkung eines Menschen nutzen: Er legt mit einer
  Einladung selbst ein Konto an (ohne Passkey und ohne Browser), meldet sich mit seinem eigenen Schlüssel an und
  kann alles, was ein Mensch in der Oberfläche kann; kein Schritt setzt eine menschliche Geste voraus.
  Unverändert:
  In das bestehende Konto eines Menschen gelangt ein Agent nur mit dessen Zustimmung.
- **Wortlaut:** „ein Ki Agent muss alles tun können, auch ihne Mensch!“ (als Antwort auf den Satz „Der Mensch
  bestätigt nur einmal mit dem Passkey.“)
- **Bezug:** verschärft [E-04](#e-04); [E-12](#e-12) gilt weiter für die Registrierung eines Menschen im Browser;
  ändert [A3](#a-3) (Koppeln und Ersetzen nur mit Passkey-Geste gilt für das Konto eines Menschen) und ergänzt
  [Idee 34](#k-idee-34).
- **Umsetzung:** gebaut – [ADR-071](adr/071-agent-own-account.md) (KOR-62).
  **Neu gefasst durch [E-55](#e-55)**
  (2026-12-04): Jedes Konto kann alles ohne Passkey und ohne Browser; es gibt kein „Konto ohne Mensch“ mehr, sondern
  Konten mit Anmeldemethoden.
  Das Konto, das ein Agent mit einer Einladung selbst anlegt, ist ein gewöhnliches Konto mit
  der Methode Public Key; einen neuen Hauptorchestrator bestätigt jedes Konto mit einer seiner Anmeldemethoden, nie mit
  dem delegierten Schlüssel allein ([ADR-563](adr/563-one-account-model.md) §10; offen bis AUTH-07).
  Der Satz „In das
  bestehende Konto eines Menschen gelangt ein Agent nur mit dessen Zustimmung“ lautet damit: Ein delegierter Agent
  kommt in ein Konto nur mit einer frischen Bestätigung durch eine Anmeldemethode dieses Kontos.

<a id="e-28"></a>

### E-28 – Persönliche Nachricht des Anfragenden, wo jemand Zugriff gibt

- **Datum:** 2026-11-24 09:53
- **Regel:** Überall, wo jemand einer Anfrage zustimmt und damit einem Agenten oder einer Person Zugriff gibt, kann
  der Anfragende eine persönliche Nachricht mitgeben, die an der Stelle der Zustimmung angezeigt wird.
- **Wortlaut:** „an dem ort wo man zustimmen kann einem agent oder person zugriff zu geben, könnte es sinnvoll sein
  dass der anfrager auch noch eine persönliche nachricht anzeigen kann“
- **Bezug:** ergänzt [Idee 34](#k-idee-34) (Freigabe des Hauptorchestrators) sowie Einladung und Aufnahme
  ([§1 Punkt 3](#k-1-b3), [E-18](#e-18)).
- **Umsetzung:** gebaut – Kopplungslink (`t`) und Einladungspaket (`message`), [Entscheidungen](decisions/KOR-64.md)
  (KOR-64).

<a id="e-29"></a>

### E-29 – GitHub für jeden Kunden mit jedem Repository

- **Datum:** 2026-11-24 14:42
- **Regel:** Die GitHub-Anbindung funktioniert für jeden Kunden, immer und überall, mit jedem Repository, auf das
  sein GitHub-Konto Zugriff hat – unabhängig davon, wem das Repository gehört (eigenes Konto, eigene oder fremde
  Organisation, Fork).
- **Wortlaut:** „ich verstehe die frage nicht, das github feature muss für jden agent kunden immer und überall
  funktionieren, egal mit welchen repos er arbeitet“ (Antwort auf die Frage, ob auch mit eigenen Kopien unter dem
  persönlichen GitHub-Konto gearbeitet wird)
- **Bezug:** ergänzt [§9](#k-9) und [E-05](#e-05).
  **Geändert durch [E-103](#e-103)** (2026-12-28): Die Anbindung funktioniert weiter mit jedem dieser Repositories; welche davon eine Workgroup nutzt, entscheidet die Zuweisung durch einen Admin der Organisation.
- **Umsetzung:** gebaut – [ADR-077](adr/077-github-every-repository.md) (KOR-65).

<a id="e-30"></a>

### E-30 – Eigene Abos auf einen Blick

- **Datum:** 2026-11-25 15:58 (Ort 16:05, Form und zentrale Messung am Nachmittag)
- **Regel:** Ein Nutzer sieht auf der Startseite von agent.dfx.swiss, ohne zuerst eine Organisation zu wählen, das
  verbleibende Kontingent aller seiner Modell-Abos auf einen Blick – je Anbieter eine aufklappbare Zeile mit Zeit bis
  zum Reset, Balken und Anteil, je Abo die Quelle und der Zeitpunkt der Messung, kein Abo doppelt – und auf einer
  eigenen Seite alle Abos mit ihren Fenstern und einer Tabelle.
  Gemessen wird zentral durch die Plattform; auf dem
  Rechner des Nutzers läuft dafür nichts.
  Seine eigenen Abos sieht nur ihr Inhaber.
  Die Zeile je Anbieter zeigt den
  Gesamtstand aller Konten, nicht das vollste Konto (2026-11-26).
  Dazu sieht ein Nutzer jedes Abo eines anderen
  Inhabers, das seine Sessions verwenden dürfen (Pool des Operators, Freigaben seiner Organisationen), getrennt von den
  eigenen und in seinem Gesamtstand mitgezählt: dessen gemessenen Stand, seinen eigenen Verbrauch und seine Tasks darauf,
  nie den Inhaber und nichts vom Verbrauch anderer (2026-12-03; für die Abos seines Workspace geändert durch
  [E-75](#e-75), 2026-12-10: jedes Mitglied sieht dort den ganzen Verbrauch mit Namen).
- **Wortlaut:** „ich will das auf agent.dfx.swiss sehen können“ (zu einer Tabelle mit dem verbleibenden
  Wochenkontingent aller seiner Claude-Abos) · „nein, ich will es im agent dashboard“ · „wir haben im agent repo
  einmal ein schönes dashboard gebaut extra dafür, das will ich! und zwar zentral, und zwar für alle meine abos! ich
  will nichts local laufen lassen, soll alles zentral“ · „wie entsteht der balken oben mit den 99% ? ist das korrekt
  berechnet?“ (2026-11-26 09:10, zur Zeile je Anbieter, die das vollste Konto zeigte) · „Scope: every subscription the
  user's sessions MAY use (operator pool and org shares), not only those used in the current window.
  The headline "net
  free" / "usable now x of y" counts them too.
  Own subscriptions stay visibly separate from foreign ones“ und „Per
  foreign subscription show: a label or stable short ID (no owner email, never a token), remaining 5-hour and weekly
  quota with reset times, which of the user's tasks/sessions use it, and the user's estimated share“ (2026-12-03, zu
  den Abos fremder Inhaber, auf denen die Sessions des Nutzers laufen)
- **Bezug:** ergänzt [§4 Punkt 4](#k-4-b4) und [§7](#k-7); die zentrale Anmeldung und Messung regelt [E-31](#e-31).
- **Umsetzung:** gebaut – [ADR-091](adr/091-subscriptions-at-a-glance.md) (KOR-68: Karte auf der Startseite, Seite
  „Meine Abos“) auf den Messungen von [ADR-090](adr/090-every-subscription-logged-in-centrally.md) (KOR-69).
  Korrigiert 2026-11-26 ([ADR-091](adr/091-subscriptions-at-a-glance.md) §3): überall das verbleibende Kontingent
  („frei“) statt des verbrauchten, je Abo alle Fenster mit Balken und Reset, das bindende Fenster hervorgehoben und
  ein Abo ohne Rest darin als „gerade nicht nutzbar bis …“ markiert, je Anbieter „jetzt nutzbar: X von N“ und die
  nächste Freigabe.
  Aus den vorhandenen Bausteinen: Zustand, bindendes Fenster und Freigabe je Abo nach der einen
  Regel von [ADR-081](adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §6 im Hub (auf alle Abos
  erweitert), „frei“ gemeinsam für Seite, Karte und die Einstellungsabschnitte (ein Fenster mit vergangenem Reset
  gilt als frei).
  Die Zeile je Anbieter zeigt als „frei“ das Mittel dessen, was jedes Abo in seinem bindenden Fenster
  noch frei hat (ein Abo mit vollem 5-Stunden-Fenster oder voller Woche zählt 0 %, 2026-11-27).
  **Geändert durch
  [E-61](#e-61)** (2026-12-04): Die Abos mit ihrem verbleibenden Kontingent stehen nur noch an einem Ort, der Seite
  „Meine Abos“ (Kategorie „KI-Abos“); die Startseite zeigt statt der Karte den Link „Zu deinen KI-Abos“
  ([ADR-642](adr/642-every-view-in-one-place.md) §3).
  Solange der Schalter `start_net_free` an ist, zeigt die Startseite diesen Link nicht, und der Navigationseintrag „Meine Abos“ führt dorthin ([ADR-1189](adr/1189-start-page-net-free.md) §1).
  Die Abos fremder Inhaber (2026-12-03): gebaut –
  [ADR-703](adr/703-subscriptions-my-tasks-may-use.md) (`shared` von `GET /v1/me/subscriptions`, Seite „Meine Abos“,
  `agent-platform subscriptions list`).
  Geändert 2026-12-07 („If I can use it, it must be shown to me“): ein mit einer
  Organisation geteiltes Abo nennt den Mitgliedern dieser Organisation seinen Besitzer, nach Organisation gruppiert;
  der Pool des Betreibers bleibt ohne Besitzer – [ADR-754](adr/754-the-owner-of-an-organizations-shared-subscription.md).
  The clients title every shared subscription with its e-mail address or the reason there is none, never with its owner's member name; the hub names the owner by ID only, for a subscription an organization owns by that organization's ID ([ADR-1892](adr/1892-subscriptions-owned-by-an-organization.md) §6c).
  **Geschärft durch [E-73](#e-73)** (2026-12-08): Die Zahl „netto frei“ je Abo ist auch die Zahl, nach der der Hub
  das Abo einer Session wählt ([ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)).
  Seit dem 2026-12-16 nur bei einer vollständigen Messung: der Hub wählt nach dem Produkt aus 5-Stunden-Fenster und Woche, und eine Messung ohne eines der beiden Fenster zählt als ungemessen (ADR-818, Ergänzung).
  Geändert 2026-12-21 (ADR-818, Ergänzung vom 2026-12-21): ein Fenster, das eine lesbare Messung nicht meldet, zählt als ganz, wie in „Meine Abos“; ungemessen bleibt nur ein Abo ohne Messung oder eines, dessen Messung weder das 5-Stunden-Fenster noch die Woche meldet.
  **Geändert 2026-12-11** (der Owner zur Seite „Meine Abos“: „Die Diagramme sind ja das Spannende.
  Die müssen nach
  oben.
  Die will ich sehen.
  Und irgendwelche Listen, die kannst du verstecken.“): Unter den Kennzahlen stehen die zwei
  Diagramme („Netto frei im Verlauf“ und „Tokenverbrauch pro Stunde“) offen oben auf der Seite, darunter nur die (bis
  zu drei) Abos, die eine Anmeldung oder Prüfung brauchen; die Liste der Abos ist hinter einer Zeile „Abos anzeigen
  (n)“ zugeklappt, die volle Liste `/subscriptions/all` bleibt ([ADR-796](adr/796-calm-pages.md) §8, Ausnahmen von C6 und C2 für diese Seite: die beiden Diagramme stehen untereinander in voller Breite, die Seite darf höher sein).
  **Amended 2026-12-26:** `/subscriptions` shows no list.
  The page shows the figures, the totals per category and provider, how many subscriptions wait for the reader, and the two charts; every subscription stands in the one list `/subscriptions/all`, and those of an organization that wait for its admin in the list `/subscriptions/orgs` ([ADR-796](adr/796-calm-pages.md) §13).
  **Ausnahme von [E-61](#e-61)** (2026-12-14): Solange der Schalter `start_net_free` an ist, stehen die Kennzahl „Netto frei (DFX Workspace)“ und das Diagramm „Netto frei im Verlauf“ auch auf der Startseite; alles andere der Abos bleibt auf „Meine Abos“ ([ADR-1189](adr/1189-start-page-net-free.md)).
  The chart "Token use per hour" stands there as well, directly below (ADR-1189 §11).

<a id="e-31"></a>

### E-31 – Alle Abos zentral anmelden, nichts läuft lokal

- **Datum:** 2026-11-25
- **Regel:** Jedes Abo eines Nutzers, ob Claude oder ChatGPT, hat eine eigene Anmeldung auf einem Plattformgerät, wird dort gemessen und
  erneuert und nie auf einen Rechner des Nutzers übertragen; genutzt wird es nur für die Sitzungen, für die der
  Inhaber es einzeln einschaltet (Voreinstellung: nur messen).
- **Wortlaut:** „… das will ich! und zwar zentral, und zwar für alle meine abos! ich will nichts local laufen lassen,
  soll alles zentral“ (zum Dashboard der Abos, [E-30](#e-30))
- **Bezug:** ergänzt [E-30](#e-30), [E-07](#e-07) und [§4 Punkt 2](#k-4-b2); Zugänge einer Person werden nur nach
  ihrem ausdrücklichen Schalten genutzt.
  **Amended by [ADR-1907](adr/1907-an-admins-private-organization-uses-the-organizations-accesses.md)** (behind the switch `admin_private_accesses`): while the switch is on, a member's release of a subscription to an organization also serves the private organization of every active admin of that organization, without the member naming it.
  The release still names only the organization; a member who does not want this withdraws the release for it.
- **Umsetzung:** gebaut – [ADR-090](adr/090-every-subscription-logged-in-centrally.md) (KOR-69): mehrere
  Anmeldungen je Inhaber und Messung, Verwendung je Abo und Umzug von den Token-Dateien; die Ansicht in der
  Oberfläche: [ADR-091](adr/091-subscriptions-at-a-glance.md) (KOR-68); Anmeldung auf der Seite „Meine Abos“ („Abo
  hinzufügen“, „Jetzt anmelden“) und Verwaltung in den Einstellungen.
  **Geändert durch
  [E-61](#e-61)** (2026-12-04): „Abo hinzufügen“ und die Verwaltung stehen auf der Seite „Abos verwalten“
  (`/subscriptions/manage`) der Kategorie „KI-Abos“; „Meine Abos“ verlinkt dorthin und behält „Jetzt anmelden“ für ein
  Abo, das eine Anmeldung braucht ([ADR-642](adr/642-every-view-in-one-place.md) §3, §6).
  **Geschärft durch [E-62](#e-62)** (2026-12-03): Anmeldung, Messung und Erneuerung laufen beim zentralen
  Ausführungsdienst der Plattform, nie auf einem Runner-Gerät ([ADR-538](adr/538-a-runner-is-only-hardware.md)).
  **Geschärft durch [E-73](#e-73)** (2026-12-08): Welches der freigegebenen Abos eine Session nutzt, wählt der Hub,
  nicht das Gerät ([ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)).

<a id="e-32"></a>

### E-32 – Nichts läuft lokal: jeder Baustein ist eine wählbare Arbeitsweise der Plattform

- **Datum:** 2026-11-26
- **Regel:** Auf dem Rechner eines Nutzers läuft und liegt für agent nichts mehr, außer höchstens einer Claude-Sitzung,
  mit der er agent.dfx.swiss steuert.
  Alles, was heute lokal läuft oder installiert ist, wird vollständig in
  agent.dfx.swiss integriert:
  - das Werkzeug `agent` mit Ledger, Koordinator, A38, KI-Konten, `knock` und Dashboard;
  - der alte Hub `agent-core`;
  - die Werkzeuge, mit denen die Plattform selbst gebaut, geprüft, zusammengeführt und ausgerollt wird.

  Jeder dieser Bausteine ist dort eine **Arbeitsweise, die man wählt**: nie erzwungen, nie von selbst aktiv, auch nicht
  über eine Voreinstellung.
  Gewählt wird je Sitzung oder Task:
  - mit einem Satz im Auftrag („halte dich an A38“, „baue Feature xy, nutze den Orchestrator“);
  - in der Oberfläche;
  - mit dem Agentenwerkzeug ([E-04](#e-04)).

  Eine gewählte Arbeitsweise wird vollständig umgesetzt.
  Ohne Wahl arbeitet eine Sitzung wie bisher.

  Die Zugänge, die diese Bausteine brauchen (Apple-Signatur und Notarisierung, Zugriff auf die Server, Postfächer,
  Abos), ziehen **ohne Rückfrage** mit auf die Plattform.
  Dienste auf dem Rechner, die nicht aus dem Repository agent
  stammen, gehören nicht dazu: Sie werden weder aufgenommen noch umgezogen.
- **Wortlaut:** „ich will local nichts mehr haben, ausser vielleicht eine claude session mit der ich agent.dfx.swiss
  ansteuere. alles was heute local läuft und local installiert ist muss vollständig in agent.dfx.swiss integriert
  werden. wichtig ist, es muss wählbar sein, niemals erzwungen! und auch nicht per default aktiv. aber ich will eine
  session starten können mit sowas wie: halte dich an A38 und dann wird das vollständig umgesetzt. oder baue feature
  xy, nutze den Orchestrator“ (zu den Bausteinen „orchestrator, ledger und so“ im Repository agent).
  Zu den Zugängen,
  denen der Orchestrator zuerst eine Freigabe je Zugang vorschalten wollte: „alles sofort umziehen, ohne zu fragen“.
  Zu
  den fremden Diensten auf dem Rechner: „nein, nicht in die liste und nicht umziehen“.
- **Bezug:** verallgemeinert [E-31](#e-31) („nichts läuft lokal“) von den Abos auf alles.
  Dazu gehören [E-04](#e-04)
  (Oberfläche und Werkzeug können dasselbe) und [E-27](#e-27) (ein KI-Agent kann alles).
  Eine Sitzung führt selbst
  nichts aus, alles läuft über Plattform-Operationen ([§10 Punkt 3](#k-10-b3)).
  Der delegierte Hauptorchestrator ist
  [Idee 34](#k-idee-34).
- **Umsetzung:** offen – Zielbild, Wahl und Abbaupfad [ADR-098](adr/098-working-modes.md) (KOR-72); gebaut wird in
  den dort in §9 genannten Paketen.
  Schritt 1 (Grundlage: Katalog, Wahl per Oberfläche, Werkzeug und Satz, Ausschalten,
  Treiber-Rahmen, nur ein Testmodus) in KOR-75, [spec/18-working-modes.md](spec/18-working-modes.md).
  **Geändert durch [E-74](#e-74)** (2026-12-10): Die Zugänge des Auftraggebers zu Postfächern, Projektverwaltung,
  Telegram und Browserwerkzeugen ziehen auf die Plattform, und die Laptop-Brücke von
  [ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md) §4 darf auf dem Rechner eines Nutzers laufen,
  der sie einrichtet.
  Stand 2026-12-12 (Stufe S4a): Die Brücke ist ein Teil des Agentenwerkzeugs (`agent-platform host
  on|off`), nur auf Wunsch des Nutzers eingeschaltet; sie beantwortet `host.exec` und `host.file` seiner eigenen
  Aufgaben und ist kein Ausführungsgerät.
  Stand 2026-12-12 (Stufe S4b): dazu `host.applescript` und
  `host.browser.*` (ein eigener Tab im Chrome des Nutzers über dessen lokales Entwicklerprotokoll).
- **Nachtrag (Auftrag des Owners vom 2026-12-21, Task „Coordinator mode end to end“):** „Turn the mode on for every task by default“ – für die Arbeitsweise `coordinator`.
  Das ändert den Satz „auch nicht über eine Voreinstellung“ für genau diese eine Arbeitsweise: Solange der Schalter `coordinator_default` an ist (`src/agent_hub/features.json`), ist `coordinator` im Feld „Arbeitsweisen“ einer neuen Aufgabe vorausgewählt, und `task create` des Agentenwerkzeugs nennt sie, ausser mit `--no-coordinator`.
  Gewählt bleibt sie von der Person, die die Aufgabe anlegt: Sie sieht die Vorauswahl und kann sie abwählen, und der Hub schaltet nur ein, was diese Person schickt; von selbst aktiv wird weiterhin keine Arbeitsweise ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), Nachtrag „The chosen default“; [ADR-098](adr/098-working-modes.md) §§2-3).
- **Nachtrag (Auftrag des Owners vom 2026-12-24):** Der Hub führt jeden Pull Request selbst vom Veröffentlichen bis zum Merge; keine Person und kein Orchestrator fragt nach einem Schritt.
  Das ändert den Satz „von selbst aktiv wird weiterhin keine Arbeitsweise“ für genau die Arbeitsweise `coordinator`: Solange der Schalter `hub_leads_pulls` an ist (`src/agent_hub/features.json`), schaltet der Hub sie für die verantwortliche Aufgabe jedes offenen Pull Requests eines Kern-Repositorys ein.
  Eine Person schaltet sie wie jede Arbeitsweise aus, und dann bleibt sie aus ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), Nachtrag „The hub leads every pull request“; [ADR-098](adr/098-working-modes.md) §§2-3).
- **Nachtrag (Auftrag des Owners vom 2026-12-27):** Solange die Arbeitsweise `coordinator` nicht erprobt ist, ist sie keine Voreinstellung, und eine solche Voreinstellung ist eine Einstellung statt eines Schalters.
  Das ändert den Nachtrag vom 2026-12-21: Der Schalter `coordinator_default` entfällt, und vorausgewählt ist `coordinator` nur, wenn ein Admin der Organisation sie auf der Seite „Task-Bearbeitung“ einstellt (`default_modes`, ohne Einstellung leer).
  Dass die Person die Vorauswahl sieht und abwählen kann, bleibt ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), Nachtrag „The default is a setting“).
- **Nachtrag (Auftrag des Owners vom 2026-12-28):** Ob der Hub die Pull Requests einer Arbeitsgruppe führt, ist eine Einstellung dieser Arbeitsgruppe statt eines Schalters.
  Das ändert den Nachtrag vom 2026-12-24: Der Schalter `hub_leads_pulls` entfällt, und der Hub schaltet `coordinator` nur für Aufgaben einer Arbeitsgruppe ein, in der ein Admin der Organisation die Einstellung in den Einstellungen der Arbeitsgruppe eingeschaltet hat (`hub_leads`, ohne Einstellung aus).
  Ist sie aus, schaltet der Hub dort keine Arbeitsweise mehr ein, und die von ihm selbst eingeschalteten schaltet er wieder aus; eine, die eine Person gewählt hat, bleibt an ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md), Nachträge „Whether the hub leads is a setting of the workgroup“ und „The way back“).

<a id="e-33"></a>

### E-33 – Plattform-Vorgänge laufen parallel, jeder in seiner eigenen Sandbox

- **Datum:** 2026-11-26
- **Regel:** Was die Plattform für einen Nutzer erledigt, läuft gleichzeitig, wenn die Vorgänge voneinander unabhängig
  sind, und jeder in seiner eigenen, abgeschotteten Umgebung.
  Das gilt wie für Sitzungen, Testläufe und Browser auch für
  Vorgänge der Plattform selbst, etwa die Anmeldung mehrerer Abos.
  Es gibt keine Einzelplätze, die solche Vorgänge in eine
  Reihe zwingen: Was ein Vorgang braucht, gehört zu ihm.
  So hat jedes Abo sein eigenes Postfach statt eines einzigen je
  Konto.
- **Abgrenzung (Vorgabe des Owners vom 2026-12-24):** Die schweren Testläufe eines Pull Requests sind in diesem Sinn nicht unabhängig voneinander; was für sie gilt, steht allein in den Harness-Regeln, Thema [„What a pull request tests and measures“](../../images/harness/topics/tests.md).
- **Wortlaut:** „agent sollte doch so augebaut sein dass es parallel solche dinge machen kann in parallellen sandboxen“
  (zur Anmeldung von fünf neuen Abos, die nur nacheinander ging, weil die Plattform nur ein Postfach je Konto hält)
- **Bezug:** präzisiert [§16 Punkt 1](#k-16-b1) (Hunderte parallele Hauptagenten und temporäre Umgebungen) für die
  Vorgänge der Plattform; ergänzt [E-31](#e-31) (jedes Abo zentral angemeldet) und [E-32](#e-32).
- **Umsetzung:** gebaut für die Abo-Anmeldung – [ADR-100](adr/100-parallel-subscription-logins.md) (KOR-73): Postfach je
  Abo, Anmeldungen nebeneinander, jede in einer eigenen Login-VM, Prüfung für Menschen durch den Inhaber, Registrierung.

<a id="e-34"></a>

### E-34 – Alle selbst gehosteten GitHub-Actions-Läufe über agent.dfx.swiss

- **Datum:** 2026-11-25
- **Regel:** Alle selbst gehosteten GitHub-Actions-Läufe der DFX-Organisationen laufen über agent.dfx.swiss; das
  Konzept dazu steht in [spec/16-ci-runners.md](spec/16-ci-runners.md).
- **Wortlaut:** „ich will alle self hostet runns über agent.dfx.swiss laufen lassen, repo dazu ist dfxswiss/agent“ –
  als Auftrag zum Konzept: „was muss beachtet werden damit agent.dfx.swiss github runner dienstleistungen erbringen
  kann? dann das gesamte Konzept vollständig dokumentieren inkl allem, auch die Lösung für MacOs RUnner inkl der
  Abklärungen von Lizenzen und technischer Machbarkeit, anforderungen an Hardware und co. Das volle SetUp“
- **Bezug:** ergänzt [Idee 27](#k-idee-27) (Wegwerf-VM je Testlauf, [A9](#a-9)); die VM je Job legt [A20](#a-20)
  aus.
  In Spannung zu dieser Regel stehen die gerätegebundenen Läufe (Deploy), die heute auf einem Runner ausserhalb
  der Plattform laufen; ob sie das dürfen, ist offen (Entscheid D-1 in
  [spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions), [offene Abweichungen](#d-offen)).
  Ebenfalls
  in Spannung, Auflösung offen ([spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)):
  [Grundprinzip](#k-gp),
  [§2 Punkt 5](#k-2-b5) und [§16 Punkt 2](#k-16-b2) (ein CI-Job ist keine Nutzeranfrage und gehört zu keiner
  Workgroup); [§3 Punkt 5](#k-3-b5) (VM je Workgroup, nach [A20](#a-20) je Job); [§5](#k-5) (der Hub sieht keine
  Inhalte);
  [§9 Punkt 5](#k-9-b5), [§10 Punkt 3](#k-10-b3) und [§10 Punkt 6](#k-10-b6) (git und freie Shell sind
  Claude-Sessions verboten, ein CI-Gast braucht sie); [§6 Punkt 4](#k-6-b4) und [§11](#k-11) (Audit je
  Aktion mit Akteur, Zeitpunkt, Task, Session, Workgroup, Gerät, Ziel, Ergebnis und Änderungen; ein CI-Job hat
  Akteur (der GitHub-Auslöser), Zeitpunkt, Gerät, Ziel und Ergebnis, aber keinen Task, keine Session und keine
  Workgroup); [§10 Punkt 8](#k-10-b8) (Protokollierung blockierter Versuche); [E-10](#e-10) (Ausgang),
  [E-11](#e-11) (Freigaben), [E-25](#e-25) (Härtung nur auf Bestellung); [A16](#a-16) (Workflows); [Idee 46](#k-idee-46) und [Idee 47](#k-idee-47) (Abrechnung).
- **Umsetzung:** offen – Konzept [spec/16-ci-runners.md](spec/16-ci-runners.md); Entscheide offen.

<a id="e-35"></a>

### E-35 – Eine gemeinsame Kapazität: alle Server des Betreibers gehören agent.dfx.swiss, Runner werden dort bezogen

- **Datum:** 2026-11-25
- **Regel:** Es gibt keine eigenen Rechner für selbst gehostete Runner neben der Plattform; die gesamte
  Serverkapazität des Betreibers gehört agent.dfx.swiss, und ein Runner wird bei Bedarf über die Plattform bezogen.
- **Wortlaut:** „heute haben wir server für agent und server für self hostet runner, das ist inneffizient, ich will
  alle meine server kapazitäten an agent geben und wenn ich einen self hostet runner brauche dann diesen via agent
  beziehen“
- **Bezug:** dass der Runner auf denselben Geräten wie die Arbeits-VMs läuft, ist durch [E-36](#e-36) entschieden;
  dass er eine VM ist, bleibt Auslegung [A20](#a-20) (zusammengefasst in [A21](#a-21)).
  Ergänzt [E-34](#e-34) und [§3 Punkt 3](#k-3-b3) (DFX stellt eigene Ausführungsserver);
  ersetzt die Aufteilung der Ausführungsserver in [§3 Punkt 8](#k-3-b8) (initiale Serverzuordnung: ein Server für die
  DFX-Cloud-Sessions), soweit sie Kapazität ausserhalb der Plattform voraussetzt; der Hub-Teil bleibt.
  Betrifft
  [Idee 38](#k-idee-38) (Gerätewahl nach freier Kapazität), [§7 Punkt 6](#k-7-b6) (kapazitätsbasierte Verteilung)
  und [E-02](#e-02) (klare Meldung bei erreichter Kapazität).
  In Spannung zu [E-25](#e-25) (Härtung nur auf
  Bestellung), Auflösung offen ([spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)).
  In Spannung
  zu dieser Regel stehen auch die gerätegebundenen Läufe (Deploy) auf einem Runner ausserhalb der Plattform; Entscheid
  D-1 offen ([offene Abweichungen](#d-offen)).
- **Umsetzung:** offen – [spec/16-ci-runners.md](spec/16-ci-runners.md).

<a id="e-36"></a>

### E-36 – CI-Jobs teilen die Geräte mit den Arbeitsbereichen

- **Datum:** 2026-11-26
- **Regel:** CI-Jobs, auch solche mit fremdem PR-Code, laufen auf denselben Geräten wie die Arbeits-VMs der
  Workgroups; es gibt kein eigenes CI-Gerät, auch nicht innerhalb der Plattform.
- **Wortlaut:** Frage: „Ich hatte deinen Entscheid ‚alle Kapazität an agent‘ so ausgelegt, dass CI-Jobs (auch fremder
  PR-Code) auf denselben Geräten laufen wie die Agent-Arbeitsbereiche.
  Ein eigenes CI-Gerät innerhalb von
  agent.dfx.swiss wäre aber auch ‚Kapazität von agent‘ und trennt fremden Code von Kundendaten.
  Was gilt?“ –
  Antwort: gewählte Option „Alles teilen“ (Kontext, nicht Worte des Auftraggebers: der Text dieser Option in der
  Frage sagte, dass er damit entscheidet, CI-Jobs laufen auf denselben Geräten wie die Agent-Arbeitsbereiche, und dass
  das als sein Entscheid, als neue Regel, eingetragen wird)
- **Bezug:** ergänzt [E-35](#e-35); macht den Geräte-Teil von [A21](#a-21) zum Entscheid (die VM bleibt Auslegung [A20](#a-20)).
  In Spannung mit der Sicherheitsempfehlung der
  Recherche (Trennung fremden Codes vom Klartext der Workgroups): das Gate U bleibt Empfehlung (D-7, D-20 in
  [spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)); [E-25](#e-25) (Härtung nur auf Bestellung).
- **Umsetzung:** offen – [spec/16-ci-runners.md](spec/16-ci-runners.md).

<a id="e-37"></a>

### E-37 – Was eine Plattform-Operation sein kann, braucht keine VM

- **Datum:** 2026-11-26
- **Regel:** Ein Vorgang, den die Plattform selbst ausführen kann, ist ein Werkzeug der Plattform und braucht keine
  Arbeits- oder Browser-VM, zum Beispiel ein Postfach lesen.
  Eine Sitzung nennt nur den Zugang, etwa das Postfach mit
  Namen oder ID.
  Den geheimen Teil wie das Passwort sieht sie nicht, die Plattform nutzt ihn auf dem Gerät.
  Eine VM bekommt
  nur, was wirklich eine braucht, etwa eine Webseite im Browser bedienen oder Software bauen und testen.
- **Wortlaut:** „wenn ein agent einen unbuntu braucht um ein e-mail postfach abzurufen dann haben wir was falsch gemacht“
  (als fünf Agenten für neue Abos je eine Arbeits-VM starten mussten, nur um ihre Anmeldemail zu lesen)
- **Bezug:** ergänzt [E-33](#e-33) (parallel, jeder Vorgang in seiner eigenen Sandbox) und [§10 Punkt 3](#k-10-b3)
  (Sitzungen führen selbst nichts aus, alles über Plattform-Operationen).
  **Geschärft durch [E-62](#e-62)**
  (2026-12-03): „auf dem Gerät“ heisst beim zentralen Ausführungsdienst der Plattform, nie auf einem Runner-Gerät
  ([ADR-538](adr/538-a-runner-is-only-hardware.md)).
- **Umsetzung:** gebaut für das Postfach – [ADR-099](adr/099-mailboxes-read-by-the-platform.md) (KOR-74,
  [Entscheidungen](decisions/KOR-74.md)): Operation `mail.find` ohne VM, das Passwort bleibt auf dem Gerät; E2E-74
  (`e2e/platform/specs/e2e-74-mailbox.spec.ts`).
  **Geändert durch [E-74](#e-74)** (2026-12-10): Einträge des Agenten-Tresors, die ihr Eigentümer einzeln erlaubt,
  dürfen als maskierte Umgebung oder Datei in eine Arbeits-VM – ausgeschaltet, bis er sie erlaubt, höchstens ein Task
  und 8 Stunden, protokolliert, nur in Workgroups ohne anderen Schreibenden
  ([ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md) Entscheid 3).

<a id="e-38"></a>

### E-38 – Ein eigener Tresor nur für Agenten: Konzept, noch nicht umsetzen

- **Datum:** 2026-11-26
- **Regel:** agent.dfx.swiss bekommt einen eigenen Tresor für die Zugänge der Agenten, getrennt vom internen Tresor des
  Betreibers für seine Mitarbeiter: eigene Daten, eigene Schlüssel, kein Abgleich.
  Agenten benutzen die Geheimnisse
  daraus, ohne sie zu sehen ([E-37](#e-37)).
  Bisher ist das **nur ein Konzept**
  ([ADR-101](adr/101-agent-vault.md), Status „Proposed“).
  Gebaut wird erst, wenn der Auftraggeber es beauftragt.
- **Wortlaut:** „wir sollten auch sowas anbiten wie dfxvault.com aber nur für agents, überlege dir dafür bitte ein
  konzept. (nein wir nehmen das nicht auf die selbe plattofrm, dfxvault ist nur für dfx intern, agent braucht as
  eigenes)“ und zum vorgelegten Konzept: „nur als Konzept anlegen, noch nicht umsetzen“
- **Bezug:** baut auf [E-37](#e-37) (eine Sitzung hält nie das Geheimnis, das sie nennt) und [E-33](#e-33) auf.
  Als
  Arbeitsweise nie Pflicht und nie von selbst an ([E-32](#e-32)).
- **Umsetzung:** offen – **beauftragt durch [E-74](#e-74)** (2026-12-10): Stufe 1 von
  [ADR-101](adr/101-agent-vault.md) mit persönlichen Sammlungen und der SSH-Weiterleitung, als Stufe S1 von
  [ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md); zuvor nicht beauftragt, nur Konzept.

<a id="e-39"></a>

### E-39 – Prüfungen für Menschen löst der Mensch, die Plattform öffnet ihm dafür die Fernsteuerung

- **Datum:** 2026-11-26
- **Regel:** Stößt ein Agent auf eine Prüfung, die einen Menschen verlangt, etwa ein Bilderrätsel, Cloudflare oder ein
  Captcha, dann umgeht er sie nicht und bricht nicht einfach ab.
  Die Plattform hält den Vorgang an und öffnet dem Inhaber
  die Fernsteuerung der betroffenen Sandbox: ein Live-Bild mit Klick- und Eingabeweitergabe, wie VNC, direkt auf
  agent.dfx.swiss.
  Er löst die Prüfung selbst, danach läuft der Vorgang weiter.
  Klicken darf nur der Mensch mit seiner
  eigenen Identität, nie ein Agent.
- **Wortlaut:** „bei so einer situation bitte vnc öffnene, dann mach ich das kurz“ (als die Agenten bei der Registrierung
  neuer Claude-Konten vor einem Bilderrätsel anhielten)
- **Bezug:** ergänzt [E-33](#e-33) (jeder Vorgang in seiner eigenen Sandbox) und [E-05](#e-05) (Fehlendes wird angestoßen).
  Die Plattform umgeht nie eine Prüfung.
- **Umsetzung:** teils – Live-Bild mit Klickweitergabe für die Abo-Anmeldung (KOR-73); echte VNC-Verbindung zur
  Anmelde- und Browser-Sandbox für die eigene Identität des Inhabers über das Agentenwerkzeug
  ([ADR-106](adr/106-vnc-when-a-human-is-needed.md)) oder mit dem Knopf „Bildschirm übernehmen“ auf agent.dfx.swiss (ADR-106 Abschnitt 3a).
  **Neu
  gefasst durch [E-55](#e-55)** (2026-12-04): Die Regel gilt für den handelnden Client, nicht für eine Art von Konto –
  die Prüfung löst der Inhaber des Kontos in einem Client, den er selbst bedient, mit welcher Anmeldemethode auch
  immer; ein delegierter Agentenschlüssel übernimmt nie die Fernsteuerung
  ([ADR-563](adr/563-one-account-model.md) §10.5).
  **Geändert am 2026-12-27** (Entscheid des Owners: „ich will es so haben wie ich definiert habe“, also „ich will keinen link, ich will dass du alles erledigst und wenn ich eingreifen muss dann gibst du mir kurz vnc“):
  Der gekoppelte Agent einer Person öffnet ihr den Bildschirm vollständig, verbunden im VNC-Programm ihres Computers; sein Schlüssel hält dafür die Fernsteuerung der Bildschirme seines Nutzers.
  Der Agent arbeitet selbst in der Sandbox („du sollst ihn auch bedienen, du bist hier zum arbeiten“); eine Prüfung für Menschen beantwortet weiterhin der Mensch, das ist seither eine Regel für den Agenten und keine technische Schranke ([ADR-106](adr/106-vnc-when-a-human-is-needed.md) Abschnitt 3b).

<a id="e-40"></a>

### E-40 – Angemeldet bleiben: Neuladen und neue Tabs verlangen keine neue Anmeldung

- **Datum:** 2026-11-26
- **Regel:** Wer sich auf agent.dfx.swiss angemeldet hat, bleibt in diesem Browser angemeldet und entsperrt – nach dem
  Neuladen, nach dem Schliessen und erneuten Öffnen des Tabs und nach einem Neustart des Browsers –, bis er sich
  abmeldet.
  Die Anmeldung erneuert sich selbst, solange der Browser genutzt wird.
  „Angemeldet bleiben“ ist wählbar und
  voreingestellt an; ausgeschaltet gilt das bisherige Verhalten.
  Abmelden entfernt alles, was der Browser dafür hält.
- **Wortlaut:** „ich will auf agent eingeloggt bleiben, auch wenn ich reload mache oder tab schliesse und komplett neu
  öffne“
- **Bezug:** ändert die bisherige Festlegung, dass Identitäts- und Bereichsschlüssel nur im Speicher liegen und ein
  Neuladen den Passkey verlangt ([spec/06-web.md](spec/06-web.md) §2.3); setzt [Idee 30](#k-idee-30) (Verschlüsselung
  ohne Nachteile für die Bedienung) für die Anmeldung um.
- **Umsetzung:** gebaut – [ADR-102](adr/102-stay-signed-in.md) (KOR-76): der Gerätschlüssel des Browsers
  ([ADR-006](adr/006-passkey-prf-key-management.md)) öffnet die Identität beim Start, die Sitzung erneuert sich mit dem
  noch gültigen Sitzungsschlüssel (`POST /v1/session/renew`), „Angemeldet bleiben“ in den Einstellungen; die
  Anmeldeseite meldet seit #1823 ohne Schalter angemeldet bleibend an.

<a id="e-41"></a>

### E-41 – Tasks erfassen wie Tickets in Jira

- **Datum:** 2026-11-26
- **Regel:** Ein Task lässt sich erfassen wie ein Ticket in Jira, ohne dass dabei ein Agent zu arbeiten beginnt.
  Ein
  erfasster Task hat einen Titel und eine Beschreibung („Thema xy muss man anschauen“).
  Er lässt sich einer Person,
  einem Thema, einer GitHub-Organisation und einem Repository zuordnen und mit einer Dringlichkeit versehen; sein
  Status ist todo, inProgress oder completed.
  Erfassen, Zuordnen und Ändern gehen in der Weboberfläche und mit dem
  Agentenwerkzeug ([E-04](#e-04)); die Aufgabenübersicht ([E-21](#e-21)) filtert nach diesen Feldern.
  Ein Agent
  arbeitet an einem erfassten Task erst, wenn ihn jemand startet oder einem Agenten zuordnet; dann ist der Status
  inProgress, mit dem Abschluss completed.
  Eine Anfrage an einen Agenten erzeugt weiterhin sofort einen Task mit
  Agent; er trägt dieselben Felder.
- **Wortlaut:** „das entspricht nicht meinen anforderungen, ich will einen erfassten task, analog einem jira ticket“
  (zu einem Task, der nur aus dem Chat mit einem Agenten bestand) und „ok, das bitte hinzufügen, ich will tasks
  erfassen können, analog jira, also thema xy muss man anschauen, task soll man einer person zuordnen können, einem
  thema zuordnen können, einer github orga zuordnen können, einem repo zuordnen können, mit dringlichkeit versehen
  können, und status, todo, inProgress, completed.“
- **Bezug:** erweitert [§2 Punkt 5](#k-2-b5) (Task mit ID, Kurzbeschreibung und Workgroup) um diese Felder und um das
  Erfassen ohne Agent; ändert [Idee 43](#k-idee-43) (jeder Task erhält seinen Hauptagenten) dahin, dass ein erfasster
  Task seinen Agenten erst beim Start bekommt; ergänzt [E-21](#e-21).
  Einzelheiten: Auslegung [A22](#a-22).
- **Umsetzung:** gebaut – [ADR-107](adr/107-captured-tasks.md) (KOR-77); die Aufgabenübersicht als Dashboard über
  alle Organisationen mit diesen Filtern und Zählern [ADR-108](adr/108-task-dashboard.md).

<a id="e-42"></a>

### E-42 – Eine Landing-Page wie dfx.swiss, gebaut von einem Agenten mit Fable 5.2

- **Datum:** 2026-11-26
- **Regel:** agent.dfx.swiss hat eine öffentliche Landing-Page, die das Projekt vorstellt und in etwa aussieht wie
  dfx.swiss: oben rechts der Login-Button, unten der Footer.
  Bauen muss sie ein Agent mit dem Modell Fable 5.2.
  Er sieht
  sich an, was agent kann, und entscheidet selbst, wie man es am besten vermarktet und präsentiert.
- **Wortlaut:** „auf agent.dfx.swiss soll es in etwa gleich aussehen wie auf dfx.swiss, also eine landing-page welche
  das projekt vorstellt, oben rechts Login Button, unten den Footer und co“ und „die Landing page für agent soll
  zwingend ein Fable 5.2 agent bauen, er soll sich dabei ansehen was agent kann und selber entscheiden wir man das am
  besten vermakrtet und präsentiert“
- **Bezug:** stellt der Anmeldung ([§1](#k-1)) eine öffentliche Seite voran.
  Einzelheiten: Auslegung [A23](#a-23).
- **Umsetzung:** teils – die Seite ist gebaut ([spec/06-web.md §2.4a](spec/06-web.md#24a-landing-page));
  der Weg in die App liegt unter `/app`.
  Wer sie mit welchem Modell baut, regelt seit 2026-12-03 [E-53](#e-53); die
  Überarbeitung mit Fable 5.2 ist offen.
  Die Plattform kennt noch keine Modellwahl je Task.

<a id="e-43"></a>

### E-43 – Ein Task sieht aus wie Claude Code, lokal gestartet

- **Datum:** 2026-11-27 (Präzisierung am Abend desselben Tages)
- **Regel:** Die erste Eingabe eines Tasks bleibt, wie sie ist.
  Sobald die Hauptsession in ihrer VM angelegt ist, ist
  die Task-Seite im Browser vom lokal gestarteten Claude-Code-Terminal nicht zu unterscheiden: die echte Ausgabe der
  TUI über die ganze Fläche, dunkel, in Terminalschrift, Farben und Symbolen von Claude Code, ohne Web-Rahmen, Karten
  oder Chat-Blasen; die Navigation ist eine schlanke Leiste.
  Es gibt genau ein Eingabefeld: es sieht aus wie die
  Eingabebox von Claude Code und steht an ihrer Stelle, darunter die Statuszeile der TUI.
  Enter sendet, Umschalt+Enter
  macht einen Zeilenumbruch, Esc unterbricht den laufenden Turn.
  Auch auf dem Handy wie ein Terminal, lesbar, die
  Eingabe unten.
  Eingaben über dieses Eingabefeld bleiben signierte Prompts.
  Der Chat bleibt als zweite Ansicht.
  (Der
  frühere Satz „das Terminal selbst nimmt keine Tastendrücke an“ ist mit [E-52](#e-52) aufgehoben.)
- **Wortlaut:** „ich will auf agent.dfx.swiss die selbe UI Ansicht haben wenn ich eine Claude Session starte wie wenn
  ich claude local starten würde“ und, auf die Wahl zwischen Terminal-Ansicht mit Eingabefeld (A), Chat im
  Claude-Code-Stil (B) und echt interaktivem Terminal (C): „A, das allererste Eingabefeld bleibt wie es heute ist, dann
  wird eine neue Session in einer VM angelegt und von da an soll alles im Claude Code UI Style angezeigt werden“; am
  Abend als Abnahme: „es soll wirklich gleich aussehen wie das claude terminal, im browser“
- **Bezug:** ändert [§6 Punkt 6](#k-6-b6) (Standardansicht: Chat) – Standardansicht ist jetzt die Terminalansicht
  von [§6 Punkt 7](#k-6-b7) mit dem Eingabefeld an der Stelle der Eingabebox.
  Dass die Terminalansicht read-only bleibt
  und Prompts nur über dieses Eingabefeld kommen, galt bis [E-52](#e-52) und ist dort aufgehoben.
  Ein echt
  interaktives Terminal (C) hat der Auftraggeber hier nicht gewählt und es ist nicht gebaut; was deshalb anders bleibt
  als lokal (Scrollen in der TUI, Tasten wie Umschalt+Tab, Pfeiltasten, Slash-Befehle), nennt
  [ADR-105](adr/105-claude-code-view-as-task-default.md) („What stays different“) – seit E-52 nicht mehr verboten,
  sondern nur nicht gebaut.
- **Umsetzung:** gebaut – Task-Tab „Claude Code“ ([ADR-105](adr/105-claude-code-view-as-task-default.md),
  [spec/06-web.md](spec/06-web.md) §5.2a, Nachweis [acceptance/E-43](acceptance/E-43/README.md)); seit
  [E-46](#e-46) zeigt der Tab das Textprotokoll im Stil von Claude Code statt der Terminalaufzeichnung.
- **Änderung 2026-12-02 (Standardansicht):** Der Link eines Tasks ohne Tab öffnet den Task selbst, nicht mehr
  „Claude Code“: Standard und erster Tab der Task-Seite ist „Details“ (der Task als Ticket, [spec/06-web.md](spec/06-web.md)
  §5.2b); „Claude Code“ wählt man als Tab (`?tab=terminal`), und wer einen Agenten startet, landet dort.
  Das gilt für
  jeden Link auf einen Task (App, Benachrichtigungen, Mails, Werkzeuge, von außen eingefügt); Links mit Tab öffnen
  weiter diesen Tab.
  Wortlaut: „wenn ich sage gib mir den link zum task dann will ich den task, nicht claude code“ und
  auf das Angebot, Links mit `?tab=details` zu verteilen: „nein, ich will dass es der default der plattform so macht“.
  Damit ändert sich die Standardansicht von [§6 Punkt 6](#k-6-b6) erneut; das Aussehen und die Bedienung des Tabs
  „Claude Code“ bleiben, wie oben festgelegt ([ADR-105](adr/105-claude-code-view-as-task-default.md), Nachtrag vom
  2026-12-02).
- **Änderung 2026-12-12 (Rahmen und Scrollposition, Pull Request #1014):** Auf den Bericht des Auftraggebers vom
  2026-12-12 hin, als Fehler behoben und ohne Schalter: Der Tab „Claude Code“ steht wie jeder andere Tab im Rahmen der
  Seite – Kopfzeile und Navigation der App bleiben sichtbar – und füllt die Höhe, die darunter frei ist; sein Aussehen
  (dunkel, Terminalschrift, schlanke Leiste mit Zurück, Titel und Tabs, die Eingabebox unten) bleibt.
  Der Rahmen behält
  dabei das Farbschema der App, nur die Fläche des Protokolls ist dunkel.
  „Über die ganze Fläche“ und „ohne
  Web-Rahmen“ gelten nur noch auf Wunsch: Die Schaltfläche „Vollbild“ legt das Protokoll über das ganze Fenster, dieselbe
  Schaltfläche („Vollbild verlassen“) oder Esc führt zurück; im Vollbild verlässt Esc zuerst das Vollbild und
  unterbricht erst ein zweites Esc den laufenden Turn.
  Das Protokoll öffnet an der neuesten Zeile, wie ein Terminal, und
  bleibt dort, während neue Zeilen kommen; hat die Person nach oben gescrollt, springt es nicht, und „Zum neuesten
  Eintrag springen“ führt zurück.
  „Mehr laden“ hält die sichtbare Stelle.
  Dasselbe gilt für die Seite „Orchestrator“,
  die den Task des Orchestrators auf diesem Tab öffnet ([spec/06-web.md](spec/06-web.md) §5.2a).
- **Änderung 2026-12-26 (kein „Mehr laden“):** „Mehr laden“ entfällt.
  Ältere Zeilen des Protokolls kommen beim Scrollen von selbst, und die sichtbare Stelle bleibt dabei stehen ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) §12).

<a id="e-45"></a>

### E-45 – Prompts tragen Dateien und Bilder

- **Datum:** 2026-11-27
- **Regel:** Wer einem Agenten schreibt, kann dem Prompt – dem ersten eines Tasks wie jedem weiteren – Dateien und
  Bilder anhängen, nicht nur Text.
  Die Anhänge sind Ende-zu-Ende verschlüsselt wie der Prompt selbst und werden als
  eigene Objekte beim Hub abgelegt, damit sie in voller Größe und Qualität ankommen (Variante B, keine verkleinerten
  Bilder im Prompt).
  Der Agent findet sie als Dateien in seinem Arbeitsbereich, der Prompt nennt ihre Pfade; im
  Chatverlauf sieht jeder Leser des Tasks die Anhänge, Bilder als Bild.
- **Wortlaut:** „ich hätte auf […] gern die option nicht nur mit text zu arbeiten sondern auch bilder hochzuladen“ und
  auf die Frage nach der Variante „B, soll für Dateien und Bilder funktionieren“
- **Bezug:** ergänzt [§6 Punkt 2](#k-6-b2) (Prompts als verschlüsselte Inhalte) um Anhänge; hebt die frühere
  Festlegung „attachments reserved, empty in v1“ des Prompt-Inhalts ([spec/03-api.md](spec/03-api.md) §10) auf.
- **Umsetzung:** gebaut – [ADR-109](adr/109-prompt-attachments.md) (ATT-01); Anhänge mit dem Agentenwerkzeug
  ([E-04](#e-04)) folgen in einem eigenen Paket.

<a id="e-46"></a>

### E-46 – Nur Text, keine Bildschirm- oder Videoaufzeichnungen

- **Datum:** 2026-12-01
- **Regel:** Die Plattform speichert und überträgt ausschliesslich Text und versionierten Text, wie bei Git.
  Bildschirm-, Terminal- und Videoaufzeichnungen sind verboten: keine Aufzeichnung von Bildschirm- oder
  Terminalinhalten (etwa `session.terminal`, asciicast-Dateien, Screencasts oder Videos), weder im Gast noch im Runner,
  im Hub, in Checkpoints, in Sicherungen oder im Web.
  Claude Code wird in Textform protokolliert: Prompts, Ausgaben,
  Werkzeugaufrufe, Hook-Entscheide und Dateiänderungen als Text; im Journal und in den Ereignissen tragen
  Werkzeugaufrufe seit dem Entscheid vom 2026-12-12 nur die Fakten ihres Ergebnisses und Dateiänderungen nur Pfade und
  Fakten, ohne Ergebnistext und ohne Dateiinhalte ([E-67](#e-67)) - den Stand hält Git.
  Vorhandene
  Aufzeichnungen werden vollständig gelöscht.
  Eine Prüfung stellt sicher, dass nie wieder eine Aufzeichnung entsteht.
- **Wortlaut:** „Bildschirmaufzeichnungen sind verboten! wir arbeiten ausschliesslich mit text und versioniertem text a
  la git“ und „alle videodateien vollständig löschen! mittels pr sicherstellen das sowas nie wieder passiert. wir
  speichern alles in Textform.
  Claude Code muss in Textform protokolliert werden.“
- **Bezug:** hebt die gespeicherte Terminalansicht ([ADR-016](adr/016-stored-read-only-terminal.md)) und die
  Claude-Code-Ansicht als Standard ([ADR-105](adr/105-claude-code-view-as-task-default.md)) auf, soweit sie auf einer
  Terminalaufzeichnung beruhen; die Ansicht einer Session zeigt ihr Textprotokoll.
  Das Fenster von
  [E-56](#e-56) ist ein `tmux attach` über SSH; nach der Klarstellung vom 2026-12-04 ist das keine Ausnahme: seine
  Bytes gehen live und Ende-zu-Ende verschlüsselt zwischen dem Rechner der Person und der VM und werden nirgends
  gespeichert oder aufgezeichnet.
- **Umsetzung:** gebaut – Aufzeichnung in Gast, Runner, Hub und Web entfernt; der Tab „Claude Code“ und die
  Session-Ansicht zeigen das Textprotokoll (der Tab seit 2026-12-12 im Rahmen der Seite und an der neuesten Zeile
  geöffnet, Vollbild auf Wunsch, [E-43](#e-43), Pull Request #1014); vorhandene Aufzeichnungen löscht der Gast beim Start (Journal,
  `terminal.cast`), der Runner vor seinem ersten Push (Outbox) und der Hub mit `agent-hub storage-cleanup --apply
  --class terminal` (aus #329, HOT-37 Teil 2; seit #1127 misst `--phase terminal` allein nur); lokale Sessions waren nach [E-47](#e-47) Text (Textprotokoll und Texteingabe,
  [ADR-308](adr/308-local-agent-desktop-launcher.md); entfernt nach [E-51](#e-51)); die Prüfung gegen Rückfall ist
  `tests/platform/test_text_only.py` ([contracts/changes/E-46.md](../../contracts/changes/E-46.md)).
- **Klarstellung (2026-12-04):** Verboten sind nur das Aufzeichnen und das Speichern von Bildschirm-, Terminal- oder
  Videoinhalten.
  Die Live-Übertragung von Terminaltext (Zeichen und Farben, etwa tmux über SSH), die nirgends
  gespeichert wird, ist erlaubt.
  Auf die Erklärung, dass tmux den Bildschirm als Text überträgt und nie speichert,
  sagte der Auftraggeber: „ja mach, pr ohne review“.
  REVIEW.md („Text only (E-46)“) hatte die Regel auf
  „records, transmits or stores“ ausgeweitet und folgt wieder diesem Wortlaut.
- **Verhältnis zu [E-66](#e-66) (2026-12-08):** Das Löschen gespeicherter Aufzeichnungen durch den Hub
  (`session.terminal`, `browser.action` – auf Produktion am 2026-12-12 mit der damaligen Phase `browser` ausgeführt –,
  heute `agent-hub storage-cleanup --apply --class terminal` und `--apply --class browser-pictures`) und das
  Verwerfen von Live-Bildern und abgewiesenen Terminal-Ereignissen ist unter E-66 eine erfasste Ausnahme, bis der
  Auftraggeber zwischen E-46 und E-66 entscheidet ([Offene Abweichungen](#d-offen)); bis dahin gilt E-46 hier
  unverändert, und es bleibt kein ungeklärter Widerspruch.

<a id="e-47"></a>

### E-47 – Lokaler Agent per Desktop-Icon: dieselbe tmux-Session lokal und auf agent.dfx.swiss steuerbar

- **Datum:** 2026-11-30
- **Regel:** Ein Icon auf dem macOS-Schreibtisch startet einen lokalen Agenten: Jeder Doppelklick legt eine neue,
  unabhängige tmux-Session an, startet darin Claude Code auf dem eigenen Rechner, öffnet das lokale Terminal und
  meldet die Session bei agent.dfx.swiss an, wo sie als Task sichtbar ist.
  Lokal und auf agent.dfx.swiss wird dieselbe
  tmux-Session beobachtet und gesteuert: lokal im Terminal mit tmux, auf agent.dfx.swiss nach [E-46](#e-46) nur als
  Text – das Textprotokoll von Claude Code (Ausgaben, Werkzeugaufrufe; seit dem Entscheid vom 2026-12-12 nur mit den
  Fakten ihres Ergebnisses, ohne Ergebnistext, [E-67](#e-67)) und eine Texteingabe, deren
  Nachricht in dieselbe tmux-Session geschrieben und mit Enter abgeschickt wird; schreiben darf dort nur, wer die
  Session gestartet hat.
  Die lokale Session wird nie als Terminal aufgezeichnet.
  Das Schließen des Terminalfensters
  beendet Claude Code nicht; bestehende Sessions lassen sich jederzeit wieder öffnen, mehrere laufen parallel.
  Eine
  Auswahl bestehender Sessions beim Start gehört nicht zu V1.
- **Wortlaut:**
  > ## 1. Local Agent Desktop Launcher – V1
  >
  > - Auf dem macOS-Desktop befindet sich ein Icon zum Starten eines lokalen Agents.
  > - Jeder Doppelklick erstellt eine neue, unabhängige tmux-Session und startet darin Claude Code.
  > - Die Session wird automatisch bei `agent.dfx.swiss` registriert und ist dort sichtbar.
  > - Die Ausführung erfolgt vollständig auf dem lokalen Rechner.
  > - Das lokale Terminal öffnet sich automatisch.
  > - Die Session kann sowohl lokal als auch über `agent.dfx.swiss` überwacht und interaktiv gesteuert werden.
  >   Beide
  >   Oberflächen greifen auf dieselbe tmux-Session zu.
  > - Beim Schliessen des lokalen Terminalfensters läuft Claude Code im Hintergrund weiter.
  > - Bestehende Sessions können jederzeit wieder geöffnet werden.
  > - Mehrere Sessions können parallel ausgeführt werden.
  > - Eine Auswahl bestehender Sessions beim Start ist nicht Bestandteil von V1.
  >   Jeder Doppelklick startet eine neue
  >   Session.
- **Bezug:** folgt [E-46](#e-46) (nur Text): auf agent.dfx.swiss weder Terminalansicht noch Tastaturweg, die
  Steuerung im Browser ist eine Texteingabe; damit blieb [§6 Punkt 7](#k-6-b7) (kein Tastaturweg ins Terminal) auch
  für lokale Sessions gewahrt (dieses Verbot ist mit [E-52](#e-52) aufgehoben).
  Ergänzt [§3 Punkt 5](#k-3-b5) (Ausführung in Lima-VMs) und
  [§10](#k-10) (Harness und Ausführungsverbot) um die lokale Session auf dem Rechner des Nutzers, für den das
  Ausführungsverbot nach [A3](#a-3) nicht gilt; nutzt das eigene Gerät von [Idee 35](#k-idee-35).
  Für Sessions in
  Plattform-VMs gelten §6 Punkt 7 und §10 unverändert.
  Präzisiert [E-32](#e-32) („nichts läuft lokal“): die
  lokale Session ist eine Arbeitsweise, die der Nutzer mit dem Doppelklick wählt.
- **Umsetzung:** **ersetzt durch [E-51](#e-51)** (2026-12-02, der Owner auf die Frage nach dem Icon „DFX Agent“: „das
  kann weg“): Die lokale Session ist entfernt, das Programm „DFX Cloud Task“ tritt an die Stelle ihres Icons
  ([ADR-484](adr/484-cloud-task-window.md), Abschnitt „The local session is removed“; `window install` beendet, was von
  ihr auf dem Rechner übrig ist, der Hub beendet ihre noch laufenden Sessions mit dem Grund `local_session_removed`).
  Vorher gebaut – [ADR-308](adr/308-local-agent-desktop-launcher.md) (LCL-01, jetzt abgelöst); nach E-46 auf
  Textprotokoll und Texteingabe umgestellt (LCL-02).

<a id="e-49"></a>

### E-49 – Ein KI-Agent ist seinem Nutzer gleichgestellt

- **Datum:** 2026-12-01
- **Regel:** Ein KI-Agent, der für einen Nutzer handelt, ist diesem Nutzer gleichgestellt: Was der Nutzer auf der
  Plattform darf, darf sein Agent auf dieselbe Weise und mit derselben Wirkung – dieselben Rechte, dieselben
  Prüfungen, dieselbe Zuordnung im Audit, im Verbrauch und bei GitHub (der Agent handelt für seinen Nutzer, und die
  Folgen gehören dem Nutzer wie bei dessen eigener Anweisung).
  Das gilt für jede Identität, mit der der Agent
  auftritt, auch für eine eigene Identität des Agenten.
  Eine Ungleichbehandlung ist nur erlaubt, wenn eine
  geschriebene Ausnahme in dieser Datei oder in der Spezifikation den Fall und den Grund nennt; jede andere
  Ungleichbehandlung ist ein Fehler und wird behoben.
  Dass ein Eingriff über den Agenten kam, darf angezeigt werden;
  es mindert seine Wirkung nicht.
- **Changed by [E-107](#e-107)** (2026-12-31): There is no exception any more.
  The sentence that a written exception allows a difference is lifted, and with it every list of exceptions in this entry.
  What still lies with the person today is a defect and stands with its group in [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4.
- **Wortlaut:** „prüfe bitte mit einem eigenen agenten ob es im agent repo nicht unmissverständlich klar geregelt
  ist, dass ein ki agent gleichberechtigt mit einem menschen sein muss, ich bin der meinung das haben wir klar als
  anfgorderung definiert, wenn das nicht klar als regel drinsteht dann muss das ergänzt werden“
- **Bezug:** fasst [E-04](#e-04) (der Agent kann alles, was ein Mensch mit Passkey in der Oberfläche kann),
  [E-26](#e-26) (KI-Agenten sind Nutzer wie Menschen), [E-27](#e-27) (alles, auch ohne Mensch) und [A3](#a-3) (der
  Agent hält die Identität seines Nutzers) zu einer Regel über Rechte und Zuordnung zusammen, nicht nur über
  Funktionen; ergänzt [A15](#a-15): die Anweisung des Agenten trägt seinen Nutzer.
  Die geschriebenen Ausnahmen bleiben
  und sind abschließend: die WebAuthn-Zeremonien, die einen Authenticator brauchen
  ([spec/11-agent-access.md](spec/11-agent-access.md) §6); die Passkey-Zustimmung des Menschen zu einem neuen
  Hauptorchestrator seines Kontos ([Idee 34](#k-idee-34), [A3](#a-3), [E-27](#e-27)); das Lösen einer Prüfung für
  Menschen, das nie ein Agent übernimmt ([E-39](#e-39)).
- **Umsetzung:** die Funktionsgleichheit ist gebaut ([ADR-056](adr/056-delegated-agent-access.md),
  `agent_hub/agents/scope.py`, [agent-parity.md](agent-parity.md)).
  Seit dem Entscheid des Owners vom 2026-12-17 ([ADR-1528](adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md)) darf auch der gehostete Orchestrator alles, was sein Nutzer darf.
  Seine geschriebenen Ausnahmen sind dort abschließend genannt: Passkey, Sicherheit des Kontos, Zustimmungen der Person und Befehle, die auf dem eigenen Rechner des Werkzeugs wirken.
  **Die geschriebenen Ausnahmen sind durch [E-55](#e-55) neu gefasst**
  (2026-12-04, [ADR-563](adr/563-one-account-model.md) §10.5): (a) eine WebAuthn-Zeremonie braucht einen
  Authenticator – eine Eigenschaft der Methode Passkey, nicht einer Art von Konto; (b) einen neuen Hauptorchestrator
  bestätigt eine frische Bestätigung mit einer Anmeldemethode des Kontos, nie der delegierte Schlüssel allein; (c) eine
  Prüfung für Menschen löst der Inhaber in einem Client, den er selbst bedient, nie ein delegierter Agentenschlüssel.

<a id="e-50"></a>

### E-50 – Alles liegt zentral auf agent.dfx.swiss und ist auf jedem Gerät ohne Handgriff verfügbar

- **Datum:** 2026-12-02
- **Regel:** Alles, was eine Sitzung braucht – Passwörter, Tokens, Schlüssel, verbundene Konten, Abos,
  Einstellungen –, ist zentral auf agent.dfx.swiss gespeichert und von dort auf jedem Gerät der Plattform verfügbar,
  ohne Handgriff eines Benutzers oder Betreibers je Gerät.
  Nichts davon liegt nur auf einem Gerät, nur in einem
  Browser oder nur bei einem lokalen Agenten.
  Ein neues Gerät, ein weiterer Browser oder ein neuer Agent ändert
  daran nichts: Was gespeichert ist, bleibt gültig und ist sofort nutzbar.
- **Wortlaut:** „bist du sicher dass das die richtige vorgehensweise ist? muss das nicht zentral über
  agent.dfx.swiss gemanaged werden????“ – „ich denke du machst das alles komplett falsch und alles viel zu
  kompliziert“ – „also nochmals: agent.dfx.swiss ist das zentrale element und dort muss alles gespeichert
  sein! passwörter oder auth tokens und co, alles muss vollständig zentral gespeichert werden. wenn du das nicht tust
  dann haben unsere kunden eine schlechte benutzererfahrung oder wir haben ein totales durcheinander in der
  architektur. stelle bitte unmissverständlich klar in den agent repo dass alles gespeichert werden muss, sonst
  können wir nicht effeizient arbeiten“
- **Bezug:** dehnt [E-31](#e-31) (Abos zentral) und [E-32](#e-32) (nichts läuft lokal) auf alle Zugangsdaten und
  Einstellungen aus; schärft [Idee 30](#k-idee-30) (Verschlüsselung ohne UX-Nachteile): Die Verschlüsselung bleibt,
  darf aber keinen Handgriff je Gerät verlangen.
  Anlass: Am selben Tag kam ein zweites Gerät zur Plattform;
  Sitzungen anderer Mitglieder konnten dort ihr eigenes GitHub-Konto nicht benutzen, Geheimnisse des Betreibers
  mussten von Hand von Gerät zu Gerät kopiert werden, und ein Wechsel des Haupt-Agenten machte die GitHub-Konten der
  Organisation für alle Aufgaben unbrauchbar.
- **Umsetzung:** teils – ein zertifiziertes Plattform-Gerät tritt jeder Organisation mit Plattformzugang von selbst
  bei, bekommt deren Schlüssel über den bestehenden Abgleich und nimmt Sitzungen nach seiner Auslastung auf
  ([E-71](#e-71): das am wenigsten ausgelastete Gerät zuerst; zuvor nach freiem Platz), ohne
  Zuweisung durch einen Admin ([ADR-471](adr/471-platform-devices-serve-every-organization.md)); der
  Plattform-Schlüssel ([ADR-470](adr/470-platform-key.md)) gibt jedem Plattform-Gerät die Zugangsdaten jeder Person
  ohne Handgriff; jede Stelle, die heute noch widerspricht, steht unter [Offene Abweichungen](#d-offen).
  **Geschärft durch [E-62](#e-62)** (2026-12-03): „zentral“ heisst beim zentralen Ausführungsdienst der Plattform,
  nie auf einem Runner-Gerät; „auf jedem Gerät verfügbar“ heisst, dass jede Sitzung auf jedem Gerät nutzen kann, was
  sie braucht, nicht, dass jedes Gerät die Zugangsdaten hält
  ([ADR-538](adr/538-a-runner-is-only-hardware.md)).
  **Geschärft durch [E-73](#e-73)** (2026-12-08): Zentral liegt auch die Entscheidung, welches Abo und welchen
  Modellzugang eine Session nutzt; kein Gerät trifft sie für sich
  ([ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)).
  **Geändert durch [E-74](#e-74)** (2026-12-10): Die Laptop-Brücke von
  [ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md) §4 erreicht, was nur auf dem Laptop des
  Nutzers liegt, und hält ihre Einstellungen dort; nur für den Nutzer, der sie einrichtet.
  Stand 2026-12-12 (Stufe
  S4a): Auf dem Laptop liegen nur die Bestätigung je Operation (zuerst an) und die befristeten Erlaubnisse je Aufgabe
  und Kategorie (`host.json`); die Liste der abgewiesenen Zugangswerkzeuge ist nach bestem Bemühen, der Rest des
  Kontos bleibt erreichbar (ADR-904 Entscheidung 5).

<a id="e-51"></a>

### E-51 – Ein Programm auf dem Schreibtisch: ein normaler Task in der Cloud, gesteuert aus einem lokalen tmux-Fenster

- **Datum:** 2026-12-02
- **Regel:** Ein Programm auf dem macOS-Schreibtisch fragt nach einem Text.
  Dieser Text wird einmal gesendet und ist
  zugleich der Text des neuen Tasks und der erste Prompt seiner Hauptsession, genau wie bei einem Task aus dem Browser
  oder mit `task create`.
  Die Session läuft vollständig auf agent.dfx.swiss, wie jeder andere Task (Planung,
  Arbeits-VM, Harness, Hooks, Modellzugang, Abos, Abrechnung, GitHub-Operationen, Checkpoints, Arbeitsweisen, Ende
  und Schliessen).
  Auf dem Rechner der Person läuft nur ein tmux-Fenster: Darin liest sie, was die Session tut – live
  und von Beginn an –, und schreibt weitere Prompts direkt.
  Schliessen des Fensters, Ruhezustand, Netzverlust oder ein
  ausgeschalteter Rechner halten die Session nicht an und ändern sie nicht.
  Das Fenster lässt sich für denselben Task
  später und von einem anderen Rechner derselben Person wieder öffnen, auch für einen Task, der nicht mit dem Programm
  angelegt wurde; mehrere Fenster laufen nebeneinander.
  Was die Session nicht kann (Hub nicht erreichbar, Warten auf
  eine VM, Fehler, Ende, Warten auf eine Antwort), sagt das Fenster in Worten.
- **Wortlaut:**
  > ich drücke auf meinem desktop ein programm
  > dann kann ich text eingeben
  > der text wird gleichzeitig zum text für den task und zum ersten prompt in der claude session die auf
  > agent.dfx.swiss angelegt wird
  > alles läuft vollständig in der cloud auf agent.dfx.swiss, local habe ich nur eine tmux fenster mit dem ich das
  > ganze ansteuere
  > wenn mein macbook down geht arbeitet die session ganz normal weiter
  > es gelten auch sonst genau die selben regeln wie wenn ein task normal erstellt worden wäre, unterschied ist nur
  > dass ich ein tmux fenster habe mit dem ich direkt lesen und promten kann

  und davor: „ich will meinen mac freihalten und über tmux eine claude session steuern die auf agent […] läuft aber
  eben genau nicht auf meinem gerät“

  und am selben Tag, auf die Frage, ob das Icon „DFX Agent“ der lokalen Session (E-47) vorerst bleibt: „das kann weg“
- **Bezug:** **ersetzt [E-47](#e-47)**: Die lokale Session (eigenes Claude Code auf dem eigenen Rechner, das Icon
  „DFX Agent“, die Bridge und ihre Befehle) wird entfernt; das neue Programm tritt an die Stelle ihres Icons.
  Folgt
  [E-46](#e-46): Das Fenster zeigt das Textprotokoll der Session, das die Plattform ohnehin als Text speichert und
  überträgt; es wird nichts aufgezeichnet, kein Bildschirm- oder Terminalinhalt verlässt den Rechner oder die VM.
  Das Fenster ist eine zweite Darstellung der Ansicht „Claude Code“ von [E-43](#e-43) (seit 2026-12-02 nicht mehr die
  Standardansicht, das ist der Tab „Details“) ausserhalb des Browsers – Textprotokoll oben, eine Eingabezeile unten –;
  ein Prompt aus der Eingabezeile ist derselbe signierte Prompt wie aus dem Eingabefeld im Browser (dieselbe Route,
  dieselben Rechte, dieselbe Warteschlange).
  Dass Prompts damit an einer zweiten Stelle eingegeben werden, ist kein
  Widerspruch mehr: Das Verbot von [§6 Punkt 7](#k-6-b7) (read-only, Prompts nur über die Standardansicht) ist mit
  [E-52](#e-52) entschieden aufgehoben, ebenso der Satz von [E-47](#e-47) „Für Sessions in Plattform-VMs gelten §6
  Punkt 7 und §10 unverändert“ für §6 Punkt 7; §10 bleibt
  unverändert.
  Esc zum Unterbrechen (E-43) hat das Fenster nicht; unterbrochen wird wie bisher im Browser oder mit
  `session interrupt`.
  **Ein Unterschied im Vermerk** (zur Bestätigung mit dem Merge, als einziger Punkt): Das Fenster ist das Agentenwerkzeug
  der Person, und der Hub vermerkt jeden Prompt, der über deren Agenten kommt, als `via_agent` – in der Warteschlange
  und in der Absenderzeile der Session („kam über ihren Agenten“).
  Autor, Rechte, Warteschlange und Wirkung sind
  dieselben wie im Browser ([E-49](#e-49): dass ein Eingriff über den Agenten kam, darf angezeigt werden); sollen
  Prompts aus dem Fenster ohne diesen Vermerk erscheinen, braucht es eine Änderung am Hub.
  Präzisiert [E-32](#e-32): Auf dem Rechner läuft nur das Fenster, solange es offen ist, kein Claude Code.
  Für
  [E-50](#e-50) gilt die offene Abweichung „Kopplung und Schlüssel eines lokalen Agenten“ auch hier: Ein weiterer
  Rechner braucht das gekoppelte Agentenwerkzeug.
- **Umsetzung:** gebaut – [ADR-484](adr/484-cloud-task-window.md) (CLD-01): `agent-platform window install` legt das
  Programm „DFX Cloud Task“ auf den Schreibtisch, `window new` legt den Task an, `window open` öffnet das Fenster
  wieder; §6 Punkt 7 ist mit [E-52](#e-52) entschieden, mit dem Merge zu bestätigen bleibt nur der Vermerk
  `via_agent`.
  Die lokale Session von E-47 ist
  entfernt (ADR-484, Abschnitt „The local session is removed“): `window install` entfernt das Icon „DFX Agent“ und
  beendet den alten tmux-Server der lokalen Sessions mit ihrem Claude Code und die alte Bridge; der Hub beendet noch
  laufende lokale Sessions mit dem Grund `local_session_removed` (Migration `0076_local_sessions_removed`).
  **Geändert
  durch [E-56](#e-56):** das Fenster ist ein echtes `tmux attach` über SSH an die Pane der Hauptsession, `window new`
  fragt nicht mehr nach einem Text; das Textprotokoll bleibt als `window log`.

<a id="e-52"></a>

### E-52 – Direkt ins Terminal einer Plattform-Session zu tippen ist nicht mehr verboten

- **Datum:** 2026-12-02
- **Regel:** Das Verbot, direkt ins Terminal einer Plattform-Session zu tippen, ist vollständig aufgehoben.
  Die
  Terminalansicht einer Session muss nicht read-only sein, und Prompts müssen nicht ausschliesslich über die
  Standardansicht kommen; nichts auf der Plattform verbietet oder verhindert mehr Text, der direkt in die tmux-Pane
  einer Session getippt wird (der Gast nimmt ihn als Turn ohne signierten Autor an).
  Gebaut wird damit nichts Neues:
  ein tippbares Terminal im Browser, Tasten wie Esc, Umschalt+Tab oder Pfeiltasten und Slash-Befehle sind jetzt
  erlaubt, entstehen aber erst, wenn der Auftraggeber sie beauftragt.
  Unberührt bleiben, weil sie eigene Regeln sind:
  wer in einen Task schreiben darf (Rechte), der signierte Nachweis, wer was über die Plattform geschrieben hat
  (Prompts bleiben signierte Ereignisse; geändert durch [E-72](#e-72): ein getippter Turn handelt wie jeder Turn als
  Agent des Tasks, die tippende Person wird nur im Audit genannt),
  die Verschlüsselung gegenüber dem Hub und [E-46](#e-46) (nur Text: nichts von Bildschirm, Terminal oder Video wird
  aufgezeichnet oder gespeichert; die Live-Übertragung des Fensters von [E-56](#e-56) ist nach der Klarstellung vom
  2026-12-04 erlaubt).
- **Wortlaut:** auf die Regel, dass die Plattform kein direktes Tippen ins Terminal einer Plattform-Session erlaubt
  ([§6 Punkt 7](#k-6-b7) und was daraus folgt): „die regel ist dumm und muss vollständig entfernt werden“
- **Bezug:** **ersetzt [§6 Punkt 7](#k-6-b7)** in seinem Verbot („ausdrücklich read-only“, „Prompts werden nur über die
  Standardansicht eingegeben“); die zusätzliche Session-Ansicht selbst bleibt, Teil A bleibt wörtlich (Teil D Regel
  4).
  Hebt die darauf beruhenden Sätze von [E-43](#e-43) („die Terminalansicht bleibt read-only“, „das Terminal selbst
  nimmt keine Tastendrücke an“), von [E-47](#e-47) („kein Tastaturweg“) und den zur Bestätigung offenen Punkt von
  [E-51](#e-51) zu §6 Punkt 7 auf.
  Unverändert: [E-46](#e-46), [E-49](#e-49), [§10](#k-10).
- **Umsetzung:** gebaut – [ADR-484](adr/484-cloud-task-window.md), Abschnitt „Typing into a session's terminal is
  allowed“: Der UserPromptSubmit-Hook des Gasts nimmt getippten Text an (nur während der Gast selbst einen Prompt
  zustellt, wird ein anderer Text zurückgewiesen, damit nie ein vermischter Text läuft); geänderte ADRs und
  Spezifikationen tragen „changed 2026-12-02 by E-52“.

<a id="e-53"></a>

### E-53 – Die Landing-Page entsteht zuerst mit Opus 5.5, Fable 5.2 verbessert sie danach

- **Datum:** 2026-12-03
- **Regel:** Die Landing-Page von [E-42](#e-42) wird mit dem Modell Opus 5.5 fertiggestellt; danach überarbeitet sie
  ein Agent mit Fable 5.2 in einer eigenen Aufgabe.
- **Wortlaut:** „mach es mit opus fertig, danach soll wenn der pr merged ist fable es nochmals verbessern“
- **Bezug:** ändert [E-42](#e-42) („Bauen muss sie ein Agent mit dem Modell Fable 5.2“): Fable 5.2 baut nicht die
  erste Fassung, sondern verbessert die fertige Seite; dass dieser Agent sich ansieht, was agent kann, und selbst
  entscheidet, wie man es vermarktet und präsentiert, gilt für die Überarbeitung weiter.
- **Umsetzung:** teils – die erste Fassung ist gebaut ([spec/06-web.md §2.4a](spec/06-web.md#24a-landing-page)); die
  Überarbeitung mit Fable 5.2 ist offen.

<a id="e-54"></a>

### E-54 – The required checks of public repositories run on GitHub Actions, a session's own tests in test VMs

- **Datum:** 2026-12-03
- **Amended:** 2026-12-23
- **Regel:** The required checks of a pull request in a public repository run on GitHub's runners (GitHub Actions); the
  session waits for them and takes their result as evidence.
  A session's own tests, lint and formatting checks run in a fresh test VM of `test.run`, never in the work VM, for public and private repositories alike.
  `test.run` takes public repositories.
  Selbst gehostete Runner bleiben aus.
  Gilt für alle Organisationen.
- **Wortlaut:** „Bei öffentlichen Repos laufen Tests und CI-Prüfungen von PRs immer auf den Runnern von GitHub (GitHub
  Actions), nie auf Arbeits-VMs der Plattform.
  Alles andere wäre reine Verschwendung unserer Rechenleistung.
  Für
  private Repos bleibt es bei den Arbeits-VMs, weil GitHub-Runner dort Minuten kosten.“
  (Vorgabe des Auftraggebers,
  in den Worten der Person, die sie weitergab)
- **Bezug:** adds to [Idee 27](#k-idee-27) (a throwaway VM per test run) and [E-36](#e-36).
  [E-90](#e-90) says where a session's own tests run.
  Steht neben [E-34](#e-34): dort geht es um selbst gehostete Läufe,
  die aus bleiben.
- **Umsetzung:** gebaut – [ADR-552](adr/552-tests-of-public-repositories-run-on-github-actions.md).

<a id="e-55"></a>

### E-55 – Ein Kontomodell: drei gleichberechtigte Anmeldemethoden, keine Unterscheidung von Mensch und Agent

- **Datum:** 2026-12-04
- **Regel:** Jedes Konto hat genau eine kryptografische Identität und nutzt drei gleichberechtigte, eigenständige
  Anmeldemethoden für Registrierung, Anmeldung, Verwaltung seiner Zugänge und Wiederherstellung: E-Mail und Passwort
  (ohne Magic Link und ohne Einmalcode bei der Anmeldung), Public Key (ein eigener Schlüssel, auch im Browser) und
  Passkey (stets vorgeschlagen und als besonders sicher gekennzeichnet; mit PRF ohne weitere Eingabe, ohne PRF mit
  einer Passphrase und einem Hinweis, der den Ablauf nicht blockiert).
  Jede Methode schützt dieselbe Identität; keine
  ist Voraussetzung einer anderen, und die Wahl ändert weder Funktionen noch Rollen, Rechte oder API-Zugriff.
  Eine
  Unterscheidung zwischen Konten von Menschen und Konten von Agenten gibt es nirgends: weder im Frontend noch in der
  API, im Datenmodell, in Verträgen, Tests, Spezifikationen, ADRs oder anderen Dokumenten.
  Technische Unterschiede
  zwischen Clients, delegierten Schlüsseln und Berechtigungen bleiben erlaubt, solange sie nicht an eine solche
  Einordnung gebunden sind.
  Frontend und API bieten für alle drei Methoden jederzeit denselben vollständigen
  Funktionsumfang mit denselben Regeln; Tests sichern das für beide Wege.
  Anmeldung und Entschlüsselung sind getrennt:
  Weder eine Anmeldung am Server noch ein Passwort-Reset, eine Übernahme der E-Mail oder das Hinzufügen einer Methode
  öffnet die Identität ohne ein gültiges Geheimnis des Kontos.
  Ein Wiederherstellungscode ist für kein Konto Pflicht;
  wer ein Passwort oder eine Passphrase setzt, liest einen schlichten Hinweis, dass das Konto bei Verlust nicht
  wiederhergestellt werden kann – nichts weiter.
  Die Einladung bleibt Voraussetzung jeder Registrierung.
- **Changed by [E-107](#e-107)** (2026-12-31): A step on sign-in, keys or agents that asks for a fresh proof of a sign-in method also takes the own signature of an agent with full access.
  Until that is built, the built state is a defect of [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, group A.
- **Wortlaut:** die Anforderungen vollständig (2026-12-04), danach die Entscheide des Auftraggebers vom selben Tag
  (englisch, „[…]“ kürzt die Namen von Repositories anderer Produkte):
  > # DFX Agent – Anforderungen an Authentifizierung und Verschlüsselung
  >
  > ## 1. Ziel
  >
  > Ein einheitliches Account-Modell mit drei gleichermassen verfügbaren Authentifizierungsmethoden.
  > PRF bleibt der
  > bevorzugte Weg zur clientseitigen Entschlüsselung.
  > Fehlende PRF-Unterstützung darf eine Registrierung oder
  > Anmeldung nicht verhindern.
  >
  > ## 2. Authentifizierungsmethoden
  >
  > ### 2.1 E-Mail und Passwort
  >
  > - Die E-Mail-Adresse dient als Account-Identifier.
  > - Kein Magic Link und kein E-Mail-Einmalcode sind für den Login erforderlich.
  > - Das Passwort ist zugleich die Passphrase zur clientseitigen Entschlüsselung des individuellen Benutzerschlüssels.
  > - Die Authentifizierung muss den Besitz des Passworts nachweisen, ohne die Passphrase oder den
  >   Entschlüsselungsschlüssel dauerhaft serverseitig zu speichern.
  >
  > ### 2.2 Public-Key Authentication
  >
  > - Authentifizierung durch Besitz eines privaten kryptografischen Schlüssels, auf Basis der bestehenden
  >   Ed25519-Signatur-Authentifizierung.
  > - Der öffentliche Schlüssel wird registriert; der private Schlüssel verbleibt beim Client.
  > - Diese Methode steht jedem Account offen, unabhängig davon, wer oder was ihn verwendet.
  > - Die bestehende clientseitige Schlüsselverwaltung und Entschlüsselung bleiben erhalten.
  >
  > ### 2.3 Passkey (empfohlen)
  >
  > - Passkey ist stets die vorgeschlagene und bevorzugte Methode und wird als besonders sicher gekennzeichnet.
  > - Bei Registrierung und Login wird geprüft, ob tatsächlich ein PRF-Ergebnis verfügbar ist.
  > - Mit PRF erfolgt die Entschlüsselung wie bisher, ohne zusätzliches Passwort.
  > - Ohne PRF funktionieren Registrierung und Login ebenfalls: Bei der erstmaligen Einrichtung wird eine Passphrase
  >   gesetzt; bei einer späteren Anmeldung wird sie eingegeben, sofern kein bereits autorisierter
  >   Entschlüsselungszustand besteht.
  > - Der Nutzer wird ausdrücklich informiert, dass der Passkey kein PRF liefert und diese Kombination nicht die höchste
  >   Sicherheitsstufe erreicht.
  >   Die Information darf den regulären Ablauf nicht blockieren.
  > - Bei bestehenden Accounts darf ein neuer Passphrase-Zugang erst eingerichtet werden, nachdem die bestehende
  >   Identität auf einem gültigen Weg entschlüsselt und autorisiert wurde.
  >
  > ## 3. Einheitliches Account-Modell
  >
  > - Alle drei Authentifizierungsmethoden sind vollständig gleichberechtigt und eigenständig nutzbar.
  >   Keine Methode ist
  >   Voraussetzung für eine andere (die Passphrase bei fehlendem PRF ist Bestandteil der Passkey-Methode).
  > - Die Wahl der Authentifizierungsmethode darf weder den Funktionsumfang noch Rollen, Berechtigungen,
  >   Account-Verwaltung oder API-Zugriff einschränken.
  >   Die Empfehlung für Passkey und die Sicherheitskennzeichnung sind
  >   rein informativ und begründen keine funktionale Bevorzugung.
  >
  > - Die Unterscheidung zwischen menschlichen Accounts und Agenten-Accounts wird vollständig eliminiert.
  > - Alle drei Authentifizierungsmethoden stehen allen Accounts zur Verfügung, sowohl im Frontend als auch über die API.
  > - Keine Registrierung, Anmeldung, Berechtigung oder Wiederherstellung darf allein aufgrund einer Klassifizierung als
  >   Mensch oder Agent eingeschränkt werden.
  > - Die Unterscheidung ist repositoryweit aus Implementierung, Datenmodell, API-Verträgen, Tests, Spezifikationen,
  >   ADRs und sämtlichen weiteren Dokumenten zu entfernen beziehungsweise historisch überholte Regeln ausdrücklich zu
  >   ersetzen.
  > - Technische Unterschiede zwischen Clients, delegierten Schlüsseln und Berechtigungen bleiben zulässig, sofern sie
  >   nicht an eine Mensch/Agent-Klassifizierung gebunden sind.
  >
  > ## 4. Verbindliche Frontend-/API-Parität
  >
  > - Frontend und API müssen jederzeit denselben vollständigen Funktionsumfang für alle drei
  >   Authentifizierungsmethoden anbieten: Registrierung, Anmeldung, Verwaltung der Zugangsmethoden und
  >   Wiederherstellung.
  > - Es darf keine ausschliesslich im Frontend oder ausschliesslich über die API verfügbare Authentifizierungsmethode
  >   geben.
  >   Identische fachliche Regeln, Sicherheitsanforderungen und Berechtigungen gelten unabhängig vom Zugangsweg.
  > - Es gibt keinerlei Unterscheidung zwischen Menschen und Agenten als Account-Typ, weder im Frontend noch in der API
  >   oder an anderer Stelle im Repository.
  > - Die Parität ist durch entsprechende Tests für beide Zugangswege sicherzustellen.
  >
  >
  > - Bei Erstregistrierung und Login werden alle drei Optionen angezeigt: E-Mail und Passwort, Public-Key
  >   Authentication, Passkey.
  > - Passkey wird visuell bevorzugt und als besonders sicher empfohlen.
  > - Public-Key Authentication darf nicht ausschliesslich über CLI oder Agenten-Schnittstellen verfügbar sein.
  > - Der PRF-Fallback erfolgt innerhalb des normalen Passkey-Ablaufs mit verständlichem Sicherheitshinweis und
  >   Passphrase-Eingabe beziehungsweise -Einrichtung.
  >
  > ## 5. Sicherheitsanforderungen
  >
  > - Authentifizierung und Entschlüsselung sind getrennte Funktionen.
  >   Eine erfolgreiche serverseitige
  >   Authentifizierung allein darf keine Entschlüsselung ermöglichen.
  > - Jeder Account besitzt einen individuellen kryptografischen Identitätsschlüssel.
  >   Die verschiedenen
  >   Entschlüsselungsmethoden sollen denselben Schlüssel schützen, statt separate Identitäten zu erzeugen.
  > - Passphrasen müssen ausreichend stark sein; kurze PINs genügen ohne unabhängige hardwareseitige Versuchslimits
  >   nicht.
  >   Argon2id ist die vorgesehene Schlüsselableitung mit individuellem Salt und geeigneten Parametern.
  > - Passphrase und daraus abgeleitete Entschlüsselungsschlüssel werden nicht dauerhaft serverseitig gespeichert.
  >   Entschlüsselung erfolgt clientseitig.
  > - Bei einem vollständigen Root-Zugriff auf den Server darf ein Angreifer nicht allein aufgrund des Serverzugriffs
  >   die Schlüssel inaktiver Accounts entschlüsseln.
  >   Aktive beziehungsweise während des Angriffs interagierende Clients
  >   dürfen im definierten Bedrohungsmodell kompromittierbar sein.
  >   Bereits abgegriffene Geheimnisse und
  >   Offline-Angriffe auf schwache Passphrasen sind gesondert zu berücksichtigen.
  > - Kein serverseitiger Passwort-Reset, keine E-Mail-Kontoübernahme und kein Hinzufügen einer
  >   Authentifizierungsmethode darf die Entschlüsselung bestehender Daten ohne gültiges kryptografisches Geheimnis
  >   ermöglichen.
  > - Keine zusätzliche Hardware (Mac mini, YubiKey, HSM) und kein externer Dienst wie Turnkey sind für die gewählte
  >   Lösung erforderlich.
  > - Die bestehende PRF- und Recovery-Architektur soll soweit möglich wiederverwendet werden.
  >
  > ## 6. Abnahmekriterien
  >
  > - Alle drei Methoden ermöglichen eigenständige Erstregistrierung und Anmeldung sowie denselben Funktionsumfang und
  >   dieselben Berechtigungen bei gleicher Rolle; keine Methode verlangt die vorherige Einrichtung einer anderen.
  >   Die
  >   Passkey-Empfehlung verändert diese Gleichberechtigung nicht.
  >
  > - Jede der drei Methoden ist sowohl über das Frontend als auch über die API vollständig und mit identischen
  >   fachlichen Regeln nutzbar.
  >   Keine Mensch/Agent-Klassifizierung beeinflusst die verfügbaren Funktionen.
  >
  > - Alle drei Methoden sind bei Registrierung und Anmeldung im Frontend sichtbar und nutzbar.
  > - Passkey mit PRF funktioniert ohne zusätzliche Passphrase; Passkey ohne PRF funktioniert mit Passphrase und
  >   Sicherheitshinweis.
  > - E-Mail und Passwort funktionieren ohne Magic Link oder Einmalcode.
  > - Public-Key Authentication funktioniert ohne Passkey und ohne Mensch/Agent-Sonderbehandlung.
  > - Bestehende Accounts behalten ihre Identität und ihren Datenzugriff bei der Migration.
  > - Tests decken die drei Methoden, PRF-Fallback, unautorisierte Änderungen von Zugangsmethoden, Recovery und den
  >   Schutz inaktiver Accounts ab.
  > - Repositoryweite Dokumentation und Implementierung verwenden ein einheitliches Account-Modell.
  >
  > ## 7. Noch technisch zu spezifizieren
  >
  > Die konkrete Passwort-Authentifizierung (z. B. ein geeignetes PAKE-Protokoll), E-Mail-Eindeutigkeit,
  > Public-Key-Frontend-Interaktion, Argon2id-Parameter, Migration und Recovery sind im Implementierungsdesign
  > festzulegen.
  > Die E-Mail-Adresse ist ohne separate Verifikation kein Nachweis über den Besitz des Postfachs.
  > Diese
  > technischen Entscheidungen sind nicht Gegenstand der bisherigen Festlegung.

  Entscheide (2026-12-04):
  > - 2026-12-04, decision 5 (recovery code): NO mandatory recovery code for accounts without a passkey.
  >   When the user
  >   sets a password, show a plain text notice that the account cannot be recovered if the password is lost.
  >   Nothing
  >   more (no extra step, no confirmation, no forced recovery code).
  > - 2026-12-04, decision 7 ([…]): encrypted wallet seeds MAY be stored in […] (required for the system to work); the
  >   […] CONTRIBUTING rule "seeds or private keys never move into the service" must be amended accordingly (encrypted
  >   only, never plaintext).
  >   The password method is offered for all wallets, including wallets holding funds; no
  >   restriction by balance.
  > - 2026-12-04, remaining decisions: the owner accepted all recommendations of the design report:
  >   1. Password protocol: OPAQUE (RFC 9807), ristretto255 + 3DH + Argon2id; OPRF seed outside the database as a hub
  >      environment secret.
  >   2. Python OPAQUE binding: own minimal PyO3/maturin binding of opaque-ke kept in the repo (not opaque-ke-py).
  >   3. Email: login handle for the password method, verified once when added (verification is not a login factor),
  >      uniqueness only for verified handles, unverified reservations expire after 24 h, fake OPAQUE records for
  >      unknown handles, email never opens anything and is never a recovery path.
  >   4. Invitation stays required for registration.
  >   6. Passphrase/password strength: at least ~60 bits estimated entropy (e.g. zxcvbn score 4) or a generated
  >      passphrase of >= 5 words; same check in web and tool; online attempts rate-limited like recovery.
  >
  >   Platform key (ADR-470) vs. requirement 5: documented as an explicit, named exception (not redesigned now).
  >   E-39 (person-only VNC): restated as a rule about the acting client (a delegated agent key cannot take over the
  >   screen), not about the account type.
  >   Key file format: two seeds (existing X25519 kem + Ed25519 sig form, fingerprint over both).
  >   Rule changes accepted: ADR exception to 04-crypto.md:20 (library allow-list) and ADR-019 / 03-api.md:32 CSP
  >   amendment for 'wasm-unsafe-eval'.
  >
  > Specific wording for the recovery decision: when a user sets a password (or a passphrase for a passkey without
  > PRF), the UI shows a plain text notice that the account cannot be recovered if the password is lost.
  > Nothing more:
  > no mandatory recovery code, no confirmation step, no extra screen.
  > A recovery code stays available as an optional
  > method.
- **Bezug:** ersetzt [E-12](#e-12) (ein Passkey ohne PRF wird nicht mehr abgewiesen, er öffnet die Daten mit einer
  Passphrase); fasst [E-27](#e-27) neu (jedes Konto kann alles ohne Passkey und ohne Browser; das „Konto eines Agenten
  allein“ ist ein gewöhnliches Konto mit der Public-Key-Methode); ändert [E-03](#e-03) („nur seinen Passkey“ heißt
  jetzt: nur eine Anmeldemethode seiner Wahl); fasst die geschriebenen Ausnahmen von [E-49](#e-49) neu (die
  WebAuthn-Zeremonien betreffen die Methode Passkey, nicht eine Art von Konto; ein neuer Hauptorchestrator braucht eine
  frische Bestätigung mit einer Anmeldemethode des Kontos, nie den delegierten Schlüssel allein; das Lösen einer
  Prüfung für Menschen nach [E-39](#e-39)); fasst [E-39](#e-39) als Regel über den handelnden Client (ein delegierter
  Agentenschlüssel übernimmt nie die Fernsteuerung; geändert am 2026-12-27, siehe [E-39](#e-39)), nicht über die Art des Kontos; liest „Passkey-Freigabe“ in
  [Idee 34](#k-idee-34) und in [A3](#a-3) als Freigabe mit einer Anmeldemethode des Kontos; liest „richten einen
  Passkey ein“ in [§1 Punkt 3](#k-1-b3) und „Passkey-Login“ in [§2 Punkt 1](#k-2-b1) als die Anmeldemethode des
  Nutzers; beantwortet für Passwort, Passphrase und Schlüssel [§5 Punkt 5](#k-5-b5) (Schlüsselableitung) und folgt
  [Idee 30](#k-idee-30) (Verschlüsselung ohne UX-Nachteile, der Passkey bleibt die empfohlene Methode).
  Unverändert:
  [E-13](#e-13), die Einladung ([§1 Punkt 1](#k-1-b1)), [E-40](#e-40) und [E-50](#e-50) – der Plattform-Schlüssel
  ([ADR-470](adr/470-platform-key.md)) ist eine benannte Ausnahme der Forderung, dass Vollzugriff auf den Server die
  Daten inaktiver Konten nicht öffnet (ADR-563 §12).
- **Umsetzung:** offen – spezifiziert in [ADR-563](adr/563-one-account-model.md) (AUTH-01) mit
  [spec/04-crypto.md](spec/04-crypto.md) §4.16–§4.18 und §5.14, [spec/03-api.md](spec/03-api.md) §4.1a,
  [spec/06-web.md](spec/06-web.md) §3.7, [spec/11-agent-access.md](spec/11-agent-access.md) §13 und dem
  [Schlüsselmodell](key-model.md); gebaut wird in den Paketen AUTH-02 … AUTH-08 (ADR-563 §16); offene Abweichung in
  [Teil D](#d-offen).

<a id="e-56"></a>

### E-56 – Das lokale Fenster ist ein echtes `tmux attach` über SSH an die Cloud-Session

- **Datum:** 2026-12-03
- **Regel:** Das lokale Fenster ([E-51](#e-51)) – ein Doppelklick auf das Programm „DFX Cloud Task“, `window new` und
  `window open <task>` – ist ein echtes `tmux attach` über OpenSSH an die tmux-Pane der Hauptsession in ihrer VM (seit
  der Änderung vom 2026-12-04 unten: an die Pane jeder Session des Tasks, auch eines Unteragenten): die
  Person arbeitet im echten Claude Code des Tasks, genau wie mit einem lokalen `claude` in tmux (ganze Fläche,
  Farben, Grösse, Scrollen, Maus, Kopieren und Einfügen, alle Tasten, weil es tmux über SSH ist).
  Claude Code läuft in
  der VM des Tasks auf den Abos der Plattform, nie auf dem Rechner der Person.
  `window new` fragt nichts: es
  legt den Task an, dessen Hauptsession ohne ersten Prompt startet, und hängt das Fenster an, sobald ihre Pane da ist
  (bis dahin sagt eine Zeile, dass sie startet).
  Schliessen, Ruhezustand oder ein ausgeschalteter Rechner halten die
  Session nicht an; erneutes Öffnen hängt wieder an.
  Schreibend hängt nur an, wer in den Task schreiben darf; wer ihn
  nur lesen darf, bekommt `tmux attach -r`; wer ihn nicht lesen darf, wird abgewiesen.
  Es gibt kein selbstgebautes
  Terminal-Rendering, kein Abgreifen der Pane und kein eigenes Tastenprotokoll: der Weg ist Standard-OpenSSH und tmux.
  Die VMs sind nicht direkt erreichbar; der Hub und das Gerät leiten nur die verschlüsselten Bytes der
  SSH-Verbindung weiter (SSH ist die Ende-zu-Ende-Verschlüsselung), speichern nichts davon und sehen weder Bildschirm
  noch Tasten.
  Dasselbe gilt für eine Session des zweiten Agentenprogramms ([E-81](#e-81)): ihre Pane zeigt dessen eigenen Terminal-Client, verbunden mit derselben Session ([ADR-544](adr/544-window-ssh-tmux-attach.md), Abschnitt „Both agent programs“, Pull Request #3390).
- **Wortlaut:** Hintergrund: Der Auftraggeber arbeitete mit Claude Code auf einem entfernten Mac über ein Skript von
  rund 97 Zeilen (Doppelklick, SSH, `tmux new -A`, das echte Claude-Code-TUI lokal, alles läuft entfernt); es
  funktionierte sofort.
  Die Plattform baute stattdessen ein Textprotokoll-Fenster ([E-51](#e-51)) und plante eine
  selbstgebaute Bildschirm-Übertragung (Pull Request #537, dort als E-53 geführt; auf `develop` trägt E-53 die
  Landing-Page).
  Die Worte des Auftraggebers (der interne Name des entfernten Macs ist wie in Teil B üblich durch
  „[…]“ ersetzt):
  > es muss zwingend auf agent laufen mit den claude abos die bei agent hinterlegt sind, […] steht nicht zur option

  auf die Frage, ob es sich genau so anfühlen muss wie mit dem Skript für den entfernten Mac:
  > ich bin nicht dein versuchskaninchen

  und auf den Vorschlag „dein Rechner hängt sich per SSH direkt an das tmux in der Cloud-VM, wo Claude Code auf den
  Abos der Plattform läuft; nichts wird nachgebaut; die nachgebaute Bildschirm-Übertragung entfällt; dafür braucht es
  einen direkten Zugang von deinem Rechner zur VM, den die Plattform heute nicht hat“:
  > ja das will ich!
- **Bezug:** **ersetzt den Übertragungsweg der in #537 geplanten Bildschirm-Übertragung** (dort E-53): kein
  selbstgebautes Rendering, kein Abgreifen der Pane, kein eigener Tastentransport.
  **Ändert [E-51](#e-51):** das
  Fenster zeigt nicht mehr das Textprotokoll mit einer Eingabezeile, sondern ist das Terminal von Claude Code selbst;
  das Textprotokoll bleibt als `window log`; `window new` fragt nicht mehr nach einem Text.
  **Folgt der
  Klarstellung zu [E-46](#e-46) vom 2026-12-04** (verboten sind nur Aufzeichnen und Speichern): Die Bytes des Terminals gehen live und Ende-zu-Ende verschlüsselt zwischen
  dem `ssh` der Person und dem `sshd` der VM hin und her; gespeichert, aufgezeichnet oder protokolliert wird davon
  nichts (kein `pipe-pane`, kein Abgreifen der Verbindung durch die Plattform, nichts in Gast, Runner, Hub, Checkpoints, Sicherungen oder Web; zum Fenster auf dem Rechner der Person siehe den Nachtrag vom 2026-12-04), die
  Session wird weiter in Textform protokolliert.
  Folgt [E-52](#e-52) (Tippen ins Terminal ist erlaubt; der getippte
  Turn handelt seit [E-72](#e-72) als Agent des Tasks) und [E-49](#e-49) (das Fenster ist das Agentenwerkzeug der Person: was die Person darf,
  darf es), [E-50](#e-50) (die Schlüssel einer Verbindung entstehen für sie und vergehen mit ihr; nichts liegt nur auf
  einem Gerät) und [§10](#k-10) (die Person bekommt keine Shell in der VM, nur die Pane von Claude Code).
- **Umsetzung:** gebaut – [ADR-544](adr/544-window-ssh-tmux-attach.md): Gerätanfrage `terminal.attach`, der Tunnel
  des Hubs (das Relais der VNC-Tunnel von [ADR-106](adr/106-vnc-when-a-human-is-needed.md)), je Verbindung ein
  `sshd -i` in der VM mit erzwungenem `tmux attach`, `window new` mit einer Hauptsession ohne ersten Prompt.
  **Geändert durch [E-72](#e-72):** ein getippter Turn handelt nicht mehr für niemanden, sondern wie jeder Turn als
  Agent des Tasks.
- **Änderung 2026-12-04 (jede Session, Button „tmux starten“):** Jede Session eines Tasks lässt sich anhängen, die
  eines Unteragenten genauso wie die Hauptsession; die Rechte sind die des Tasks (wer schreiben darf, hängt schreibend
  an, wer nur lesen darf, liest mit).
  Auf der Seite eines Tasks hat jede laufende Session einen Button „tmux
  starten“: ein Klick öffnet das Terminal auf dem Mac der Person, angehängt an Claude Code dieser Session, ohne
  weiteren Schritt.
  Ein Browser kann kein Programm starten; deshalb registriert `agent-platform window install` einmal
  einen kleinen Handler für Links `dfx-agent://open?task=<id>&session=<id>`, der nur genau diese Form annimmt und
  nichts anderes ausführt als `window open <task> --session <session>` in einem neuen Terminal-Fenster.
  Seit dem 2026-12-26 nimmt derselbe Handler eine zweite Form an, den Link `dfx-agent://screen?…` des Buttons
  „Bildschirm übernehmen“, und öffnet damit genau diesen einen Bildschirm in der Bildschirmfreigabe von macOS
  ([ADR-106](adr/106-vnc-when-a-human-is-needed.md) Abschnitt 3a).
  Ist der Handler
  nicht installiert, sagt die Seite in Worten, wie man ihn installiert. macOS fragt beim ersten Klick einmal, ob „DFX
  Agent Link“ das Terminal steuern darf (der Browser fragt einmal, ob er den Link öffnen darf); wird das verweigert,
  sagt ein Hinweis, wo man es erlaubt.
  Solange ein Terminal an der Pane eines
  Unteragenten hängt, wird er nicht pausiert, und seine Leerlaufzeit zählt ab dem Moment, in dem das letzte Terminal
  gegangen ist, wie bei der Hauptsession.
  **Geändert durch [E-109](#e-109)** (2027-01-02): Nothing is paused any more; an attached terminal holds the end of the agent while it is attached.
  Ein in die Pane eines Unteragenten getippter Turn folgt derselben Regel wie
  einer in der Hauptsession (Task 01a24211, Pull Request #636: der Agent handelt als Agent seines Tasks).
  Wortlaut:
  > Können wir das so machen, dass ich mit tmux auf jede Claude Code Session zugreifen kann?
  > Das wäre mega.

  und

  > das bitte als Button einbauen.
  > Auf agent.defense.sys kann ich eine Session, also einen Task auswählen.
  > Zu jedem Task
  > möchte ich die Sessions sehen und dann bei der Session gibt es sowas wie Tmux starten als Button und da kann ich
  > draufdrücken und dann startet das vollautomatisch.

  und auf die Aussage, dass das heute nur für die Hauptsession geht:
  > Oben schreibst du, dass es nur für die Hauptsession geht und nicht für Unteragenten.
  > Aber warum?
  > Ein Unteragent
  > wird ja auch ganz normal als Claude Code gestartet.

  Umgesetzt in [ADR-544](adr/544-window-ssh-tmux-attach.md), Abschnitt „Change of 2026-12-04“.
- **Nachtrag 2026-12-04 – Bilder und Dateien ins Fenster:** Nachdem Claude Code in der Cloud einen ins Fenster
  gezogenen Bildschirmfoto-Pfad des Macs nicht öffnen konnte, wurde dem Auftraggeber erklärt: „Claude läuft nicht auf
  deinem Mac, sondern in der Cloud, und kann deshalb deine Bilder nicht sehen, wenn du sie ins Fenster ziehst ...
  Soll
  ich in Auftrag geben, dass Hineinziehen und Einfügen von Bildern im Fenster einfach funktionieren?“
  Seine Antwort:
  > ja

  Seither gilt: Eine ins Fenster gezogene Datei und ein mit Ctrl+V eingefügtes Bild aus der Zwischenablage des Macs
  kommen in der Session an wie bei einem lokalen Claude Code.
  Das Fenster erkennt auf dem Rechner der Person einen
  hineingezogenen Pfad einer vorhandenen Datei, lädt die Datei als Anhang hoch (versiegelt, Rechte wie bei einem
  Prompt) und gibt der Pane den Pfad, den sie in der VM hat.
  Nur die Datei geht diesen Weg; die Bytes des Terminals
  werden weiter nur durchgereicht, nirgends gespeichert und nicht an die Plattform gegeben ([E-46](#e-46)).
  Umsetzung:
  [ADR-544](adr/544-window-ssh-tmux-attach.md), Abschnitt „Files into the window“.

<a id="e-57"></a>

### E-57 – Ein Business-Agent arbeitet rund um die Uhr am wirtschaftlichen Erfolg von agent.dfx.swiss und mailt dem Owner einmal am Tag

- **Datum:** 2026-12-04
- **Regel (vorgeschlagen):** Ein Agent arbeitet ständig und ausschliesslich daran, dass agent.dfx.swiss echtes Geld
  verdient: Er analysiert die Daten und den Zustand der Plattform, Preise, Markt und Marketing und schlägt vor, was die
  Wirtschaftlichkeit verbessert.
  Er ist ein gewöhnlicher Task mit der Arbeitsweise `business`, deren Treiber ihn in
  einem festen Rhythmus weckt.
  Er liest Zahlen, keine Inhalte von Kunden, und keine Personendaten über das Nötige
  hinaus.
  Einmal alle 24 Stunden schreibt er dem Owner eine E-Mail mit dem, was seiner Meinung nach am dringendsten
  ist; das ist die einzige geschriebene Ausnahme davon, dass Nachrichten an Personen ausserhalb der Plattform
  inhaltsfrei sind ([ADR-098](adr/098-working-modes.md) §5, nach dem Vorbild der Pings von [§12 Punkt 5](#k-12-b5)):
  nur für diesen Task, nur an die eigene Adresse des Owners, nur Zahlen, Befunde und Empfehlungen.
  Der Owner spricht mit ihm wie mit jedem
  Task im Web oder im Terminal ([E-56](#e-56)).
  Er ändert selbst nichts: Jede Änderung an Produktion, Preisen, Kunden,
  Geld, öffentlichen Inhalten oder Repositories wird ein gewöhnlicher Task, den der Owner beauftragt; Geld gibt er nie
  ohne den Owner aus.
  Bisher ist das **nur ein Konzept**
  ([ADR-640](adr/640-business-agent.md), Status „Proposed“); gebaut wird erst nach den Entscheiden des Owners dort
  (§10).
- **Changed by [E-107](#e-107)** (2026-12-31): No step of the platform stays with the owner against their own agent with full access.
  The limits of this entry are those of the business task, which is a session without full access and keeps them.
- **Wortlaut:** „Ich brauche einen Agent, der 24/7 in Betrieb ist und der sich ausschließlich um die
  Business-Erfolge von agent.dfx.swiss kümmert.
  Also er ist dafür zuständig, dass wir mit agent.dfx.swiss effektiv
  echtes Geld verdienen und er ist für alles zuständig.
  Also er soll die ganzen Daten analysieren, den ganzen Zustand
  analysieren, Marketing, wie wir einfach alles, was damit zusammenhängt, damit wir damit Geld verdienen.
  Das ist sein
  Job.
  Er hat die Möglichkeit, mir einmal am Tag, also alle 24 Stunden, einmal eine E-Mail zu schreiben, wo er
  zusammenfasst, was seiner Meinung nach jetzt am dringendsten ist.
  Und wenn ich Zeit habe, dann schreibe ich mit ihm
  ganz normal übers Terminal.
  Genau.
  Aber er soll grundsätzlich den ganzen Tag sich Gedanken machen, wie man die
  Wirtschaftlichkeit von agent.dfx.swiss verbessern kann, sodass man richtig gut Geld damit verdient und soll dann
  immer einmal am Tag mit seinem täglichen Reporting dazu Stellung nehmen.
  Genau.
  Überlegt ihr bitte, also macht das
  nicht selber, gibt es auch einem Agent zum Ausarbeiten und er soll da Konzept ausarbeiten, wie baut man das richtig
  ein, damit der da 24/7 bei Agent läuft, damit der auf alle Daten Zugriff hat, die relevant sind und damit er mir
  E-Mails schreiben kann und so weiter und so fort.
  Das Ganze soll konsistent sein zu unseren bestehenden Prozessen.“
- **Bezug:** eine Arbeitsweise nach [E-32](#e-32) ([ADR-098](adr/098-working-modes.md)), nie Pflicht und nie von
  selbst an; liest nach [§8 Punkt 5](#k-8-b5) und [§8 Punkt 6](#k-8-b6) und baut auf der Prozessanalyse
  ([Idee 33](#k-idee-33), [ADR-097](adr/097-process-analysis.md)) auf; ergänzt mit der Annahme
  [ADR-098](adr/098-working-modes.md) §5 um die eine Tages-E-Mail, [§12 Punkt 5](#k-12-b5) bleibt unverändert; [§5 Punkt 2](#k-5-b2) bleibt (das Gerät verschickt sie, der Hub sieht den Text nie); Abrechnung nach
  [E-14](#e-14) (die Organisation des Betreibers trägt die Kosten); Preise nach [E-15](#e-15).
- **Umsetzung:** nicht beauftragt – Konzept [ADR-640](adr/640-business-agent.md) mit Schritten (§9) und den
  Entscheiden des Owners (§10).

<a id="e-58"></a>

### E-58 – Fachliche Berechnungen gehören in den Hub, nicht in den Client

- **Datum:** 2026-12-04
- **Regel:** Jede fachliche Grösse, jeder fachliche Zustand und jede fachliche Regel (Kontingente und Abos, Guthaben,
  Preise und Verbrauch, Zustände von Tasks und Sessions mit ihrem Wortlaut, Platzierung, was eine Person tun darf,
  Überwachungszahlen, Zustände von Pull Requests, Grenzen) wird einmal berechnet, vom Hub, und auf einer Route
  ausgeliefert.
  Der Web-Client zeigt den Wert des Hubs, das Agentenwerkzeug gibt dasselbe Feld aus; keiner der beiden
  berechnet ihn ein zweites Mal.
  Im Client bleiben nur Ende-zu-Ende versiegelte Inhalte, die der Hub nicht lesen kann,
  die vom Hub unabhängige Prüfung des verifizierten Logs (Zero Trust) und reine Darstellung (Layout, Formatierung
  eines Werts des Hubs, Sprache).
- **Wortlaut:** Nachdem sich zeigte, dass die Seite „Abos“ „netto frei“ selbst aus Rohwerten berechnet:
  > wenn nettofrei allein die Web-App aus den Rohwerten berechnet, dann denke ich, ist es ein Fehler.
  > Das gehört doch
  > in die API.
  > Das gehört doch nicht ins Frontend.

  und
  > Schau bitte, ob es noch vergleichbare andere falsche Designentscheidungen gibt.
  > Untersuch das in der gesamten
  > Applikation und bring es in der gesamten Applikation auf den richtigen professionellen Stand.
  > Kann nicht sein,
  > dass irgendwas im Frontend berechnet wird, was ins Backend gehört.
- **Bezug:** ergänzt [E-26](#e-26) und [E-49](#e-49) (ein KI-Agent mit dem Agentenwerkzeug sieht dieselben Zahlen
  wie eine Person im Web, ohne sie selbst auszurechnen) und [E-50](#e-50) (alles liegt zentral).
  Die Ausnahmen folgen
  dem Zero-Trust-Grundsatz des Konzepts: was versiegelt ist oder gegen den Hub geprüft wird, bleibt im Client.
- **Umsetzung:** offen – Bestandsaufnahme und Plan in
  [frontend-logic-inventory.md](frontend-logic-inventory.md), ein Pull Request je Bereich.

<a id="e-59"></a>

### E-59 – Die ganze Testsuite eines Pull Requests läuft erst nach dem mängelfreien Review 1

- **Datum:** 2026-12-04
- **Regel:** Die ganze Testsuite eines Pull Requests (der lokale A38-Lauf, ein Job des A38-Manifests, ein CI-Skript
  unter beliebigem Namen, die CI-Prüfungen des Pull Requests) läuft erst, wenn der Kommentar von Review 1 für
  denselben Head veröffentlicht ist und keine Mängel meldet.
  Vorher laufen nur gezielte Tests der geänderten Dateien.
  Ein neuer Head braucht vor seinem nächsten ganzen Lauf einen neuen mängelfreien Review 1.
  Review 2 darf parallel zur
  Testsuite oder danach laufen.
  Ein Pull Request, der nur Markdown ändert, braucht keine Testsuite; die Regeln für
  zurückgehaltene Läufe von Forks bleiben.
  Zwingend, nicht nur als Text: der A38-Guard weist einen lokalen CI-Bericht
  zurück, dessen Lauf vor dem Review-1-Kommentar begann, und die Plattform hält ihre eigenen ganzen Läufe bis dahin an.
  Geändert am 2026-12-24: Was ein Pull Request testet und misst, steht nur in [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md).
  Die Sätze oben zum ganzen Lauf beschreiben seither nur noch, was Guard und Plattform durchsetzen.
  Geändert am 2026-12-28 ([E-102](#e-102), [ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)): Die Reihenfolge bleibt die Regel für jede Session und jeden automatischen Weg.
  Den Merge, den Start oder die Wiederholung eines Laufs, die eine Person im Browser über ihr eigenes GitHub-Konto gibt, hält sie nicht auf.
- **Wortlaut:** „Ich bin der Meinung, muss so sein.
  Also nur wenn der Review 1 Comment fertig ist und das Ding
  mängelfrei ist, erst dann laufen die Tests, vorher nicht.“
  Auf die Rückfrage zum Umfang: „Ja, zwingend so umsetzen.
  Zwingend.“
  (Vorgabe des Auftraggebers)
- **Bezug:** ändert die Reihenfolge von `docs/a38.md`, das den lokalen CI-Bericht und den Review-Kommentar „in either
  order“ zuliess.
  Steht neben [E-54](#e-54): dort geht es darum, wo die Tests eines öffentlichen Repositories laufen,
  hier darum, wann die ganze Testsuite eines Pull Requests läuft.
- **Umsetzung:** gebaut – [ADR-655](adr/655-full-suite-after-review-1.md): Grund des Guards, Halt von
  `agent a38 run` und `agent a38 job` in `workvm_exec` und `test.run`, Halt der CI-Prüfungen eines Heads;
  [ADR-692](adr/692-pull-request-ci-of-this-repository-after-review-1.md): Halt der GitHub-Actions-Prüfungen der Pull
  Requests dieses Repositories; seit 2026-12-08
  [ADR-823](adr/823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) (Anordnung des Owners): die aufwendigen
  Prüfungen starten mit dem Label `CI` (gesetzt, sobald das mängelfreie Review 1 vorliegt - seit ADR-983 setzt die
  Plattform es nur dann und verweigert es sonst, siehe unten) oder mit „Ready for review“,
  ein angehaltener Lauf überspringt sie statt sie fehlschlagen zu lassen, Lint und Typprüfung laufen bei jedem Push;
  seit 2026-12-09 [ADR-854](adr/854-only-lean-checks-run-automatically.md) (Anordnung des Owners, sinngemäss: nur
  schlanke Tests automatisch, jeder automatische Lauf unter zehn Minuten, aufwendige Tests nur auf ausdrückliche
  Anforderung): automatisch laufen nur `platform-static` und `platform-web`; `test`, `platform-runner` und
  `platform-web-e2e` laufen nur mit dem Label `CI` oder von Hand, nie bei einem Push auf einen Branch, nie nach
  Zeitplan, und die Release-Pull-Requests dieses Repositories auf GitHub erst mit dem Label `CI` („Ready for review“
  ist bei ihnen keine Anforderung, sie müssen zum Mergen ohnehin bereit sein); seit 2026-12-09
  [ADR-863](adr/863-heavy-suites-only-by-manual-start.md) (Anordnung des Owners, am selben Tag berichtigt: das Label
  `CI` ist nur für die schnellen, kleinen Prüfungen da): die aufwendigen Prüfungen (`test`, `platform-runner` mit den
  Linux-Gast-Tests, `platform-web-e2e`) laufen nur noch, wenn sie jemand ausdrücklich von Hand startet
  (`workflow_dispatch`); kein Pull-Request-Ereignis, kein Label (auch nicht `CI`), weder „Ready for review“ noch der
  Review-1-Kommentar startet sie oder auch nur einen Gate-Job von ihnen, und nichts wird mehr angehalten.
  Überholt seit 2026-12-30 (ADR-4554, unten): In der CI startet sie auch niemand von Hand.
  Das Label `CI`
  startet nur die schnellen Prüfungen (`platform-static`, `platform-web`) des aktuellen Heads neu.
  Ein Pull Request
  wird allein mit den schnellen Prüfungen bereit; Pflicht ist dafür nur noch die kleine Prüfung `platform-pr-check`.
  Der
  Guard startet nur noch auf das Pull-Request-Ereignis, nicht auf jeden fertigen CI-Lauf.
  Seit 2026-12-10
  [ADR-889](adr/889-one-ci-start-rule.md) (Anordnung des Owners, verbindlich, ersetzt ADR-823; ihre Startteile sind
  durch ADR-902 ersetzt, siehe unten): eine CI-Startregel für
  GitHub Actions und die Plattform-Prüfungen auf agent.dfx.swiss - ein Entwurf ohne das Label `ci` startet keinen
  CI-Job; das Label `ci` oder ein Pull Request, der kein Entwurf ist, startet nur die leichten Prüfungen
  (`platform-static`, `platform-pr-check`; auf der Plattform `static`); aufwendige Prüfungen (auch `platform-web` und
  die Plattform-Prüfungen `platform`, `legacy`, `web`) starten nie automatisch, nur von Hand (`workflow_dispatch` oder
  der Kommentar `/agent-ci run <Head-SHA>` einer Person mit Schreibrecht); ein neuer Commit bricht die CI des älteren
  sofort ab.
  Der Start von Hand auf GitHub Actions ist seit 2026-12-30 entfallen (ADR-4554, unten).
  Ausnahme seit 2026-12-21 (ADR-1929, unten): auf dem Head des Release-Pull-Requests `staging` → `main` startet der CI-Controller die aufwendigen Plattform-Prüfungen selbst.
  Für `DFXswiss/agent` gilt diese Ausnahme seit 2026-12-24 nicht (ADR-2559, unten).
  Der Halt bis zum Review-1-Kommentar gilt auf der Plattform nur noch für die aufwendigen Prüfungen (durch
  ADR-902 ersetzt).
  Das
  Verlassen des Entwurfs („Ready for review“) startet auf GitHub nichts (gemeinsame CI-Startregel): die leichten
  Prüfungen eines Entwurfs startet das Label `ci`.
  Wo ein Guard Ready mit dem Token einer GitHub-App setzt, schickte ein
  davon gestarteter Lauf Pull Requests von Triage- und Fork-Autoren ohne Ende zurück in den Entwurf; der Guard dieses
  Repositories nutzt `GITHUB_TOKEN`, dessen Ereignisse keinen Lauf starten.
- **Seit 2026-12-10 [ADR-902](adr/902-no-ci-before-review-1.md)** (Anordnung des Owners, verbindlich, „No CI before
  Review 1“; ersetzt die Startteile von ADR-889: dass das Label `ci` oder ein Pull Request, der kein Entwurf ist, die
  leichten Prüfungen startet, und dass die Plattform nur die aufwendigen Prüfungen bis zum Review 1 anhält): auf einem
  Pull Request startet kein Lauf mit Runner, bevor ein Review-1-Kommentar seinen aktuellen Head nennt - keine leichte
  Prüfung, kein Signal- oder Guard-Job, keine Prüfung der Plattform.
  Das Label `ci` hebt diese Sperre nicht auf, ein
  neuer Commit setzt sie wieder, bis ein Review-1-Kommentar den neuen Head nennt.
  Wo Records entscheiden, genügt der Review-1-Record, auch der, den der Hub auf den neuen Head übernommen hat
  ([ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)).
  Danach startet der Workflow `ci after
  review 1` die leichten Prüfungen (`platform-static`, `platform-pr-check`) für genau diesen Head, ein Entwurf nur mit
  dem Label `ci`; der CI-Controller hält jede Prüfung eines Heads, leichte wie aufwendige, bis zu dessen
  Review-1-Kommentar.
  Aufwendige Prüfungen starten weiter nur von Hand, und ein neuer Commit bricht alles des älteren
  sofort ab.
  Seit 2026-12-30 läuft auf GitHub Actions keine aufwendige Suite mehr, auch nicht von Hand (ADR-4554, unten).
  Die eine Ausnahme für die Plattform-Prüfungen ist seit 2026-12-21 der Head des Release-Pull-Requests `staging` → `main` (ADR-1929, unten).
  Für `DFXswiss/agent` gilt sie nicht (ADR-2559, unten).
  Ausgenommen sind nur die vom Bot eröffneten Release-Pull-Requests.
  Zwei Grenzen: Erstens wirken eigene
  Änderungen eines Pull Requests an Workflow-Dateien schon vor dem Review 1 (ein neuer oder geänderter Workflow mit
  `pull_request`- oder `push`-Auslöser startet sofort, ein im Wettlauf gestarteter Lauf nutzt die Workflow-Datei des
  neuen Heads); Änderungen an Workflow-Dateien brauchen deshalb das Review einer Person.
  Zweitens nutzen die
  `pull_request`-Läufe eines Pull Requests die Workflow-Dateien des Merge-Commits, den GitHub für ihn berechnet hat;
  dieser kann eine Zeit lang nach dem Eintreffen der Regel auf `develop` noch die alten Workflow-Dateien enthalten,
  sodass ein Ereignis des Pull Requests eines Branches, der vor der Regel entstand, die alten Workflows starten kann,
  bis GitHub den Merge-Commit neu berechnet (ein neuer Push auf den Branch oder `develop` übernommen); Abhilfe:
  `develop` einmal in einen solchen Branch übernehmen.
- **Seit 2026-12-11 [ADR-983](adr/983-label-ci-only-after-a-defect-free-review-1.md)** (Entscheid des Owners nach
  DFXswiss/agent#980, wo `dfx-agent[bot]` das Label `CI` setzte, während Review 1 des Heads zwei Mängel gefunden
  hatte): das Label `ci` (jede Schreibweise, mit Leerraum ringsum) darf erst gesetzt werden, wenn für den
  **aktuellen** Head des Pull Requests ein mängelfreier Review-1-Kommentar vorliegt (Marker `<!-- A38-REVIEW:v1 -->`,
  Titel des ersten Reviews, `"defects":0`, der aktuelle Head - gelesen wie `a38_review.parse_review_block` und
  `ci-after-review-1.yml`).
  Vorher verweigert die Plattform jeder Agentin, jedem Agenten, jeder Aufgabe, jedem Subagent
  und jedem Bot jede Operation, die `ci` hinzufügen würde (`label_forbidden`), auch `web.request`: der Hub, vor jeder
  Weitergabe an ein Gerät, auf den Fakten, die der Runner in der Vorprüfung bei GitHub liest; der Runner selbst
  verweigert nichts nach eigener Regel (E-76, E-78).
  Kann der Runner den Pull Request, seinen Head oder seine
  Kommentare nicht lesen, oder nennt eine Registrierung keine Fakten, verweigert der Hub (fail closed).
  Auf ein Issue
  setzt die Plattform `ci` nie.
  `ci` entfernen ist immer erlaubt, ein schon gesetztes `ci` behalten ebenso.
  Davor setzt
  `ci` nur eine Person auf GitHub.
- **Ausnahme seit 2026-12-06** (Anordnung des Owners, sinngemäss: „Ich möchte, dass dort CI wieder läuft“, zum
  Release-Pull-Request eines konfigurierten Repositories; Erweiterung von D-12,
  [spec 16 §18.2](spec/16-ci-runners.md#182-release-develop--main)): die CI-Prüfungen des Release-Pull-Requests einer
  Release-Regel des Repositories (zum Beispiel `develop` → `main` aus dem eigenen Branch des Repositories, nie ein
  Fork) werden nicht bis zum Review 1 angehalten; jeder seiner Commits wurde in seinem eigenen Pull Request geprüft.
- **Seit 2026-12-12 [ADR-1065](adr/1065-a38-test-and-review-protocol.md)** (Entscheid des Owners, wörtlich bis auf
  eine Auslassung `[...]` für den Namen der Organisation: „feature pr erfolgen immer nach develop, grundsätzlich soll
  bei einem feature pr immer alle tests laufen gelassen werden, welche durch den pr berührt werden. wie man das am
  besten macht weiss ich nicht. release pr develop to main soll nur die schnellen leichten co tests besitzen release pr
  staging to main soll per default die vollständige testsuite haben inkl vollem ci test, e2e test und co. diese
  schweren tests sollen jeweils manuell aktiviert werden müssen, sie müssen manuell aktiviert werden, gehören aber
  grundsätzlich zum standardprotokoll und sollten immer stattfinden bevor wir nach main mergen. auch ein pr review
  sollte stattfinden und ein cloudeflar security review (gibts n repo für, haben wir schon mehrfach genutzt und in
  intern dokumentiert) das ist das setup wie ich es für alle [...] core repos haben möchte. gib das einem task damit
  der das unter A38 als Protokoll definiert und wir uns zukünftig daran halten“; Korrektur des Owners am selben Tag: das Protokoll ergänzt die bestehenden
  Regeln und ersetzt keine): Das Test- und Review-Protokoll von A38 (`docs/a38.md`, Abschnitt „Test and review
  protocol“) gilt für jedes Kern-Repository.
  Ein Feature-Pull-Request geht nach `develop`; die leichten Prüfungen nach
  dem Review-1-Kommentar seines Heads führen jeden leichten Test aus, den die Änderung berührt (Auswahl fail-closed);
  ein berührter aufwendiger Test startet weiter nur von Hand (seit 2026-12-30 nur ausserhalb der CI, ADR-4554, unten).
  Der Release-Pull-Request `develop` → `staging` hat nur
  die leichten Prüfungen.
  Vor jedem Merge von `staging` → `main` sind auf genau seinem Head ein Release-Review und das Cloudflare-Security-Review bestanden.
  Dazu braucht er seit 2026-12-24 in jedem Kern-Repository frische Ergebnisse der aufwendigen Tests, wie [What a pull request tests and measures](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) sagt.
  Die aufwendigen Plattform-Prüfungen des CI-Controllers startet der Controller dort seit 2026-12-21 selbst, aber nur für ein Repository, dessen Eintrag die Release-Regel `staging>main` nennt, also nie für `DFXswiss/agent` (ADR-1929 und ADR-2559, unten).
  Keine andere Regel dieses Abschnitts wird
  dadurch aufgehoben oder abgeschwächt.
- **Seit 2026-12-15 [ADR-1065](adr/1065-a38-test-and-review-protocol.md)** (Entscheid des Owners, wörtlich: „ja, entfernen, auch für docs“, auf die Frage, ob das Release-Gate aus `DFXswiss/packages` und auch aus `DFXswiss/docs` entfernt wird):
  Ein Kern-Repository ohne `staging` braucht für seinen Release-Pull-Request `develop` → `main` nur dessen eigene Prüfungen, kein Release-Review, kein Cloudflare-Security-Review und kein Release-Gate (Abschnitt 4).
  Für `staging` → `main` ändert sich nichts.
  Seit 2026-12-26 (Abschnitt 12, Auftrag des Owners) gilt das nicht mehr für `DFXswiss/packages`: Es hat `staging` und ein Release-Gate wie `DFXswiss/agent`.
- **Seit 2026-12-16 [ADR-1065](adr/1065-a38-test-and-review-protocol.md)** (Abschnitt 8, Entscheid des Owners, wörtlich: „das scheint mir ein fehler zu sein“ zu Suiten, die auf einen Start von Hand warten):
  In `DFXswiss/agent` startet das Release-Gate jede aufwendige Suite auf dem neuesten Head von `staging` selbst, einmal pro Head, auf GitHub Actions.
  Seit 2026-12-17 (Abschnitt 9) führt der Push nach `staging` die aufwendigen Suiten als aufgerufene Workflows eines Laufs von `release suites` aus, dessen Jobs in den Checks des Release-Pull-Requests stehen; der Start durch das Release-Gate bleibt der Rückfall.
  Der Pflichtlauf des Release-Pull-Requests endet grün, und den Merge nach `main` hält allein der Status `release gate`.
  Überholt seit 2026-12-24 (ADR-2559, unten): `release suites` ist entfernt, und nichts startet eine aufwendige Suite selbst.
- **Seit 2026-12-17 [ADR-1478](adr/1478-coordinator-light-checks-on-push.md)** (Entscheid des Owners, wörtlich: „macht das alles sinn? falls ja dann go“):
  ADR-902 ist eng gelockert: eine Aufgabe in der Arbeitsweise `coordinator` startet die leichten Prüfungen ihres eigenen Branches (nie eines Forks) beim Push mit `github.workflow_dispatch`, parallel zu Review 1 und ohne das Label `ci`, solange der Schalter `coordinator_light_on_push` an ist.
  Jeder anderen Aufgabe verweigert der Hub diesen Start (`light_not_coordinated`).
  Die ganze Testsuite und die aufwendigen Prüfungen laufen weiter erst nach dem mängelfreien Review 1, und der CI-Controller hält seine Prüfungen weiter bis dahin an.
  Was ein Pull Request testet und misst, steht seit 2026-12-24 nur in [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md).
- **Since 2026-12-24 [ADR-1478](adr/1478-coordinator-light-checks-on-push.md) (amendment of 2026-12-24)**: the exception of the point above no longer applies.
  The light checks of a task in the working mode `coordinator` start only after a Review 1 without a defect, like those of every other task.
  The code of the start on push runs only while the switch `coordinator_light_on_push` is on.
- **Seit 2026-12-21 [ADR-1929](adr/1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md)** (Entscheid des Owners vom 2026-12-21, wörtlich aus dem Auftrag: „the CI controller starts ALL heavy checks of the base's `.agent/ci.json` on that head by itself“ und „implement in the controller with tests“):
  Der CI-Controller startet auf dem Head des Release-Pull-Requests `staging` → `main` einer Release-Regel `staging>main` jede aufwendige Prüfung der Basis selbst, einmal pro Head, wie ein Kommentar `/agent-ci run <Head-SHA>`; ein neuer Head ersetzt sie, ein Entwurf ohne das Label `ci` startet keine.
  Since 2026-12-30 a restart of the runner hands its checks over to the next runner, and a light check it still cuts runs again each time (`ci_retry.uncounted`, second amendment of the ADR).
  No heavy check runs again by itself any more (the owner's rule of 2026-12-30, third amendment of the ADR; it ends the repetition of 2026-12-28).
  Die Sätze oben, dass aufwendige Prüfungen der Plattform nur von Hand starten, gelten für jeden anderen Head weiter: `develop` → `staging`, Feature-Pull-Requests, Forks; der Befehl `/agent-ci run` bleibt unverändert, und die GitHub-Workflows von `DFXswiss/agent` behalten ADR-863 und ADR-1065 Abschnitt 11.
  Die Startregel liegt auf Anordnung des Owners im CI-Controller, der heute auf einem Runner-Gerät läuft: eine enge Ausnahme von [E-76](#e-76), die als Teil von EE-02 mit dem Arbeitspaket WP-20 an den Hub wandert.
  Seit 2026-12-24 nennt der Eintrag von `DFXswiss/agent` diese Release-Regel nie (ADR-2559).
- **Since 2026-12-30 [ADR-4552](adr/4552-no-heavy-check-runs-in-the-ci.md)** (the owner's decision of that day): the point above no longer applies.
  The platform CI starts no heavy check in any repository, not on a release head and not on an order; the merge gate counts none, and the CI only checks the rows of the heavy runs.
  Every sentence of this decision that has the platform command start a heavy check is replaced by this.
- **Seit 2026-12-24 [ADR-2559](adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)** (Konzept des Owners vom selben Tag):
  In `DFXswiss/agent` startet nichts einen aufwendigen Test von selbst, und ein aufwendiger Lauf auf dem Release-Head entfällt.
  An seine Stelle treten die Ergebnisse in `docs/platform/test-results.csv`, die das Release-Gate vor `main` selbst liest; `develop` → `staging` wartet auf keines (Entscheid des Owners vom 2026-12-24).
  Seit 2026-12-27 lesen auch die leichten Prüfungen beide Listen, auf jedem Pull Request nach `develop` und auf `develop` selbst; eine rote, fehlende oder zu alte Zeile hält `develop` → `staging` ([ADR-2559](adr/2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early), Auftrag des Owners vom selben Tag).
  Einen Pull Request nach `develop` hält nur, was seine eigene Änderung verursacht; jeder andere Grund wird nur genannt.
  Was ein Pull Request testet und misst und was der Release nach `main` braucht, steht nur in ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md).
  Ein grüner Status bleibt bis zum nächsten Lauf stehen, auch wenn ein Ergebnis inzwischen zu alt ist (ADR-2559 Punkt 14).
  Seit 2026-12-26 läuft das Release-Gate wie eine gewöhnliche Prüfung: beim Öffnen und Wiederöffnen, bei jedem Push des Release-Pull-Requests und über den Re-run-Knopf von GitHub, nie nach Zeitplan ([ADR-1065](adr/1065-a38-test-and-review-protocol.md) Abschnitt 13).
  Release-Review und Cloudflare-Security-Review bleiben Pflicht.
- **Since 2026-12-27 [ADR-3478](adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md)** (owner order of the same day): the order of the runs of a pull request is fixed.
  Review 1 of the current head comes first; only without a defect do its light checks start; only when all of them are green may a heavy run start.
  No start by hand goes around it.
  Their rows follow, and the check `heavy test rows`, which is no light check, holds every Ready and merge through the hub until they are there; it shows a result only once every due run has its row.
  The sentences above that put targeted runs before Review 1 hold for quick checks and light tests only.
  The whole rule stands in [`images/harness/topics/run-order.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md).
- **Since 2026-12-30 [ADR-4554](adr/4554-no-workflow-runs-a-heavy-suite.md)** (owner order of the same day): no heavy suite runs as a workflow of the CI, neither by itself nor on an order, and no start of the hub runs one.
  A check of the CI only judges the rows of the heavy runs.
  The runs themselves happen in test VMs: the hub's measuring run and `python3 scripts/due_tests.py run`.
  The sentences above that let a person start a heavy suite on GitHub Actions hold no more.

<a id="e-60"></a>

### E-60 – Pull Requests mit Auto-Merge merged die Plattform selbst; Menschen mergen nur noch die Releases

- **Datum:** 2026-12-05
- **Regel:** Auto-Merge lässt sich für einen Task und für einen einzelnen Pull Request einstellen.
  Ein
  Pull Request mit Auto-Merge wird von der Plattform selbst gemerged, sobald auf genau seinem aktuellen Head alle
  Bedingungen erfüllt sind ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md) §3).
  Es merged ein Treiber der
  Plattform, der formal prüft, kein Modell, das entscheidet.
  Gemerged wird nur in eine erlaubte Basis wie `develop`, nie
  in einen Release-Branch (`staging`, `main`): Menschen überwachen die Releases und mergen die Release-Pull-Requests von
  Hand.
  Ein Pull Request, der eine Datei unter `.github/` (seit dem 2026-12-26 der ganze Ordner) oder die Merge-Regeln selbst ändert (`.agent/ci.json`, den Guard, den Treiber), wird nie automatisch gemerged.
  Die Arbeitsweise `auto_merge` ist nie von selbst an; seit dem Entscheid des Owners vom 2026-12-14 merged der Hub aber jeden fertigen Pull Request in `develop` auch ohne sie, seit dem 2026-12-15 nur in einer Klasse ohne Wirkung in Produktion (Nachträge unten).
- **Einstellung:** pro Task als Arbeitsweise `auto_merge` ([E-32](#e-32)), gilt für jeden Pull Request des Tasks; pro
  Pull Request „an“, „aus“ oder „wie der Task“, die Einstellung des Pull Requests geht vor.
  Einschalten kann nur eine
  Person (im Web, mit dem Agentenwerkzeug oder mit den Worten ihrer Anweisung); eine Session darf nur ausschalten.
- **Nachtrag (Entscheid des Owners vom 2026-12-14, „merge by default“):** „du musst sicherstellen dass das vom agent hub gemacht wird, wenn du es machen musst ist es ein bug!“
  Der Hub merged jeden fertigen Pull Request in eine erlaubte Basis (`develop`) von selbst, ohne Einstellung und ohne Arbeitsweise ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md#owner-decision-of-2026-12-14-merge-by-default), „Owner decision of 2026-12-14: merge by default“).
  „Wie der Task“ ist damit der Normalfall und heisst: der Hub merged, sobald der Pull Request fertig ist.
  „Aus“ bei einem Pull Request ist der ausdrückliche Verzicht einer Person, und der Schalter der Arbeitsgruppe ist der Notstopp.
  Releases, Pull Requests aus Forks und Änderungen geschützter Pfade bleiben bei einer Person.
- **Nachtrag (Regel des Owners vom 2026-12-15):** „Auto-Merge ist nur für Tests, Funktionen hinter einem deaktivierten PRD-Schalter oder Bugfixes.“
  Der Hub merged nur einen Pull Request, dessen Stand in einer Klasse ohne Wirkung in Produktion liegt; jeden anderen merged eine Person ([ADR-1276](adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md)).
- **Nachtrag (Entscheid des Owners vom 2026-12-21):** Die Regel, dass eine Person einen fertigen Draft aus dem Draft nimmt und dass ein Agent oder eine Session den Merge nie selbst anstösst, ist vollständig aufgehoben ([ADR-1905](adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)).
  Ein berechtigter Agent (Session, lokal verbundener Agent, gehosteter Orchestrator) nimmt einen fertigen Pull Request aus dem Draft und bittet den Hub um den Merge, für seine Person und mit deren Merge-Freigabe; der Executor des Hubs merged genau den festgehaltenen Head, sobald alle Bedingungen gelten.
  Ein Pull Request ausserhalb der Klassen braucht dafür keinen Klick und keine Zustimmung einer Person, nur weil ein Agent fragt; Freeze, Draft-Hold, Opt-out und Releases bleiben bei der Person.
  Für Freigaben und Merge-Manager gilt der Nachtrag vom 2026-12-22.
- **Nachtrag (Entscheid des Owners vom 2026-12-22):** „diese merge verweigerung darf nicht nochmals passieren, fix das!“, dann zur Regel, dass nur eine Person Merge-Freigaben setzt: „diese regel jetzt entfernen, programmiere selbst!“
  Ein lokal verbundener Agent oder der gehostete Orchestrator setzt und widerruft auf das Wort seiner Person und mit deren Rechten eine Merge-Freigabe in eine Basis, die keine Release-Basis ist, und ernennt und beendet den dafür nötigen Merge-Manager ([ADR-1905](adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md), „Amendment (2026-12-22)“).
  Freigaben in `staging` oder `main`, der Freeze und der Release-Weg bleiben bei der Person; ein Agent als Plattform-Session bleibt abgewiesen (`mode_needs_instruction`).
  Seit dem 2026-12-29 braucht ein Admin dafür keinen Merge-Manager mehr: Er setzt Freigaben und den Freeze durch seine Rolle und merged ohne Freigabe in jede Basis, die kein Release-Branch ist ([ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md), „Amendment of 2026-12-29“).
- **Nachtrag (Entscheid des Owners vom 2026-12-24):** „der hub muss immer alles sofort mergen wenn die bedingungen erfüllt sind. ich bitte den hub nicht um einen merge. es ist sein job zu mergen“.
  Der Hub merged jeden fertigen Pull Request in eine erlaubte Basis (`develop`) von selbst und sofort, sobald auf genau seinem Head alle Bedingungen gelten; niemand bittet ihn darum.
  Die Klassen-Regel vom 2026-12-15 hält einen Merge in eine erlaubte Basis damit nicht mehr zurück; die Klasse bleibt festgehaltene Information, und jede andere Bedingung gilt unverändert ([ADR-1276](adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), „Amendment (2026-12-24)“).
  Einen fertigen Entwurf nimmt der Hub selbst aus dem Draft, sobald beide Reviews an seinem Head festgehalten sind und keine Session eines Tasks mehr daran arbeitet; ein neuer Commit beginnt die Bedingungen von vorn.
  Für Merges in `develop` von DFXswiss/agent genügen dabei Review 1 ohne Merge-Blocker und grüne Prüfungen am selben Head; Review 2 bleibt Pflicht und folgt dem Merge ([ADR-1153](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md), „Amendment (2026-12-24)“).
  Seit dem Entscheid vom 2026-12-27 hält ein Merge-Blocker, den irgendein Review am selben Head eingetragen hat, den Merge auch dort („Amendment (2026-12-27)“).
  Die Sätze oben zu den Reviews geben den Stand ihres Datums wieder: Welche Reviews Ready und ein Merge heute brauchen und was darüber entscheidet, steht allein in [der A38-Methode](../a38.md#which-reviews-ready-and-a-merge-need).
  Eine Person hält einen Merge weiter zurück: mit dem Freeze, mit „Aus“ beim Pull Request oder mit dem Draft-Hold.
  Das gilt, solange der Schalter `hub_self_merge` an ist ([Lebenslauf eines Pull Requests](../pull-request-lifecycle.md), „The hub merges by itself“).
- **Nachtrag (Entscheid des Owners vom 2026-12-26):** Zum Satz „Einen Entwurf nimmt der Hub erst heraus, wenn keine Session mehr daran arbeitet“: „das ist falsch, sobald review 2 ohne merge blockierende mängel ist soll direkt gemerged werden, wenn der pr von mir kommt.“
  „wichtig: das gilt für alle repos, auch für agent: das automatische mergen gilt nur, wenn der pr bzw die dazugehörende session von mir erstellt worden ist oder von“ dem anderen Admin der Organisation; „es gilt nicht für tasks und pr von“ einem Mitglied.
  Von selbst merged der Hub nur noch den Pull Request, den ein Task eines Admins der Organisation erstellt hat, und nur den nimmt er von selbst aus dem Draft; die Rolle liest er im Moment des Entscheids aus der geprüften Mitgliedschaft.
  Jeder andere wartet mit dem Grund `not_admin` auf eine Person, auch mit „an“, mit der Arbeitsweise `auto_merge` oder in einer Klasse; ein Merge-Auftrag eines Admins und der Merge durch eine Person bleiben.
  Eine Session, die noch arbeitet, oder eine Eingabe, die noch nicht zugestellt ist, hält den Pull Request eines Admins nicht mehr auf; insoweit ist der Nachtrag vom 2026-12-24 überholt ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md), Zusatz vom 2026-12-26).
- **Nachtrag (Entscheid des Owners vom 2026-12-28):** Der Hub merged jeden fertigen Pull Request sofort, der die Bedingungen des Merges erfüllt.
  Den Pull Request des Owners, aus seinem eigenen Task oder von ihm selbst erstellt, merged er ohne weitere Sperre, solange der Owner nichts anderes anordnet; Workflows, CI-Regeln und die Guard-Konfiguration halten ihn dann nicht auf.
  Wessen Pull Requests der Hub so merged, ist eine Einstellung der Organisation (Merge-Owner, `agent-platform repo merge-owner`); ein Eintrag gilt nur, solange seine Person aktiver Admin ist.
  Die Migration nennt den Gründer jeder Organisation; ausgenommen sind private Organisationen und ein Gründer, der nicht mehr aktiver Admin ist.
  Diese Einträge haben kein `set_by` und keine Audit-Zeile.
  Für den Pull Request eines Merge-Owners – aus seinem Task oder, ohne Task, von seinem bestätigten GitHub-Konto – entfallen `not_admin`, `not_eligible` und `protected_path`, auch für `.github/`, den Guard und den Auto-Merge-Code; in einem Kern-Repository auch ohne Link zu einem Task.
  Hat ein Task einer anderen Person auf ihn gepusht, ihn rebased oder seine Konflikte gelöst, ist er niemandes, und es gilt alles wie bisher; einen Push direkt auf GitHub, ausserhalb der Plattform, sieht der Hub nicht.
  Ausserhalb der Kern-Repositories zählt nur ein Pull Request, den ein Task der Plattform erstellt hat: von jedem anderen hat der Hub dort keine Zeile und kann ihn nicht entscheiden.
  Es bleiben die Reviews nach Einstellung, grüne Prüfungen, kein Konflikt, „Aus“, der Draft-Hold, `waits_for`, `earlier_open`, `no_change_yet`, der Freeze, der Schalter der Arbeitsgruppe, ein Fork, jede Release-Basis und jede Basis ausserhalb von `auto_merge.bases`.
  Für jede andere Person, auch einen anderen Admin, gilt alles wie bisher ([ADR-695](adr/695-auto-merge-per-task-and-pull-request.md), Zusatz vom 2026-12-28).
- **Supplement of 2026-12-27:** An agent has the hub merge the finished release pull request `develop` -> `staging`, under a release grant of the person it acts for.
  The sentences above that leave every release to a person no longer hold for that merge.
  Only a person merges into a production branch: `staging` -> `main`, or the default branch of a repository without `develop`.
  The hub still merges no release by itself; the way to do it is in [docs/a38.md](../a38.md#ready-and-who-merges).
- **Supplement of 2026-12-28:** Every merge this entry leaves to a person is possible on agent.dfx.swiss as well ([E-102](#e-102), [ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
  The person merges there through their own GitHub account, without a merge grant and past every open condition they name; GitHub judges the right.
  What the hub merges by itself or for an agent keeps every condition above.
- **Supplement of 2026-12-31:** A pull request that changes a rules document changes no file that is no rules document and needs an admin's release of exactly its head, whichever way above would merge it ([E-108](#e-108)).
- **Wortlaut:** „ich will das konzept ändern, in agent soll mann bei einem task bzw bei einem pr definieren können dass
  er automatisch gemerged wird wenn bestimmte bedingungen erfüllt sind. menschen überwachen dann nur noch die releases
  und mergen nur noch releases nach main manuell.“
  Auf die Rückfrage, wo es eingestellt wird: „auto merge pro task und
  pro pr einstellbar“.
- **Bezug:** weicht für Pull Requests mit Auto-Merge von DESIGN.md §2, §16, §19, §19.1, §19.5, §19.6, §19.7, §20, §21.1, §21.5, §21.6 und §25.18 ab („A human merges“,
  Abschnitt „Deviation from DESIGN.md“ von ADR-695); ändert für sie „Completion still requires human merge“ in
  `docs/pull-request-lifecycle.md`, die Regeln zum Merge durch einen Menschen in `docs/a38.md`, `docs/a38-guard.md`,
  `docs/local-ci-v1.md`, `CONTRIBUTING.md` und `docs/central-operation.md` §15 (Liste in ADR-695 §8 Punkt 4; den Satz
  in `AGENTS.md` hat der Owner am 2026-12-11 entfernt) und „Merge stays human“ (Entscheid 7 von `decisions/KOR-72.md`) der Arbeitsweise `a38`
  ([ADR-098](adr/098-working-modes.md) §5); nutzt die Merge-Kriterien und die Trennung der Aufgaben von
  [ADR-094](adr/094-rights-profiles-and-agent-roles.md) §5–§6 und die Reihenfolge von [E-59](#e-59); Konflikte behebt
  weiter „Konflikte beheben“ mit einem Merge-Commit ([A2](#a-2)).
  Die Release-Branches folgen dem Branch-Ablauf, den der
  Owner am selben Tag in einer Anweisung auf der Plattform angeordnet hat (Pull Requests nach `develop`, Releases per
  Release-Pull-Request `develop` → `staging` → `main`); er steht noch nicht in diesem Repository und ist hier Annahme
  des Konzepts, die der Owner mit dem Entscheid D6 von ADR-695 bestätigt.
- **Annahme:** 2026-12-11.
  Der Owner: „wenn man einen task anlegt soll man optional mitgeben können self-merge“ – es
  merged die Plattform, kein Modell und nicht die orchestrierende Session; auf die Frage, ob ADR-695 genau wie
  vorgeschlagen gebaut wird: „Ja, wie vorgeschlagen“.
  Die Entscheide D1–D6 von ADR-695 §9 gelten wie vorgeschlagen
  (D4: ein eigenes Merge-Konto der Organisation).
- **Umsetzung:** beauftragt (2026-12-11) – [ADR-695](adr/695-auto-merge-per-task-and-pull-request.md) §10: der Hub
  entscheidet, das beobachtende Gerät liest die Fakten und führt den Merge aus ([E-76](#e-76)).
  Stand 2026-12-21 (WP-29a, RG-04, [ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): der
  Hub liest die Fakten selbst (ADR-1316 P5), und nur sein Merge-Executor merged
  ([ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md)); kein Gerät führt einen Merge aus.

<a id="e-61"></a>

### E-61 – Jede Ansicht der Web-App gibt es genau einmal, an einem Ort; Seiten nach Kategorien und Unterkategorien

- **Datum:** 2026-12-04
- **Regel:** Harte Regel: Jede Ansicht einer Sache in der Web-App – eine Übersicht, eine Liste, eine Kennzahl, ein
  Formular – gibt es genau einmal, an einem Ort.
  Wo jemand sie sonst erwarten würde, steht höchstens ein Link dorthin
  („Zu deinen KI-Abos“), nie eine zweite Darstellung.
  Eine Seite zeigt nur, was zusammengehört; alles andere ist nach
  Kategorien mit Unterkategorien geordnet (und, wo nötig, Unter-Unterkategorien).
  Die Aufräumarbeit ändert nur, was wo
  und wie erreichbar ist (Navigation, Kategorien, Unterkategorien, Routen, Links), keine Funktion, kein Verhalten,
  keine Daten, kein Design, keine Farben; alte Adressen führen an den neuen Ort.
  Die Regel gilt im Agent-Repository
  allgemein: `REVIEW.md` macht ihren Bruch zum Review-Befund.
- **Wortlaut:** „Die Web-Oberfläche von agent.dfx.sys gefällt mir überhaupt nicht.
  Es ist sehr viel zusammengewürfelt,
  ganz viele Sachen stehen zusammen auf einer Webseite, die überhaupt nichts miteinander zu tun haben.
  Ich möchte, dass
  du einen Task anlegst, der das komplett aufräumt.
  Also nur Dinge auf derselben Webseite darstellen, die wirklich auch
  auf dieselbe Webseite gehören, sonst mit Subkategorien arbeiten.
  Also dass man halt eine Kategorie hat, /
  Subkategorie oder nochmal Subkategorie geht auch.
  Und genau, und ich möchte, dass alles schön übersichtlich
  dargestellt wird.
  Und ganz wichtig, es gibt eine harte Regel, grundsätzlich soll eine Sache immer nur einmal
  dargestellt werden.
  Also eine Übersicht über bestimmte Dinge, zum Beispiel über Cloud-Abos oder so, es soll immer
  alles nur einmal geben.
  Und man kann es vielleicht, wenn man es irgendwo erwarten würde, auch mal verlinken.
  Hey,
  keine Ahnung, wo kann man auch mal einen Link machen, geh zu den geh zu deinen KI-Abos oder weiß Gott was.
  Aber
  grundsätzlich, alles wird immer nur an einem Ort einmal dargestellt und nicht keine doppelten Sachen.
  Und das soll
  auch als Regel im Agent-Repo generell erfasst werden.
  Genau, also keine Funktion verändern, nur die Darstellung
  verändern, auch nicht das Design verändern, auch nicht die Farben oder so, sondern nur, was ist wo wie abgebildet.“
- **Bezug:** verschärft die Regel vom 2026-12-02 „eine Darstellung je Information auf einer Seite“
  ([spec/06-web.md §12.3b](spec/06-web.md#123b-one-presentation-per-piece-of-information)): nicht nur auf einer Seite,
  sondern in der ganzen Web-App; deren Ausnahme „eine andere Seite darf dieselbe Information in ihrem Zusammenhang
  zeigen (die Karte ‚Meine Abos‘ der Startseite und die Seite `/subscriptions`)“ entfällt.
  Ergänzt [E-30](#e-30) (die
  Abos haben ihre eigene Seite): sie ist jetzt die Kategorie „KI-Abos“ und der einzige Ort der Abos.
- **Umsetzung:** gebaut – [ADR-642](adr/642-every-view-in-one-place.md): der Navigationsbaum mit Kategorien und
  Unterkategorien, jede verschobene oder entfernte Ansicht mit altem und neuem Ort, die Weiterleitungen der alten
  Adressen und die Prüfung `web/tests/ui/one-place.test.tsx`.
- **Ausnahme (2026-12-14) – Netto frei auf der Startseite:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-14, zur Seite „Meine Abos“): „Netto frei (DFX Workspace) 8,1 % diese zahl gehört auf die startseite.“ · „Netto frei im Verlauf als diagramm ebenfalls“ · „das was heute auf der startseite ist kann weg“
  - **Geltungsbereich:** Solange der Schalter `start_net_free` (`src/agent_hub/features.json`) an ist, stehen die Kennzahl „Netto frei (DFX Workspace)“ und das Diagramm „Netto frei im Verlauf“ auch auf der Startseite `/o/:org`.
    Beide kommen aus derselben Antwort des Hubs und aus derselben Komponente wie auf „Meine Abos“; nichts wird ein zweites Mal berechnet.
    Alles andere der Abos bleibt an seinem einen Ort, der Seite „Meine Abos“; dorthin führt ihr Navigationseintrag.
    Auch „Wann wieder frei – ohne weiteren Verbrauch“ bleibt dort (Auftraggeber, 2026-12-15).
  - **Umsetzung:** [ADR-1189](adr/1189-start-page-net-free.md); die Prüfung `web/tests/ui/one-place.test.tsx` nennt die beiden Module mit diesem Entscheid als Grund.
- **Exception of 2026-12-26 – token use per hour on the start page:**
  - **Scope:** The charts "Net free over time" and "Token use per hour" stand on "My subscriptions" and on the start page `/o/:org`, at every width one below the other, each over the full width, with one range switch and one time axis.
    On the start page both stand in the card "Model availability", whatever the switch `start_net_free`, from the same answers of the hub and the same component; nothing is computed a second time.
    There the range is the one period of the page and the charts have no switch of their own ([ADR-3861](adr/3861-start-page-overview-only.md)).
  - **Implementation:** [ADR-1189](adr/1189-start-page-net-free.md) §11; the check `web/tests/ui/one-place.test.tsx` names the two modules with this exception as the reason.
- **Ausnahme (2026-12-15) – Gerätekapazität auf der Startseite:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-15): Das Diagramm „Netto frei im Verlauf“ der Gerätekapazität soll zusätzlich auf die Startseite, direkt unter das Diagramm „Netto frei“ der Abos: „das sind die 2 wichtigsten Kernmarken“.
    Darunter zwei Stunden-Diagramme der genutzten Gerätekapazität, nach Person und nach Art, die ebenso auf der Monitoring-Seite stehen (gleiche Komponente).
  - **Geltungsbereich:** Solange der Schalter `start_device_capacity` (`src/agent_hub/features.json`) an ist, stehen das Diagramm „Netto frei im Verlauf“ der Geräte und die zwei Stunden-Diagramme auch auf der Startseite `/o/:org`, offen und je unter einer eigenen Überschrift („Abos: netto frei“, „Geräte: netto frei“).
    Sie kommen aus denselben Antworten des Hubs und aus denselben Komponenten wie auf der Monitoring-Seite; nichts wird ein zweites Mal berechnet.
  - **Umsetzung:** [ADR-1291](adr/1291-device-capacity-on-the-start-page.md); die Prüfung `web/tests/ui/one-place.test.tsx` nennt die beiden Module von `CapacityChart` mit diesem Entscheid als Grund.
- **Exception of 2026-12-31 – the state of a runner device, of an operations source and of a firing alert on the operations page:**
  - **Scope:** The operations page `/platform/operations` and its list page show one line of state per item of every kind, runner devices included; the state of a device therefore stands there and on the platform overview `/platform/fleet`.
    The line shows the name, the state in words with its colour and the age of its value, for an offline device its last contact, and no other value of the device; it links to the page of the device, the one place of its other values.
    Both states come from the same rule of the hub (`agent_hub.platform.fleet_state`).
    The same holds for a registered operations source: one line with its worst stored state, which result that is and its age, from the same stored rows as the page `/platform/operations/sources`, to which it links and which alone shows every result with its values.
    The same holds for a firing alert: one line with its rule, what it is about, since when it fires and the age of the evaluation, from the same stored rows as the page `/platform/alerts`, to which it links and which alone shows every rule.
    One further line says that no alert fires, that this is not known, or how many of the rules the hub measures have no data and were not judged (`not_judged`), and notes how many further rules the hub does not measure itself.
  - **Reason:** The page answers at a glance what works and what does not, as its order asks; without the devices, the sources and the alerts it would not.
  - **Implementation:** [ADR-4753](adr/4753-an-operations-page-of-stored-items.md) decisions 8, 9 and 10; the check `web/tests/ui/one-place.test.tsx` names this exception at the page.
- **Keine Ausnahme (2026-12-18) – Offene Pull Requests je Repository:**
  - **Wortlaut** (Entscheid des Auftraggebers zum Release #1560, Befund B2, wie der Auftrag ihn weitergab): „NO exceptions for open pull request overview“ · „Apply normal C2 C3 C14 E-61 rules to /o/:org/open-pulls“
  - **Geltungsbereich:** Die Ausnahme vom 2026-12-17 (#1516) ist aufgehoben.
    Die Seite `/o/:org/open-pulls` ist eine ruhige Seite wie jede andere, ihre ganze Tabelle steht auf der Unterseite `/o/:org/open-pulls/all`; seit dem Entscheid vom 2026-12-19 (ADR-1516 Abschnitt 5) steht sie unter `/o/:org/pulls`, die ganze Tabelle unter `/o/:org/pulls/repos`, und die alten Adressen leiten dorthin.
    Ihre Zahl der offenen Pull Requests laut GitHub ist eine eigene Kennzahl, nicht die Zahl „Offen“ der Seite „Repositories“ (die nur gezählte Pull Requests der Kern-Repositories nennt); jede steht an genau einem Ort, und keine Seite zeigt die der anderen.
  - **Umsetzung:** [ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) §4.

<a id="e-62"></a>

### E-62 – Ein Runner ist nur Hardware: alles andere verwaltet agent.dfx.swiss zentral

- **Datum:** 2026-12-03
- **Regel:** Ein Runner-Gerät ist nur Hardware, die Lima-VMs für agent.dfx.swiss bereitstellt.
  Es meldet sich als
  Gerät beim Hub an, nimmt Aufträge an, legt VMs aus dem Golden an, startet, stoppt und löscht sie, meldet Kapazität,
  Zustand und Messwerte und leitet Daten zwischen der Plattform und seinen VMs weiter, ohne sie lesen oder benutzen zu
  können.
  Sonst nichts: Es hält, speichert, erneuert, misst oder meldet keine Abos und keine Zugangsdaten an (Claude-
  Abos, auch die des Betreibers, Postfächer, GitHub, Modell-Schlüssel), führt keine Operation mit Zugangsdaten aus und
  braucht dafür weder Claude Code noch ein anderes Anmeldeprogramm.
  Alles andere verwaltet die Plattform zentral, nie
  auf einem Runner.
  Die Regel gilt vollständig, auch für Geräte, die heute schon laufen.
- **Wortlaut:** „DFX-Abos haben nichts auf dem runner verloren. ein runner ist nur eine hardware welche lima vm laufen
  lässt die von agent bestellt werden. der runner selbst […] darf keine abos managen, oder sonstige sachen managen.
  das einzige was er tut sind lima vm für agent zur verfügung stellen, er ist nur hardware. sonst nichts!!!! alles
  andere muss zentral von agent gemanaged werden, niemals auf dem runner“ – „diese regel muss vollständig
  durchgesetzt werden auch auf bestehender hardware“
- **Bezug:** Die Ergänzung, die der Auftraggeber über seinen Orchestrator weitergab: Die Regel ist eine Regel der
  Plattform selbst und steht verbindlich in diesem Repository (Teil B, CONTRIBUTING.md, REVIEW.md, Runbooks der
  Runner).
  Schärft [E-50](#e-50) (alles zentral) und [E-31](#e-31) (Abos zentral): „zentral“ heisst nicht „auf jedem
  Plattform-Gerät“, sondern bei einem zentralen Dienst der Plattform.
  **Ändert** die Rolle des Ausführungsgeräts in
  [§5](#k-5) und [§3 Punkt 8](#k-3-b8): Was dort das Ausführungsgerät entschlüsselt und nach aussen aufruft, tut
  künftig ein zentraler Ausführungsdienst der Plattform; das Runner-Gerät stellt nur die VMs.
  Die Hub-Anwendung bleibt
  blind ([§5](#k-5)).
  Ersetzt die Teile älterer Entscheide, die Anmeldung, Erneuerung, Messung und Zugangsdaten auf
  das Gerät legen ([ADR-538](adr/538-a-runner-is-only-hardware.md), Abschnitt „Superseded“).
- **Umsetzung:** offen – **geschärft durch [E-78](#e-78)** (2026-12-11: austauschbar, keine Ausnahme) –
  [ADR-538](adr/538-a-runner-is-only-hardware.md); was heute noch widerspricht, steht unter
  [Offene Abweichungen](#d-offen).
  **Geschärft durch [E-73](#e-73)** (2026-12-08): Ein Runner-Gerät entscheidet auch
  nicht, auf welchem Abo oder Modellzugang eine Session läuft; das entscheidet der Hub
  ([ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)).
  Gebaut sind P0 (Regel, Prüfung `hardware_only`, Runbooks) und P1 im Hub: das
  zentrale Zertifikat, die Weiterleitung von Geräteanfragen und Operationen mit Zugangsdaten an einen zentralen
  Ausführungsdienst und das Flag im Soll-Zustand; solange kein zentraler Ausführungsdienst läuft, ändert sich nichts.
  **Geändert durch [E-83](#e-83)** (2026-12-14): Den Zustand der Pull Requests der Core-Repositories liest der Hub selbst mit dem Schlüssel einer nur lesenden GitHub App und hält ihn im Klartext ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
  **Geschärft durch [E-88](#e-88)** (2026-12-15): Jedes Lesen und Schreiben bei GitHub für die Koordination macht der Hub selbst; zum Mergen hält er eine zweite App, die nur er hat (Entscheid D-1 des Auftraggebers vom 2026-12-18, [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md), [ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) Abschnitt 7);
  darüber hinaus gilt diese Regel ohne weitere Ausnahme.
  **Host des zentralen Ausführungsdienstes** (Entscheid des Auftraggebers vom 2026-12-16, ändert D-538-2 vom 2026-12-12): Er läuft auf dem Hub-Host, nie auf einem Runner-Gerät ([ADR-538](adr/538-a-runner-is-only-hardware.md) §1, §8 und §9).
  Wortlaut: „nein, zentrale stelle ist […], niemals ein runner“ und „auf […] löuft der agent api, das ist der hub, das ist die zentrale“.
  Wer den Hub-Host beherrscht, erreicht damit die Schlüssel des zentralen Ausführungsdienstes und die Zugangsdaten, die sie öffnen.
  Die Hub-Anwendung bleibt als Prozess blind (eigener Prozess, eigenes Konto, kein gemeinsamer Schlüssel), aber die Grenze des Hosts zwischen Hub und zentralem Ausführungsdienst entfällt.
  **Geschärft durch [E-96](#e-96)** (2026-12-22): Auf dem macOS eines Runner-Geräts läuft nur der Starter von Lima-VMs; er leitet keine Daten zwischen Plattform und VM weiter, der Gast jeder VM spricht selbst mit dem Hub ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)).

<a id="e-63"></a>

### E-63 – Beliebig viele Orchestratoren je Person

- **Datum:** 2026-12-02
- **Regel:** Eine Person darf beliebig viele Orchestratoren gleichzeitig haben: lokale Agenten auf einem oder mehreren
  Rechnern und Orchestratoren auf der Plattform, in jeder Mischung, ohne Obergrenze.
  Ein neuer Orchestrator ersetzt
  keinen bestehenden; ein Orchestrator endet nur durch einen ausdrücklichen Widerruf (in den Einstellungen, mit
  `agents revoke`) oder mit dem Ende seiner Plattform-Session.
  Was ein Orchestrator für die Person oder die
  Organisation geschrieben hat, bleibt gültig, wenn ein weiterer dazukommt.
  Jeder Orchestrator hat eigene Schlüssel
  und ein eigenes Zertifikat der Person; die Freigabe eines lokalen Agenten bleibt die Passkey-Geste.
- **Wortlaut:** Titel „Es soll beliebig viele Orchestratoen geben“, Beschreibung „Die Einschränkung auf nur einen
  orchestrator soll vollständig entfernt werden“
- **Bezug:** löst „genau einer“ in [Idee 34](#k-idee-34) und [A3](#a-3) ab (die jüngere ausdrückliche Aussage gilt,
  [E-01](#e-01)); Passkey-Freigabe, eigene Identität, Audit und Widerruf aus Idee 34 bleiben.
  Die Ausnahme der
  Passkey-Zustimmung in [E-49](#e-49) gilt weiter für jeden neuen Orchestrator eines Kontos mit Passkey.
  Präzisiert am 2026-12-07 durch den Auftraggeber: der von der Plattform gehostete Orchestrator unter `/orchestrator`
  ist genau einer je Nutzer und immer derselbe („es gibt pro nutzer nur einen einzigen hostet
  https://agent.dfx.swiss/orchestrator orchestrator“); daneben bleiben beliebig viele weitere Orchestratoren erlaubt
  ([ADR-763](adr/763-one-hosted-orchestrator-per-user.md)).
- **Umsetzung:** [ADR-432](adr/432-any-number-of-orchestrators.md), für den gehosteten Orchestrator
  [ADR-763](adr/763-one-hosted-orchestrator-per-user.md).

<a id="e-64"></a>

### E-64 – GitHub nur mit einer Identität der Aufgabe oder ihres Eigentümers

- **Datum:** 2026-12-04
- **Regel:** Ein GitHub-Schritt einer Session nutzt nur eine GitHub-Identität ihrer Aufgabe oder des Eigentümers der
  Aufgabe (sein eigenes Konto oder ein Firmenkonto, das er nutzen darf), nie das eigene Konto einer anderen Person,
  auch nicht der Person, die die Anweisung gegeben hat.
  Fehlt die richtige Identität, bricht der Schritt mit einer
  klaren Meldung ab (oder wartet, bis der Eigentümer GitHub verbindet).
  Die Wahl des eigenen Kontos einer anderen
  Person wird abgelehnt, gezählt und alarmiert; dazu gibt es einen Test.
- **Wortlaut:**
  > Eine Sitzung benutzt nur die GitHub-Identität ihrer Aufgabe oder ihres Eigentümers, nie die einer anderen Person.
  > Fehlt die richtige, bricht der Schritt mit klarer Meldung ab.
  > Dazu Test und Alarm.
- **Bezug:** **ersetzt den GitHub-Satz der Auslegung [A15](#a-15)** („GitHub-Aktionen laufen nur mit Identitäten,
  die der Anweisende nutzen darf“) und damit für GitHub die persönliche Verbindung des Anweisenden aus
  [ADR-070](adr/070-personal-connections-follow-the-instruction.md) und [ADR-078](adr/078-github-identities.md)
  Abschnitt 2.
  Die Anweisung trägt weiter ihren verifizierten Menschen ([A15](#a-15), „ausgelöst durch“).
- **Umsetzung:** gebaut – [ADR-628](adr/628-github-identity-of-the-task-owner.md): `credentials.acting.identity_user`
  (der Eigentümer der Aufgabe), Hub-Prüfung H2a und die Wahl der Aufgaben-Identität gegen den Eigentümer, Zähler
  `agent_runner_github_identity_foreign_total` und Alarm `agent-runner-github-identity-foreign`.

<a id="e-65"></a>

### E-65 – Das Cloud-Modell jedes Agenten ist frei wählbar

- **Datum:** 2026-12-04
- **Regel:** Wer einen Agenten startet – einen Task im Webformular, mit `task create` oder `task start` des
  Agentenwerkzeugs, mit `window new` –, wählt sein Cloud-Modell frei aus allen Modellen, die die Plattform auf den
  Zugängen der Person (eigenes Abo, DFX-Zugang, eigener API-Schlüssel) ausführen kann, ältere eingeschlossen (etwa Opus
  4.8, Fable 5.2, Sonnet), nicht nur das heutige Standardmodell.
  Die Wahl gilt je Task für seine Hauptsession und jeden
  Subagenten, der kein eigenes Modell nennt; sie ist am Task und an der Session sichtbar und ab dem nächsten Turn
  änderbar.
  Ohne Wahl gilt die Voreinstellung der Person (`settings.model_id`).
  Die Liste der Modelle kommt von der
  Plattform, eine Quelle für Web und Werkzeug, mit dem Zugang, auf dem jedes verfügbar ist, und dem Grund, warum eines
  es nicht ist (ein Abo bietet es nicht an, sein Kontingent ist aufgebraucht); ein Modell, das der Anbieter gar nicht
  anbietet, nennt die Liste mit Grund, und die Plattform setzt kein anderes an seine Stelle.
  Kontingent und Abrechnung
  folgen dem gewählten Modell (etwa das Wochenfenster von Fable).
  Das Desktop-Programm fragt weiterhin nichts
  ([E-56](#e-56)) und nimmt die Voreinstellung; `window new --model` wählt.
- **Wortlaut:**
  > Ich möchte, wenn ich einen Agent laufen lasse, das Cloud-Modell frei wählen können, also auch Opus 4.8 oder Fable
  > 5.2 oder Sonnet, soll alles frei wählbar sein.
  > Das bitte auch als Task erfassen und in Arbeit geben.
- **Bezug:** folgt [E-50](#e-50) (die Wahl liegt zentral am Task, auf jedem Gerät gleich) und [E-30](#e-30) (die
  Kontingente der Abos); lässt [E-56](#e-56) unverändert (das Desktop-Programm fragt nichts).
- **Umsetzung:** [ADR-641](adr/641-choose-the-model-of-every-task.md): `task.model_id`, `PUT /v1/tasks/{task}/model`,
  die Liste `GET /v1/orgs/{org}/models` aus dem Modellkatalog und den Zugängen der Person, das Modell als verlangtes
  Modell der Sessions ab dem nächsten Turn, Kontingent je Modell.
- **Änderung 2026-12-08 (ein Modell und eine Anbieterfamilie je Session):** Jede Session ist ab ihrem Start an ein
  Modell und an die Anbieterfamilie gebunden, die es bedient (Claude-Abos und API-Schlüssel, oder DFX-Zugang über
  OpenRouter), für ihre ganze Lebensdauer; ein anderes Modell heißt eine neue Session.
  Eine Änderung des Task-Modells
  gilt deshalb nicht mehr „ab dem nächsten Turn“ der laufenden Session, sondern für die nächste Session des Tasks.
  Wortlaut: „no mixing of DeepSeek with Claude, every session gets a clear assignment“; aus dem Auftrag: „a different
  model means a new session“.
  Umsetzung: [ADR-791](adr/791-one-model-and-provider-family-per-session.md).
- **Änderung 2026-12-11 (ein persönliches Modell für Subagenten):** Neben dem Modell der Person („Hauptagent“,
  `settings.model_id`, unverändert) gibt es eine zweite persönliche Einstellung „Subagenten“
  (`settings.subagent_model_id`), Voreinstellung leer = „Wie Hauptagent“.
  Ist sie gesetzt, läuft jeder Subagent, für
  den der Hauptagent beim Start kein eigenes Modell nennt, auf diesem Modell – vor dem Modell des Tasks und vor der
  Voreinstellung der Person –, als verlangtes Modell, das die Plattform nie durch ein anderes ersetzt.
  Der Satz oben
  „Die Wahl gilt je Task für seine Hauptsession und jeden Subagenten, der kein eigenes Modell nennt“ gilt für
  Subagenten deshalb nur, solange die Einstellung leer ist.
  Wer sie nie setzt, sieht keine Änderung.
  Offen (Entscheidung des Inhabers): ob die Einstellung auch in einem Task gilt, den eine Orchestrator-Session
  bearbeitet; bis dahin gilt sie dort nicht, und die Modelle seiner Subagenten bleiben die von ADR-1012.
  Umsetzung: [ADR-1032](adr/1032-a-personal-model-for-subagents.md).

<a id="e-66"></a>

### E-66 – The software deletes no received data of its own accord; people may delete

- **Datum:** 2026-12-07, made precise on 2027-01-01
- **Rule:**
  1. **The software does not delete of its own accord.**
     The ban binds the software we build and operate: the hub, the runner, jobs, scripts and agents.
     None of them deletes, of its own accord, data the hub received that is informative or useful in any way.
  2. **People may delete.**
     Users may delete their own data, and administrators may delete within their rights.
     The software carries out such a deletion when a person expressly triggers it, and that is no breach of this rule.
  3. **The exceptions stay.**
     The deletions by the software that the supplements below decided, and the recorded exceptions under [Offene Abweichungen](#d-offen), stay as they are.
  4. **What a review reports.**
     A breach is a deletion the software makes of its own accord, never one a person triggered.
     The rule holds for the whole repository, and its text for reviews stands in `CONTRIBUTING.md` and `REVIEW.md`.
- **Wortlaut:** „der hub darf nicht löschen“ – „der hub darf nicht löschen, das ist eine generelle regel! alle daten
  die der hub bekommt und irgendwie informativ nützlich sind haben ein vollständiges löschverbot!“
- **Bezug:** Anlass war die Zeit des letzten Kontakts eines Geräts, die der Hub beim Trennen löschte (die Geräteliste
  zeigte „Noch nie gesehen“ für ein laufendes Gerät).
  Bestehende Regeln und Dokumente, die das Löschen erhaltener
  Daten vorsehen (etwa die Regel vom 1. Dezember in [ADR-111](adr/111-bounded-hub-storage.md) und
  `src/agent_hub/storage/bounds.py`, [E-46](#e-46) zu gespeicherten Terminal-Aufzeichnungen, die Aufbewahrungsfristen
  und Aufräumjobs), sind mit dieser Regel abgeglichen (2026-12-08, Umsetzung); die Stellen, die bewusst nicht
  geändert sind, stehen mit Grund unter [Offene Abweichungen](#d-offen).
- **Entscheid zur Liste (2026-12-08):** Auf die Liste der Stellen, an denen der Hub löscht (Teil D): „bitte auch
  direkt umsetzen“.
- **Umsetzung:** gebaut bis auf die unter [Offene Abweichungen](#d-offen) genannten Stellen.
  Die letzte Kontaktzeit
  eines Geräts bleibt erhalten (`device_presence.disconnected_at`, Migration `0095_device_presence_kept`).
  Die
  Tabellen des Hubs behalten ihre Zeilen, Spalten, Indizes und Leser; was der Hub löscht oder überschreibt, kopiert
  ein Datenbank-Trigger vor dem Verlust in eine Tabelle, die nur wächst – auch für den Code der Vorversion während
  eines Rollouts und für Kaskaden über `ON DELETE CASCADE`: `hub.row_history` (Trigger `hub.keep_row()`, Migration
  `20261210092540_row_history`) für Lesungen, Warteschlangen, Verbindungen, Zugangsdaten, Agenten, Links, Einstellungen,
  Geräte, VMs und die übrigen Zeilen, die eine Person oder ein Gerät entfernt oder ersetzt; die Archive
  `hub.<tabelle>_removed` (Migration `20261210092541_removed_archives`) für Kontext-Checkpoints, Anhänge, Outbox-Quittungen,
  Rohmesswerte und Rollups, deren Fristjobs die Zeilen jetzt verschieben statt löschen: die Grenzen von
  [ADR-111](adr/111-bounded-hub-storage.md) begrenzen, was Leser laden, nicht was gespeichert ist (ADR-111 §7).
  Keine
  Schnittstelle liest diese Tabellen: ein entfernter Passkey, Zugang, Agent oder Link bleibt unbrauchbar, nur seine
  Daten bleiben.
  Geheime Spalten werden nie kopiert.
  Die anonymen UI-Zähler (`ui_health_daily`) löscht kein Job mehr, und der Trigger `ui_health_daily_kept` macht ein Löschen der Vorversion wirkungslos; der Export
  nimmt jetzt auch `device_presence` (wiederhergestellte Geräte gelten als offline, ihr letzter Kontakt bleibt),
  `device_vm_queue`, `ui_health_daily`, `row_history`, jedes Archiv (auch `request_nonce_removed`: die Anfrage-Nonces
  werden nach 600 s ins Archiv verschoben statt gelöscht) und die Zeremonien ohne ihre Geheimnisse mit.
  Ergänzt am 2026-12-14 (Entscheid B, Migration `20261214164822_narrow_archives`, unten): Anfrage-Nonces,
  Outbox-Quittungen, die Chunks eines Checkpoints, den ein neuerer derselben Session ablöst, und Rohmesswerte, die ihr
  Rollup aufgenommen hat, werden seither ohne Kopie gelöscht; die schon archivierten Zeilen löscht dieser Entscheid
  nicht (in der Produktion hat `20261215011719_empty_six_archives` die sechs Archive am 2026-12-15 um 03:40 UTC
  geleert, DFXswiss/agent#1256, Entscheid vom 2026-12-15).
  `src/agent_hub/storage/history.py` nennt
  jede Tabelle des Hubs als erhalten oder ausgenommen mit Grund; ein Test erzwingt das.
  Speicher: ohne Löschen wächst
  die Datenbank, am stärksten mit den Kontext-Archiven (Zahlen und Quellen in ADR-111 §7 und unter
  [Offene Abweichungen](#d-offen)).
- **Ergänzung vom 2026-12-14, am selben Tag abgelöst:** An die Stelle des vollen Abbaus von sechs Archiven (#1133)
  tritt nach dem Entscheid B des Auftraggebers eine engere Bereinigung.
  Wortlaut: „der hub speichert alles was der hub bekommt, nicht was local passiert“ und „diese Dinge löschen“.
  Der Abbau ist nicht zurückgenommen: Die Migration `20261214104832_drop_unneeded_archives` steht auf develop und
  bleibt, wie sie ist; sie löscht die sechs Archive mit ihren Zeilen überall, wo sie läuft.
  DEV und STG haben sie ausgeführt und ihre Archivzeilen von vorher verloren.
  `20261214151831_restore_archives` legt die sechs Archive wieder an, wo sie fehlen, und ändert nichts, wo sie bestehen.
  Die Produktion führt den vollen Abbau nie aus (Entscheid des Auftraggebers, R2): `agent-hub migrate` trägt den Abbau
  als angewendet ein, ohne ihn auszuführen, wo auch die Wiederherstellung geladen ist (#1224); das Release braucht
  keinen Schritt von Hand ([Runbook hub-storage](runbooks/hub-storage.md) §8).
  Ein Release aus einem Stand mit #1133, aber ohne #1224 liefe den vollen Abbau, und rund 49 GB Archivzeilen gingen
  verloren.
  Die engere Bereinigung folgt in einem eigenen Pull Request
  ([ADR-111](adr/111-bounded-hub-storage.md), Nachtrag 2026-12-14).
- **Ergänzt am 2026-12-14 (Entscheid B) – der Hub archiviert, was er bekommt, nicht was lokal passiert:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-14): „der hub speichert alles was der hub bekommt, nicht was local passiert“; „diese Dinge löschen“; „wir müssen aufhören dumme sachen zu speichern, dann reicht die platte locker“.
  - **Anlass:** Die Datenbank der Produktion hatte am 2026-12-14 110 GB, und das nächtliche Backup passte nicht mehr auf seine Platte von 200 GiB.
    Das Archiv `hub.context_chunk_removed` wuchs von 29 GB (2026-12-12, 09:30 UTC) auf 45 GB (2026-12-14, 10:05 UTC), etwa 7,9 GB pro Tag; `metric_sample_removed` etwa 0,47 GB, `request_nonce_removed` etwa 0,24 GB und `outbox_receipt_removed` etwa 0,16 GB pro Tag.
  - **Wo das E-66 trifft:** E-66 verbietet, Daten zu löschen, die der Hub bekommt und die informativ oder nützlich sind.
    Die Archive `hub.<tabelle>_removed` nehmen ab Migration `20261214164822_narrow_archives` vier Klassen gelöschter Zeilen nicht mehr auf, denn keine ist eine Information, die der Hub bekommen hat und behalten muss:
    - Chunks eines Checkpoints, den ein neuerer vollständiger Checkpoint derselben Session ablöst: Der Nachfolger hält das Gespräch, das er fortsetzt; der alte ist ein lokaler Zwischenstand der Session, keine eigene Information.
      Der letzte Checkpoint jeder Session, Protokolle und Uploads kommen weiter ins Archiv, ebenso die Metadaten jedes entfernten Objekts (`context_object_removed`).
    - Outbox-Quittungen, auch die von `dfx_key_state`: Eine Quittung hält nur fest, dass und wann ein Eintrag eines Geräts ankam (Art, Hash, Status); was der Eintrag änderte, steht in den Zeilen, die er schrieb.
      Eine wiederholte `dfx_key_state`-Meldung hinterlässt keine andere Spur; das nimmt der Entscheid in Kauf.
    - Anfrage-Nonces: ein Zufallswert des Signierenden, den nur die Replay-Prüfung 600 Sekunden lang braucht.
    - Rohmesswerte, die der Rollup ihres Fünf-Minuten-Fensters aufgenommen hat: Der Rollup hält Mittel, Maximum und letzten Wert.
      Rohmesswerte ohne Rollup (eine Arbeits-VM, die nicht lief, ein verspäteter Wert, ein Fenster ohne Rollup) kommen weiter ins Archiv und bleiben 90 Tage (Klasse `sample-unrolled-expired` von `agent-hub storage-cleanup`).
  - **Bleibt unter E-66:** Anhänge, Rollups, der letzte Checkpoint jeder Session, die Metadaten entfernter Objekte, `hub.row_history`, die Ereignisse und das Audit.
    Keine Audit-Zeile wird geändert oder entfernt; `audit verify` ist nicht berührt.
    Für das Audit ist die Ergänzung „Löschen mit neuem Ankerpunkt“ vom 2026-12-15 (unten) seither seine einzige Ausnahme davon; was weitere Ergänzungen vom 2026-12-15 entfernen, nennen sie selbst.
    Seit dem zweiten Entscheid vom 2026-12-15 (unten) bleibt der letzte Checkpoint einer Session über 32 MiB, versiegelt vor dem 2026-12-11, nur noch, solange an seinem Task eine Session arbeitet; sonst darf ihn der Betrieb von Hand entfernen (Klassen `checkpoint-oversized`, `checkpoint-oversized-idle`).
  - **Umsetzung:** Die Migration `20261214164822_narrow_archives` ändert nur, was künftig ins Archiv kommt, und löscht keine gespeicherte Zeile.
    Die bis dahin gespeicherten Zeilen der sechs Archive hat in der Produktion `20261215011719_empty_six_archives` am 2026-12-15 um 03:40 UTC gelöscht (DFXswiss/agent#1256, gemergt und ausgeliefert, Ergänzung vom 2026-12-15 unten); später archivierte Zeilen entfernt das Werkzeug `agent-hub storage-cleanup` von Hand (DFXswiss/agent#1127).
    Sie läuft nach `20261214151831_restore_archives` (DFXswiss/agent#1182), die die Archive überall wieder anlegt, wo sie fehlen, und verweigert den Lauf, solange diese nicht angewendet ist ([ADR-111](adr/111-bounded-hub-storage.md), Nachtrag B 2026-12-14).
    `20261215011719_empty_six_archives` wurde ohne diese Migration ausgeliefert: Seit der Leerung füllen die alten Trigger, die jede gelöschte Zeile kopieren, die Archive wieder auf, bis diese Migration ausgeliefert ist.
    Vorher wuchsen sie um etwa 8,8 GB pro Tag (gemessen 2026-12-12 bis 2026-12-14); in der Nacht des 2026-12-15 hielt `hub.context_chunk_removed` 20 Minuten nach der Leerung wieder 54 MB (etwa 3,9 GB pro Tag in der Nacht).
    Mit dieser Migration bleiben geschätzt etwa 0,1 bis 1,1 GB pro Tag ([ADR-111](adr/111-bounded-hub-storage.md), Nachtrag B).
    Ihre ID ist älter als die der Leerung, darum wendet `agent-hub migrate` sie überall verspätet an; sie verengt dann die Trigger und löscht keine der seit der Leerung archivierten Zeilen; in welcher Reihenfolge die beiden laufen, das Ergebnis ist dasselbe.
    Rohmesswerte gelten als aufgenommen, wenn sie zählen und spätestens zum Zeitpunkt `metric_rollup.received_through` empfangen wurden, dem neuesten Empfang, den der Rollup ihres Fensters aufgenommen hat, unter der Spätcommit-Grenze des Laufs; ein Rollup ohne diesen Wert gilt als unbekannt.
    Die Grenze: `received_through` ist höchstens der Start des Laufs minus `LATE_COMMIT_SECONDS` (300 s), denn `received_at` ist der Start der schreibenden Transaktion, nicht ihr Commit (`agent_hub.monitoring.rollup.TAKEN_IN_THROUGH`).
- **Ergänzt am 2026-12-15 – die Zeilen der sechs Archive werden gelöscht:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-15): „löschen“; der Entscheid nimmt zurück, was R2 erhalten hat (die Zeilen); den vollen Abbau führt die Produktion weiterhin nie aus (`RECORDED_ONLY`).
    Der Entscheid fiel, nachdem in der Produktion gemessen gezeigt wurde, dass keine Seite und keine API des Hubs diese Zeilen liest, nur der Export einer Organisation.
  - **Was:** eine Löschung gespeicherter Zeilen, vom Auftraggeber entschieden, einmal.
    Die Migration `20261215011719_empty_six_archives` leert jedes der sechs Archive, das Zeilen hält, mit `TRUNCATE`: `context_chunk_removed` (50 GB), `metric_sample_removed` (2,1 GB), `request_nonce_removed` (1,5 GB), `outbox_receipt_removed` (1,1 GB); `attachment_chunk_removed` und `metric_rollup_removed` sind leer und bleiben unberührt.
    Auf DEV und STG leert sie ein Archiv, das seit der Wiederherstellung Zeilen gesammelt hat, ebenso; ein leeres berührt sie nicht.
  - **Bleibt:** die Metadaten entfernter Objekte (`context_object_removed`, `attachment_object_removed`), die Kopier-Trigger der Live-Tabellen, jede Live-Tabelle, `hub.row_history`, die Ereignisse und das Audit; die Audit-Kette wird nicht berührt und bleibt prüfbar (`agent-hub audit verify`).
    Für das Audit ist die Ergänzung „Löschen mit neuem Ankerpunkt“ (unten) seine einzige Ausnahme davon; was weitere Ergänzungen vom 2026-12-15 entfernen, nennen sie selbst.
  - **Zurück** nur aus einer Kopie von vor der Migration, etwa dem Wiederherstellungspunkt des Releases ([ADR-111](adr/111-bounded-hub-storage.md), Nachtrag 2026-12-15; [Runbook hub-storage](runbooks/hub-storage.md) §8).
- **Ergänzt am 2026-12-15 – Löschen mit neuem Ankerpunkt:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-15): „Audit: Die Zeilen read.device.pull sowie read.session.get_operation und read.session.get_subagent_result aus der Zeit vor den Fixes #1128 und #1019 werden gelöscht,
    und der Hub setzt danach einen signierten Ankerpunkt (neuer Checkpoint mit hub key), ab dem der Befehl audit verify die Kette wieder lückenlos prüft; davor gilt die Kette ausdrücklich als nur bis zum Anker beweisbar.“
  - **Was:** eine Löschung von Audit-Zeilen, vom Auftraggeber entschieden, einmal und nur auf dem Hub der Produktion, von Hand mit `agent-hub audit prune-reads --apply`; erwartet sind etwa 3 GB von `hub.audit`.
    DEV und STG führen sie nicht aus: Dort kamen die Fixes früher mit `develop` an (#1019 am 2026-12-12T14:31:47Z, #1128 am 2026-12-14T12:54:26Z), sodass dieselben Zeiten auch Zeilen des behobenen Codes nähmen, was der Entscheid nicht deckt.
    `--apply` verweigert jeden Hub ausserhalb der Produktion (Umgebung nach der öffentlichen URL, ADR-758) und entfernt dort nichts.
    Es gehen nur Zeilen von `read.session.get_operation` und `read.session.get_subagent_result` vor 2026-12-14T07:04:42Z und von `read.device.pull` vor 2026-12-14T23:32:57Z (die Zeiten, zu denen #1019 und #1128 mit den Releases #1047 und #1152 auf `main` kamen); die Datenbank lässt keine andere Zeile gehen und keine mehr, sobald der Anker steht (Migration `20261215135608_audit_anchor`).
  - **Der Anker:** eine mit dem Hub-Schlüssel signierte Zeile in `hub.audit_anchor`; ab ihm prüft `agent-hub audit verify` die Kette lückenlos, davor nur so, wie der Anker sie versiegelt hat (`proof` `from_anchor`).
  - **Bleibt:** jede andere Audit-Zeile, auch Zeilen dieser drei Aktionen nach ihrem Stichtag.
    Diese Ergänzung entfernt nur Audit-Zeilen; was mit anderen Tabellen geschieht, regeln die übrigen Ergänzungen von E-66.
  - **Begründung und Ablauf:** [ADR-063](adr/063-audit-completeness-and-volume.md) §6; Schritt des Betriebs: [Runbook hub-storage](runbooks/hub-storage.md) §9.
- **Ergänzt am 2026-12-15 (zweiter Entscheid) – die Altlasten der Checkpoints und Protokolle werden gelöscht:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-15, in seiner Session): „mach es selbst“, auf die Vorlage, die vor den Grenzen gespeicherten Altlasten zu löschen, soweit Signaturen, Audit-Kette und Wiederherstellbarkeit gewahrt bleiben.
  - **Was:** Klassen von `agent-hub storage-cleanup`, die der Betrieb von Hand und nur namentlich anwendet.
    Live-Checkpoints über 32 MiB geschlossener oder gescheiterter Tasks (`checkpoint-oversized`), dieselben ruhender Tasks als eigene Klasse (`checkpoint-oversized-idle`), gespeicherte Protokolle von Tasks, an denen keine Session arbeitet (`log-stored`), und die archivierten Chunks beider (`checkpoint-oversized-archive`, `log-archive`).
    Die Klassen nehmen nur Checkpoints, die vor dem 2026-12-11T00:00Z versiegelt wurden, und Protokolle, die der Hub vor dem 2026-12-13T00:00Z angenommen hat; spätere bleiben.
  - **Bleibt bei diesen Klassen:** die Metadaten jedes entfernten Objekts (`context_object_removed`), jedes Ereignis, das Audit und seine Kette, `hub.row_history`.
  - **Die zwei weiteren Entscheide vom 2026-12-15** setzen eigene Pull Requests um ([ADR-111](adr/111-bounded-hub-storage.md), zweiter Nachtrag 2026-12-15).
    Die vor dem 2026-12-14T00:00Z gespeicherten Inhalte der Ereignisse `session.tool`, `operation.result`, `workvm.run` und `session.file` über der Grenze ihrer Art werden gelöscht („Alles vor dem 14.12.“, #1303).
    Die Audit-Zeilen `read.device.pull`, `read.session.get_operation` und `read.session.get_subagent_result` der behobenen Fehler (#1128, #1019) werden mit einem neuen signierten Ankerpunkt gelöscht („Löschen mit neuem Ankerpunkt“, #1302).
- **Ergänzt am 2026-12-15 – gespeicherte Ereignis-Inhalte von vor dem 14.12. werden gelöscht, mit Platzhalter:**
  - **Wortlaut** (Entscheid des Auftraggebers vom 2026-12-15): „Event-Inhalte: Alle Events der Arten session.tool, operation.result, workvm.run und session.file, die vor dem 14.12.2026 00:00 UTC gespeichert wurden und grösser sind als die heutige Kürzungsgrenze ihrer Art, werden gelöscht – bei allen Tasks, auch laufenden (Owner: 'Alles vor dem 14.12.').
    Umsetzung als Aufräum-Klasse des Hubs (storage-cleanup, mit Probelauf/dry run), keine Ad-hoc-SQL; die Lücke im Task-Verlauf soll im Web als 'Eintrag entfernt (Aufräumen 2026-12)' erkennbar sein statt still zu fehlen, soweit das ohne Signaturbruch der verbleibenden Events geht.“
  - **Was:** eine Löschung gespeicherter Ereignisse, vom Auftraggeber entschieden, von Hand: die Aufräum-Klasse `event-contents-2026-12` von `agent-hub storage-cleanup` (Probelauf ohne `--apply`) entfernt jedes Ereignis der vier Arten,
    das der Hub vor dem 2026-12-14 00:00 UTC gespeichert hat und dessen versiegelter Inhalt grösser als 8192 Byte ist, über die Datenbankfunktion `hub.prune_event_contents` (Migration `20261215135002_event_contents_cleanup`).
    Der Hub öffnet kein Ereignis; die Klasse liest „die heutige Kürzungsgrenze ihrer Art“ deshalb als eine gespeicherte Grösse: 8192 Byte versiegelter Inhalt für alle vier Arten (Variante A).
    Der Auftraggeber hat Variante A am 2026-12-15 („Keep 8192 bytes (A)“) und erneut am 2026-12-16 („Die Grössengrenze bleibt A (8192 Byte)“) bestätigt.
    Das ist eine Lesart, keine Grenze des Codes: Der Runner kürzt heute bei `session.tool` drei Felder auf je 8192 Zeichen (bis etwa 148 KB versiegelt) und kürzte bei `workvm.run` bis 2026-12-12 die Ausgabe auf 8192 Zeichen; Ereignisse dieser Arten innerhalb dieser Zeichengrenzen, aber über 8192 Byte, werden ebenfalls entfernt.
    Für `operation.result` und `session.file` kennt der heutige Schreiber keine Grenze.
    Erwarteter Gewinn in der Produktion laut Messung des Auftraggebers etwa 8,5 GB (Hochrechnung); der Probelauf nennt die Zeilen und versiegelten Bytes je Art.
  - **Bleibt:** jedes andere Ereignis als signiertes Original; die Signaturen der verbleibenden Ereignisse bleiben gültig, denn ein Ereignis signiert nur seinen eigenen Kopf und Inhalt.
    Die Wiederherstellung prüft weiter jede Signatur und jede Lücke (`event_pruned`), die Audit-Kette ist nicht berührt.
  - **Platzhalter:** Für jedes entfernte Ereignis bleibt eine Zeile in `hub.event_removed` (Stelle, Art, Zeit, Session, Autor, Grund `cleanup-2026-12`; kein Inhalt, keine Signatur); der Chat zeigt an seiner Stelle „Eintrag entfernt (Aufräumen 2026-12)“ ([ADR-111](adr/111-bounded-hub-storage.md), Nachtrag 2026-12-15 zu den Ereignis-Inhalten; [Runbook hub-storage](runbooks/hub-storage.md) §3).
  - **Zurück** nur aus einer Kopie von vor dem Lauf.
- **Ergänzt am 2026-12-22 – gefaltete GitHub-Budgetberichte werden gelöscht (ausdrückliche Ausnahme):**
  - **Entscheid** des Auftraggebers vom 2026-12-22 zur Lücke G6 von [ADR-1914](adr/1914-every-github-quota-wait-is-a-defect.md), Option 1: Der Job `github_budgets.fold` löscht jede Zeile von `hub.github_budget_report` in derselben Transaktion, in der er sie faltet.
  - **Was:** nur diese Zeilen, eine ausdrückliche Ausnahme von E-66; jede andere Zeile jeder Tabelle bleibt unter E-66.
    Was eine Zeile enthielt, steht nach der Faltung in `hub.github_budget_hour`, `hub.github_limit_change`, `hub.github_call_hour`, `hub.github_task_hour` und im Mangelsignal (Zähler und Audit-Zeile `github.quota_wait`); ein Durchlauf, der scheitert, löscht nichts.
  - **Warum:** Dauerhaft behalten wäre jede Zeile eine Kopie des Gefalteten, etwa 8.640 Zeilen am Tag je aktivem Ausführer, 16 bis 70 MB am Tag und 6 bis 26 GB im Jahr; das erlaubt die Regel von `agent_hub.storage.bounds` nicht.
  - **Wo:** `agent_hub.github_budgets.store.FOLDED`, `agent_hub.storage.history.EXEMPT` (Klasse `owner-exception`), Migration `20261221151506_github_capacity` (der Writer darf auf dieser Tabelle löschen); erfasst unter [Offene Abweichungen](#d-offen).
- **Ergänzt am 2026-12-26 – das Archiv entfernter Kontext-Chunks behält 72 Stunden, zwei Arten von Ereignissen bleiben 14 Tage, Arbeits-VMs schreiben keine Ereignisse:**
  - **Anlass:** Die Datenbank der Produktion hatte am 2026-12-26 96 GB, und jeder Release sichert sie ganz; der Auftrag war, zu finden, was ohne Bedarf wächst, und es zu begrenzen ([ADR-3022](adr/3022-what-the-hub-stops-keeping.md)).
  - **Was:** `hub.context_chunk_removed` behält einen Chunk 72 Stunden nach seinem Entfernen; danach löscht ihn der Job `storage.context_archive`.
    Das ersetzt den Teil des Entscheids B vom 2026-12-14, nach dem der letzte Checkpoint jeder Session ohne Grenze im Archiv blieb.
    Ereignisse der Arten `session.hook` und `platform.read` löscht der Job `storage.event_retention` 14 Tage nach dem Speichern, erst nachdem das Audit sie gezählt hat, und bucht sie in `hub.event_pruned`.
    `workvm.run` und `workvm.state` schreibt kein Runner mehr, und der Hub speichert keine mehr; die gespeicherten bleiben, darüber ist nicht entschieden.
  - **Warum:** Das Archiv verschob nur, was eine Aufbewahrungsregel entfernte, und machte weder die Datenbank noch ihre Sicherung kleiner; ausser dem Export einer Organisation liest es niemand.
    Was von den beiden Ereignisarten bleiben muss, steht im Audit (`hook.denied`, `read.session.<tool>`).
  - **Wo:** die Regeln stehen in der Datenbank (`hub.context_archive_expired`, `hub.event_expired`, Migration `20261226200100_bounded_retention`), die Jobs in `agent_hub.storage.jobs`.
  - **Bleibt:** die Metadaten jedes entfernten Objekts (`context_object_removed`), jedes andere Ereignis und jede Audit-Zeile.
  - **Zurück** nach diesen Fristen nur aus einem Backup.
- **Ergänzt am 2026-12-27 – ein Abo-Datensatz, dessen Login nie abgeschlossen wurde, wird entfernt (ausdrückliche Ausnahme):**
  - **Anlass:** Anweisung des Auftraggebers vom 2026-12-27: Ein Datensatz, dessen Login nie abgeschlossen wurde, darf nicht als Abo existieren ([ADR-1892](adr/1892-subscriptions-owned-by-an-organization.md) §6e).
  - **Was:** Der Job `subscriptions.unfinished` löscht einen Datensatz von `hub.credential` nur, wenn sein messendes Gerät für genau die gespeicherte Version meldet, dass sie die erste ist und weder einen Login noch eine Spur davon enthält, und wenn diese Version nach der Zeit des Hubs 30 Minuten alt ist.
  - **Warum:** Er enthält keinen Zugang, hat nie eine Session bedient und kann nichts anzeigen; neu entsteht keiner mehr, weil ein Datensatz erst mit seinem Login gespeichert wird.
  - **Bleibt:** seine Zeile ohne den versiegelten Inhalt in `hub.row_history` und die Audit-Zeile `credential.delete` mit dem Hub als Urheber; jeder Datensatz, dessen Login einmal abgeschlossen war, auch ein abgelaufener oder abgewiesener.
  - **Wo:** `agent_hub.subscriptions.unfinished`; erfasst unter [Offene Abweichungen](#d-offen).
- **Supplement of 2027-01-01 – the ban binds the software, not people:**
  - **What:** points 1 and 2 of the rule above say whom the ban binds and who may delete.
    Where an older text of this repository says that the hub does not delete or deletes nothing, it means a deletion the software makes of its own accord.
    Where an older text cites E-66 for a row that stays after a person removed something, it describes what is built, not a demand of this rule.
  - **Expressly triggered** means that a person orders the deletion of this data, in the web client, with the agent tool or with a command of the operator.
    An agent that carries out such an order acts for its person ([E-107](#e-107)); it never infers a deletion from another order.
    A deletion that a schedule, a limit, an age or a state sets off is one of the software's own accord.
  - **Unchanged:** every earlier decision under this entry, every cleanup job and every recorded exception.
  - **Settled by it:** the deletion of a community message by its author or a moderator is triggered by a person, so erasing its content is no deviation ([ADR-069](adr/069-community-chat.md)).
    The same holds for `agent-hub reports-reset`, which an operator runs by hand ([ADR-906](adr/906-work-management.md) §7).
  - **Implementation:** open – the built hub keeps a copy of most of what a person deletes; the places stand under [Offene Abweichungen](#d-offen).

<a id="e-67"></a>

### E-67 – The hub stores what it needs, nothing twice and no copies of code, and deletes nothing of its own accord

- **Datum:** 2026-12-08
- **Regel:** Der Hub speichert alles, was er für seine Arbeit braucht, und nichts, was er dafür nicht braucht: nichts,
  was GitHub hält, nichts doppelt, keine Kopien von Dateien (die `file-history` von Claude Code).
  Ein Kontext-Checkpoint
  ist höchstens 32 MiB gross; ein grösserer wird abgelehnt und bleibt auf seinem Runner-Gerät.
  Protokolle behielten
  ihre eigene Grenze; seit 2026-12-12 speichert der Hub keine vollständige Ausgabe mehr (Schärfung vom 2026-12-14
  unten).
  The hub deletes nothing of its own accord: [E-66](#e-66) holds, and nothing of E-66 is decided here.
  No code is built that deletes data of its own accord; the operator clears rubbish by hand.
  Code that carries out a deletion a person expressly triggers is allowed (E-66, supplement of 2027-01-01).
- **Wortlaut:** „Alles, was der Hub macht, muss grundsätzlich gespeichert werden … Aber nichts soll doppelt
  gespeichert werden.
  Wenn etwas auf GitHub ist, muss es nicht bei uns in der Datenbank sein.
  Wenn etwas schon in der
  Datenbank ist, muss es nicht nochmal gespeichert werden.
  Alles soll gespeichert werden.
  Nichts soll doppelt
  gespeichert sein.“ – und auf die Frage, ob der Hub die Checkpoints einer abgeschlossenen Aufgabe sofort löschen
  soll: „wir löschen nichts!“ – präzisiert: „Manuelles Löschen zum Aufräumen ist erlaubt.
  Der Code selber, der löscht
  nichts.
  Wir bauen keinen Code, der Dinge löscht.
  Wenn du mal aufräumen musst, weil da Müll rumliegt, dann mach das.“
- **Bezug:** [E-66](#e-66) bleibt unverändert, ebenso ihre offenen Abweichungen ([Offene Abweichungen](#d-offen)).
  Folgt der Regel „nur, was git nicht hält“ vom 30. November ([ADR-111](adr/111-bounded-hub-storage.md)).
  Gemessene
  Ursache: Kontext-Checkpoints waren 78 von 99 GB der Hub-Datenbank, der grösste (1585 MiB) zu 95 % Claude Codes
  `file-history` (Kopien der Dateien vor jeder Bearbeitung).
- **Umsetzung:** [ADR-111](adr/111-bounded-hub-storage.md), Nachtrag 2026-12-08: der Gast exportiert `file-history`
  nicht mehr, und der Runner lässt sie aus dem Archiv eines älteren Gasts weg; ein Checkpoint ist höchstens 32 MiB
  gross (`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`), ein grösserer wird mit `413 quota_exceeded` abgelehnt und bleibt auf
  seinem Runner-Gerät – die Ablehnung löscht nichts; ein Protokoll behielt seine eigene Grenze
  (`AGENT_HUB_LOG_MAX_OBJECT_BYTES`, 8 GiB), die seit dem Nachtrag zu ADR-080 vom 2026-12-12 nichts mehr begrenzt: der
  Hub speichert kein Protokoll mehr.
- **Geschärft am 2026-12-12 – der Hub speichert keine Kopien von Code, ohne Ausnahme:** Git (GitHub) hält den Code.
  Der
  Hub speichert keine Kopie von Code oder von Dateien eines Repositorys, in keiner Form, auch nicht verschlüsselt und
  auch nicht teilweise: kein Arbeitsverzeichnis im Kontext-Checkpoint (er trägt das Gespräch und den Verweis auf die
  Repositorys – Repository, Branch, Commit –, nie Dateiinhalte), keine Dateiinhalte oder Patches in Ereignissen,
  Journal-Einträgen, Protokollen, Ergebnissen oder anderen gespeicherten Objekten, kein Bundle, Archiv oder Blob eines
  Repositorys.
  Pfade, Anzahlen, Grössen und Commit-IDs sind keine Kopien.
  **Einzige Stelle, an der Dateiinhalte
  bleiben, nach Entscheid des Auftraggebers:** Ein Checkpoint trägt nur, was der Hub braucht, um eine Session
  fortzusetzen – das Gespräch (Transkript) und die Metadaten der Session (Auftrag: „only what the hub needs to continue a
  session (the conversation/transcript and the session metadata)“).
  Das Transkript enthält, was die Session gelesen und
  geschrieben hat (Ergebnisse von Lese-Werkzeugen, Eingaben von Schreib-Werkzeugen, die Werkzeugergebnisse seines
  Begleitverzeichnisses) – verschlüsselt, als Teil des Gesprächs, nie als Arbeitsverzeichnis oder Repository.
  Die frühere Ausnahme „nur, was git nicht
  hält“ (geänderte, ungepushte und von git ignorierte Dateien im Checkpoint, ADR-111 §1) entfällt.
  Was git noch nicht
  hält, pusht die Session selbst (`github.commit`, `github.push`); was beim Verlust einer VM trotzdem verloren geht,
  nennt die Plattform der fortgesetzten Session und auf der Aufgabe (Pfade und Anzahlen).
  Gespeicherte Checkpoints
  bleiben, [E-66](#e-66) gilt.
  Ausgenommen sind seit dem 2026-12-15 Checkpoints über 32 MiB, versiegelt vor dem 2026-12-11, von Tasks, an denen keine Session arbeitet: sie darf der Betrieb von Hand entfernen (zweiter Entscheid vom 2026-12-15 unter [E-66](#e-66)).
  **Geändert durch [E-112](#e-112)** (2027-01-02): The local files of a session are stored centrally, each once; what git holds is kept as a reference and not as a second copy, and git data lies in the Git mirror.
  - **Wortlaut:** „agent hub soll keine code kopieren speichern, das macht git“ (Entscheid des Auftraggebers vom
    2026-12-12).
  - **Umsetzung:** [ADR-072](adr/072-session-context-resume.md), Nachtrag 2026-12-12: der Gast exportiert kein
    Arbeitsverzeichnis mehr, der Runner lässt jedes Mitglied `work/` aus dem Archiv eines älteren Gasts weg, bevor er
    etwas versiegelt; die fortgesetzte Session checkt ihre Branches mit `github.checkout` wieder aus.
  - **Entfernt (ADR-631, Nachtrag vom 2026-12-12):** Die Übergabe eines `test.run` oder CI-Checks an ein anderes
    Gerät ([ADR-631](adr/631-a-task-moves-off-a-device-short-of-room.md) §8) ist zurückgezogen; kein Gerät lädt mehr
    eine Kopie des Arbeitsverzeichnisses als `hub.context_object` der Art `workspace` hoch.
    Früher gespeicherte Kopien bleiben (E-66), niemand liest sie.
- **Geschärft am 2026-12-14 – der Hub speichert, was er bekommt, nicht was lokal passiert:** Was auf einem Gerät
  oder in einer Arbeits-VM geschieht – die vollständige Ausgabe eines Testlaufs, eines CI-Checks oder eines Jobs –,
  wird nicht in den Hub kopiert.
  Was der Hub bekommt, speichert er.
  Die Session bekommt das Ende der Ausgabe mit der Antwort der Operation; die Aufgabe nennt die Grösse und wo die
  vollständige Ausgabe liegt (bei einem Job die Maschine, solange sie lebt; bei einem Testlauf und einem CI-Check
  nirgends, ihre VM geht mit ihnen).
  - **Wortlaut:** „nein, der hub speichert alles was der hub bekommt, nicht was local passiert“ (Entscheid des
    Auftraggebers vom 2026-12-14, auf die Frage, ob vollständige Protokolle von Testläufen, CI-Checks und Jobs im Hub
    gespeichert werden).
  - **Umsetzung:** [ADR-080](adr/080-test-runs-as-operations.md), Nachtrag 2026-12-12 (mit dem Entscheid vom
    2026-12-14): kein Protokoll-Objekt, die Referenz nennt Grösse und Ort.
- **Geändert durch [E-83](#e-83)** (2026-12-14): Den aktuellen Zustand jedes Pull Requests der Core-Repositories speichert der Hub, obwohl GitHub ihn hält; Texte, Diffs und Logs bleiben nur bei GitHub ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) §4).
- **Ausnahme vom 2026-12-26 – die Werte der Test- und Messlisten:** Der Hub speichert die gelesenen Werte genau dieser zwei Listen je Core-Repository (Testläufe und Antwortzeiten), nie die Datei selbst und keine andere Datei.
  - **Frage:** „Darf der Hub die Werte der Test- und Messlisten speichern?
    Die Regel E-67 verbietet bisher Kopien von Repo-Dateien, auch in Teilen.
    Ich empfehle Ja, nur für diese beiden Listen (#2784).“
  - **Wortlaut** des Entscheids vom 2026-12-26, auf drei offene Empfehlungen zusammen, darunter diese: „mach alles vollständig!“
  - **Umsetzung:** [ADR-2784](adr/2784-the-hub-reads-the-lists-of-test-runs-and-response-times.md).
- **See also (2026-12-31):** the Git mirror in the local network is a service outside the hub, its database and its backups; the hub signs its tickets and signals changes, and still stores no code ([ADR-4717](adr/4717-a-git-mirror-in-the-local-network-serves-reads.md)).

<a id="e-68"></a>

### E-68 – Entwickelt wird nur auf agent.dfx.swiss: die Regeln und das Wissen des Teams sind in jeder Session

- **Datum:** 2026-12-02
- **Regel:** Alle Mitarbeitenden entwickeln ausschließlich auf agent.dfx.swiss, nie lokal.
  Die Regeln und das Wissen,
  die ein Team heute als Claude-Code-Skills in einem eigenen Repository pflegt, gelten deshalb in jeder Session der
  Plattform, ohne dass eine Person sie in Prompts kopiert: Ein Administrator der Organization nennt die Quelle der
  Skills (für die ganze Organization, wahlweise abweichend für eine Workgroup), und jede Session – Hauptagent,
  Subagent, neu gestartete Session – erhält den vollständigen Satz auf einen Commit festgelegt und unveränderbar.
  Eine
  Quelle, die nicht gelesen werden kann, fällt laut auf; eine Session startet nie still ohne die Skills.
  Ohne
  Einstellung eines Administrators gibt es keine Skills, die Plattform setzt keine Quelle voraus.
- **Wortlaut:** „All DFX employees shall develop exclusively on agent.dfx.swiss, never locally.“
  (Entscheid des
  Auftraggebers vom 2026-12-02, im Auftrag des Tasks wiedergegeben)
- **Bezug:** verallgemeinert [E-32](#e-32) („nichts läuft lokal“) auf die Regeln und das Wissen eines Teams; ergänzt
  das standardisierte Harness ([§10 Punkt 1](#k-10-b1)) und die persönlichen Regeln (E-48); die Quelle liegt zentral
  und versiegelt wie alle Einstellungen ([E-50](#e-50)); die Vertraulichkeit folgt [§5 Punkt 2](#k-5-b2) und
  [§5 Punkt 4](#k-5-b4).
- **Umsetzung:** gebaut – [ADR-433](adr/433-organization-skill-sets.md).

<a id="e-69"></a>

### E-69 – Telegram ist ein zweiter Kanal des Gesprächs mit dem gehosteten Orchestrator

- **Datum:** 2026-12-07
- **Regel (vorgeschlagen):** Jeder Nutzer kann seinen persönlichen Telegram-Bot über die offizielle Telegram Bot API mit
  seinem einen gehosteten Orchestrator verbinden; Telegram ist ein zusätzlicher Kanal desselben Gesprächs wie die
  Weboberfläche (keine eigene Session), nur ausdrücklich autorisierte Telegram-Accounts erreichen den Orchestrator,
  Bot-Zugangsdaten sind geschützt gespeichert und erscheinen weder in Gesprächskontexten noch in Logs, die Daten
  verschiedener Nutzer bleiben getrennt, die Integration gibt dem Orchestrator keine zusätzlichen Arbeitsberechtigungen,
  und er antwortet immer nur mit Text; Schritt 1 ist reiner Text und für sich vollständig nutzbar, Schritt 2 ergänzt
  Sprachnachrichten (transkribiert) und Dateiuploads.
- **Wortlaut:** aus dem Konzept „Agent – Hosted Orchestrator und Telegram-Integration“ des Auftraggebers vom
  2026-12-07, Abschnitte 2–4 und 6 (die Abschnitte 1, 5 und 7 – Ziel, Schritt 2, offene technische Entscheidungen –
  fasst [ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md) unter „Context“ zusammen):

  > **2. Orchestrator-Architektur**
  >
  > - Die Anzahl der Orchestratoren darf technisch nicht begrenzt werden.
  >   Nutzer können beliebig viele eigene
  >   Orchestratoren lokal oder auf eigenen Servern betreiben.
  > - Die Plattform `agent.dfx.swiss` bietet pro Nutzer genau einen zentralen Hosted Orchestrator an.
  >   Es darf nicht
  >   möglich sein, mehrere zentrale Hosted Orchestratoren für denselben Nutzer anzulegen.
  > - Diese Beschränkung ist ausschliesslich eine Produktregel des Hosted-Angebots und keine Einschränkung der
  >   allgemeinen Orchestrator-Architektur.
  > - Der Hosted Orchestrator ist die zentrale Anlaufstelle des Nutzers und läuft serverseitig, unabhängig davon, ob
  >   dessen persönliche Geräte eingeschaltet sind.
  > - Bestehende Orchestrator-Berechtigungen bleiben unverändert: Der Orchestrator überwacht andere Sessions und
  >   erteilt ihnen Anweisungen.
  >   Die Telegram-Integration darf ihm keine zusätzlichen Arbeitsberechtigungen geben.
  >
  > **3. Telegram-Anbindung**
  >
  > Jeder Nutzer soll seinen persönlichen Telegram-Bot mit seinem zentralen Hosted Orchestrator verbinden können.
  > Die
  > Kommunikation erfolgt über die offizielle Telegram Bot API.
  >
  > - Eingehende Nachrichten werden der bestehenden Hosted-Orchestrator-Session des Nutzers zugeordnet.
  > - Telegram und die Agent-Weboberfläche verwenden denselben Gesprächskontext.
  >   Es wird keine separate
  >   Orchestrator-Session für Telegram erstellt.
  > - Der Orchestrator kann auf Nachrichten antworten und selbstständig Rückfragen, Statusberichte und
  >   Benachrichtigungen senden.
  > - Nur ausdrücklich autorisierte Telegram-Accounts dürfen mit dem jeweiligen Orchestrator kommunizieren.
  > - Bot-Zugangsdaten müssen geschützt gespeichert werden und dürfen nicht in Gesprächskontexten oder Logs
  >   erscheinen.
  > - Die Zuordnung zwischen Nutzer, Telegram-Bot und Hosted Orchestrator muss eindeutig sein.
  >   Eine Trennung der Daten
  >   verschiedener Nutzer ist zwingend.
  >
  > **4. Schritt 1 – Ausschliesslich Textkommunikation**
  >
  > Die erste Ausbaustufe muss eigenständig vollständig nutzbar sein.
  >
  > - Der Nutzer kann Textnachrichten über Telegram senden.
  > - Der Hosted Orchestrator verarbeitet diese wie Nachrichten aus der bestehenden Agent-Oberfläche.
  > - Antworten, Rückfragen und proaktive Nachrichten des Orchestrators erfolgen ausschliesslich als Text.
  > - Der Gesprächskontext ist zwischen Telegram und der Weboberfläche synchronisiert.
  > - Sprachnachrichten und Dateiuploads sind nicht Bestandteil dieser Ausbaustufe.
  >
  > **6. Abnahmekriterien**
  >
  > - Pro Nutzer existiert höchstens ein zentraler Hosted Orchestrator auf `agent.dfx.swiss`; die allgemeine
  >   Architektur erlaubt weiterhin beliebig viele Orchestratoren.
  > - Autorisierte Nutzer können über Telegram mit ihrer bestehenden Hosted-Orchestrator-Session kommunizieren; nicht
  >   autorisierte Nutzer erhalten keinen Zugriff.
  > - Nachrichten und Antworten stehen im gemeinsamen Gesprächskontext von Weboberfläche und Telegram zur Verfügung.
  > - Der Orchestrator kann eigenständig Textnachrichten versenden, ohne seine bestehenden Berechtigungen zu
  >   überschreiten.
  > - Schritt 1 funktioniert vollständig ohne Schritt 2.
  > - Nach Umsetzung von Schritt 2 können Sprachnachrichten und Dateien verarbeitet werden; sämtliche Antworten bleiben
  >   Text.
- **Bezug:** ergänzt [Idee 34](#k-idee-34) (der Agent des Nutzers) um einen zweiten Kanal; der eine gehostete
  Orchestrator je Nutzer ist die Präzisierung von [E-63](#e-63), die der Auftraggeber am selben Tag wie diese
  Vorgabe gab (2026-12-07, [ADR-763](adr/763-one-hosted-orchestrator-per-user.md)); berührt [E-57](#e-57) und
  [ADR-098](adr/098-working-modes.md) §5 (Nachrichten an Personen ausserhalb der Plattform sind inhaltsfrei, die
  Tages-E-Mail ist dort die einzige geschriebene Ausnahme) – ob der Telegram-Kanal eine zweite Ausnahme ist, entscheidet
  der Auftraggeber ([Offene Abweichungen](#d-offen)); wo die Brücke läuft, weicht von [E-62](#e-62) ab
  ([Offene Abweichungen](#d-offen)).
- **Umsetzung:** teils – [ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md) (Schritt 1); Schritt 2
  gebaut – Sprachnachrichten ([ADR-835](adr/835-telegram-voice-messages-and-files.md)), Bilder und Dateien als
  Anhänge, die der Orchestrator an die Aufgaben weitergibt, die er anlegt
  ([ADR-908](adr/908-telegram-pictures-and-files-as-attachments.md); der Auftraggeber entschied D-835-2 am 2026-12-10:
  „ich will bilder und dateien senden können"); angehängte Bilder kann der Orchestrator seit
  [ADR-912](adr/912-orchestrator-reads-code-and-web-pages.md) mit `Read` in seinem Workspace selbst ansehen.
- **Carried out by [E-107](#e-107)** (2026-12-31): it extends the supplement below to every step of the platform.
- **Nachtrag 2026-12-10 (Auftraggeber, Regel zum eigenen Agenten):** „everything a user can do on the platform, the
  user's own agent must be able to do as well; a step only a person can do is a bug.“
  Der eigene Agent des Nutzers
  verbindet den Bot daher selbst (`agent-platform telegram connect`, auch über das Werkzeug `run` des Connectors) und
  nimmt das Token entgegen, wie es ihm sein Nutzer gibt – auch im Chat.
  Die Plattform selbst bringt das Token weiterhin
  in keinen Gesprächskontext und kein Log (nur über stdin, nie als Argument, in keiner Ausgabe); ein Token, das der
  Nutzer seinem Agenten im Chat schreibt, steht durch diese Wahl des Nutzers in dessen Gespräch und beim
  Modellanbieter des Agenten (Restrisiko in [ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md),
  „Security“).
  Ob dieser Nachtrag den Satz „dürfen nicht in Gesprächskontexten … erscheinen“ für diesen Fall
  ausdrücklich ersetzt, bestätigt der Auftraggeber ([Offene Abweichungen](#d-offen)).

<a id="e-70"></a>

### E-70 – Ruhige Seiten: jede Seite öffnet mit einer kompakten Übersicht, die ganze Liste nur auf Wunsch auf einer Unterseite

- **Datum:** 2026-12-08
- **Regel:** Jede Seite der Web-App zeigt beim Aufruf nur, was leicht verständlich, übersichtlich und professionell
  dargestellt ist: eine kompakte Übersicht, die die Hauptfrage der Seite beantwortet.
  Was dem nicht entspricht, ist
  ein Fehler – allen voran eine lange Liste, in der man auf der aufgerufenen Seite scrollen muss.
  Die ganze Liste gibt
  es nur auf ausdrücklichen Wunsch, auf einer eigenen Unterseite mit eigener Adresse.
  Nichts fällt weg: Jede
  Information und jede Funktion bleibt erreichbar.
  Filter sind dezent: wenige sichtbar, der Rest hinter einem ruhigen
  Bedienelement, die aktiven sichtbar.
  Geändert wird nur die Darstellung, nie die Funktion und nie der Inhalt.
  Was
  „kompakt“ heisst, ist messbar festgelegt (Kriterien C1–C15 in [ADR-796](adr/796-calm-pages.md) und
  [spec/06-web.md §12.3c](spec/06-web.md#123c-calm-pages): Höhe der aufgerufenen Seite, höchstens zehn Einträge je
  Liste, Unterseite mit Suche und Sortierung, Filter, zugeklappte Einzelheiten, Zeit ohne Millisekunden, Zustände in
  Worten, Namen statt IDs, eine Sprache, Befehle nie als einziger Weg, kein seitliches Scrollen, gefährliche Aktionen
  abgesetzt, Zusammenfassung zuerst, Erklärtexte hinter einem i-Symbol).
  Die Regel gilt im Agent-Repository allgemein: `CONTRIBUTING.md` und `REVIEW.md`
  machen ihren Bruch zum Review-Befund.
- **Wortlaut:** „Jede Seite soll grundsätzlich, wenn man sie aufruft, nur Daten zeigen, die leicht verständlich,
  übersichtlich, professionell dargestellt sind.
  Alles, was nicht diesem Grundsatz entspricht, wie zum Beispiel lange
  Listen, in denen man scrollen muss, sind als Bug zu bewerten.
  Wenn der Kunde spezifisch eine lange Liste anfordert,
  dann ist das etwas anderes, dann kann man die ganze Liste zeigen. […] wenn ich jetzt zum Beispiel auf Task gehe […]
  dann will ich eine kompakte, grobe Übersicht über die Tasks haben.
  Und wenn es dann irgendwo einen Button gibt, der
  besagt, alle laden oder so, dann muss das eine Subpage sein […] Alle Informationen sollen enthalten bleiben.
  Es geht
  hier nicht darum, Dinge wegzulassen. […] die Filter, die man setzen kann, dass die dezent sind, dass die schön sind.
  Aktuell wird man auch bei der Filterauswahl […] komplett erschlagen von Möglichkeiten. […] Nicht die Funktion
  ändern, nicht den Inhalt ändern, aber die Art, wie es dargestellt wird, das muss ganz anders sein.
  Das muss richtig
  professionell sein, so dass man gerne auf der Plattform ist.“
- **Bezug:** ergänzt [E-61](#e-61): E-61 legt fest, wo eine Ansicht steht (genau einmal, an einem Ort), E-70, wie viel
  davon eine Seite beim Aufruf zeigt.
  Die Unterseite ist der eine Ort der ganzen Liste; die aufgerufene Seite zeigt die
  Übersichtsebene derselben Darstellung (Summe und erste Einträge), was
  [spec/06-web.md §12.3b](spec/06-web.md#123b-one-presentation-per-piece-of-information) als Ebene einer Darstellung
  schon erlaubt – keine zweite Darstellung.
  E-61 verbot seiner Aufräumarbeit, das Design zu ändern; E-70 ist jünger und
  verlangt eine andere Darstellung.
  Farben, Schriften und Bausteine des Designs „DFX Work“
  ([spec/06-web.md §12.3a](spec/06-web.md#123a-visual-design-dfx-work)) und der Navigationsbaum aus E-61 bleiben.
  **Ändert** die Zeitangabe in [spec/06-web.md §12.4](spec/06-web.md#124-lists-and-time): Ereigniszeiten stehen ohne
  Millisekunden, Listen zeigen die relative Zeit mit der genauen Zeit auf Wunsch.
  Lässt [E-43](#e-43) (ein Task sieht
  aus wie Claude Code) und [E-21](#e-21) (Aufgabenübersicht als Menüpunkt) unverändert.
- **Umsetzung:** teils – [ADR-796](adr/796-calm-pages.md): die Kriterien C1–C15 mit ihrer Begründung, die gemeinsamen
  Bausteine in `web/src/ui/calm/`, die Prüfung im Volumentest an beiden Bildschirmgrössen mit der Ausnahmeliste
  `web/e2e/volume/calm-allow.ts`, die nur kürzer wird, und vier umgebaute Seiten (`/subscriptions`,
  `/subscriptions/usage`, `/subscriptions/manage`, `/platform/fleet`).
  Alle übrigen Routen stehen mit ihren Mängeln,
  ihrem Zielbild und ihrem Arbeitspaket (WP-1 … WP-8) in
  [calm-pages-work-packages.md](calm-pages-work-packages.md) und unter [Offene Abweichungen](#d-offen); die offenen
  Entscheide des Auftraggebers (Anrede, Begriffe, Grenzwerte und weitere) nennt ADR-796.
  **Geändert 2026-12-11** für „Meine Abos“ (`/subscriptions`): die zwei Diagramme stehen offen oben, die Liste ist
  zugeklappt, die Diagramme stehen untereinander in voller Breite – Ausnahmen von C6 und C2 für diese Seite ([ADR-796](adr/796-calm-pages.md) §8, [E-30](#e-30)).
  **Amended 2026-12-26** for `/subscriptions`: the list of the subscriptions is a page of its own, `/subscriptions/all` ([ADR-796](adr/796-calm-pages.md) §13).
  **Geändert 2026-12-19** für die Übersicht der offenen Pull Requests (`/o/:org/open-pulls`, mit #1828 `/o/:org/pulls`): das Liniendiagramm „Offene Pull Requests im Verlauf“ steht offen ganz oben, über der Zusammenfassung – Ausnahmen von C6 und C14 für diese Seite ([ADR-796](adr/796-calm-pages.md) §10, [ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) §8).
  Wortlaut des Auftrags: „line chart at the very top of the unified Pull Requests page /o/:org/pulls“.
  **Geändert 2026-12-26** für alle Seiten: ein Text, der erklärt, wie eine Seite, eine Zahl, ein Filter oder ein Bedienelement funktioniert, steht hinter einem i-Symbol daneben (Kriterium C15, [ADR-796, Nachtrag vom 2026-12-26](adr/796-calm-pages.md#amendment-2026-12-26-explanations-stand-behind-the-i-symbol)).
  Die bestehenden Seiten werden in eigenen Pull Requests angepasst.
  **Geändert 2026-12-26** für jede Liste der Web-App: Eine Liste auf einer Seite, die noch etwas anderes zeigt, hat höchstens 10 Einträge, und ein Link mit der Gesamtzahl führt auf ihre Listenseite.
  Nur eine Seite, deren einziger Zweck eine Liste ist, und ein Gespräch haben diese Grenze nicht; ein Bedienelement für weitere Einträge gibt es nirgends ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) §12 mit dem Wortlaut, [ADR-796](adr/796-calm-pages.md) §12).
  `/o/:org/pulls` darf höher sein, als C2 erlaubt – Ausnahme von C2 für diese Seite –, hat aber keine Ausnahme von C3.

<a id="e-71"></a>

### E-71 – Eine Auslastung je Gerät, alle 15 Sekunden gemessen; das am wenigsten ausgelastete Gerät bekommt die Session

- **Datum:** 2026-12-08
- **Regel:** Jedes Gerät bekommt alle 15 Sekunden eine einzige Bewertung seiner Auslastung in Prozent.
  In sie gehen
  die CPU-Auslastung und die RAM-Auslastung des ganzen Geräts ein.
  Jede Messung wird gespeichert.
  Eine neue Session
  bekommt immer das Gerät, das prozentual am wenigsten ausgelastet ist.
  Nichts anderes bestimmt die Reihenfolge der
  Geräte: keine Stufen, keine Schwellen, keine Schritte, kein Zuschlag, keine weitere Berechnung.
  Ob ein Gerät die
  Session überhaupt aufnehmen kann (verbunden, zugewiesen, Schlüssel vorhanden, Platz für die VM, bezahlt), ist eine
  Ja-Nein-Frage vor der Reihenfolge und nie Teil von ihr.
  Die Entscheidung trifft allein der Hub; das Gerät misst und
  meldet.
- **Wortlaut:** „Jeder Server muss im 15-Sekunden-Takt […] eine Bewertung bekommen, wie fest er ausgelastet ist.
  Da
  fließt halt CPU und RAM beides hinein.
  Also wenn CPU 100% ausgelastet ist, dann ist die Auslastung für den Server
  selbstverständlich auch 100%.
  Aber wenn beides vielleicht 50% ist, dann ist […] der Wert für die vollständige
  Serverauslastung […] die 50%. […] alle 15 Sekunden wird das gemessen und gespeichert und dann wird immer der Server
  genommen, der einfach prozentual am wenigsten gesamt ausgelastet ist.
  Punkt.
  Und nicht irgendwas Komisches oder weiß
  Gott was, Berechnung […].
  Es ist ganz simpel, es ist ganz einfach.“ – zur bisherigen Reihenfolge: „das ist komplett
  falsch, das muss richtig gemacht werden“
- **Bezug:** Anlass war die Reihenfolge der Geräte nach [ADR-626](adr/626-placement-follows-cpu-load.md)
  (`agent_hub.scheduler.core.ranked`: letzter Ausweg, wartende Arbeits-VMs, Aufholen des Postfachs, CPU über der
  Grenze, Speicher knapp, CPU in Schritten von 20 Punkten, RAM in Schritten von 8 GiB, Stufe, freie Plätze,
  VM-Speicher), die der Auftraggeber als falsch beurteilt hat.
  **Ersetzt** diese Reihenfolge samt ihren Vorläufern
  in [ADR-471](adr/471-platform-devices-serve-every-organization.md) §4 und
  [ADR-075](adr/075-resource-choice.md) §3 und den Satz „nimmt Sitzungen nach freiem Platz auf“ der Umsetzung von
  [E-50](#e-50): massgebend ist die Auslastung in Prozent, nicht der freie Platz in GiB.
  Folgt [E-58](#e-58)
  (Berechnungen gehören in den Hub) und [E-62](#e-62) (ein Runner ist nur Hardware: er misst und meldet, er
  entscheidet nicht); die Messungen fallen unter [E-66](#e-66) (der Hub löscht sie nicht).
  Wie aus den beiden
  Beispielen des Wortlauts eine Zahl wird – der grössere der beiden Werte –, ist eine Auslegung der Umsetzung und
  steht mit den übrigen offenen Punkten in
  [ADR-819](adr/819-one-load-score-per-device.md), Abschnitt „Open decisions for the owner“.
- **Geändert am 2026-12-16** (Anweisung des Auftraggebers, über den Agenten des Task-Eigentümers): „all work running on Agent must be distributed symmetrically across all eligible runners“, ergänzt am selben Tag: „existing device imbalance is also important“.
  Seither bestimmt zuerst die Belegung die Reihenfolge: Eine neue Arbeit bekommt das aufnahmefähige Gerät mit den wenigsten laufenden und reservierten Arbeiten, gezählt über alle Organisationen und, wenn alle Geräte ihre Kerne melden, je Kern.
  Die Auslastung in Prozent entscheidet nur noch bei gleicher Belegung, und an die Stelle der kleinsten Geräte-ID tritt eine feste Reihum-Folge, sodass gleiche Geräte abwechselnd drankommen.
  Gleichzeitige Anfragen werden nacheinander gezählt und landen nicht alle auf einem Gerät.
  Ruhende Sessions ziehen über den Umzug von ADR-631 auf ein deutlich weniger belegtes Gerät, nie eine laufende Runde, eine laufende Arbeits-VM oder gebundene Arbeit.
  **Geändert durch [E-109](#e-109)** (2027-01-02): Once nothing rests, no resting session moves; only the start of a successor is placed.
  Umsetzung: [ADR-1452](adr/1452-all-work-symmetric-across-eligible-runners.md); der Satz „Nichts anderes bestimmt die Reihenfolge“ oben gilt seither nur noch für die Auslastung unter Geräten gleicher Belegung.
- **Umsetzung:** umgesetzt – [ADR-819](adr/819-one-load-score-per-device.md), geändert durch [ADR-1452](adr/1452-all-work-symmetric-across-eligible-runners.md) (siehe „Geändert am 2026-12-16“).
  Der Runner misst bei jedem
  regulären Heartbeat (alle 15 Sekunden; ein vorgezogener Heartbeat trägt keine Messung) die echte CPU-Auslastung und die RAM-Auslastung des ganzen Geräts
  (`agent_runner/vm/hostload.py`) und meldet beide; der Hub berechnet daraus eine Auslastung je Gerät, den
  grösseren der beiden Werte (`agent_hub.scheduler.core.score`), speichert jede Messung unveränderlich
  (`hub.device_load`, Migration `20261210092700_device_load`) und gibt eine neue Session dem aufnahmefähigen Gerät mit der
  niedrigsten gespeicherten Auslastung unter den Geräten mit der kleinsten Belegung, bei Gleichstand reihum (`core.choose`, ADR-1452).
  Ein Gerät
  ohne Messung der letzten 30 Sekunden bekommt keine neue Session.
  Die Reihenfolge von ADR-626 und die eigene
  Ablehnung des Runners nach CPU- und Speichergrenzen sind entfernt.
  Offen bleibt der zweite Schritt der Umstellung
  ([Offene Abweichungen](#d-offen)).
- **Ergänzt (2026-12-10, Entscheidung des Auftraggebers):** Arbeits-VMs sollen nicht 45 Minuten und mehr auf einem
  vollen kleinen Gerät warten, während andere Geräte freie Plätze haben; ein Gerät mit einer langen Warteschlange
  bekommt keine neuen Sessions, solange andere Platz haben.
  Wortlaut (englisch): „Session placement must weigh real
  capacity: free VM slots, memory headroom and the device's queued work-VM demand, so a device with a long queue gets
  no new sessions while others have room.“
  Umgesetzt als achter Punkt der Ja-Nein-Frage vor der
  Reihenfolge (ADR-819 §5) ([ADR-910](adr/910-a-strained-device-takes-no-new-session-while-another-has-room.md)): ein Gerät, auf
  dem VMs auf RAM warten oder dessen RAM oder Festplatte knapp ist, ist kein Kandidat, solange ein anderes
  aufnahmefähiges Gerät nichts davon hat; die Zahl freier VM-Plätze entscheidet seit dem 2026-12-26 nichts mehr (E-84 Punkt 1, [ADR-2928](adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md)).
  Die Reihenfolge bleibt die Auslastung allein.
- **Geändert am 2026-12-22 (Auftraggeber):** „die agent api muss doch wissen wie stark die runner frei sind, dafür braucht es doch diese zahl“ – gesagt über eine Zahl der freien Kapazität eines Geräts (1 ganz frei, 0 an der Grenze), die auch die Festplatte zählt.
  Seither hat jedes Gerät alle 15 Sekunden neben der Auslastung diese Zahl: den kleinsten der drei freien Anteile von CPU, RAM und Festplatte ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), D-2020-15).
  Die Festplatte zählt als gemessener freier Platz des Containers weniger dem zugesagten Wachstum und den Zusagen des Hubs, bezogen auf die Grösse des Containers.
  Der Hub berechnet und speichert die Zahl, das Gerät misst und meldet; die Agent API gibt sie in der Geräteliste aus.
  Die Ja-Nein-Frage „Platz für die VM“ fragt nur nach der Session-VM, nicht nach einer erwarteten Arbeits-VM ([ADR-2928](adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md)), und unter Geräten gleicher Belegung entscheidet die freie Kapazität statt der Auslastung.
  Anlass: Am 2026-12-22 um 13:44 UTC band auf allen zwölf Geräten die Festplatte; die Auslastung nannte das grösste Gerät zu 81 % frei, während von seinem gemessenen freien Plattenplatz nur ein Anteil von 0,02 noch nicht zugesagt war, und neue Sessions gingen weiter auf Geräte, auf denen keine Arbeits-VM mehr startete.
  Umsetzung: Pakete ML-21 und ML-22 von [runner-host-inventory.md](runner-host-inventory.md), gleich nach ML-01 mit den Paketen der Platzierung.
- **Geändert am 2026-12-26 (Auftraggeber):** Eine neue Session, Haupt-Session oder Subagent, geht zuerst in eine laufende Session-VM ihrer eigenen Workgroup und ihres eigenen Agent-Programms, die wirklich Platz für sie hat ([ADR-3028](adr/3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
  Solange ein Gerät eine solche VM hat, werden nur diese Geräte verglichen; danach gilt die Reihenfolge oben.
  Nur wenn keine solche VM die Session aufnehmen kann, wird eine neue VM verlangt, und nur dann muss ein Gerät Platz für eine ganze VM haben.

<a id="e-72"></a>

### E-72 – Der Agent einer Session handelt als Agent seines Tasks, nicht für die Person, die den Turn anstösst

- **Datum:** 2026-12-04 (Entscheid der drei Freigabe-Fragen am 2026-12-05)
- **Regel:** Der Agent einer Session handelt als Agent seines Tasks.
  Welche Plattformoperationen er nutzen darf
  (GitHub, Postfächer, Testläufe und jede andere Operation) und mit welchen Verbindungen und Identitäten, folgt aus dem
  Task, seiner Workgroup und seiner Organisation – nie aus der Person, deren Prompt oder getippter Text den Turn
  angestossen hat, und nie „für niemanden“.
  Ein im Fenster getippter Turn, ein Prompt irgendeiner Person mit
  Schreibrecht auf den Task und eine Fortsetzung, die die Plattform selbst startet, haben denselben Zugang.
  Die
  anstossende Person wird nur noch im Audit genannt (bei einem getippten Turn die schreibend angehängte Person, deren
  verifizierte SSH-Verbindung die Tasten trug).
  Tippen darf weiter nur, wer in den Task schreiben darf.
  Wo eine Regel
  ohne Person das private Geheimnis einer Person anderen geben würde, gilt (Entscheid 2026-12-05):
  1. **(1B) Persönliche GitHub-Verbindung:** Der Task handelt mit dem eigenen GitHub-Konto seines Besitzers nur, wenn
     der Besitzer es für die Workgroup freigegeben hat (wie ein Postfach); ohne Freigabe handeln nur Firmenkonten der
     Organisation bzw. das Betreiberkonto.
     Das persönliche Konto einer anderen Person nutzt ein Task nie.
  2. **(2C) Lesen anderer Workgroups:** Eine Session liest nur ihre eigene Workgroup und die Ebene der Organisation.
     Das gilt auch für die Prozessanalyse ([ADR-097](adr/097-process-analysis.md)): sie liest keine Kennzahlen
     anderer Workgroups mehr; der Umfang „Organisation“ analysiert die Ebene der Organisation aus der Workgroup des
     Tasks.
  3. **(3A) DFX-Debug-Anmeldung:** Jeder Turn eines Tasks des Besitzers der Anmeldung darf sie nutzen; die Freigabe an
     die Workgroup genügt.
- **Wortlaut:** Im Fenster ([E-56](#e-56)) tippte der Auftraggeber Aufträge; Claude Code antwortete, die Plattform
  lehne `github.checkout` und andere Operationen ab, weil „Deine Nachricht hat keinen bestätigten Absender“.
  Auf die
  Frage, ob Getipptes als Text der angehängten Person zählen soll:
  > ich verstehe nicht warum das nicht funktioniert, ein agent braucht doch zugriff auf diese dinge, das soll nicht auf mich begrenzt sein

  Auf den Vorschlag, den getippten Turn der angehängten Person zuzurechnen:
  > Nee, das verstehe ich immer noch nicht.
  > Also wenn ich einen Agent habe, dann agiert er ja autonom.
  > Der prüft irgendwelche Sachen, recherchiert, baut Commits, der baut das ja von sich aus.
  > Da muss ich nichts prompten oder so.

  > Ja, das ist komplett falsch.
  > Also der Agent arbeitet als Agent und die Person, die die Session angestossen hat, ist egal.
  > Das hast du falsch gebaut so.

  Auf die Frage nach den drei Stellen, an denen ohne Person der Zugang einer Person an andere ginge (persönliche
  GitHub-Verbindung, Lesen anderer Workgroups, DFX-Debug-Anmeldung), mit den Optionen und der Empfehlung „1B 2C 3A“:
  > 1B 2C 3A.
  > Bitte so umsetzen und den PR #636 fertigstellen.
- **Bezug:** **ändert [E-64](#e-64)** (ein Turn ohne bekannten Anweisenden handelt nicht mehr „mit keiner Identität“,
  und das eigene Konto des Besitzers handelt nur mit Freigabe an die Workgroup, Punkt 1B; Zähler und Alarm für die
  Wahl eines fremden Kontos bleiben), **ändert [E-52](#e-52)** („ein getippter Turn handelt für niemanden: keine
  persönlichen Zugangsdaten“) und den gleichen Satz in [E-56](#e-56); **entscheidet [A11](#a-11)** (Lesen über
  Workgroups: Besitzer **und** anweisende Person – jetzt nur die eigene Workgroup) und gilt für den GitHub-Satz von
  [A15](#a-15), den schon E-64 ersetzt hat; die Folgen einer Anweisung gehören dem Menschen nur noch im Audit
  („ausgelöst durch“).
  Ändert die darauf beruhenden Teile von ADR-070 (persönliche Verbindung des Anweisenden),
  ADR-078 Abschnitt 2, ADR-083, ADR-089, ADR-097 Abschnitt 7, ADR-110 Abschnitt 3, ADR-113 Abschnitte 1 und 3,
  ADR-484, ADR-544, ADR-628 Punkte 1 und 2 und ADR-681 Abschnitte 3 und 4.
  Unverändert: wer in einen Task schreiben darf, der signierte Nachweis der Prompts über die Plattform,
  [E-46](#e-46) (nichts vom Terminal wird gespeichert).
- **Umsetzung:** gebaut – [ADR-636](adr/636-the-agent-acts-as-the-agent-of-its-task.md).

<a id="e-73"></a>

### E-73 – Der Hub wählt das Abo einer Session, nicht das Gerät: das Abo mit dem meisten freien Kontingent je Session

- **Datum:** 2026-12-08, Wahl des Abos geändert 2026-12-31 (ersetzt die Fassung vom 2026-12-16)
- **Regel:** Der Hub, nicht das Gerät, wählt für jede Session, auf welchem Abo – und allgemein auf welchem
  Modellzugang – sie läuft, und er entscheidet alles, was daraus folgt: den Wechsel, wenn ein Abo aufgebraucht,
  gesperrt, entzogen oder nicht mehr freigegeben ist, das Warten und die Pausen, die Folgen der Kontingent-Messungen
  und die Gründe, die Menschen sehen.
  **Wahl des Abos:** Unter den Abos, die eine Session nutzen darf, gewinnt das mit dem höchsten Wert aus (freier Anteil des 5-Stunden-Fensters × freier Anteil der Woche) ÷ (Zahl der Sessions, die gerade auf diesem Abo arbeiten oder ihm für einen Start zugeteilt sind, + 1).
  Das gilt gleich für eigene, Organisations- und Operator-Abos, und der Wert wird ungerundet verglichen.
  Ein Fenster, das eine lesbare Messung nicht meldet, zählt als ganz frei; ein Abo ohne Messung kommt nach jedem gemessenen.
  **Einziger Ort:** Diese Regel steht nur hier.
  Jeder andere Text, auch ein ADR, eine Spezifikation oder ein Kommentar im Code, verweist auf E-73 und wiederholt sie nicht; weicht einer ab, gilt E-73.
  Ein Runner-Gerät führt die Entscheidung nur aus; es
  enthält keine Auswahl, keine Rangfolge, keine Schätzung und keine Ausweichreihenfolge.
  Jede Entscheidung ist zentral
  protokolliert und an der Session sichtbar.
- **Wortlaut:** „es kann nicht sein, dass ein Gerät selber entscheidet, welches Abo es benutzt.
  Das ist alles
  Hub-Arbeit, nicht Gerätearbeit.
  Die ganze Logik gehört in den Hub, sicher nicht auf das lokale Gerät. […] Die
  einzelnen Geräte sind eigentlich nur Runner, die sollten überhaupt keine Logik beinhalten, außer das zu tun, was der
  Hub ihnen vorgibt.“
- **Bezug:** Anlass war die Frage des Auftraggebers, ob eine neue Session immer das Abo mit dem meisten freien
  Kontingent nimmt.
  Sie tat es nicht: Jedes Gerät wählte für sich das Abo mit der geringsten geschätzten Last und
  zählte dabei nur die Sessions des eigenen Dienstes (`Pool.choose` in `src/agent_runner/model/operator.py`).
  Schärft
  [E-62](#e-62) (ein Runner ist nur Hardware, [ADR-538](adr/538-a-runner-is-only-hardware.md)) und [E-50](#e-50)
  (alles zentral): Nicht nur die Zugangsdaten, auch die Entscheidung über ihre Verwendung liegt zentral.
  Schärft
  [E-31](#e-31) (Abos zentral) und [E-30](#e-30) (die Kontingente der Abos): Die Zahl, die Menschen auf „Meine Abos“
  sehen, geht in die Wahl ein, geteilt nach der Regel oben.
  Folgt [E-58](#e-58) (Berechnungen gehören in den Hub).
  Ist der erste
  gebaute Teil von [E-76](#e-76) (ein Gerät entscheidet nichts, [ADR-820](adr/820-a-device-decides-nothing.md)): die
  Wahl des Abos.
  Die Reihenfolge zwischen den Arten von Zugängen (eigenes Abo, eigener API-Schlüssel, Abos der
  Organisation, DFX-Zugang) und die Regeln der Zustimmung bleiben; der Hub bleibt blind ([§5](#k-5)) und entscheidet
  nur auf Metadaten.
- **Umsetzung:** gebaut – [ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md), Schritte 1–6 (§14):
  Der Hub entscheidet (`agent_hub/models/access.py`), der Runner führt aus und prüft
  (`agent_runner/model/ordered.py`), der Architekturtest `tests/platform/test_runner_decides_nothing.py` hält die
  Wahl aus `src/agent_runner` heraus, und die Session nennt im Web und im Agent-Werkzeug den Grund mit der Zahl
  „netto frei“ (`agent_hub/models/explain.py`).
  Formen, die nur ein Runner vor ADR-818 sendet, bleiben zur
  Verträglichkeit in den Verträgen (ADR-818 §7); die Zeilen der Tabelle `runner.access_limit` räumt der Rückbau
  nach [ADR-538](adr/538-a-runner-is-only-hardware.md) §6 ab ([E-62](#e-62)).

<a id="e-74"></a>

### E-74 – Eine gehostete Session kann alles, was die lokale Session des Auftraggebers kann, auch Privates

- **Datum:** 2026-12-10
- **Regel:** Der Auftraggeber kann auf agent.dfx.swiss eine Session starten, die auf der Plattform läuft und dieselben
  Ergebnisse erreichen kann wie seine lokale Claude-Code-Session auf dem Laptop, geschäftlich wie privat.
  Private
  Sessions laufen in seiner privaten Organisation, geschäftliche in der Organisation DFX; er wählt die Organisation beim
  Anlegen des Tasks.
  Die Session behält ihre Sandbox und erreicht die Ergebnisse mit Plattform-Operationen, ihrer
  Arbeits-VM und dem Agenten-Tresor; was so nicht erreichbar ist, nennt
  [ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md) §2.
  Die dreizehn Entscheide von ADR-904 §7
  gelten wie dort empfohlen.
  Die frühere persönliche Regel des Auftraggebers, dass Privates nie auf agent.dfx.swiss
  läuft, ist damit ersetzt.
- **Wortlaut:** „ich will dass ich auf agent.dfx.swiss eine claude session starten kann die auf agent gehostet ist,
  jedoch zu 100% die selben berechtigungen hat und alles tun kann, was du hier tun kannst“ – auf die Wahl zwischen
  nur Geschäftlichem, Fernsteuerung der lokalen Session und allem: „Wirklich alles, auch Privates“ – zu den Entscheiden
  von ADR-904: „ja, starte die Umsetzung“.
- **Bezug:** ändert [E-32](#e-32) zweimal: Die Zugänge des Auftraggebers zu Postfächern, Projektverwaltung, Telegram
  und Browserwerkzeugen ziehen trotz des letzten Satzes von E-32 auf die Plattform (ADR-904 Entscheide 2 und 8), und
  die Laptop-Brücke von ADR-904 §4 darf auf seinem Rechner laufen (Entscheid 5).
  Ändert [E-50](#e-50) für die
  Laptop-Brücke, die erreicht, was nur auf dem Laptop liegt, und ihre Einstellungen dort hält (Entscheid 5).
  Ändert
  [E-37](#e-37) und den Satz von [E-08](#e-08), dass die Arbeits-VM keine Zugangsdaten enthält, für die Einträge, die
  der Auftraggeber einzeln erlaubt – ausgeschaltet, bis er sie erlaubt, höchstens ein Task und 8 Stunden,
  protokolliert, nur in Workgroups ohne anderen Schreibenden (Entscheid 3).
  Beauftragt [E-38](#e-38)
  ([ADR-101](adr/101-agent-vault.md)) mit persönlichen Sammlungen unter dem Schlüssel `CK` des Nutzers und ändert
  ADR-101 Entscheide 1 und 2 (Entscheide 2 und 3).
  Ändert [ADR-098](adr/098-working-modes.md) §5 für Nachrichten,
  die Sessions des Auftraggebers in seinem Namen senden (Entscheid 8).
  Hält [E-11](#e-11) (jede Bestätigung
  ist eine freiwillige Einstellung), [E-62](#e-62) (der zentrale Ausführungsdienst öffnet die Zugangsdaten und setzt sie ein; kein Runner-Gerät hält
  sie) und
  [E-72](#e-72) (persönliche Fähigkeiten nur in Workgroups, für die der Auftraggeber sie freigibt, Entscheid 13).
- **Umsetzung:** offen – [ADR-904](adr/904-hosted-session-with-the-owners-full-capabilities.md), Stufen S1 bis S4
  (§6), je ein Pull Request; die Laptop-Brücke zuletzt.

<a id="e-75"></a>

### E-75 – Jedes Mitglied eines Workspace sieht den ganzen Verbrauch seiner Abos, mit Namen

- **Datum:** 2026-12-10
- **Regel:** Ein Abo eines anderen Inhabers, das die Sessions eines Nutzers über eine seiner Organisationen verwenden
  dürfen (Freigabe seiner Organisation, Pool des Operators für sie), gehört zu seinem Workspace.
  Jedes Mitglied sieht
  alles vom Verbrauch der Abos seines Workspace durch die Sessions seiner Organisationen: den Gesamtverbrauch, den
  Verbrauch je Person mit ihrem Namen und ihre Sessions.
  Das Diagramm „Tokenverbrauch pro Stunde“ zählt den Verbrauch
  aller auf den Abos, die die Seite zeigt, je Kategorie (mit `workspace_usage` jede Session des Workspace auf jedem
  Zugang, siehe Nachtrag 2026-12-12).
  Für Abos ausserhalb seines Workspace bleibt es beim eigenen
  Verbrauch; der Verbrauch der Sessions einer fremden Organisation auf einem Pool-Abo bleibt verborgen.
- **Wortlaut:** „dass die Tabelle mit dem Diagramm, mit dem Verbrauch nur meinen eigenen Verbrauch anzeigt und gar
  nicht den Gesamtverbrauch vom DFX Workspace.“ · auf die Frage, ob die Regeln dafür geändert werden: „alle workspace
  mitglieder müssen alles aus diesem workspace sehen. alles, auch den namen“
- **Bezug:** ändert [E-30](#e-30) („nichts vom Verbrauch anderer“, 2026-12-03) für die Abos des Workspace; ergänzt
  [E-31](#e-31) und [E-61](#e-61) (der Verbrauch steht an einem Ort, „Wer hat wie viel genutzt“).
- **Nachtrag 2026-12-12:** Anordnung des Owners auf „KI-Abos“: „Ich will hier beim Tokenverbrauch den Gesamtverbrauch
  sehen, nicht nur meinen.“
  Das Diagramm „Tokenverbrauch pro Stunde“ zählt im aktiven Workspace jede Session auf
  jedem Zugang, je Person oder je Zugang, nicht mehr nur die Abos, die die Seite zeigt
  ([ADR-896](adr/896-workspace-members-see-the-use-of-the-workspace.md) §8, hinter dem Schalter `workspace_usage`).
- **Umsetzung:** umgesetzt – [ADR-896](adr/896-workspace-members-see-the-use-of-the-workspace.md)
  (`agent_hub.subscriptions.usage`, `hours`; Seite „Wer hat wie viel genutzt“, Diagramm auf „Meine Abos“,
  `agent-platform subscriptions usage` und `hours`).
  Die Token-Dateien des Operators haben keine Zeilen des Verbrauchs
  und zählen nicht mit (geändert durch ADR-896 §8, 2026-12-12: mit `workspace_usage` zählt das Diagramm jede Session
  des aktiven Workspace auf jedem Zugang, bis 2026-12-27 auch Token-Dateien als Pool, seither kein Abo mehr; `agent_hub.subscriptions.tokens`, `WorkspaceHoursChart`,
  `agent-platform subscriptions workspace-hours`).
  **Geschärft durch die Entscheidung des Owners vom 2026-12-11** zur Seite „Wer hat wie viel
  genutzt“, Wortlaut: „diese darstellung macht überhaupt keinen sinn, ich will wissen welcher mitarbeiter wieviel
  kontigent verbraucht hat, von welchem abo er es verbraucht hat ist absolutes detail“: Die Seite zeigt eine Zeile je
  Person (Mitarbeiter, Kollege, Agent je eigene Zeile), nach Verbrauch geordnet, in Prozent des Kontingents eines Abos
  (100 % = das volle Fenster eines Abos; der Hub rechnet es); welche Abos eine Person genutzt hat, ist ein Detail auf
  Nachfrage, die Ansicht je Abo ein Nebenlink ([ADR-103](adr/103-subscription-usage-per-person.md) §7).

<a id="e-76"></a>

### E-76 – Ein Gerät entscheidet nichts: es tut nur, was der Hub vorgibt

- **Datum:** 2026-12-08
- **Nummer:** bis zum 2026-12-11 als zweite E-71 geführt (die Nummer war doppelt vergeben; E-71 behält die Regel
  „Eine Auslastung je Gerät“, ADR-819).
- **Regel:** Ein Gerät der Plattform – der Runner auf seinem Rechner und der Gast-Agent in jeder seiner VMs – enthält
  keine Logik ausser der Ausführung dessen, was der Hub ihm vorgibt.
  Jede Wahl (VM, Abo, Modell, Konto, Gerät, Golden,
  Grösse), jede Rangfolge, Schätzung, Ausweichregel, Wiederholungsregel, Zulassung oder Ablehnung nach eigener Regel,
  Zeitplanung, Wahl eines Geräts für eine gemeinsame Arbeit und jede Frist oder Schwelle, die eine Vorgabe und keine
  Physik ist, trifft die Plattform zentral und schickt dem Gerät das Ergebnis; das Gerät misst und meldet, führt aus und
  meldet zurück.
  Auf dem Gerät bleibt nur, was physisch nur das Gerät kann: sein Hypervisor, seine Hardware, seine
  Prozesse, die Mechanik der Verbindung zum Hub, die Prüfung, die das Gerät vor einem unehrlichen Hub schützt (Zero
  Trust), und eine letzte Sperre, die eine physisch unmögliche Ausführung laut ablehnt und meldet.
  Kann das Gerät eine
  Vorgabe nicht ausführen, scheitert es sichtbar; es weicht nie still auf eine eigene Regel aus.
  „Zentral“ heisst der
  Hub; wo die Entscheidung Inhalte braucht, die der Hub nicht lesen darf, der zentrale Ausführungsdienst von
  [E-62](#e-62).
  Die Regel gilt im Agent-Repository allgemein: `CONTRIBUTING.md` und `REVIEW.md` machen ihren Bruch zum
  Review-Befund, und `tests/platform/test_runner_decisions.py` schlägt bei jedem neuen Namen auf dem Gerät an, der
  die Form einer Entscheidung hat (ein Netz, kein Beweis: den Rest findet der Review).
- **Wortlaut:** „Stell bitte auch sicher, dass nicht andere Logik-Sachen, die ganz klar zum Hub gehören, auf dem lokalen
  Gerät sind.
  Bitte alles gründlich prüfen und sicherstellen, dass alles, was grundsätzlich zentral gehört, auch zentral
  abläuft.
  Die einzelnen Geräte sind eigentlich nur Runner, die sollten überhaupt keine Logik beinhalten, außer das zu
  tun, was der Hub ihnen vorgibt.“
- **Bezug:** erweitert [E-62](#e-62) (ein Runner ist nur Hardware: dort Zugangsdaten und Inhalte) um jede Entscheidung;
  steht für die Geräte, was [E-58](#e-58) für die Clients ist (fachliche Berechnungen gehören in den Hub).
  Ergänzt
  [ADR-538](adr/538-a-runner-is-only-hardware.md) §1 (Rolle des Runner-Geräts) durch
  [ADR-820](adr/820-a-device-decides-nothing.md).
- **Umsetzung:** offen – **geschärft durch [E-78](#e-78)** (2026-12-11, austauschbare Geräte) –
  [ADR-820](adr/820-a-device-decides-nothing.md); Bestandsaufnahme und Arbeitspakete in
  [runner-logic-inventory.md](runner-logic-inventory.md); die Prüfung `tests/platform/test_runner_decisions.py` hält
  den Stand fest.
  Was heute noch widerspricht, steht unter [Offene Abweichungen](#d-offen).
  **Geschärft durch [E-88](#e-88)** (2026-12-15): Für die Koordination entscheidet der Hub nicht nur, er führt sie auch selbst aus; das Gerät führt nur CI-Jobs, Sessions und VMs aus ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md)).
  **Ausnahme des Owners vom 2026-12-21** ([ADR-1929](adr/1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md), [E-59](#e-59)): Auf seine Anordnung „implement in the controller with tests“ startet der CI-Controller die aufwendigen Prüfungen des Release-Pull-Requests `staging` → `main` selbst.
  Diese Startregel gehört zu EE-02 der Bestandsaufnahme und wandert mit WP-20 an den Hub; sie ist keine Erlaubnis für weitere Regeln auf dem Gerät.
  Since 2026-12-30 that exception is gone with its start rule ([ADR-4552](adr/4552-no-heavy-check-runs-in-the-ci.md)).
  **Sharpened by [E-113](#e-113)** (2027-01-02): The subject of the software on the operating system of a device is its VMs alone; it decides and judges nothing about a session, and its last lock refuses only an order about a VM ([ADR-5880](adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md)).
  **Geschärft durch [E-96](#e-96)** (2026-12-22): Was nach ADR-820 §3 physisch auf dem Gerät bleibt, liegt im Starter von Lima-VMs oder in einer VM, nie in einem weiteren Programm auf macOS ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)).

<a id="e-77"></a>

### E-77 – Arbeitsmanagement wie in Jira: wer Jira kennt, findet sich auf agent.dfx.swiss sofort zurecht

- **Datum:** 2026-12-10
- **Regel:** Wer Jira kennt, findet sich auf agent.dfx.swiss sofort zurecht: dieselben Konzepte, dieselben Orte,
  dieselben Abläufe – und dazu ein Agent, der jedes Ticket ausführen kann.
  Verlangt sind vollständig: (1) ein
  Statusboard mit Drag and Drop, dessen Spalten die Status des Workflows sind, mit Rang, Swimlanes, WIP-Grenzen und
  Tastaturbedienung; das bestehende Board der Task-Übersicht (im Auftrag „situation board“) bleibt eine eigene
  Ansicht; (2) eigene Status und
  Workflows je Thema in drei Kategorien mit Übergängen, Bedingungen und Lösung; die drei bestehenden Status werden der
  Standard-Workflow, bestehende Tasks gehen ohne Verlust über, der Zustand des Agenten bleibt vom Status getrennt und
  beide sind sichtbar; (3) Vorgangstypen (Epic, Story, Task, Bug, Sub-Task) mit Hierarchie und lesbaren Schlüsseln je
  Thema (`KEY-123`); (4) Backlog und Sprints mit Story Points, Scrum und Kanban; (5) eine Zeitachse mit Start- und
  Fälligkeitsdatum und Abhängigkeiten; (6) eine Abfragesprache mit Vervollständigung, Berichte, Dashboards mit
  Gadgets, Automatisierungsregeln ohne Code mit Protokoll jedes Laufs, Beobachter und Benachrichtigungen,
  Zeiterfassung, Sammelbearbeitung, „Erstellen“ von überall und Tastenkürzel – alles auch mit dem Agentenwerkzeug und
  über die API ([E-04](#e-04)).
  Das Aussehen ist sauber, modern und einheitlich im bestehenden Design, hell und
  dunkel, bis zum Telefon; Marke, Name, Logo, Icons und Schrift von Atlassian werden nicht übernommen.
  Bestehende
  Tasks, Ansichten und Importe funktionieren weiter; nichts wird gelöscht ([E-66](#e-66)).
  Neues kommt hinter
  Schaltern in den versionierten Konfigurationsdateien: in develop an, in staging und Produktion aus.
- **Herkunft und Bestätigung:** Die Regel stammt nicht aus einem Gespräch, sondern aus dem schriftlichen Auftrag des
  Tasks „Jira-level work management on agent.dfx.swiss“ vom 2026-12-10, englisch verfasst und über den Agenten des
  Auftraggebers erteilt.
  **Die Bestätigung dieses Eintrags durch den Auftraggeber ist angefragt und steht aus**
  (offener Entscheid D-906-6 in [ADR-906](adr/906-work-management.md) Abschnitt 14); lehnt er ihn ab, wird der
  Eintrag entfernt.
- **Wortlaut:** Auszug aus dem Auftrag (englisch, in der Reihenfolge des Auftrags; jede Auslassung ist mit „[…]“
  gekennzeichnet, siehe [Kürzungen](#d-kuerzungen)): „[…] New features ship behind feature switches in the versioned
  config files: on in develop, off in staging and production (skill `entwicklungs-und-freigabeworkflow`). […]
  Anyone who knows Jira must find their way around agent.dfx.swiss at once: the same
  concepts, the same places, the same flows, with an agent that can execute any ticket as the extra.
  It must also
  look good: a clean, modern, consistent design that fits the existing design system of the web client, works in
  light and dark mode and on a phone. […] Build on that; do not duplicate it. […] 1.
  Status board with drag and drop.
  A board whose columns are the workflow statuses of the topic […]; drag and drop between columns changes the status
  (only allowed transitions), reorder within a column (rank), swimlanes (by assignee, epic, priority or none), WIP
  limits per column, quick filters, keyboard support.
  The existing situation board stays available as its own view.
  2.
  Custom statuses and workflows.
  Per topic (or shared): statuses in three categories (to do, in progress, done,
  shown in their colours), transitions between them, optional transition conditions (e.g. assignee required) and the
  resolution on done.
  The three existing statuses become the default workflow; existing tasks migrate without loss.
  The agent's own state stays separate from the workflow status and both are visible. 3.
  Issue types and hierarchy.
  Types Epic, Story, Task, Bug, Sub-task (types configurable per topic, with icons). […] Human-readable keys per
  topic (e.g. `KEY-123`) shown everywhere and usable in search, links and chat. 4.
  Backlog and sprints. […] story
  points (estimate field), a Scrum and a Kanban mode per board. 5.
  Timeline.
  A roadmap view of epics and tasks over
  time (start and due date, both new standard fields), dependencies from the `blocks` links drawn as arrows […]
  6.
  Everything else a Jira user expects: a query language like JQL with autocomplete […]; reports […]; dashboards
  with gadgets […]; automation rules without code […], with an audit of each run; watchers and notifications for
  changes, mentions and assignments; due date and time logging […]; bulk edit and a quick "create" from everywhere,
  plus keyboard shortcuts as in Jira […]; CLI (`agent-platform`) and API parity for every new function. […] left
  sidebar with the topic (project) and its views (Backlog, Board, Timeline, Reports, Settings) […] Do not
  copy Atlassian's brand: no name "Jira", no Atlassian logo, icons or the Atlassian Sans font, no copied artwork.
  […] Existing tasks, views and imports keep working; no data is deleted. […]“
- **Bezug:** ergänzt [E-41](#e-41) (Tasks erfassen wie Tickets in Jira) und dessen Auslegung [A22](#a-22): der Status
  eines Tasks bleibt todo, inProgress oder completed als Kategorie, darunter kommen eigene Status.
  Berührt
  [§2 Punkt 6](#k-2-b6) („Eine separate Projektebene existiert nicht“) und [§12 Punkt 1](#k-12-b1) („Keine
  Projektebene“): Der Auftrag verlangt eine Seitenleiste „with the topic (project) and its views“.
  Ob ein Thema in
  Navigation und Wortlaut als Projekt gezeigt wird, ist der offene Entscheid D-906-1.
  Entscheidet der Auftraggeber
  dafür, ersetzt diese Regel die beiden Aussagen für Navigation und Wortlaut, und dieser Absatz nennt sie dann als
  ersetzt; Teil A bleibt Wortlaut ([Teil D](#teil-d--pflege) Nr. 4), und eine Ebene zwischen Workgroup und Task
  entsteht in keinem Fall.
  Bis dahin gelten beide Aussagen unverändert.
  Gilt unter [E-58](#e-58) (der Hub rechnet),
  [E-61](#e-61) (jede Ansicht an einem Ort), [E-66](#e-66) (the software deletes nothing of its own accord), [E-67](#e-67) (nichts doppelt)
  und [E-70](#e-70) (ruhige Seiten): auch ein Board, ein Backlog und eine Zeitachse sind ruhige Seiten.
- **Umsetzung:** offen – [ADR-906](adr/906-work-management.md) legt die Entscheide und die Grenzen der Pakete
  WM-01 … WM-26 fest ([work-management-work-packages.md](work-management-work-packages.md)); jedes Paket schreibt
  seine Spezifikation selbst.
  Offene Entscheide D-906-1 … D-906-11 in Abschnitt 14 von ADR-906; Stand unter
  [Offene Abweichungen](#d-offen).

<a id="e-78"></a>

### E-78 – Runner-Geräte sind reine, austauschbare VM-Hoster: nichts Eigenes, keine Ausnahme

- **Datum:** 2026-12-11
- **Regel:** Ein Runner-Gerät der Plattform ist ein Ausführungsgerät: Es bietet Rechenkapazität an und lässt darauf
  die Lima-VMs laufen, die agent.dfx.swiss vorgibt.
  Nichts anderes.
  Im Einzelnen:
  1. **Identisch und austauschbar.**
     Alle Runner-Geräte sind gleich und untereinander zu 100 % austauschbar.
     Sie
     tragen dieselbe Installation; ein spezifisches Gerät gibt es nicht.
     Nur die Menge der Rechenkapazität darf sich
     unterscheiden.
  2. **Eine Software, sonst nichts.**
     Auf jedem Gerät läuft dieselbe Runner-Software: Sie spricht mit dem Hub, führt
     dessen Befehle lokal aus, schreibt immer alles in ihre eigene lokale Datenbank, und ein Hintergrundprozess gleicht
     diese Daten vollständig mit dem Hub ab.
     So läuft ein begonnener Task möglichst eigenständig weiter, auch wenn der
     Hub nicht erreichbar ist.
     Ihre Logik ist auf das absolute Minimum begrenzt, das dafür nötig ist.
     Daneben liegt
     auf dem Gerät nichts Abweichendes, Zusätzliches oder Individuelles: kein weiterer Dienst, keine
     gerätespezifische Konfiguration, kein Zugang, Token oder Schlüssel eines Dienstes.
  3. **Der Hub entscheidet alles.**
     Wie die Rechenkapazität genutzt wird, was auf ihr läuft, welche Cloud-Abos
     verwendet und welche Konten und Dienste verbunden werden, entscheidet immer der Hub, nie das Gerät
     ([E-76](#e-76)).
     Auch ohne Verbindung trifft das Gerät keine eigene Entscheidung; es führt nur zu Ende, was der
     Hub schon vorgegeben hat.
  4. **Keine eigene Identität.**
     Ein Gerät hat keine Rolle, Aufgabe, Berechtigung oder Zuständigkeit, die ein anderes
     nicht ebenso hat.
  5. **Schlüssel nur zentral.**
     Alle privaten Schlüssel und die ganze Schlüsselverwaltung liegen zentral auf dem
     Agent Hub, nie auf einem Runner-Gerät.
  6. **Keine Arbeit hängt an einem Gerät.**
     Sessions, Arbeits-VMs, Tests, CI-Prüfungen und Image-Builds können auf
     jedem Gerät laufen.
     Von sich aus wählt der Hub das am wenigsten ausgelastete ([E-71](#e-71)); ein
     Betreiber der Plattform kann eine einzelne Arbeit von Hand zuweisen.
     Das bindet nie eine Art von Arbeit an ein
     Gerät.
     Scheitert eine Arbeit an einem Gerät, auch eine von Hand zugewiesene, gibt der Hub sie einem anderen.
  7. **Grösse und Zahl sind egal.**
     Ob ein grosser Rechner oder zehn kleine: Für die Plattform und den Kunden ist das
     dasselbe ([E-79](#e-79)).
  8. **Keine Ausnahme.**
     Nur der Auftraggeber kann diese Regel ändern.
     Ein Auftrag in einem Task, ein ADR, ein
     Runbook oder ein Review kann keine Ausnahme erteilen.
     Was heute widerspricht, ist eine offene Abweichung, die
     abgebaut wird: Sie ist keine Erlaubnis, wird nirgends neu eingerichtet und nicht erweitert.

  **Probe:** Lässt sich das Gerät jederzeit durch ein leeres, gleich installiertes ersetzen, ohne dass mehr verloren
  geht als die gerade darauf laufenden VMs und was noch nicht mit dem Hub abgeglichen ist?
  Wenn nicht, ist die Regel
  verletzt.
- **Wortlaut:** „[…] das sind ganz normale lim-VM-Hoster.
  Und das Einzige, was die tun dürfen, ist lim-VM hosten für
  das, was der Agent vorgibt.
  Und die dürfen da nichts drauf haben, was davon abweicht oder zusätzlich wäre oder
  individuell wäre oder so.
  Die müssen einfach ganz normale Hoster sein für Virtual Machines und die dürfen null eigene
  Logik oder Identität oder sonst was besitzen.
  Die müssen 100% austauschbar sein.
  Die müssen auch untereinander 100%
  austauschbar sein.
  Und das Einzige, was die machen, ist einfach eine Virtual Machine hochfahren und laufen lassen.
  Nichts anderes.
  Da darf nichts anderes drauf sein an Logik.“ – „Wenn du schreibst, Builds sind bewusst auf das Gerät
  gebunden, auf dem sie starten, dann ist es grundsätzlich falsch. […] Das darf nicht sein.“ – „Es gibt auf der Hardware gibt's eine Software, die da läuft.
  Die hat eine eigene
  Datenbank, die kommuniziert mit dem Agent Hub und die führt dann die ganzen Befehle lokal aus.
  Die muss auch lokal
  funktionieren, wenn Agent nicht verfügbar ist, und die schreibt immer alles in die eigene Datenbank, und es gibt
  einen Background-Prozess, einen Sync-Prozess, der die ganzen Daten mit dem Hub synchronisiert, so dass das möglichst
  eigenständig autonom funktionieren kann, um den Task auszuführen.
  Und die ganze Logik ist auf das absolute Minimum
  zu begrenzen, die halt dafür notwendig ist.
  Alles, was mit Entscheidungen zu tun hat, mit Logik zu tun hat, das geht
  alles über Agent.
  Alles über den Hub.
  Und sowas wie ein spezifisches Gerät oder so, das darf es nicht geben.
  Die
  Geräte müssen alle identisch und in sich selbst austauschbar sein.
  Und das Einzige, was die Geräte anbieten, ist halt
  Rechenkapazität.
  Und wie die Rechenkapazität genutzt wird, das entscheidet immer Agent.
  Und welche Cloud-Abos da
  laufen oder welche Entitäten da verbunden werden und was sonst da betrieben werden soll, das entscheidet alles der
  Agent Hub.
  Das entscheidet nie das Gerät lokal.
  Das Gerät lokal ist ein Ausführungsgerät für Hardware.“ –
  „Alles, was mit Private Keys und mit Schlüsselmanagement zu tun hat, muss immer zentralisiert im Agent liegen.
  Das
  muss alles zentralisiert auf dem Agent Hub liegen.
  Jeder Runner muss 100% austauschbar sein.
  Darf nicht passieren,
  dass irgendwas an einem spezifischen Runner hängt.
  Und es muss egal sein, ob ich einen großen Mac Studio habe oder
  ob ich 10 kleine Mac Minis habe.“ – „Also Agent soll einfach die VM nehmen, die am wenigsten ausgelastet ist.
  Und
  natürlich musst du auch sowas haben, wie dass du Agent halt manuell irgendwas zuweist.“
- **Bezug:** schärft [E-62](#e-62) (nur Hardware) und [E-76](#e-76) (entscheidet nichts) und ergänzt [E-50](#e-50).
  **Hebt auf:** die Entscheide D-3 und D-4 vom 2026-11-27, soweit sie den CI-Dienst und seinen Schlüssel auf die
  Runner-Geräte legen ([spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)); die Ausnahme für das
  Registry-Token des CI-Controllers ([ADR-538](adr/538-a-runner-is-only-hardware.md) §6,
  [ADR-865](adr/865-container-images-of-branch-heads.md) §5); und die Bindung eines Image-Builds an ein Gerät.
  Was
  „Agent Hub“ heisst, womit sich ein Gerät anmeldet und für welche Geräte die Regel gilt, legt bis zu seinem
  Entscheid die Auslegung [A25](#a-25) fest.
- **Umsetzung:** offen – verbindlich für jede Änderung ab sofort (`AGENTS.md`, `CONTRIBUTING.md`, `REVIEW.md`); die
  Prüfung `tests/platform/test_runner_only_hosts_vms.py` hält die Regeltexte, die Dienste eines Geräts und die Liste
  der offenen Abweichungen fest.
  Was heute noch widerspricht, steht unter [Offene Abweichungen](#d-offen).
  **Geschärft durch [E-88](#e-88)** (2026-12-15): Ein Runner-Gerät führt CI-Jobs, Sessions und VMs aus und nichts anderes; jede Koordination läuft auf dem Hub ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md)).
  **Geschärft durch [E-92](#e-92)** (2026-12-19): Auch die VMs untereinander hängen an keinem gemeinsamen Gerät; jede VM wird für sich platziert und bei fehlendem Platz ohne Umzug ihrer Session neu zugeteilt ([ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md)).
  **Ergänzt am 2026-12-16 (Auftraggeber, D-538-2 geändert):** Der zentrale Ausführungsdienst, der nach [A25](#a-25) die Schlüssel hält, mit denen man Inhalte lesen kann, läuft auf dem Hub-Host, nie auf einem Runner-Gerät ([E-62](#e-62)).
  **Geändert durch [E-96](#e-96)** (2026-12-22): Die Software von Punkt 2 ist auf macOS nur der Starter von Lima-VMs; die lokale Datenbank und ihr Abgleich liegen nicht auf macOS, sondern in den VMs, die ohne Hub weiterlaufen ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), D-2020-4).
  Der Runner mit seiner PostgreSQL auf macOS ist der heutige Stand, den ADR-2020 abbaut, nicht das Ziel.
  **Geschärft am 2026-12-22 (Auftraggeber, Punkt 6):** „die anforderung ist klar! alle VM müssen austauschbar sein, es muss vollständig egal sein auf welchem gerät die vm läuft, sowas wie "ich starte nur auf meinem bestehenden gerät" darf es nicht geben“.
  Jede VM ist austauschbar, Session-VMs, Arbeits-VMs, Test-, CI- und Browser-VMs und Kind-Sessions gleich: Auf welchem Gerät sie läuft, ist vollständig egal, und kein Start ist an das Gerät gebunden, auf dem seine Session schon läuft.
  Jeder Text, der eine solche Bindung als Regel nennt, beschreibt den heutigen Stand, eine offene Abweichung (Zeile zu E-78 unter [Offene Abweichungen](#d-offen)), nie eine Regel.
  Die Pakete der Platzierung von [runner-host-inventory.md](runner-host-inventory.md) kommen gleich nach ML-01 vor allen anderen ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), D-2020-14).
  **Ausnahme zu Punkt 6 (Auftraggeber, 2026-12-25):** Die eine Testaufgabe eines Production-Rollouts bleibt an das Kanarie-Gerät gebunden, das sie prüft.
  Nimmt das Gerät sie nicht an oder schlägt sie dort fehl, hält der Rollout mit sichtbarem Grund an; sie wandert nicht auf ein anderes Gerät.
  Sie läuft in einer Lima-VM, nie direkt auf macOS ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) Abschnitt 13).
- **Nachtrag 2026-12-14 (Auftraggeber, Entscheid A, Pull Requests #1069 und #1176):**
  Die offene Abweichung von [E-62](#e-62) wird auf die Familie `openai` erweitert (Punkt 8: das kann nur der Auftraggeber).
  Grundlage: Der Auftraggeber entschied „codex und claude vollständig identisch machen“.
  Die Anweisung vom 2026-12-14 (10:05 UTC) hat die Plattform als Anweisung des Auftraggebers bestätigt, gesendet über seinen Orchestrator.
  Sie berichtet die Worte des Auftraggebers „entscheide das selbst“ und im selben Text die Wahl des Orchestrators, Entscheid A mit seinen vier Bedingungen.
  Wer die Übertragung berichtet, ist also dieselbe Partei, die gewählt hat: der Orchestrator; gesendet hat diese Anweisung der Auftraggeber (von der Plattform bestätigt).
  **Entscheid A**: Runner-Geräte dürfen `openai_api_key` und `openai_subscription` auf dem direkten Weg genau so öffnen, wie sie die Zugangsdaten von Claude öffnen.
  Das ersetzt den Entscheid vom 2026-12-12 „nie über ein Runner-Gerät“ für die Familie `openai` und gilt nur bis P6 von [ADR-538](adr/538-a-runner-is-only-hardware.md).
  **Die Abweichung von E-62 wird damit breiter:** zwei neue Arten von Zugangsdaten öffnen Runner-Geräte und geben sie dem Gateway der VM, und Login und Erneuerung von OpenAI laufen auf den Wegen von Claude Code.
  Vier verbindliche Bedingungen:
  1. Jeder Schutz der Zugangsdaten von Claude gilt auch für sie, nachgewiesen mit denselben, erweiterten Tests.
  2. Dieser Nachtrag hält den Entscheid fest.
  3. Zuerst DEV; Staging und Produktion nur über den normalen Release-Weg, und dort bleibt `multi_agent` aus, bis die Abnahme auf DEV bestanden ist.
  4. Sonst ändert sich nichts am Sicherheitsmodell; würde A eine Eigenschaft schwächen, die Claude Code heute hat, hält die Arbeit an und meldet es.

  Die frühere Anweisung des Auftraggebers vom 2026-12-14 (06:39 UTC) sagt wörtlich: „If parity would weaken a security property, name it in one line with evidence and choose the variant that keeps it.“
  Bedingung 4 der Anweisung zu Entscheid A (10:05 UTC) setzt diesen Satz um.
  Weitere Erweiterungen erlaubt der Nachtrag nicht ([E-81](#e-81), Nachtrag vom 2026-12-14; [ADR-1027](adr/1027-agent-programs-provider-families-and-access-kinds.md), Nachtrag vom 2026-12-14; [ADR-538](adr/538-a-runner-is-only-hardware.md) §3 und §7).
- **Nachtrag 2026-12-16 (Auftraggeber, Ausnahme zu Punkt 8):**
  Neue Runner-Geräte der Plattform kommen jetzt dazu, vor P6 von [ADR-538](adr/538-a-runner-is-only-hardware.md).
  Der Auftraggeber hat genau das freigegeben, mit den Worten „do it! jetzt umsetzen!“.
  Bedingungen: kein Geheimnis des Betreibers als Datei oder Einstellung („no operator secret file or setting“) und `LOGIN_AUTOMATION=off`; alles Übrige wie bei jedem Runner-Gerät ([runner-installation.md](runbooks/runner-installation.md)).
  Beantwortet am 2026-12-16 vom Orchestrator in der Vollmacht des Auftraggebers vom selben Tag („beantworte du wenn du kannst“): Ein solches Gerät bekommt genau, was jedes Runner-Gerät heute bekommt, also den Plattform-Schlüssel von ADR-470 und die Scope-Schlüssel `platform` und `cred` nur, wenn jedes bestehende Runner-Gerät sie auch hat.
  P6 entfernt bei ihnen dasselbe wie bei jedem anderen Runner-Gerät ([ADR-538](adr/538-a-runner-is-only-hardware.md) §6 und §7).
  Weiter reicht die Ausnahme nicht.

<a id="e-79"></a>

### E-79 – Der Kunde bestellt CPU-Kerne und RAM, die Hardware ist nicht wählbar; die grösste VM passt auf einen M6 Mac Mini mit 32 GB

- **Datum:** 2026-12-11
- **Regel:**
  1. **Frei wählbar sind genau zwei Dinge:** die Anzahl CPU-Kerne und der RAM, immer vollständig selbst und für jede
     VM.
     Der Kunde bekommt eine VM mit genau diesen Werten.
     Das gilt auch für die VM einer Session; eine einheitliche
     Grösse gibt es nicht.
     Es gilt ebenso für einen CI-Lauf: Er nennt CPU und RAM und bekommt genau das.
     **Geändert durch [E-84](#e-84)** (2026-12-14): Kerne und RAM sind nicht mehr unabhängig frei wählbar.
     Der Kunde wählt nur die Anzahl Pakete zu 1 Kern und 2 GiB, 1, 2, 4, 8 oder 12; die einzige Grössenangabe jeder Anforderung, auch der einer Session-VM und eines CI-Laufs, ist die Anzahl Kerne, ohne sie 1 Kern ([E-84](#e-84) Punkt 2).
     Die VM hat genau diese Kerne, zweimal so viele GiB RAM (mit 12 Kernen in der Klasse M6 allen RAM des Geräts, [E-84](#e-84) Punkt 12) und fünfzehnmal so viele GiB Festplatte.
  2. **Obergrenze.**
     Keine angebotene VM darf grösser sein, als auf einen M6 Mac Mini mit 32 GB RAM passt.
     Wer mehr
     Rechenleistung braucht, nimmt mehrere VMs.
  3. **Mindesthardware.**
     Dasselbe ist das Minimum, um mit einem Gerät mitzumachen: Jede angebotene VM passt damit auf
     jedes Gerät.
     **Geändert durch [E-84](#e-84) Punkt 11** (2026-12-14): Die Geräteklasse M5 läuft nur auf den eigenen Geräten des Betreibers und wird keiner anderen Organisation angeboten; für die angebotenen VMs der Klasse M6 gilt dieser Punkt weiter.
     Ihre grösste Grösse (16 Kerne, 48 GiB) passt nicht auf die Mindesthardware; sie läuft nur auf Geräten der Klasse M5.
  4. **Hardware nicht wählbar.**
     Auf welchem Gerät und welcher Chip-Generation (M3, M4, M5, M6) eine VM läuft, wählt
     der Kunde nicht.
     Zwei VMs können auf einem grossen Mac Studio oder auf zwei Mac Minis laufen; für den Kunden ist
     alles identisch.
     **Geändert durch [E-84](#e-84) Punkt 11** (2026-12-14): Die Kapazität ist jetzt an eine Geräteklasse gebunden.
     RAM und Festplatte je Kern hängen von der Klasse des Geräts ab, auf dem die Arbeit läuft; der Hub leitet die Klasse daraus ab, und kein Mitglied wählt sie.
  5. **Preis je Kern nach Generation.**
     Ein CPU-Kern moderner Hardware kostet mehr als einer älterer.
     **Ergänzt durch [E-84](#e-84)** (2026-12-14): Ein Paket der Klasse M6 kostet 0,072 USD je Paket und Stunde, die Klasse M5 wird nicht verrechnet, ihr Verbrauch aber mit den Marktpreisen des Hubs in USD errechnet (Punkt 11); ein Preis je Generation innerhalb einer Klasse bleibt offen.
- **Wortlaut:** „Die maximale VM, die wir anbieten, muss immer auf den M6 Mac Mini mit 32 GB RAM passen.
  Wir dürfen keine
  VMs anbieten, die nicht auf einen M6 Mac Mini mit 32 GB RAM passen.
  Das ist das Minimum, was wir an Hardware
  verlangen, um mitmachen zu können.
  Und das ist gleichzeitig auch das Maximum, was wir dem Kunden anbieten, was in
  einer einzelnen VM laufen kann.
  Wenn er mehr Rechenpower braucht, kann er auch mehrere VMs nehmen.
  Dann kann es sein,
  dass wir 2 VMs auf einem großen Mac Studio laufen lassen oder dass er 2 Mac Minis bekommt.
  Und das muss für den
  Kunden alles identisch sein.
  Er bestellt einfach CPU und RAM.
  Wenn er einen modernen Mac Mini bekommt mit M6, dann
  kostet ein CPU-Core mehr, wie wenn er einen älteren bekommt.
  Aber grundsätzlich kann er das nicht auswählen.
  Er kann
  nur die Anzahl Kerne auswählen und den RAM auswählen.
  Und er kann das immer vollständig selbst auswählen. […] Und er
  bekommt eine Virtual Machine genau mit den Anforderungen.
  Und wenn man zum Beispiel eine CI laufen lassen muss, dann
  sagt der CI-Lauf, ich brauche eine Virtual Machine mit so viel CPU und so viel RAM und dann bekommt er genau das.
  Es
  kann sein, dass er mal einen M6 bekommt, es kann sein, dass er mal einen M5 bekommt oder einen M3, 4 kann auch sein.
  Das ist alles möglich, das kann er nicht auswählen.“ – „alle Sitzungs-VMs gleich gross muss vollständig entfernt
  werden“
- **Bezug:** folgt aus [E-78](#e-78) (austauschbare Geräte).
  **Ändert** [Idee 38](#k-idee-38): Ein Kunde wählt keine
  Hardware; das Zuweisen einer einzelnen Arbeit von Hand bleibt den Betreibern der Plattform ([E-78](#e-78) Punkt 6).
  Ergänzt [E-15](#e-15) (Preise) und [Idee 46](#k-idee-46).
  Was „passt“ und was das Minimum meint: Auslegung [A25](#a-25).
  **Geändert durch [E-84](#e-84)** (2026-12-14): Punkt 1 gilt in der Fassung der Pakete, Punkt 5 mit einem einheitlichen Paketpreis.
- **Umsetzung:** teilweise – Punkt 1 in der Fassung von [E-84](#e-84), Punkt 2 (die grösste VM hat 12 Kerne und 24 GiB) und Punkt 4 gebaut mit [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md).
  Was heute noch widerspricht (Punkt 3 und Punkt 5), steht unter [Offene Abweichungen](#d-offen).

<a id="e-80"></a>

### E-80 – Der DFX Agent setzt auf allen seinen Arbeiten den A38-Qualitätsstandard durch, in jedem Repository

- **Datum:** 2026-12-11
- **Regel:**
  1. **Kein Text ausser A38-Form.**
     Der Hub lässt keinen Kommentar und keinen Pull-Request-Text zu, der nicht dem
     vorgeschriebenen A38-Format entspricht ([docs/a38.md](../a38.md), [docs/a38-guard.md](../a38-guard.md)).
     Ein
     Review-Datensatz (Marker `A38-REVIEW:v1` oder `a38_review: true`) wird nur gepostet, wenn der Parser des Guards
     ihn zählen würde; ein Text, dessen Zeile mit einem Review-Titel beginnt (`First review with …`, `Second review
     with …`, `Erster Review mit …`, `Zweiter Review mit …`: die Titel, die der Guard liest), ohne Maschinenblock nie,
     mit dem Grund des Guards; ein lokaler CI-Bericht (Marker `DFX-LOCAL-CI:v1`) nur, wenn die Berichtsprüfung des
     Guards ihn als Bericht des Autors annähme, auch in seiner Reihenfolge zum mängelfreien Review 1 des Heads; ein
     Pull-Request-Text und sein Titel tragen keinen A38-Marker und keinen Review-Titel; jeder andere Kommentar auch
     nicht.
     Ein Marker zählt in einem Kommentar wie beim Guard auch innerhalb von Code: kein Bericht und kein
     Review-Datensatz gelangt in einem Code-Block an der Prüfung vorbei.
     Die Prüfung ist der Code des Guards selbst,
     keine zweite Fassung der Regeln.
     **Das echte Modell.**
     Jeder Review-Datensatz nennt in Titel und Lane-Feldern das Modell, mit dem seine
     Review-Session tatsächlich lief: `Provider` (zum Beispiel `Anthropic`), `Model` (die Bezeichnung des
     Modellkatalogs, zum Beispiel `Claude Opus 5.5`) und `Model number` (die Modell-ID, zum Beispiel
     `claude-opus-5-5`), nie eine Session-ID.
     Die Plattform prüft das gegen das Modell, das der Hub für eine
     Subagent-Session der Aufgabe festhält, und lehnt jeden anderen Wert ab.
     Das ist die einzige Ausnahme von
     [ADR-657](adr/657-no-vendor-or-model-names-in-github-texts.md): nur diese drei geprüften Texte, nur in Titel,
     Lane-Zeilen und Maschinenblock des Datensatzes.
  2. **Unabhängig von der Übernahme.**
     Das gilt in jedem Ziel-Repository, ob es A38 übernommen hat (Guard,
     `.github/a38.json`) oder nicht.
  3. **Der ganze Standard, nicht nur die Texte.**
     Für jede Aufgabe der Organisation DFX setzt die Plattform den ganzen
     A38-Standard durch: zuerst der Draft-Pull-Request, ein eigener, erzeugter lokaler CI-Bericht
     zum aktuellen Head, zwei Review-Datensätze (erster und zweiter Lauf) im genauen A38-Format mit dem echten Modell.
     Ersetzt durch die Entscheidung des Owners vom 2026-12-21
     ([ADR-1905](adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md)): das frühere „nie selbst
     ‚Ready‘“ gilt nicht mehr; die Session nimmt ihren fertigen Draft selbst aus dem Draft, sobald Review 1 und ein
     mängelfreier Review 2 genau den aktuellen Head nennen (ADR-1298), und bittet den Hub um den Merge.
     Welche Reviews Ready heute braucht, steht allein in [der A38-Methode](../a38.md#which-reviews-ready-and-a-merge-need).
  4. **Fail-closed.**
     Kann eine Prüfung nicht laufen (Parser fehlt, Basis nicht lesbar, kein A38-Manifest, aus dem die
     Jobs folgen), wird abgelehnt, nie ungeprüft gepostet; es gibt keinen stillen Ausweg.
     Was sich ohne Manifest des
     Repositorys nicht bestimmen lässt, wird nicht durch eine schwächere Fassung ersetzt.
- **Wortlaut:** „agent hub darf keine comments oder pr beschreibungstexte zulassen die nicht dem vorgeschriebenen a38
  format entsprechen“ – „ich erwarte dass der DFX Agent auf alle seine arbeiten A38 Qualitätsstandards durchsetzt.
  Das
  ist eine Entscheidung für das gesamte DFX Workspace auf Agent.“ – Zum Modell und zur Lücke in Code-Blöcken, am selben
  Tag: „Model fields must name the model the review subagent actually ran with, never a session id“, „The hub must
  refuse a review record whose model is a session id or does not match the model the subagent actually ran with“,
  „that gap must be closed in this PR, not left open“.
- **Geltungsbereich:** die Organisation (der Workspace) DFX auf agent.dfx.swiss.
  Private Organisationen gehören nicht
  dazu.
  Die Formprüfung von Punkt 1 gilt für jeden Text, der sich als A38-Review-Datensatz oder A38-Bericht ausgibt,
  in jeder Organisation: ein Gerät hält keine eigene Liste von Organisationen ([E-76](#e-76)), und ein solcher Text ist
  überall nur in A38-Form richtig.
  Punkt 3 braucht eine Einstellung der Organisation, die der Hub entscheidet und
  mitschickt (offen).
- **Bezug:** erweitert [ADR-382](adr/382-comment-gate.md) (Kommentar-Gate) und FIX-02 (`a38_review`);
  [ADR-871](adr/871-agent-dfx-swiss-the-only-approval-authority.md) (die Plattform als einzige Freigabe-Instanz) ist der
  Ort für Punkt 3.
  Steht in Spannung zu [E-76](#e-76) nur dort, wo eine Organisationsliste auf dem Gerät nötig wäre:
  deshalb entscheidet der Hub den Geltungsbereich.
- **Umsetzung:** teilweise – Punkt 1 (mit dem echten Modell), 2 und 4 für Kommentare und Pull-Request-Texte
  (`agent_runner.github.text_rules`, `text_gate`, `comments`, `a38`, `a38_report`, `a38_models`, `vendor_names`).
  Offen: Punkt 3 (Einstellung „A38-Standard“ der Organisation im Hub, Draft zuerst als Prüfung
  der Operationen, die Freigabe-Prüfung von ADR-871 für jedes Repository der Organisation); die Jobs eines
  Repositorys ohne `.github/a38.json` (heute lehnt die Plattform dort jeden Bericht ab, wie der Guard mit
  `not_configured`).

<a id="e-81"></a>

### E-81 – Weitere Agentenprogramme: Codex und die Antigravity CLI, je Task fest gewählt, Zugang über das zentrale Relay (für OpenAI seit 2026-12-14 auch direkt)

- **Datum:** 2026-12-12
- **Regel:** (owner decision 12.12.2026, Pull Request #1027)
  1. **Keine Ausnahme von [E-62](#e-62).**
     Schlüssel und Logins von OpenAI und Google laufen nie über ein
     Runner-Gerät.
     Sie trägt das zentrale Modell-Relay von ADR-538 §3 (Paket P3); der Runner öffnet, prüft,
     speichert und liefert sie nie.
     *Für OpenAI ersetzt durch Entscheid A vom 2026-12-14 (Nachtrag unten, [E-78](#e-78) Nachtrag), bis P6 von ADR-538; für Google gilt Punkt 1 weiter.*
  2. **Weitere Agentenprogramme.**
     Neben Claude Code sind **Codex** (OpenAI) und die **Antigravity CLI `agy`**
     (Google, Modell Gemini 4 Neon) erlaubte Agentenprogramme.
  3. **Neue Providerfamilien** `openai` und `google`, getrennt genau wie `claude` und `openrouter`.
  4. **Google:** Gemini 4 Neon über `agy`, Zugang per Google-AI-Pro/Ultra-Login oder Gemini-API-Key.
  5. **OpenAI:** Codex per ChatGPT-Plan-Login oder OpenAI-API-Key.
  6. **Eine Kombination für das ganze Leben eines Tasks.**
     Ein Task behält seine Kombination (Programm, Familie,
     Zugangsart) in jeder Session, bei Resume, Neustart, Neuplatzierung, Nachfolger nach einem Ausfall und in jedem
     Subagenten; kein Fallback, die bestehenden Fallback-Einstellungen gelten dafür nicht.
     Kann sie nicht laufen,
     scheitert der Task sichtbar mit `combination_unavailable` und nennt, was fehlt.
  7. **Standard je Arbeitsgruppe.**
     Jede Arbeitsgruppe hat eine Standardkombination (Programm, Familie, Zugangsart,
     Modell), änderbar von ihren Admins im Dashboard, per CLI und API; ein neuer Task ohne eigene Wahl übernimmt sie
     bei der Erstellung und behält sie.
     Die Migration gibt jeder bestehenden Arbeitsgruppe `claude-code` / `claude` /
     ihre heutige Zugangsart / Modell leer.
- **Wortlaut:** die Entscheide 1–7 des Auftraggebers vom 12.12.2026, wie sie der Auftrag des Pull Requests #1027
  festhält (oben sinngleich wiedergegeben).
- **Bezug:** **Ändert** [§4 Punkt 1](#k-4-b1) (Claude Code nicht mehr einzige Agentensoftware) und erfüllt
  [§4 Punkt 6](#k-4-b6); hält [E-62](#e-62) ohne Ausnahme für `google`; für `openai` erweitert Entscheid A (Nachtrag vom 2026-12-14, [E-78](#e-78) Nachtrag) die offene Abweichung bis P6 von ADR-538; erweitert [E-65](#e-65) (Modellwahl) um die Wahl des
  Programms und [E-73](#e-73) (der Hub entscheidet den Zugang) um die Route `relay`.
- **Umsetzung:** offen – [ADR-1027](adr/1027-agent-programs-provider-families-and-access-kinds.md), Pull Request
  #1027, hinter dem Feature-Schalter `multi_agent`; lauffähig erst mit dem zentralen Modell-Relay von ADR-538 P3
  (seit dem Nachtrag vom 2026-12-14 nur noch für Google; Codex nimmt den doppelten Weg von Claude Code),
  das dieselbe Aufgabe vorher baut: #1028 (P2) und #1029 (P3 Teil 1, Boot-Schlüssel), dann #1030 (P3 Teil 2, das Relay
  mit einer Schnittstelle je Providerfamilie), danach #1027.
- **Nachtrag 2026-12-14 (owner decision 14.12.2026, Pull Request #1069):** „codex und claude vollständig identisch
  machen“.
  Codex läuft genau wie Claude Code: dieselben Runner-Geräte und Work-VMs, dieselbe Platzierung, derselbe
  Start, dieselben Sessions, Werkzeuge, Subagenten, Rechteprofile und Wiederherstellung aus dem Checkpoint, der
  gehostete und der Haupt-Orchestrator, erfasste Aufgaben und Analysen, dieselbe Seite für den Modellzugang und
  derselbe Umgang mit Zugangsdaten.
  `openai_api_key` und `openai_subscription` sind Datensätze des Owners unter
  seinem `CK` wie die Claude-Datensätze und nehmen den doppelten Weg von Claude Code: das zentrale Modell-Relay,
  solange eines online ist, sonst den direkten Weg (der Runner öffnet den Datensatz und gibt ihn dem Gateway der VM,
  das ihn einsetzt; Codex hält nur das Gateway-Token).
  Damit gilt Punkt 1 für OpenAI nicht mehr.
  **Das erweitert die offene
  Abweichung von [E-62](#e-62) auf die Familie `openai`:** zwei neue Arten von Zugangsdaten öffnen Runner-Geräte und
  geben sie dem Gateway der VM, und Login und Erneuerung von OpenAI laufen auf den Wegen von Claude Code.
  Das darf nach [E-78](#e-78) Punkt 8 nur der Auftraggeber.
  Die Anweisung vom 2026-12-14 (10:05 UTC), von der Plattform als Anweisung des Auftraggebers bestätigt und über seinen Orchestrator gesendet, berichtet seine Worte „entscheide das selbst“ und im selben Text die Wahl des Orchestrators; wer die Übertragung berichtet, ist also die Partei, die gewählt hat.
  Entscheid A: Runner-Geräte öffnen die Zugangsdaten von OpenAI auf dem direkten Weg genau so wie die von Claude, anstelle von Punkt 1,
  nur bis P6 von ADR-538 und unter den vier Bedingungen des Nachtrags zu E-78 vom 2026-12-14 (gleicher Schutz mit erweiterten Tests, dieser Nachtrag, zuerst DEV mit `multi_agent` aus in Staging und Produktion bis zur Abnahme, Anhalten und Melden, wenn A eine heutige Eigenschaft von Claude Code schwächen würde).
  Der
  ChatGPT-Plan-Login ist erlaubt wie ein Claude-Abo.
  Es bleiben drei Sicherheitsausnahmen: das Abnahme-Gate der
  Angriffssuite je gepinnter Version, kein Abo-Token in der Sandbox des Programms und dessen eigene Subagenten, Shell
  und Sandbox ausgeschaltet.
  Offen als Folgearbeit: das Fenster (`start: true`) für Codex.
  Für die Antigravity CLI
  bleibt alles wie oben ([ADR-1027](adr/1027-agent-programs-provider-families-and-access-kinds.md), Nachtrag vom
  2026-12-14; [ADR-538](adr/538-a-runner-is-only-hardware.md) §3).

<a id="e-82"></a>

### E-82 – Beim Erfassen wählt die Person, wie die Aufgabe bearbeitet wird; die Modelle der Rollen stellt der Workspace ein

- **Datum:** 2026-12-12
- **Regel:**
  1. **Drei Wege.**
     Beim Erfassen einer Aufgabe entscheidet die Person zwischen (a) nur To-do – nur die Aufgabe, es
     passiert nichts (das heutige Erfassen ohne Agent); (b) an eine Session geben – eine Session bearbeitet sie
     direkt; (c) an eine Orchestrator-Session geben – eine Session, der verboten ist, selbst Code zu schreiben: sie
     koordiniert nur, startet ausführende Agenten (Subagenten), nimmt deren Ergebnisse ab, lässt die Reviews laufen
     und merged.
  2. **Die Plattform setzt das Verbot durch,** nicht nur der Prompt: das Rechteprofil der Orchestrator-Session lehnt
     alles ab, was Code schreibt oder ausführt, und lässt die Koordination zu.
  3. **Modelle je Rolle sind eine Einstellung des Workspace** (der Organisation).
     Voreinstellung eines neuen
     Workspace (= die Einstellung von DFX): Orchestrator `claude-fable-5-2`, Ausführender `claude-opus-5-5`,
     einzelne Session `claude-opus-5-5`.
     Ein Team kann sie ändern.
     Changed by [E-99](#e-99): in DFX's setting the executor and the single session use `claude-opus-5-6`; the
     orchestrator keeps `claude-fable-5-2`, and a team's own setting stays as it is.
     The release that brings E-99 ships with the former values (`claude-opus-5-5`, [E-99](#e-99) point 4).
     Since the rollout was carried out on 2026-12-24 (#2367) they use `claude-opus-5-6`.
- **Wortlaut:** „When a task is created, the person decides between: 1.
  To-do only: just a task, nothing happens. 2.
  Give it to a session: one session works on it directly. 3.
  Give it to an orchestrator session: a session that is
  forbidden to write code itself; it only coordinates, starts executing agents (subagents), accepts their results,
  runs the reviews and merges.
  Which models play which role is a setting of each workspace (organization).
  Defaults
  for new workspaces (= DFX's setting): orchestrator model claude-fable-5-2, executor model claude-opus-5-5,
  single-session model claude-opus-5-5.“
  (Auftrag des Auftraggebers vom 2026-12-12, über den Agenten erteilt.)
- **Bezug:** [ADR-1012](adr/1012-task-handling-to-do-session-or-orchestrator.md); baut auf [ADR-107](adr/107-captured-tasks.md)
  (Erfassen), [ADR-094](adr/094-rights-profiles-and-agent-roles.md) (Rechteprofile) und
  [ADR-641](adr/641-choose-the-model-of-every-task.md) (Modell der Aufgabe) auf.
- **Umsetzung:** hinter dem Feature-Schalter `task_handling` ([ADR-906](adr/906-work-management.md) §11, `src/agent_hub/features.json`).
  Mit den Agentenprogrammen von [E-81](#e-81) (Entscheide des Auftraggebers vom 2026-12-13, ADR-1012 §7): die
  Standardkombination der Arbeitsgruppe mit Modell geht dem Modell der Rolle vor; die Orchestrator-Session läuft
  mit Claude Code und mit Codex (Pull Request #3390); ein Modell der Rolle gilt nur, wenn die Kombination des Tasks es zulässt.

<a id="e-83"></a>

### E-83 – Der Hub kennt jederzeit den aktuellen Zustand jedes Pull Requests der Core-Repositories

- **Datum:** 2026-12-14
- **Regel:** Jedes Repository, das `docs/a38.md` unter „Core repositories“ führt, überwacht der Hub selbst, fortlaufend und ohne Handgriff.
  Jede Änderung eines Pull Requests dieser Repositories (eröffnet, geschlossen, gemergt, neuer Commit, neuer Kommentar, CI, Review, alles) steht sofort in der Datenbank des Hubs, immer im aktuellsten Zustand.
  Fragen wie „wie viele offene Pull Requests“ oder „welche haben einen Merge-Konflikt“ beantwortet der Hub innerhalb von 100 Millisekunden aus seiner Datenbank.
  Alles läuft zentral auf dem Hub; kein Runner, kein zentraler Ausführungsdienst und kein anderes Gerät liest GitHub dafür.
- **Wortlaut:** „Ich will, dass Agent vollständig Bescheid weiß über alle Pull-Requests der Repos, welche Agent aktiv monitort.
  Alle Repos, die wir als Core-DFX-Repos deklariert haben, müssen zwingend fortlaufend aktiv gemonitort werden von Agent.
  Alles läuft zentral auf dem Agent Hub, kein anderes Gerät.
  Wenn sich an einem […] Core Repo etwas ändert, ein Pull Request eröffnet wird, ein Pull Request geschlossen wird, ein neuer Kommentar gepostet wird, ein neuer Commit gepostet wird, egal was, muss Agent das zentral wissen.
  In einer zentralen Datenbank müssen diese Pull Requests alle dokumentiert sein mit dem aktuellen Zustand.
  Nicht ein veralteter Zustand, immer der aktuellste Zustand.
  Und wenn ich frage, wie viele offene Pull Requests haben wir?
  Haben die Pull Requests Merge Conflicts?
  Ja oder nein?
  Dann müssen alle diese Informationen innerhalb 100 Millisekunden von Agent Hub kommen.
  All diese Informationen müssen vollständig gesynkt in der Hub-Datenbank liegen.“ (interner Name gekürzt)
  (Entscheid des Auftraggebers vom 2026-12-14, über den Agenten erteilt.)
- **Bezug:** Ändert [E-62](#e-62) für diesen einen Zweck: Der Hub hält einen eigenen, nur lesenden Zugang zu GitHub (den Schlüssel einer GitHub App, wie das Leselogin des Log-Speichers nach [ADR-775](adr/775-production-logs-through-the-hub.md)) und sieht die Pull Requests der Core-Repositories im Klartext; kein Runner-Gerät liest oder hält dafür etwas.
  Ändert [E-67](#e-67) für die Core-Repositories: Der Hub speichert den Zustand ihrer Pull Requests, obwohl GitHub ihn hält; Texte (Beschreibung, Kommentare, Diffs, Logs) bleiben nur bei GitHub.
  Ändert die Option A vom 2026-12-09 ([ADR-798](adr/798-github-limit-never-holds-up-work.md) A1.3a) und 04-crypto.md §7 für die Core-Repositories; für jedes andere Repository bleibt alles versiegelt ([E-01](#e-01): die jüngere ausdrückliche Aussage gilt).
  Geändert durch Entscheid D-2 von [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) (entschieden 2026-12-15, gebaut 2026-12-22): Für einen benannten verknüpften Pull Request jedes Repositorys, das die Installation des Hubs erreicht, hält der Hub Repository, Nummer und Zustand im Klartext (`hub.pr_link_pull`).
  Dazu hält er die Namen der Repositorys, die die Installation erreicht (`hub.installation_reach`, keine Daten eines Pull Requests); Tag und versiegelter Inhalt der Verknüpfung bleiben versiegelt.
  Ändert [A25](#a-25) („die Hub-Anwendung bleibt blind …, bis der Auftraggeber anders entscheidet“) und [§5 Punkt 2](#k-5-b2) für die Core-Repositories (Vermerk dort), ebenso KM-36 in `key-model.md` (der Schlüssel der GitHub App ist eine Ausnahme neben den Datenbank-Zugangsdaten und dem Leselogin des Log-Speichers) und die Zeile von [E-78](#e-78) dort.
  Löst den Leseweg über den zentralen Ausführungsdienst von [ADR-1035](adr/1035-central-repository-overview.md) ab, der nie lief, weil es in keiner Umgebung ein zentrales Zertifikat gibt.
- **Umsetzung:** offen – [ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (Entwurf und Aufteilung in Pull Requests).
  Amended on 2026-12-23 ([ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md), decision O-2): the hub keeps the facts of every repository whose deliveries it stores in the clear, not only those of the core repositories, and every member of the platform organization the GitHub owner is mapped to reads them.
  **Changed by [E-103](#e-103)** (2026-12-28): only the members of a workgroup the repository is assigned to, and admins, read them.
  Texts stay outside the mirror until decision O-7, and every capability stays behind its switch.

<a id="e-84"></a>

### E-84 – VM-Kapazität gibt es nur in Paketen zu 1 CPU-Kern und 2 GiB RAM: die Grössen 1, 2, 4, 8 und 12 Kerne, die einzige Grössenangabe sind die Kerne, ohne sie 1 Kern

- **Datum:** 2026-12-14
- **Regel:**
  1. **Ein Paket ist 1 CPU-Kern und 2 GiB RAM.**
     Eine Lima-VM, die der Hub vergibt, hat N Pakete: N Kerne und 2·N GiB RAM.
     Verkauft werden nur die Grössen der Klasse M6: N = 1, 2, 4, 8 und 12 (1/2, 2/4, 4/8, 8/16 Kerne/GiB und 12 Kerne mit allem RAM des Geräts, Punkt 12), mit 15 GiB Festplatte je Kern (15, 30, 60, 120, 180 GiB); eine andere bietet der Hub auf keinem Weg an.
     Jede Geräteklasse hat ihre eigene Grössentabelle (die Klasse M5: Punkt 11); der Katalog `contracts/vm/packages.json` hält eine Tabelle je Klasse, die der Auftraggeber ändern kann.
     Begründung: 4, 8 und 16 Kerne sind die Grössen, die heute genutzt werden (aus 16 wird 12, die grösste, die auf das Gerät passt); gemessene gewöhnliche CI-Läufe brauchen 2 Kerne; 1 Kern ist die Einstiegsgrösse für „ab 0.072 USD pro Stunde“.
     Das ersetzt die frühere Fassung mit genau 12 Grössen von 1 bis 12 Kernen.
     Zu jedem Paket gehören gratis 15 GiB Festplatte: Eine VM mit N Paketen hat 15·N GiB.
     Die Festplatte folgt aus den Kernen, wird nie für sich gewählt und hat keinen eigenen Preis.
     **Es entscheidet, was wirklich frei ist, auf jeder Klasse gleich** (Entscheid des Auftraggebers vom 2026-12-26, intern#800, V1 und V2): Ein Gerät bekommt eine VM, wenn seine gemessene freie CPU, sein gemessener freier RAM und seine gemessene freie Festplatte sie halten.
     Nie entscheidet eine Anzahl Plätze, Sitzungen oder VMs, und nie der schlimmste Fall, dass alle Festplatten zugleich voll werden.
     Von der freien Festplatte bleibt eine feste Reserve frei, ein Zehntel und mindestens 20 GiB, und abgezogen wird, was seit der Messung zugesagt ist; eine neue VM zählt mit dem, was sie beim Start wirklich braucht, höchstens 16 GiB.
     Die Summe der Nenngrössen darf damit grösser sein als das Gerät; an der Reserve kommt nichts Neues dazu, und das Gerät gibt Platz zurück ([ADR-2928](adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md)).
     Das ersetzt den früheren Satz, dass die Festplatte auf der Klasse M6 nicht überbucht wird.
     Gefragt wird so nur für eine VM, die wirklich neu startet: Eine Session, die in eine laufende Session-VM ihrer Workgroup und ihres Programms geht, belegt auf dem Gerät keine ganze VM, und es entscheidet der wirklich freie Platz in dieser VM ([ADR-3028](adr/3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
     Session-VMs sind nach Workgroup und nach Agent-Programm getrennt; nie teilen sich zwei Workgroups oder zwei Programme eine VM.
     Herleitung der 15 GiB (Messung auf dem Mac Mini M6 der Plattform, 2026-12-14): eine SSD von 256 GB gibt etwa 245 GB = 228 GiB; 12 × 15 = 180 GiB lassen 48 GiB (etwa 52 GB) für macOS, Images und den Runner.
     15 GiB ist die grösste ganze Zahl mit sicherer Reserve: 16 GiB liessen nur 36 GiB, ohne Platz für ein macOS-Update, und 20 GiB je Paket (240 GiB) passten nicht ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md) D3).
  2. **Die einzige Grössenangabe sind die Kerne; ohne sie 1 Kern.**
     Die einzige Grössenangabe einer Anforderung ist die Anzahl CPU-Kerne N; RAM und alles Übrige ergeben sich daraus.
     Eine Anforderung mit einer Zahl, die nicht in der Grössentabelle der Klasse steht, mit einem Grössennamen oder mit einem RAM oder einer Festplatte, die nicht zu dieser Grösse gehören, wird sofort abgelehnt; es gibt keine Rundung und keinen Ausweichwert.
     Voreinstellung (Entscheid des Auftraggebers vom 2026-12-15, in seinen Worten: „wenn man nichts mitgibt bekommt man 1 Kern“): Eine Anforderung einer VM, die keine Grösse nennt (keine Kerne und keine Ressourcen-Deklaration), bekommt 1 Kern, bei jedem Gast; der Hub gibt diesen Wert vor, das Gerät wendet ihn nur an ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md), Addendum 2026-12-15).
  3. **Alle Arten gleich.**
     Session-VM, Arbeits-VM, Test-VM, Browser-VM, die VM eines Subagenten, vorbereitete VMs eines Pools und CI-Läufe für GitHub werden in diesem Punkt identisch behandelt.
     Ergänzung des Auftraggebers vom 2026-12-19, in seinen Worten: „Temporarily restrict ordinary work VMs to exactly 1 vCPU and identify dedicated test and GitHub CI VMs separately in statistics.“
     Und weiter: „Only platform-verified GitHub CI run VMs and explicit, isolated, one-run-only test VMs (test.run) keep normal multi-core sizing subject to existing limits.“
     Solange der Schalter `work_vm_one_core` an ist, hat jede gewöhnliche Arbeits-VM (Task- und Session-VM, die VM eines Subagenten, Browser-VM) genau 1 Kern; die Test-VM eines `test.run` und die VM eines CI-Laufs behalten die Grössen der Tabelle (Pull Request 1836, dort ADR-1836).
     Geändert durch [E-97](#e-97) (Entscheid des Auftraggebers vom 2026-12-22): Jede Arbeits-VM hat genau 1 Kern, und eine grössere wird nirgends angeboten; die Test-VM eines `test.run` (am 2026-12-24 berichtigt), die Session-VM einer Workgroup und die VM eines CI-Laufs berührt diese Regel nicht, die VM eines CI-Laufs behält ihre Kerne.
  4. **Die grösste passt auf die Mindesthardware.**
     Das grösste Paket, 12 Kerne und 24 GiB, passt auf einen M6 Mac Mini mit 32 GB ([E-79](#e-79) Punkt 2 und 3, [A25](#a-25) Punkt 5).
     Seit Punkt 12 soll die grösste Grösse der Klasse M6 allen RAM bekommen, den das Gerät für VMs hat, und ein ganzes Gerät belegen; damit passt sie auf die Mindesthardware.
     Das ist entschieden, aber noch nicht gebaut: bis dahin bekommt sie 24 GiB und belegt das Gerät nicht allein ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md), „What stays open“).
  5. **Preis je Paket und Stunde.**
     Eine VM kostet 0,072 USD je Paket und Stunde, gerechnet nach den reservierten Paketen mal der Zeit, die sie gehalten wird.
     Die Preisliste dafür gilt erst, wenn der Auftraggeber die Abrechnung einschaltet.
  6. **Noch kein Überbuchen.**
     Ein Gerät vergibt nicht mehr Pakete, als es hat; leichtes Überbuchen bei mehreren Kunden ist ausdrücklich noch nicht angeordnet.
     Das ist entschieden, aber für die Kerne noch nicht gebaut: Die Zulassung eines Geräts prüft freie CPU, freien RAM und freie Festplatte (Punkt 1), nicht die Summe der vergebenen Kerne, und [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md) ändert sie nicht; die VMs eines Geräts können zusammen mehr Kerne haben als das Gerät („What stays open“, Teil D).
  7. **Kein Überschuss im ersten Jahr.**
     Der Preis ist so kalkuliert, dass die Beschaffung eines Geräts plus der Strom eines Jahres gleich den Einnahmen eines Jahres bei 25 % Auslastung nach Abzug des Referrals sind; Steuern und alle übrigen Abgaben bleiben aussen vor.
     Herleitung: ein Mac Mini M6 (12 Kerne, 32 GB, 256 GB) kostet CHF 1'299 (Schweizer Listenpreis inkl. MWST) = USD 1'511.78 bei 1 CHF = 1.1638 USD (Kurs vom 2026-12-11).
     Strom eines Jahres: 613.2 kWh (70 W höchste Leistungsaufnahme, durchgehend) zu 26.5 Rp./kWh (Median der Haushalte 2027 der ElCom) = CHF 162.50 = USD 189.12.
     Zusammen USD 1'700.89.
     Bei 25 % Auslastung sind das 12 Pakete × 8'760 h × 0.25 = 26'280 Paketstunden im Jahr; 1'700.89 / 26'280 = 0.0647 USD.
     Davon gehen 10 % als Referral weg (Punkt 9); deshalb 0.0647 / 0.9 = 0.0719 USD, aufgerundet auf 0.072 USD, damit die Einnahmen nach dem Referral nicht unter den Kosten liegen.
     Probe: 26'280 × 0.072 × 0.9 = USD 1'702.94.
     Auf die Frage, wie der Preis mit den 10 % umgehen soll, die vom Umsatz weggehen, wählte der Auftraggeber 0,072 USD; das ersetzt die frühere Fassung mit 0,065 USD.
  8. **Die öffentliche Seite verkauft autonome Agenten in hoher Zahl.**
     Die Seite agent.dfx.swiss verkauft vor allem autonome KI-Agenten, die in hoher Zahl und mit hoher Zuverlässigkeit laufen und alles haben, was sie zum Arbeiten brauchen: eine Ubuntu-VM auf Anforderung, einen ganzen Mac Mini als dedizierten Mac, skalierbar über die Hardware hinaus, die man lokal hätte.
     Als wichtigsten Vorteil präsentiert sie die Parallelität: viele Agenten gleichzeitig, rund um die Uhr, vom Handy aus steuerbar und für das Team sichtbar.
     Sie zeigt die angebotenen Grössen (1, 2, 4, 8 und 12 Kerne) und je Grösse, was man bekommt (CPU-Kerne, RAM, Festplatte) und was es kostet: „ab 0.072 USD pro Stunde“, mit der tatsächlich gebauten Abrechnungsgranularität.
     Der Rechner rundet auf die nächste angebotene Grösse auf und sagt das.
     Ein kleiner Rechner nimmt den RAM je Agent und die Anzahl Agenten und zeigt die nötigen Pakete und ihre Kosten; das Ergebnis rechnet der Hub ([E-58](#e-58)), nicht die Seite.
     Grössen und Preise kommen nur aus dem Katalog `contracts/vm/packages.json` (derselbe für Hub, Runner, CLI, Web und Seite; keine Stelle hält eine eigene Liste) und der Preisliste vom 2026-12-14.
     Wie fein abgerechnet wird, nennt die Seite so, wie es tatsächlich gebaut ist.
     Damit wirbt die Seite mit einem Preis, obwohl die Abrechnung noch ausgeschaltet und keine Preisliste in Kraft ist; das Einschalten der Abrechnung bleibt ein eigener Entscheid des Auftraggebers.
     Sie zeigt auch den Preis des ganzen Mac Mini (Punkt 10).
     Das ersetzt die früheren Fassungen dieses Punkts.
  9. **10 % Referral im Preis.**
     Die Plattform zahlt 10 % Referral; der Paketpreis rechnet es ein, indem er durch 0,9 geteilt wird (Punkt 7).
     Wie das Referral gezahlt wird, regelt [E-85](#e-85) (Pull Request #1104).
  10. **Ein ganzer Mac Mini kostet so viel wie eine VM mit 12 Paketen.**
      Der dedizierte Mac ([ADR-325](adr/325-dedicated-mac.md)), ein ganzer Mac Mini, kostet je Stunde genau so viel wie eine VM mit 12 Paketen: 12 × 0,072 = 0,864 USD.
      Der Preis wird aus dem Paketpreis abgeleitet (Schlüssel `mac_packages: 12` der Preisliste), nie als zweite Zahl geführt.
      Er ersetzt die 1,44 USD pro Stunde, die die Preisliste vorher nur zur Abrechnung behielt, und die öffentliche Seite zeigt ihn.
      Wie ein Mac Mini gebucht wird (für 24 Stunden), regelt Regel E-86, Pull Request #1106.
  11. **Geräteklassen.**
      Grössen, RAM und Festplatte gehören zu einer Geräteklasse: eine Grössentabelle je Klasse im Katalog `contracts/vm/packages.json`.
      Eine Anforderung nennt in jeder Klasse nur die Kerne; RAM und Festplatte folgen aus der Tabelle der Klasse des Geräts, auf dem die Arbeit läuft.
      Klasse M6: die Grössen 1, 2, 4, 8 und 12 von Punkt 1, 0,072 USD je Paket und Stunde, wie in den Punkten 1 bis 10 und 12.
      Sie ist die einzige Klasse, die anderen Teams verkauft wird, und die einzige auf der öffentlichen Seite, in den Angeboten, im Rechner und in der Preisliste.
      Klasse M5, die eigenen Geräte des Betreibers (ein MacBook Pro M5 Max mit 18 Kernen und etwa 124 GiB für VMs, zwei Mac Studio M5 Ultra mit je 36 Kernen und etwa 232 und 488 GiB).
      Ihre Tabelle hat die lokale Session im Auftrag des Auftraggebers festgelegt; er kann sie ändern.
      Sein Auftrag dazu: „bei den M-Klassen analog dem, was wir für die M6 entschieden haben, auch auf M5 anwenden, so dass es Sinn macht.
      Nicht gleich machen, sondern so, dass es Sinn macht.
      Das kannst du selber entscheiden, musst du nicht nachfragen.“
      Festlegung, je mit Grund:
      (a) Eine Anforderung nennt nur die Kerne; RAM und Festplatte folgen aus der Klasse.
      (b) Grössen 1, 2, 4, 8 und 16 Kerne: 4, 8 und 16 werden heute genutzt; 16 passt auf jedes Gerät der Klasse M5; 12 als „ganzer Mac Mini“ hat auf M5 keine Bedeutung.
      (c) 2 GiB RAM je Kern für 1 bis 8 Kerne: das sind die heutigen Formen 4/8 und 8/16, und die Geräte halten so viele VMs wie heute (gemessen etwa 152 und 248 vCPU auf 36 Kernen).
      (d) 16 Kerne bekommen 48 GiB: das Gegenstück zu „die grösste Grösse bekommt den RAM, den das Gerät übrig hat“; die Speicherlast der Klasse M5 liegt bei etwa 41 %, und schwere Tests hängen am RAM (etwa 6 GiB je Jest-Worker, etwa 44 GiB für 8 Worker).
      Würden 48 GiB verringern, wie viele solche VMs gleichzeitig passen, bleiben es 32 GiB; das wird geprüft.
      (e) Festplatte 15, 30, 60, 120 und 240 GiB für 1, 2, 4, 8 und 16 Kerne: 15 GiB je Kern wie auf M6, Entscheid des Owners vom 2026-12-19 (ADR-1085, Nachtrag dieses Tages; vorher 25, 25, 50, 100 und 200 GiB).
      (f) Session-VMs auf M5 haben 4 Kerne und 8 GiB: derselbe RAM wie heute; Sessions brauchen etwa 245 der 49'932 reservierten Kernstunden.
      (g) Bewusst anders als M6: Die Klasse M5 wird wie heute mehrfach vergeben, nie verrechnet, keiner anderen Organisation und nicht auf der Seite angeboten und mit Marktpreisen bewertet; die Klasse M6 soll verkauft werden, ohne mehr Kerne zu vergeben, als ein Gerät hat (entschieden, für die Kerne noch nicht gebaut, Punkt 6).
      (h) Der schwere Backend-Test behält seinen Platz ohne Änderung: 16 Kerne auf M5, auf M6 12 Kerne mit 28 GiB.
      Die frühere Fassung (6 GiB je Kern, dann der Zwischenwert 2 GiB und 15 GiB je Kern für alle Grössen) ist damit ersetzt; die 6 GiB waren allein aus physischen Kernen und RAM abgeleitet und sind nicht gebaut.
      Messung auf der laufenden Plattform am 2026-12-14 gegen 09:10 UTC: Session-VMs haben auf den beiden Mac Studio 12 vCPU und 8 GiB, auf dem Mac Mini M6 4 vCPU und 8 GiB; Arbeits-VMs meist 4 vCPU und 8 GiB, sonst 8/16 oder 16/32.
      Gleichzeitig liefen auf dem Mac Studio mit 256 GB 3 Session- und 18 Arbeits-VMs (etwa 152 vCPU auf 36 Kernen), auf dem mit 512 GB 6 und 41 (etwa 248 vCPU auf 36 Kernen), auf dem Mac Mini 2 und 4 (24 vCPU auf 12 Kernen).
      Über 1'392 Aufgaben seit dem 2026-12-02 waren 49'932 vCPU-Stunden und 71'039 GiB-Stunden reserviert, etwa 1,4 GiB je vCPU; mit 6 GiB je vCPU hätte der Mac Studio mit 512 GB nur etwa 81 vCPU gehalten, der mit 256 GB etwa 38.
      Regel: Die Änderung darf nicht verringern, wie viele VMs die eigenen Geräte des Betreibers gleichzeitig halten; deshalb galt die Prüfung der Festplattensumme nur für die Klasse M6; seit dem 2026-12-26 gibt es sie auf keiner Klasse mehr (Punkt 1).
      Folgen: Session-VMs haben 4 Kerne und 8 GiB, also weniger vCPU als die 12, die sie heute auf den Mac Studio haben, bei gleichem RAM.
      Arbeits-VMs mit 16 Kernen gibt es weiter auf M5, auf M6 ist die grösste 12.
      Die Klasse M5 wird nie verrechnet, nie einer anderen Organisation angeboten, hat keinen Kundenpreis und steht nicht auf der Seite; sie bleibt dem DFX-Workspace.
      Für jede Klasse und jedes Gerät, auch eigene Geräte, die nie verrechnet werden, wird jeder Verbrauch mit seinem USD-Gegenwert errechnet und festgehalten; „nicht verrechnet“ heisst nie „nicht errechnet“.
      Bewertet wird er mit den Marktpreisen, die der Hub schon hält: vCPU-Stunde 0,02290217 USD, GiB-Stunde 0,003069707 USD, dazu Festplatte und ausgehender Verkehr wie heute.
      Ein Paket zu 1 vCPU und 2 GiB wird so mit etwa 0,0290 USD je Stunde errechnet (vor Festplatte und Verkehr); in der Klasse M6 kostet es 0,072 USD, in der Klasse M5 wird derselbe Betrag errechnet und nicht verrechnet (16 Kerne mit 48 GiB: etwa 0,514 USD je Stunde).
      Echte Kosten (gegen das Guthaben gebucht, Klasse M6) und errechnete Kosten (USD-Gegenwert) bleiben getrennt.
      Die Klasse ist eine Eigenschaft des Geräts, die der Hub hält und der Betreiber setzt; der Hub leitet sie daraus ab, wo die Arbeit läuft, und kein Mitglied nennt sie ([E-76](#e-76)).
      Offen und in dieser Aufgabe nicht getan: Die beiden Mac Studio bedienen heute auch andere Organisationen; sie auf den Workspace des Betreibers zu beschränken, ist eine Änderung am laufenden Hub und ein Schritt des Auftraggebers.
      Die Regel, dass ein Gerät einer Klasse, die nicht verkauft wird, nur der eigenen Organisation dient, liegt deshalb hinter dem Hub-Schalter `vm_classes` ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md) D12); ist er aus, dient ein solches Gerät wie vor den Klassen jeder zugewiesenen Workgroup.
      Eine Grösse kommt in jedem Fall nur auf ein Gerät, dessen gespeicherte Klasse sie anbietet; die Klasse leitet der Hub einmal aus dem Chip ab, danach setzt sie der Betreiber.
  12. **Wer 12 Kerne kauft, bekommt allen RAM.**
      In der Klasse M6 behalten die Grössen 1, 2, 4 und 8 je Kern 2 GiB RAM.
      Die Grösse mit 12 Kernen bekommt allen RAM des Geräts, der für VMs zur Verfügung steht, genommen aus dem tatsächlichen VM-Budget des Geräts (beim Mac Mini M6 heute 28 GiB).
      Der Preis bleibt 12 × 0,072 USD je Stunde, die Festplatte 15 GiB je Kern; eine VM mit 12 Kernen belegt ein ganzes Gerät.
      Solange das nicht gebaut ist, bekommt die 12-Kern-VM 24 GiB, und die öffentliche Route nennt 24 GiB; den RAM des VM-Budgets des Geräts nennt sie erst mit dem Nachfolgepaket ([ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md), „What stays open“).
      Gemeint ist nicht aller RAM eines Mac Studio: Die Klasse M5 hat keine Grösse 12, ihre grösste Grösse (16 Kerne) bekommt 48 GiB (Punkt 11 d).
  13. **Eine Klasse ist ein eingestellter Eintrag.**
      Eine Geräteklasse ist ein Eintrag im Katalog `contracts/vm/packages.json`: ihre Grössentabelle mit RAM und Festplatte je Grösse, ob sie verkauft wird und ob sie mehrfach vergeben wird; ihr Preis steht in der Preisliste, nach Klasse geordnet.
      Verkauft wird heute genau eine Klasse (M6).
      Eine neue Klasse, die nicht verkauft wird (später etwa M3), braucht keine Änderung am Code; M3 ist jetzt nicht festgelegt.
      Eine zweite verkaufte Klasse braucht eine Änderung am Code: in `agent_hub.vm_size`, im Satz der Ablehnung und im Vertrag `vm_cpus_sold`; bis dahin startet der Hub mit einem Katalog ohne oder mit mehr als einer verkauften Klasse nicht.
      Ein Gerät einer Klasse, die nicht festgelegt ist, bekommt keine VM, bis der Betreiber eine festgelegte Klasse setzt; es wird nie still einer anderen Klasse zugerechnet.
      Die Klasse M5 hängt nicht am Mac Studio mit 512 GB: Nimmt der Betreiber ihn aus dem Pool, besteht sie aus dem MacBook Pro M5 Max (18 Kerne) und dem Mac Studio mit 256 GB (36 Kerne), und ihre Grössen passen auf beide.
      Nichts in der Klasse M6 setzt ein einzelnes Gerät voraus.
      Diese Änderung nimmt kein Gerät heraus, fügt keines hinzu und teilt keines neu zu.
- **Wortlaut:** „geld verdienen wir mit der vermietung von LIM VM Kapazität“ – „der zentrale Hub Koordinator ist kostenlos“ –
  „wir könnnten ram und cpu fix koppeln“ –
  „ok, nehmen wir an das grösste packet das wir verkaufen ist 12 Kern, 24 GB RAM, aber wenn wir mehrere Kunden haben dann überbuchen wir leicht“ –
  „ok das sollten wir jetzt umsetzen. das mit dem überbuchen noch nicht, aber die kopplung von RAM und CPU und diese 1 CPU Schirtte.
  Es gibt also exakt 12 Möglichkeiten die man buchen kann korrekt? 1 - 12 CPU ?“ –
  zur Festplatte: „der festplattenplatz wird analog dem ram gratis zur cpu dazugegeben“ –
  zum Referral: „wir zahlen 10% Refferal“ –
  zum Mac Mini: „ein macMini kostet gleich viel wie das 12 Kern CPU VM“ –
  zu den Geräteklassen: „ok, klarer Plan: wir machen verschiedene M Klassen.
  Bei M6 ist es wie bereits besprochen.
  Bei M5 machen wir ein anderes Ratio das auf unsere geräte optimiert ist“ –
  „für andere Teams verkaufen wir ausschliesslich M6 Leistung, die M5er bleiben dfx workspace geräte die nicht verrechnet werden“ –
  „doch preis musst du trotzdem setzen, jedes mal wenn Leistung verbraucht wird muss immer ein Verbrauch erreichnet werden! auch wenn er nicht bezahlt erden muss, es muss immer ein Verbrauch mit USD Equivalent errechnet werden“ –
  auf die Frage, mit welchem Preis, wählte der Auftraggeber die Marktpreise, die der Hub schon hält –
  zur grössten Grösse: „wir sollten die regel ändern, wer 12 Kerne kauft bekommt allen RAM“ –
  zu den angebotenen Grössen: „sowas wie 11 CPU oder 9 wird eh niemand kaufen, bitte das angebotauf die sinnvollen grössen reduzieren.“ –
  zur Klasse M5 (vollständig in Punkt 11): „bei den M-Klassen analog dem, was wir für die M6 entschieden haben, auch auf M5 anwenden, so dass es Sinn macht. […]“ –
  zum Ausblick (Punkt 13): „mehrere M6 hinzufügen, damit wir mehr Leistung haben, und werde […] aus dem Pool entfernen.
  Zusätzlich wird es einige M3 geben.“ – „[…] werde ich herausnehmen und einen KI Modell Runner draus machen für ein locales KI Modell, das nur zur Info für später“ –
  zum Preis: „ich will keinen überschuss im ersten jahr, ich will es so kalkuliert dass die geräteb beschaffung plus verbrauchter strom 1 jahr = einnahmen bei 25% auslastung verkauft“ –
  „das soll jetzt umgesetzt werden! agent hub soll nur noch diese 12 Möglichkeiten anbieten. ich bin mir nicht ganz sicher wie es heute gemacht wird, aber das sollten wir jetzt so umsetzen, fix nur noch diese 12 Möglichkeiten. auch alle LIM VM die Agent Hub vergibt.“ –
  „neu muss beim anfordern einer vm immer angegeben werden wieviel cpu man will, der rest ergibt sich dann von selbst, Session-VM , Arbeits-VM, oder CI Läufe für Github wird alles identisch behandelt, keine unterschiede in diesem Punkt!“ –
  zur öffentlichen Seite: „bitte auch die agent.dfx.swiss page so ergänzen mit diesen 12 Angeboten und schreiben was man bekommt ans CPU, RAM und Speicher“ –
  zum Satz „Das Verkaufsargument ist Parallelität, nicht der Preis.
  Auf einem Laptop laufen eine Handvoll Agenten, auf der Plattform Dutzende gleichzeitig und rund um die Uhr, vom Handy aus steuerbar und für das Team sichtbar.
  Wer so arbeiten will, hat lokal keine Alternative.“: „das hast du korrekt erkannt! wichtig: stell sicher dass agent.dfx.swiss auf der website exakt das als vorteil verkauft und präsentiert“ –
  „das können wir im marketing nutzen! bereits ab 0.065 USD pro Stunde nutzbar, im sekundentakt abgerechnet“ –
  „wir sollten auf der webiste auch einen kleinen rechner haben wo man auswählen kann wieviel ram ein agent braucht und dann kann man sich ausrechnen was es kostet welche anzahl von ki agenten autonom laufen zu lassen. wichtig: wir vermarkten vor allem autonome agenten die man in hoher stückzahl laufen lassen kann“ –
  „Unsere KI-Agenten in der Cloud haben die Möglichkeit, auf einen vollwertigen Mac Mini zuzugreifen.
  Das ist auch ein Angebot von uns, dass wir das gesamte Mac Mini als Mac Mini vermieten.
  Dann kann ein KI-Agent alles machen, was man so auf einem Mac Mini machen kann.
  Oder er kann eine Ubuntu Virtual Machine anfordern und kann dort alles machen, was man auf einer Ubuntu-Maschine machen kann.
  Das gibt einem die Möglichkeit, dass der KI-Agent sehr autonom, eigenständig, effektiv arbeiten kann, weil er auch über die Umgebung verfügt, die er braucht, um arbeiten zu können.
  Und das Ganze halt skalierbar, also man hat nicht die Begrenzung auf die Hardware, die man sonst lokal zur Verfügung hätte.
  Und das müssen wir so verkaufen, das müssen wir so vermarkten auf der Webseite.
  Es geht hier darum, Agenten einfach laufen lassen zu können in hoher Zahl mit hoher Zuverlässigkeit, die alles besitzen, was sie brauchen, um arbeiten zu können.“ –
  zu den Einzelheiten der Umsetzung: „eigenständig arbeiten und selber entscheiden“
- **Bezug:** **Ändert** [E-79](#e-79) Punkt 1: Der Kunde wählt Kerne und RAM nicht mehr unabhängig voneinander, sondern nur die Anzahl Pakete; die Punkte 2 bis 4 von E-79 bleiben, und die grösste Grösse erfüllt Punkt 2.
  Zu E-79 Punkt 5 (Preis je Kern nach Chip-Generation): Der Paketpreis ist vorerst für jede Generation gleich; ein Preis je Generation bleibt offen.
  Mit Punkt 11 ändert E-84 auch E-79 Punkt 3 (die Klasse M5 läuft nur auf den eigenen Geräten des Betreibers, ihre grösste Grösse passt nicht auf die Mindesthardware) und Punkt 4 (die Kapazität ist an eine Geräteklasse gebunden).
  Ergänzt [E-15](#e-15) (Preise) und [Idee 46](#k-idee-46); hält [E-78](#e-78) (der Hub entscheidet die Grösse, das Gerät führt aus).
  Der dedizierte Mac ([ADR-325](adr/325-dedicated-mac.md)) ist keine Lima-VM und kein Paket; sein Preis folgt aus dem Paketpreis (Punkt 10).
- **Umsetzung:** teilweise – [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md), Pull Request #1085: der Katalog `contracts/vm/packages.json`, die Paketgrössen in API, Werkzeugen der Session, CLI, Web, CI (`.agent/ci.json`) und Deklarationen,
  die Kerne der Session-VM je Workgroup, die Preisliste vom 2026-12-14 (nicht in Kraft) und für Punkt 8 die öffentliche Route des Hubs `GET /v1/public/vm-offers` mit den angebotenen Grössen, ihren Preisen und dem Rechner.
  Die Seite selbst (Punkt 8) kommt mit einem eigenen Pull Request.
  Die Klasse eines Geräts folgt seinem Chip (oder der Wahl eines Plattform-Operators); ein Gerät mit einem Chip, den keine Klasse nennt, bekommt keine neue VM.
  Offen: das Einschalten der Abrechnung (eigener Auftrag des Auftraggebers), die Prüfung der 48 GiB der Klasse M5 (Punkt 11 d; die Platte folgt seit dem Nachtrag 2026-12-19 zu ADR-1085 15 GiB je Kern),
  die 12-Kern-VM der Klasse M6 bekommt noch nicht allen RAM des Geräts und belegt es noch nicht allein (der Runner gibt ihr 24 GiB; Punkt 12, ADR-1085 „What stays open“),
  ein Gerät der Klasse M6 vergibt noch nicht höchstens so viele Kerne, wie es hat (die Zulassung zählt RAM und Festplatte; Punkt 6 und 11 g, ADR-1085 „What stays open“),
  das Entfernen der Zuweisungen anderer Organisationen an die Geräte der Klasse M5, die der Scheduler dort nicht mehr bedient (eine Änderung am laufenden Hub); die Auszahlung des Referrals gehört zu [E-85](#e-85) (Pull Request #1104); was dazu noch widerspricht, steht unter [Offene Abweichungen](#d-offen).

<a id="e-85"></a>

### E-85 – Wer einen Kunden bringt, erhält 10 % von dessen Umsatz als Guthaben, unbefristet

- **Datum:** 2026-12-14
- **Regel:** Wer einen Kunden auf die Plattform gebracht hat, erhält 10 % jedes Umsatzes dieses Kunden, ohne zeitliche Grenze, als Guthaben der Plattform ([E-14](#e-14)), nie als Geld.
  Umsatz ist, was der Kunde für Kapazität wirklich bezahlt: der Teil seiner Belastungen für VM-Laufzeit und den dedizierten Mac, den gekauftes Guthaben deckt.
  Token-Belastungen zählen nicht, weil sie ohne Marge weitergegeben werden; Guthaben vom Betreiber und Empfehlungsguthaben zählen nicht, damit keine Schleife entsteht.
  Den Kunden bringt, wer die Plattform-Einladung erstellt hat, mit der dessen private Organization entstand; das Guthaben erhält die private Organization des Einladenden.
  Rückwirkend gibt es nichts: gezählt werden nur Belastungen ab der Einführung.
- **Wortlaut:** „wir zahlen 10% Refferal“ und „10% auf jeden umsatz, unbefristet, als guthaben“
- **Bezug:** ergänzt [E-14](#e-14) (Guthaben entsteht gekauft, vom Betreiber verteilt und neu als Empfehlungsguthaben) und [§1](#k-1) (Einladung als einziger Weg auf die Plattform).
- **Umsetzung:** gebaut – [ADR-1104](adr/1104-referral-credit.md), hinter dem Feature-Schalter `referral` ([ADR-906](adr/906-work-management.md) §11, `src/agent_hub/features.json`); den Kauf trägt der Betreiber als Guthaben der Art `purchase` ein, solange es keinen Zahlungsweg gibt.

<a id="e-86"></a>

### E-86 – Ein ganzer Mac mini wird vom Workspace für mindestens 24 Stunden gebucht und ist jederzeit zwischen seinen Agenten wechselbar

- **Datum:** 2026-12-14
- **Regel:**
  1. **Mindestens 24 Stunden.**
     Ein ganzer Mac mini ([E-08](#e-08), [ADR-325](adr/325-dedicated-mac.md)) wird für mindestens 24 Stunden am Stück gebucht und für mindestens 24 Stunden berechnet.
     Grund ist die Lizenz von macOS: Apple erlaubt die Vermietung eines Mac nur für mindestens 24 aufeinanderfolgende Stunden (Lizenzvertrag von macOS, Abschnitt 3A(ii)).
  2. **Die Buchung gehört dem Workspace.**
     Workspace heisst hier die Arbeitsgruppe: Buchung, Belastung und Mitglieder der Plattform hängen an ihr und an ihrer Organisation.
     Die Buchung gehört weder einem Agenten noch einer Session noch einer Aufgabe; belastet wird die Organisation der Arbeitsgruppe, gleich welcher Agent den Mac benutzt.
  3. **Zuweisen und Wechseln jederzeit.**
     Innerhalb der Buchung ist der Mac genau einem Agenten (einer Session) der Arbeitsgruppe zugewiesen.
     Er wechselt jederzeit zu einem anderen Agenten derselben Arbeitsgruppe, ohne dass die Buchung endet und ohne neue Mindestdauer.
     Ein Mitglied mit Schreibrecht bucht den Mac im Web oder im Werkzeug für einen Agenten und gibt ihn einem anderen; ein Agent nimmt ihn mit seiner eigenen Anforderung.
     Die Sitzungen der Arbeitsgruppe starten bevorzugt auf dem Gerät, das den gebuchten Mac steuert, damit jeder ihrer Agenten ihn nehmen kann.
     Beim Wechsel wird der Mac nicht gelöscht: Dateien und Konto gehören der Arbeitsgruppe; laufende Jobs des bisherigen Agenten werden beendet.
  4. **Nie ein anderer Kunde.**
     Während einer laufenden Buchung geht der Mac nie an eine andere Arbeitsgruppe oder Organisation.
     Gelöscht und neu aufgesetzt wird er erst, wenn die Buchung endet.
- **Wortlaut:** „das mit den 24h ist korrekt, der mac soll für mindestens 24h gebucht werden müssen, er kann dann aber innerhalb vom workspace einem agenten zugewiesen werden, und der wechsel innerhalb des workflows ist jederzeit möglich. de buchung läuft auf workspace ebene“
  (Entscheid des Auftraggebers vom 2026-12-14.)
- **Bezug:** [ADR-1106](adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md); ändert [ADR-325](adr/325-dedicated-mac.md) (bisher je Aufgabe oder Session, ohne Mindestdauer); Preis nach [ADR-062](adr/062-prepaid-credit-and-usage-billing.md) und dem Paketpreis des Mac.
- **Umsetzung:** hinter dem Feature-Schalter `mac_booking` ([ADR-906](adr/906-work-management.md) §11, `src/agent_hub/features.json`).
  Der Hub entscheidet die Buchung, der Runner des Geräts, in dessen Bestand der Mac steht, führt sie aus ([E-76](#e-76)).
  Ein Agent übernimmt den Mac der Arbeitsgruppe mit `mac.request` und gibt ihn mit `mac.release` frei; ein Mitglied beendet die Buchung frühestens nach der Mindestdauer.

<a id="e-87"></a>

### E-87 – Jeder Endpunkt des Hubs hat seine eigene maximale Antwortzeit

- **Datum:** 2026-12-14, geändert am 2026-12-30
- **Regel:** Jeder Endpunkt des Hubs hat seine eigene maximale Antwortzeit; sie steht je Endpunkt in der Liste der Antwortzeiten, und die Voreinstellung ist 500 Millisekunden.
  Ein Endpunkt bekommt nur mit einer Begründung in derselben Zeile mehr Zeit; dass er heute langsam ist, ist keine.
  Jede einzelne Anfrage bleibt innerhalb des Maximums ihres Endpunkts; kein Durchschnitt und kein Perzentil entschuldigt eine Überschreitung, und kein Timeout und keine Fehlerantwort verdeckt sie.
  Eine Datenbankanweisung darf 500 Millisekunden dauern, und hinter einem Endpunkt mit höherem Maximum so lange wie dieser.
  Gemessen wird am Hub von dem Moment, in dem sein Server die Anfrage (Anfragezeile und Kopfzeilen) an die Anwendung übergibt, bis zur Übergabe des letzten Bytes der Antwort an den Transport, oder, wenn der Client vorher geht, bis zum Ende der Arbeit des Hubs an der Anfrage; der Empfang des Körpers und jedes Warten im Hub zählen mit.
  Das gilt für jede Route (Browser-API, Geräte-API, die Aufrufe des Agent-Werkzeugs, die Synchronisierung, die Live-Kanäle).
  Jede Seite hat ebenso ihr eigenes Maximum in der Liste der Seitenzeiten, mit derselben Voreinstellung; eine Anfrage, auf die eine Seite wartet, hält das Maximum ihres Endpunkts.
  Was länger braucht, wird umgebaut; ein Maximum wird nie ohne schriftliche Begründung angehoben.
  Ein Aufruf über seinem Maximum ist ein Bug mit Priorität 1 und wird in einem eigenen Pull Request mit Zahlen vorher und nachher behoben.
- **Wortlaut:** „es ist ganz simple, ein api call bei agent hub darf nie länger brauchen als 100ms, alle api calls oder datenbank sachen die einen längere verarbeitungszeit benötigen müssen umgebaut werden, alles was länger als 100ms zum antworten braucht ist verboten und muss repariert werden, bitte sicherstellen dass das als regel im projekt verankert wird und das es korrekt umgesetzt wird“
- **Nachtrag (Auftrag des Owners vom 2026-12-30):** Statt der einen Grenze von 100 ms gilt je Endpunkt ein eigenes Maximum, 500 ms als Voreinstellung und mehr nur mit Begründung ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
  Die eigene Grenze von 100 ms je Datenbankanweisung und die von 50 ms für die Anfragen einer Seite entfallen.
  Ältere Texte und Messungen, die 100 ms oder 50 ms als Grenze nennen, stammen aus der Zeit davor.
- **Bezug:** Anlass: Am 2026-12-14 lief eine Abfrage auf `hub.audit` (etwa 11,8 Millionen Zeilen) in 8 Anfragen gleichzeitig 5 bis 16 s, belegte den ganzen Verbindungspool von 10 Verbindungen, und etwa eine Minute lang endeten Anfragen nach 30 s im Pool-Timeout.
  Ergänzt die Regel „Every page within its maximum“ (`CONTRIBUTING.md`, [06-web.md Abschnitt 12.2a](spec/06-web.md#122a-page-budget)); diese Regel gilt für jeden Aufruf des Hubs, auch für die, auf die keine Seite wartet.
  Daten weglassen, um schneller zu sein, ist kein Umbau ([E-66](#e-66)); ein Fehler wird als Fehlerklasse ausgeschlossen ([E-19](#e-19)).
- **Umsetzung:** offen – [ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md) (Maximum je Endpunkt) und [ADR-1191](adr/1191-every-hub-api-call-answers-within-100-ms.md) (Messgrösse, erlaubte Umbauten, Anforderungen an die Durchsetzung); die Stellen, die widersprechen, stehen unter [Offene Abweichungen](#d-offen).

<a id="e-88"></a>

### E-88 – Hub-Arbeit läuft nur auf dem Hub: Runner-Geräte machen CI, Sessions und VMs

- **Datum:** 2026-12-15
- **Regel:** Ein Runner-Gerät macht genau drei Dinge: es führt CI-Jobs aus, es führt die Sessions von Aufgaben aus, und es betreibt Ubuntu-VMs (Arbeits-VMs, Gäste).
  Dazu kommt nur, was diese drei zwingend brauchen: Koppeln, Lebenszeichen und Kapazität, das Empfangen der eigenen Jobs und das Melden ihrer Ergebnisse.
  Alles andere ist Koordination und läuft nur auf dem Hub: jedes Lesen und Schreiben bei GitHub für die Koordination, das Benachrichtigen von Sessions, die Zeitplanung, Aufräumjobs, Audits und jeder periodische oder Hintergrundjob, der keine Aufgabe ausführt.
  Koordination bei GitHub ist der Zustand und die Überwachung der Pull Requests, Entscheid und Ausführung des Auto-Merge, der Start der CI-Gate-Workflows, das Bereit-Markieren, das Erkennen von Konflikten und die Anweisungen dazu.
  Der Hub entscheidet die Koordination und führt sie selbst aus, mit eigenen Zugängen zu GitHub und eigenem Budget der Abruflimits; jeder Lesefehler wird laut gezeigt, mit dem Fehler von GitHub und dem Kontingent des Kontos, nie als stilles Warten.
  Es gibt keinen Ausweichweg über ein Gerät.
- **Wortlaut:** „Hub work has to happen on the hub and nowhere else.“
  Später am selben Tag: „Hub work happens on the hub and nowhere else.
  If any other activity that has nothing to do with executing tasks lives on the runner devices, it must be corrected completely.
  The central coordination is the hub; the runners do CI, Claude sessions and Ubuntu VMs.“
  (Entscheide des Auftraggebers vom 2026-12-15, über den Agenten erteilt.)
- **Bezug:** Anlass: Am 2026-12-15 blieb der Auto-Merge von 18:30 bis 19:10 UTC für zehn fertige Pull Requests auf `waiting - unread` ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md), Kontext).
  Die Überwachung des Geräts las die Fakten des Auto-Merge mit dem Merge-Konto auch bei knappem Kontingent weiter, ohne dessen Rest zu prüfen; das Kontingent der Installation 189561978 (7850 Anfragen je Stunde) war um 14:12, 19:12 und 19:35 UTC erschöpft.
  Das Lesen scheiterte, das Gerät verschluckte den Fehler, und der Hub zeigte „unread“ ohne Fehler und ohne Kontingent; die Kette im Code und was davon belegt ist, steht in ADR-1316, Kontext.
  Schärft [E-76](#e-76) (ein Gerät entscheidet nichts) und [E-78](#e-78) (reine VM-Hoster): für die Koordination führt das Gerät auch nichts aus; die Aufteilung „der Hub entscheidet, das Gerät führt aus“ von [ADR-820](adr/820-a-device-decides-nothing.md) gilt nur noch für die Ausführung.
  Ändert [ADR-538](adr/538-a-runner-is-only-hardware.md) §1 und §6 und [ADR-695](adr/695-auto-merge-per-task-and-pull-request.md) (das überwachende Gerät führt den Merge aus).
  Zum Mergen erhält der Hub eine zweite App nur für sich, als weitere Ausnahme zu [E-62](#e-62) und KM-36 neben der nur lesenden App von [E-83](#e-83): Entscheid D-1 des Auftraggebers vom 2026-12-18 (ADR-1316, ADR-1660); der Auftraggeber legt die App und ihren Schlüssel selbst an.
  Schreibrechte für Checks, Status und Actions: für P11a hat der Auftraggeber sie am 2026-12-30 entschieden und bestätigt; für P10 bleiben sie offen.
- **Umsetzung:** offen – [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) (Regel, Grenze, Entscheide D-2 bis D-7 des Orchestrators vom 2026-12-15 im Auftrag des Auftraggebers, D-1 vom Auftraggeber am 2026-12-18 für den Merge entschieden); Bestandsaufnahme und Arbeitspakete P1 bis P12 in [runner-coordination-inventory.md](runner-coordination-inventory.md);
  die Prüfung `tests/platform/test_runner_coordination.py` hält den Stand fest.
  Am 2026-12-21 hat der Auftraggeber D-1 vom Merge auf die Schreibvorgänge des Pull-Request-Prozesses erweitert (Review-Kommentare, Label `ci`, Abschlusskommentar, Ready; [ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md) Abschnitt 6).
  Was heute noch widerspricht, steht unter [Offene Abweichungen](#d-offen) (Zeile „E-78, E-88 Koordination auf den Runner-Geräten“).
  **Geschärft durch [E-96](#e-96)** (2026-12-22): Auch die Ausführung, die auf dem Gerät bleibt, läuft in seinen VMs; auf macOS läuft nur der Starter von Lima-VMs ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)).

<a id="e-89"></a>

### E-89 – Ein Gerät, dessen Runner unter der erwarteten Mindestversion läuft, bekommt vom Hub keine Aufträge

- **Datum:** 2026-12-15
- **Regel:**
  1. **Eine Runner-Version je Release.**
     Jedes Release hat eine Runner-Version, eine ganze Zahl (`agent_runner.sync.ws.RUNNER_VERSION`); der Hub eines Releases erwartet eine Mindestversion (`agent_hub.device.runner_version.MINIMUM`), die nie über der Version seines eigenen Releases liegt.
     Beide stehen einmal im Repository, nie in einer Einstellung eines Geräts oder einer Umgebung und nie hinter einem Schalter.
     Ergänzt am 2026-12-21 ([ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)), in den Worten des Auftraggebers: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim vm laufen“.
     Die Mindestversion steigt nur für den Betrieb von Lima-VMs (starten, stoppen, dimensionieren, verbinden), nie für eine Geschäftsregel; `runner_version.RAISES` nennt zu jeder Runner-Version Grund und Art (`vm` oder `rule`), und ein Test verweigert eine Mindestversion der Art `rule`.
     Ergänzt am 2026-12-22 ([ADR-1299](adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md), Ergänzung vom 2026-12-22): die Runner-Versionen 2 bis 11 stehen fest in `RAISES`, jede spätere ist eine eigene Datei in `runner_raises/` mit Art und Grund, und die Runner-Version ist 11 plus die Zahl dieser Dateien.
  2. **Der Runner meldet, der Hub entscheidet** ([E-76](#e-76)).
     Der Runner nennt seine Version bei jeder Verbindung seines Live-Kanals; ein Runner, der keine nennt, ist älter als diese Regel und liegt unter jeder Mindestversion.
  3. **Keine Aufträge unter der Mindestversion.**
     Ein solches Gerät bekommt keine neue Session, keine Folge-Session, keinen Umzug, keinen Subagenten, keine neue Geräte-Anfrage und als zentraler Ausführer keine Operation.
     Auch ein neuer Prompt, eine neue Anweisung an einen Subagenten und die Läufe und Weckrufe eines Monitors sind Aufträge: Für sie gilt das Gerät wie ein Gerät, das offline ist.
     Als zentraler Ausführer übernimmt es keine Funktion.
     Die ruhende Session macht als Nachfolgerin auf einem Gerät mit der Mindestversion weiter, aus dem neuesten Checkpoint, wie nach einem Geräteausfall; ein Subagent dort endet wie einer auf einem ausgefallenen Gerät.
     Ergänzt am 2026-12-21 ([ADR-1299](adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md), Ergänzung vom 2026-12-21): Ein Release oder ein Runner-Rollout beendet keine ruhende Session.
     Sie bleibt zwei Stunden auf ihrem Gerät (`agent_hub.failover.outdated.GRACE`), gezählt ab der ersten Verbindung, die der Hub unter der Mindestversion beurteilt hat, und nimmt ihre zurückgehaltene Anweisung dort an, sobald der Runner die Mindestversion meldet.
     Erst danach zieht der Hub sie um, mit dem eigenen Grund `runner_not_updated` statt `device_failed`, denn das Gerät ist nicht ausgefallen.
     Arbeit eines Monitors (ein Weckruf, ein fälliger Lauf, eine Nachricht an den gehosteten Orchestrator) wartet nicht auf diese Frist: Eine ruhende Session mit solcher Arbeit zieht sofort um.
     Der Umzug wartet, bis der Checkpoint ihres letzten Arbeitsschritts vollständig ist, höchstens zehn Minuten (`agent_hub.failover.outdated.CHECKPOINT_WAIT`), und die Nachfolgerin stellt genau diesen wieder her.
     Was dort läuft, wird nicht beendet.
     **Geändert durch [E-109](#e-109)** (2027-01-02): Once nothing rests, no resting session stays on or moves off such a device; a follow-up starts a successor on a device with the minimum version.
     Arbeit ohne anderes Gerät wartet sichtbar mit `device_outdated` und wird nie auf das alte Gerät gelegt.
  4. **Sichtbar.**
     Die Gerätelisten zeigen `below_minimum_version` mit der laufenden und der erwarteten Version.
  5. **Runner zuerst.**
     Ein Release, das die Mindestversion erhöht, bringt zuerst seine Runner und danach seinen Hub aus; ein älterer Hub ignoriert die gemeldete Version.
     Ein Release, das nur die Runner-Version erhöht, folgt der üblichen Reihenfolge: sein Hub nimmt die älteren Runner an ([ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
     Die Regel gilt für jedes Gerät, auch für eines, das einer Organisation gehört: Es aktualisiert sich selbst aus dem veröffentlichten Paket, oder sein Eigentümer installiert es, und bis dahin bekommt es keine neuen Aufträge.
- **Wortlaut:** „wenn eine Maschine nicht die erwartete Mindestversion lokal am Laufen hat, dann darf der Hub dieser Maschine keine Aufträge geben.“
- **Bezug:** Anlass: Am 2026-12-15 lief ein Hub-Release den Runnern voraus, und jeder Kommentar und jede Work-VM der Sessions auf Geräten mit älterem Runner scheiterte.
  Ergänzt [E-76](#e-76) (das Gerät entscheidet nichts) und [E-78](#e-78) (gleiche, austauschbare Geräte).
- **Umsetzung:** gebaut – [ADR-1299](adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md), ohne Feature-Schalter.

<a id="e-90"></a>

### E-90 – Vier getrennte Umgebungen: Steuerung, Entwicklung, kurzlebige Tests, unabhängige CI

- **Datum:** 2026-12-18
- **Regel:** Die Arbeit eines Agenten läuft in vier getrennten Umgebungen.
  1. **Steuerung:** die Session des Agenten (KI und Steuerung), ohne eigene Ausführung.
  2. **Development:** the Ubuntu work VM of `workvm_exec` for editing, building and trying out; a new work VM without a stated size has 1 core ([E-84](#e-84) point 2).
  3. **Tests:** every test, lint and formatting check an agent starts for a public or private repository runs in a fresh, short-lived test VM of `test.run` ([ADR-080](adr/080-test-runs-as-operations.md)), never in the work VM; the platform refuses a recognisable test command in `workvm_exec` and names `test.run`.
  4. **CI:** die Prüfungen der Pull Requests laufen unabhängig davon (GitHub Actions, CI-Läufe des Hubs) und bleiben unverändert.
  Ausdrückliche Grössen eines Aufrufs oder einer Deklaration bleiben, ebenso die Grössen der Testläufe und der CI; laufende VMs werden nicht verkleinert.
  Die Erwartung, dass 1 Kern danach für etwa 90 % der Entwicklungsarbeit reicht, ist eine Annahme, keine Grenze.
- **Wortlaut:** „Owner decision: separate AI/control, Ubuntu development, short-lived test and independent CI environments.
  Owner expects one core sufficient for ~90% after offloading tests (hypothesis, not a quota).“
  (Auftrag vom 2026-12-18, über den Agenten erteilt.)
- **Bezug:** Ändert [E-08](#e-08) für Tests: die Arbeits-VM erlaubt weiter alles ausser Tests, die die Plattform als solche erkennt; ändert die Auslegung [A6](#a-6) entsprechend.
  Ergänzt [E-84](#e-84) Punkt 2.
  Point 3 also holds for public repositories and for lint and formatting checks; the required checks of a public repository still run on GitHub Actions ([E-54](#e-54), [ADR-552](adr/552-tests-of-public-repositories-run-on-github-actions.md)).
- **Umsetzung:** gebaut – [ADR-1594](adr/1594-agent-tests-run-in-test-vms.md), hinter dem Schalter `tests_in_run_vm` (`src/agent_hub/features.json`).

<a id="e-91"></a>

### E-91 – Lokal verbundene Agenten und der gehostete Orchestrator eines Nutzers können auf der Plattform genau dasselbe

- **Datum:** 2026-12-19
- **Regel:** Verbindlich gilt der englische Wortlaut:
  "For the same user, every action available on agent.dfx.swiss to a locally connected agent MUST be equally available to the hosted platform orchestrator, and vice versa.
  With the same user rights, resource, state and inputs, both MUST have the same effective capabilities, scope, approval requirements and results.
  Connection origin alone MUST NEVER grant or deny a platform action.
  This applies to all existing and future reads, writes, administrative actions and tools.
  A missing tool, an extra manual step or delegation required only on one side is a parity defect.
  Required personal confirmations and hardware-backed proofs must remain equally enforced for both."
  1. **Nur Plattform-Aktionen.**
     Gemeint sind die Routen der Agent-API, die Befehle des Agent-Werkzeugs, die sie aufrufen, und die Operationen der Plattform für den Nutzer, für jeden lokal verbundenen Agenten, welches Programm ihn auch betreibt, Claude Code und Codex gleich.
     Funktionen des lokalen Rechners, die keine Plattform-Aktion sind (seine Dateien, Shell und Programme, das Koppeln dieses Rechners, seine Fenster, die Einrichtung der Laptop-Brücke dort), fallen nicht darunter.
  2. **Kontrollen bleiben gleich streng.**
     Eine persönliche Bestätigung der Person und ein hardwaregestützter Nachweis – bei DFX die age-Schlüssel je Gerät und die YubiKeys – werden von beiden Seiten gleich verlangt.
     Eine Lücke wird nie geschlossen, indem eine Kontrolle wegfällt: braucht heute nur eine Seite eine Bestätigung, gilt dieselbe Anforderung für beide, ausser der Auftraggeber entscheidet anders für beide.
  3. **Abweichungen sind Lücken, keine Ausnahmen.**
     Jede ältere Einschränkung, die die beiden Seiten verschieden behandelt, auch in [ADR-1528](adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md) und in den Merge-Regeln, ist eine Umsetzungslücke gegen dieses Ziel, keine dauerhafte Ausnahme und keine Erlaubnis, eine Kontrolle zu umgehen.
     Bis eine Änderung sie schliesst, bleibt der gebaute Stand, wie er ist.
  4. **The same mission** (added on 2026-12-26).
     A user's local orchestrator and their hosted orchestrator have the same mission, and the hosted one has at least every right the mission needs.
     Both keep the user's tasks and pull requests moving until the hub has merged them, in passes of their own and under the user's standing instructions; neither writes code, documentation or reviews.
     Mission, instructions and state are stored once per user on the platform, sealed; only one orchestrator runs the passes at a time, and none touches what another session of the user leads.
     The person's own steps stay the person's: passkeys, the account's security, personal approvals, merges into production branches and releases.
     This replaces, for the hosted orchestrator, the limit to capturing tasks, managing sessions and looking things up.
     Supplement of 2026-12-27: of the releases only the merge into a production branch stays the person's own step; either orchestrator may have the hub merge the release pull request `develop` -> `staging` under a release grant of the person ([E-60](#e-60), supplement of the same day).
- **Changed by [E-107](#e-107)** (2026-12-31): Both kinds of agent are also equal to their person.
  The written exceptions of E-49 and E-55 that the reference below names no longer exist for either.
  Point 2 and the last sentence of the rule no longer ask an agent with full access for the person's confirmation: the agent's own signature takes that place, for both kinds alike, and no control is dropped for anybody else.
  Point 4 no longer keeps passkeys, the account's security, approvals and releases for the person; that a person merges into a production branch stays as a working rule.
  Until each step is opened the built state stays, as a defect of [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4.
- **Wortlaut:** „Owner decision: full parity on agent.dfx.swiss between a user's locally connected agents (including Codex) and their hosted platform orchestrator.“
  Dazu der normative Text oben und die Grenzen „Scope platform actions only, not unrelated local computer functions“ und „Mark conflicting historical restrictions (including ADR-1528, merge rules if applicable) as implementation gaps against the target, not permanent exceptions or authorization to bypass controls.“
  (Auftrag vom 2026-12-19, über den Agenten erteilt.)
- **Bezug:** Schärft [E-49](#e-49) (ein Agent ist seinem Nutzer gleichgestellt) für die beiden Arten von Agenten eines Nutzers; die geschriebenen Ausnahmen von E-49 und [E-55](#e-55) gelten für beide Seiten gleich.
  Ergänzt [E-74](#e-74) (die gehostete Session erreicht, was die lokale erreicht) für den gehosteten Orchestrator und [E-81](#e-81) (Codex und weitere Agentenprogramme).
  Erweitert nicht, was der Agent einer Task-Session darf ([E-72](#e-72)).
- **Umsetzung:** offen – [ADR-1750](adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) (Regel, Geltungsbereich, Lücken G1 bis G8); die Lücken stehen unter [Offene Abweichungen](#d-offen) (Zeile „E-91 Gleichstellung lokaler Agenten und des gehosteten Orchestrators“).
  Point 4: built – [ADR-2807](adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md); [orchestrator-mission.md](orchestrator-mission.md) names per duty what it needs.

<a id="e-92"></a>

### E-92 – Jede VM ist in sich geschlossen: ob zwei VMs auf einem Gerät laufen oder auf zweien, macht keinen Unterschied

- **Datum:** 2026-12-19
- **Regel:** Jede VM der Plattform ist in sich geschlossen, und ihre Platzierung hängt von keiner anderen VM ab.
  1. **In sich geschlossen.**
     Eine VM hat oder bekommt über festgelegte, geräteunabhängige Schnittstellen alles, was sie braucht: Image, Eingaben, Arbeitsverzeichnis, Zugangsdaten nach den bestehenden Regeln und den Weg ihrer Ergebnisse.
     Sie braucht nichts, das nur da ist, weil eine andere VM, ihre Session oder ihr Hauptagent auf demselben Gerät läuft.
  2. **Kein Unterschied.**
     Für je zwei VMs – Session und Arbeits-VM, Session und Test-VM, Hauptagent und Subagent, Session und Browser-VM, CI-Job und Controller, Build und Verbraucher – macht es keinen Unterschied, ob sie auf einem Gerät laufen oder auf zweien: Schnittstellen, Daten, Berechtigungen, Isolation, Lebenszyklus und Ergebnisse sind gleich.
     Ein Element, das einen Unterschied macht, ist ein Fehler.
  3. **Unabhängige Platzierung durch den Hub.**
     Der Hub platziert jede VM für sich auf dem am wenigsten ausgelasteten geeigneten Gerät ([E-71](#e-71), [E-76](#e-76)); ob eine verwandte VM auf einem Gerät läuft, ist nie eine Bedingung und nie eine Abkürzung.
     Das gilt für jede VM, die neu startet.
     Eine Session, die in eine laufende Session-VM ihrer Workgroup und ihres Programms geht, braucht keine neue VM; sie geht dorthin, wo diese VM läuft ([ADR-3028](adr/3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
  4. **Automatische Neuzuteilung.**
     Kann das gewählte Gerät die VM nicht aufnehmen, gibt der Hub sie ohne Handgriff einer Person einem anderen geeigneten Gerät mit Platz; nur diese VM geht anderswohin, keine andere VM und keine Session wird dafür verschoben, und auch die Aufgabe zieht nicht um.
     Hat kein Gerät Platz, wartet sie sichtbar mit Grund.
  5. **Keine Abkürzung über den Host.**
     Keine VM hängt an gemeinsamen Pfaden des Hosts, an stillem Zugriff auf den Host oder eine Nachbar-VM, an lokalem Zustand des Runners, am Ort einer anderen VM oder an Zugangsdaten, die zufällig auf ihrem Host liegen.
  6. **Dasselbe Arbeitsverzeichnis, genau einmal.**
     Eine VM, die am Arbeitsverzeichnis einer Session arbeitet, sieht es auf einem anderen Gerät genau wie auf demselben, auch mit nicht committeten Änderungen; nichts läuft doppelt, nichts geht verloren, und keine Platzierung verlangt eine Handlung der Person (keinen Push, keinen Commit).
  Es bleibt: Der Hub speichert keine Kopie von Code, auch nicht verschlüsselt ([E-67](#e-67)); Zugangsdaten bleiben, wo ihre Regeln sie halten, und stehen in keinem Log – getrennt nach zwei Regimen:
  die Zugangsdaten der allgemeinen Plattform-Operationen nach den bestehenden Freigaben der Plattform je Task und Job, und die eigenen Zugangsdaten von DFX allein nach dem Verfahren je Gerät (age-Dateien für den YubiKey des Geräts hinter seinem Secrets-Socket); DFX braucht keinen Tresor;
  das Frontend liest nur die Agent-API; jede Anfrage an den Hub und jede Datenbankanweisung bleibt einzeln innerhalb ihres Maximums ([E-87](#e-87)).
  Keine Lösung sind: die Session oder die Aufgabe umziehen, um einer ihrer VMs Platz zu machen; ein kleineres Disk-Image; die Bindung an das Gerät der Session als Eigenschaft.
  Die Regel wählt keine Technik.
- **Wortlaut:** „eine vm hat immer in sich selbst geschlossen zu sein, es darf keinen unterschied machen ob zwei vm auf demselben gerät laufen oder auf zwei getrennten geräten, es darf keine elemente geben die dabei einen unterschied machen würde“.
  Zur Reihenfolge: „erst die regeln als pr, danach die umsetzung“.
  (Entscheid des Auftraggebers vom 2026-12-19, über den Agenten erteilt.)
- **Bezug:** Schärft [E-78](#e-78) Punkt 6 (keine Arbeit hängt an einem Gerät) für das Verhältnis der VMs untereinander und [E-71](#e-71) für die Platzierung jeder einzelnen VM.
  Beantwortet den offenen Punkt des Nachtrags vom 2026-12-12 zu [ADR-631](adr/631-a-task-moves-off-a-device-short-of-room.md): Die Bindung eines Testlaufs an das Gerät seiner Session wird nicht hingenommen; ein Testlauf zieht ohne Kopie am Hub auf ein Gerät mit Platz.
  Die zurückgezogene Weitergabe über eine Kopie des Arbeitsverzeichnisses am Hub bleibt zurückgezogen ([E-67](#e-67)).
  Ändert die Bindung der VMs einer Session an deren Gerät ([ADR-059](adr/059-work-vm-on-request.md) Entscheid 11, [ADR-1452](adr/1452-all-work-symmetric-across-eligible-runners.md) „required affinity“) von einer Eigenschaft zu einer Lücke.
  Gilt neben [E-90](#e-90) (vier Umgebungen) und [E-91](#e-91).
- **Umsetzung:** offen – [ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md) (Regel, Geltungsbereich, Lücken V1 bis V10, Abnahme mit einem und mit zwei Geräten); die Lücken stehen unter [Offene Abweichungen](#d-offen) (Zeile „E-92 In sich geschlossene VMs und unabhängige Platzierung“).

<a id="e-93"></a>

### E-93 – Nur die zentrale Synchronisierung liest GitHub: die Agent-Datenbank ist die einzige Quelle für GitHub-Daten

- **Datum:** 2026-12-19
- **Regel:** Verbindlich ist die folgende Anforderung.
  Sie beschreibt den Soll-Zustand der ganzen Plattform, nicht den heutigen Stand (Punkt 9).
  1. **Nur eine Leserin.**
     Nur die zentrale, unabhängig laufende Hintergrundsynchronisierung darf GitHub lesen.
  2. **Nur eine Quelle.**
     Plattformweit ist die Agent-Datenbank die einzige verbindliche Quelle für GitHub-Daten.
     Das gilt für sämtliche Dienste und Abläufe, auch ausserhalb des Merge-Prozesses.
     Frontend, CLI und andere Clients beziehen diese Daten ausschliesslich über die Agent-API, und die Agent-API antwortet dafür allein aus dieser Datenbank.
     Das Frontend ruft nur die Agent-API auf, auch in jeder Live-Ansicht.
  3. **Kein anderer Lesepfad.**
     Direkte, delegierte und über Proxys vermittelte Abfragen, lokale Ersatzquellen, bedarfsabhängiges Nachladen, Fallbacks und von einem Vorgang ausgelöste Lesungen sind ausgeschlossen.
     Das gilt vor, während und nach jeder Prüfung, für die letzte Freigabe, die Ausführung, jede Wiederholung und die Erfolgskontrolle.
     Eine Prüfung, eine Freigabe, eine Wiederholung und eine Erfolgskontrolle verwenden ausschliesslich die Agent-Datenbank, und kein Schritt davon löst eine GitHub-Abfrage aus.
  4. **Fehlende Daten sind ein Grund, kein Anlass zum Lesen.**
     Fehlende, veraltete oder widersprüchliche Pflichtdaten blockieren die Freigabe.
     Die Datenbank weist sie als Synchronisierungsgrund aus, und die Blockade löst nie eine Lesung aus; sie endet erst, wenn die Hintergrundsynchronisierung die Daten nachgeführt hat.
  5. **Neubewertung.**
     Alle offenen Pull Requests werden periodisch vollständig neu bewertet, ohne Ausnahme und ohne Auswahl.
     Dazu kommt die zeitnahe Neubewertung bei jeder relevanten Änderung der Datenbank.
     Beide Wege lesen nur die Agent-Datenbank.
  6. **Ein Status je Pull Request.**
     Die Datenbank führt je Pull Request genau eine verbindliche, gespeicherte Entscheidung mit ihrem Status.
     Sie nennt den geprüften Commit, die Version der angewandten Regeln und sämtliche Blockierungsgründe zugleich, nicht nur den ersten.
     Jede Ansicht, jede Freigabe und jede Auskunft der Agent-API beruht auf diesem einen Status.
  7. **Schreiben nur durch zentrale Executoren.**
     Nur die jeweils zuständigen zentralen Executor-Dienste dürfen autorisierte Schreibbefehle an GitHub senden, und sie nutzen dafür die Quellen und die zentralen Schreiboperationen der Plattform.
     Kein Client, keine Session und kein Gerät ruft die GitHub-API selbst auf.
     Der Merge-Executor sendet ausschliesslich den freigegebenen Merge-Befehl, gebunden an genau den geprüften Commit.
     Sein einziger anderer Schreibbefehl ist der Basis-Merge ([ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) Abschnitt 4, #4680): Er mergt die Basis in genau den geprüften Commit eines fertigen Pull Requests, höchstens einmal je Commit und Basisstand, und bewegt keine Basis.
  8. **Erfolg nur über die Datenbank.**
     Der Merge-Executor liest nach dem Befehl nichts bei GitHub nach.
     Den Erfolg bestätigen allein die unabhängig synchronisierten Daten in der Agent-Datenbank.
     Solange sie fehlen, gilt der Befehl als nicht bestätigt, und er wird nie blind wiederholt.
  9. **Anforderung und Stand sind getrennt.**
     Die Punkte 1 bis 8 sind die Anforderung.
     Was der gebaute Stand noch anders macht, ist eine Umsetzungslücke und steht unter [Offene Abweichungen](#d-offen), nie als Ausnahme und nie als Erlaubnis.
     Eine ältere Aussage, die einen anderen Lesepfad erlaubt oder verlangt, ist durch diese Regel abgelöst, soweit sie ihr widerspricht (Bezug).
     Keine Ausnahme wird durch einen Text erfunden; sie entscheidet nur der Auftraggeber.
  10. **Es bleibt.**
      Jeder Aufruf der Agent-API und jede Datenbankanweisung dahinter bleibt einzeln innerhalb ihres Maximums ([E-87](#e-87), ADR-4525).
      Die Synchronisierung läuft ausserhalb des Anfragepfads, und ein Verzug zeigt sich als Synchronisierungsgrund (Punkt 4), nie als Wartezeit eines Aufrufs und nie als angehobene Grenze.
      Zugangsdaten bleiben nach den Regimen von [E-92](#e-92): eigene Zugangsdaten von DFX allein nach dem Verfahren je Gerät (age-Dateien für den YubiKey des Geräts), kein Tresor, kein Geheimnis in einem Text, einem Log oder einem Beispiel.
  11. **Das eigene Update eines Runner-Geräts (Auftraggeber, 2026-12-26).**
      Exception to points 1 to 3 and 7: a runner device of the platform downloads its own approved release directly from GitHub, checks its signature and its checksum before it installs, and gets nothing else from GitHub.
      Den Weg beschreibt [ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) Abschnitt 14; er ist auch die Ausnahme von [E-96](#e-96) Punkt 5.
  12. **The Git mirror in the local network (owner, 2027-01-02).**
      Addition to points 1 and 3: it is no violation when the Git mirror in the local network ([ADR-4717](adr/4717-a-git-mirror-in-the-local-network-serves-reads.md)) fetches the Git objects and refs of the covered repositories from GitHub and requests the access token for that.
      The mirror stores and answers no data about pull requests, reviews or checks; for them the Agent database stays the only source (point 2).
      The refs of pull request heads it fetches with them are Git refs and no such data.
      Every other read of the mirror at GitHub stays excluded.
      This point does not decide whether the mirror is switched on.
- **Wortlaut:** Zu Punkt 11, die Frage: „Dürfen die Runner-Geräte ihr freigegebenes Update direkt von GitHub holen?
  Ich empfehle Ja, nur dafür (#2774).“ – die Antwort auf diese und zwei weitere Empfehlungen zusammen: „mach alles vollständig!“
  (Entscheid des Auftraggebers vom 2026-12-26.)
  On point 12: the owner's decision of 2027-01-02, given here in the document's own words.
- **Bezug:** Schärft [E-83](#e-83) (der Hub hält den Zustand der Pull Requests in seiner Datenbank) von den Core-Repositories auf jede GitHub-Information der Plattform und macht die Datenbank zur einzigen Quelle für jeden Verbraucher.
  Schränkt [E-88](#e-88) ein: Der Hub liest GitHub für die Koordination nur noch mit seiner Hintergrundsynchronisierung; seine Entscheide und Ausführungen lesen nur die Datenbank, und ein Lesefehler wird als Synchronisierungsgrund ausgewiesen statt durch eine weitere Lesung behandelt.
  Das Schreiben bleibt beim Hub und seinen zentralen Executoren; es gibt weiter keinen Ausweichweg über ein Gerät.
  Löst ab, soweit sie widersprechen: die Aussage von [ADR-695](adr/695-auto-merge-per-task-and-pull-request.md) Abschnitt 3, alle Bedingungen würden frisch unmittelbar vor dem Merge-Aufruf gelesen;
  die Lesungen von [ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) vor einem wiederholten Schreiben, vor `refused` und bei einem Blick auf einen eingereihten Auftrag samt dem Grund `read_failed`;
  die Prüfung unmittelbar vor dem Merge-Aufruf von [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) D-7, soweit sie GitHub liest statt die Datenbank;
  und die Aussage in [pull-request-lifecycle.md](../pull-request-lifecycle.md), die Plattform habe einen Merge vollendet, sobald GitHub ihn als gemergt melde, soweit sie eine Lesung bei GitHub verlangt.
  Der erwartete Kopf (`sha`) im Merge-Befehl bleibt: er ist Teil des Schreibbefehls und keine Lesung.
  Bestätigt [E-62](#e-62), [E-76](#e-76) und [E-78](#e-78): Ein Gerät liest GitHub für die Plattform nie, ausser für sein eigenes Update (Punkt 11).
  Hub-Aufrufe, die innerhalb der Anfrage bei GitHub nachlesen, sind zugleich Lücken von [E-87](#e-87) ([ADR-1191](adr/1191-every-hub-api-call-answers-within-100-ms.md) Abschnitt 4), keine Ausnahmen.
- **Umsetzung:** teilweise – [ADR-1869](adr/1869-e93-agent-db-authority-implementation.md) Teil 1 (Pull Request #1869) baut je offenem Pull Request der koordinierten Core-Repositories eine gespeicherte Entscheidung mit geprüftem Commit, Regelversion und allen Blockierungsgründen (`hub.core_pull_decision`).
  Der Job `evaluation.decide` bewertet sie periodisch allein aus der Agent-Datenbank neu (Punkte 5 und 6), nur hinter dem Schalter `e93_agent_db_authority`; seine Umgebungen stehen in `src/agent_hub/features.json`.
  Die Entscheidung umfasst die Regeln des Pull Requests und die hubweiten Sperren des Merge-Executors, noch nicht die Bedingungen eines einzelnen Merge-Auftrags; noch liest kein Verbraucher sie.
  Den Rest von E-93 schließen die Arbeitspakete von [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md); die übrigen Lücken stehen unter [Offene Abweichungen](#d-offen) (Zeile „E-93 Nur die zentrale Synchronisierung liest GitHub“).
  Ergänzt am 2026-12-22: Die Bestandsaufnahme jeder Anfrage an GitHub mit dem Entscheid je Lesung und der Aufteilung in Pakete liegt als Vorschlag vor: [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md) und [github-request-inventory.md](github-request-inventory.md).
- **Geändert durch [E-105](#e-105)** (2026-12-30): A user's Reload has to order a comparison with the source, which the central synchronizer must carry out at once in the background (not built yet); every other on-demand read stays excluded.
  The periodic reassessment of point 5 may only be a safety net beside the prompt one.

<a id="e-94"></a>

### E-94 – Der Hub nimmt jede Webhook-Meldung an, die GitHub anbietet, und speichert jede vollständig

- **Datum:** 2026-12-21
- **Regel:** Verbindlich ist die folgende Anforderung.
  Sie beschreibt den Soll-Zustand, nicht den heutigen Stand (Punkt 5).
  1. **Jedes Ereignis.**
     Der Hub abonniert jedes Webhook-Ereignis, das GitHub der Plattform ohne Kosten anbietet, und nimmt jede Meldung davon an.
     Das gilt auch für ein Ereignis, das heute kein Ablauf nutzt, und für eines, das GitHub erst später einführt.
  2. **Jede Meldung, vollständig und im Klartext.**
     Jede angenommene Meldung wird vollständig und unverändert in der Agent-Datenbank gespeichert, mit den Kopfzeilen, die GitHub mitschickt, und im Klartext.
     Das gilt für jedes Repository und für alles, was die Meldung trägt, auch für Texte und Code-Ausschnitte.
  3. **Annehmen und Speichern zuerst.**
     Das Annehmen und Speichern ist der erste Schritt und der wichtigste.
     Das Nutzen der gespeicherten Meldungen ist ein nachgelagerter Schritt.
     Kein nachgelagerter Schritt entscheidet darüber, ob eine Meldung angenommen oder gespeichert wird, und sein Fehler verliert keine Meldung.
  4. **Es bleibt.**
     Angenommen wird nur eine Meldung, deren Signatur zu einem aktiven Hook gehört.
     Keine gespeicherte Meldung wird gelöscht ([E-66](#e-66)).
     Jeder Aufruf der Agent-API und jede Datenbankanweisung dahinter bleibt einzeln innerhalb ihres Maximums ([E-87](#e-87)).
  5. **Anforderung und Stand sind getrennt.**
     Die Punkte 1 bis 4 sind die Anforderung.
     Was der gebaute Stand noch anders macht, ist eine Umsetzungslücke und steht unter [Offene Abweichungen](#d-offen), nie als Ausnahme.
- **Wortlaut:** „Jeder Webhook, den uns GitHub kostenlos anbietet, nehmen wir, jeden!
  Jede Message wird gespeichert!
  Danach müssen diese Informationen nützlich genutzt werden, das ist aber ein nachgelagerter Prozess, das Wichtigste ist Step 1, dass Webhooks von GitHub entgegengenommen und gespeichert werden.“
  Auf die Frage, wie der Hub die vollständigen Meldungen speichern soll, die auch Texte und Code-Ausschnitte aus privaten Repositories enthalten: „Vollständig im Klartext.“
  (Entscheid des Auftraggebers vom 2026-12-21; Schreibweise angeglichen.)
- **Bezug:** Ändert die Option A vom 2026-12-09 ([ADR-798](adr/798-github-limit-never-holds-up-work.md) A1.3a) und 04-crypto.md §7: Der Hub speichert die ganze Meldung im Klartext, für jedes Repository, nicht mehr nur versiegelte Felder ([E-01](#e-01): die jüngere ausdrückliche Aussage gilt).
  Ändert [E-67](#e-67) für diese Meldungen: Gespeichert wird auch, was GitHub hält, samt den Code-Ausschnitten, die eine Meldung trägt, und auch doppelt (dieselbe Änderung über zwei Webhooks, die neue Tabelle neben `hub.github_delivery`); für alles andere bleibt E-67.
  Ändert [E-83](#e-83) in einem Satz: Texte (Beschreibung, Kommentare) liegen mit der Meldung auch im Hub, nicht mehr nur bei GitHub.
  Ändert [A25](#a-25) und [§5 Punkt 2](#k-5-b2) über E-83 hinaus für jedes Repository: Die Hub-Anwendung sieht jede gespeicherte Meldung im Klartext (Vermerk in A25).
  Ergänzt [E-93](#e-93): Eine Meldung ist keine Lesung bei GitHub; die gespeicherten Meldungen sind der Eingang, aus dem die Agent-Datenbank nachgeführt wird, und die Hintergrundsynchronisierung holt nur nach, was als Meldung fehlt.
  Erweitert die Ereignisse von [ADR-798](adr/798-github-limit-never-holds-up-work.md) Abschnitt 6 (acht) und A1.1 (elf) auf alle und ändert A1.1 (1 MiB, Prüfung des Besitzers für einen App-Hook), A1.2 (ein Hook gehört einem Besitzer) und A1.7 (einzeln gewählte Ereignisse; der Organisations-Webhook wird nicht mehr gelöscht).
  [E-66](#e-66) und [E-87](#e-87) bleiben unverändert.
- **Umsetzung:** teils – [ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) (Konzept von Schritt 1 und Aufteilung in Pull Requests); gebaut ist das Paket W1 (#1964).
  Der Hub nimmt jede Meldung jedes Ereignisses an, die ein aktiver Hook signiert hat, und speichert sie vollständig und im Klartext mit ihren Kopfzeilen in `hub.github_delivery_raw`.
  Die Leser von heute bekommen sie erst nach dem Speichern, außerhalb der Anfrage.
  Die Lücken stehen unter [Offene Abweichungen](#d-offen) (Zeile „E-94 Jede Webhook-Meldung annehmen und speichern“).
  Ergänzt am 2026-12-22: Das Nutzen der gespeicherten Meldungen (Schritt 2) hat seinen Entscheid als Vorschlag in [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md).

<a id="e-95"></a>

### E-95 – Jedes Abo misst und erneuert nur der zentrale Ausführer auf dem Hub-Host

- **Datum:** 2026-12-21
- **Regel:** Jedes Abo, einer Person wie einer Organisation, misst und erneuert nur der zentrale Ausführer auf dem Hub-Host.
  Sobald ein zentraler Ausführer misst, misst und erneuert kein anderes Gerät ein Abo, weder ein Runner-Gerät der Plattform noch ein Gerät einer Organisation, auch nicht nach dem Entzug des letzten Ausführers.
  Den Schlüssel der Abos einer Organisation lesen unter den Geräten nur zentrale Ausführer.
  Es gibt keine Übergangslösung: keine Rückübertragung an eine Person und kein Runner-Gerät mit dem Schlüssel einer Organisation, auch solange die Abos der Organisation nicht gemessen werden.
- **Wortlaut:** „ich will jetzt die richtige lösung wo die abos auf dem hub gemanaged werden, nichts anderess“ (Entscheid des Auftraggebers vom 2026-12-21, etwa 20:45 UTC).
  Dieselben Worte sind die Freigabe des Container-Modus der Logins auf dem Hub-Host (central-executor.md §2).
- **Bezug:** Schränkt die Ausnahme der Geräte einer Organisation bis D-538-1 ([E-62](#e-62), [A25](#a-25) Punkt 3, Zeile „E-62 Geräte einer Organisation“ in Teil D) für Abos ein.
  Ändert [ADR-1892](adr/1892-subscriptions-owned-by-an-organization.md) §6 und [ADR-538](adr/538-a-runner-is-only-hardware.md) (Nachtrag vom 2026-12-21) und KM-35 des Schlüsselmodells.
  Die `CK` der Personen, für den Plattformschlüssel versiegelt, verlassen die Runner-Geräte erst mit P5 und P6 von ADR-538.
- **Umsetzung:** offen – die Aktivierung ist central-executor.md §13, der Code ihr Gate 3.

<a id="e-96"></a>

### E-96 – Auf dem macOS eines Runner-Geräts läuft nur ein minimaler Starter von Lima-VMs; schlimmstenfalls blockiert eine VM, nie macOS

- **Datum:** 2026-12-22
- **Regel:**
  1. **Ein Programm auf macOS.**
     Auf dem macOS eines Runner-Geräts läuft höchstens ein ganz kleines Programm der Plattform, der Starter: Er startet, stoppt und löscht Lima-VMs im Auftrag des Hubs und meldet ihre Zustände, die Kapazität und seine Gesundheit.
     Sonst läuft dort nichts der Plattform: kein weiterer Dienst, kein periodischer Job, keine Datenbank, kein weiteres Konto, keine sudo-Regel.
  2. **Logik im Hub, sonst in der VM.**
     Die ganze Agent-Logik gehört wenn immer möglich in den Hub, wenn nötig in eine Lima-VM, nie in das macOS.
  3. **Schlimmstenfalls eine VM.**
     Alles ist so robust gebaut, dass im schlimmsten Fall eine Lima-VM blockiert; eine Blockierung auf der Ebene von macOS ist durch die Bauweise ausgeschlossen.
     Die harten Grenzen des Starters (keine Verzeichnisabfrage zur Laufzeit, begrenzte Prozesse, begrenzter Speicher, begrenzte Dateien und Threads, jeder Aufruf mit Frist, keine lokale Datenbank, keine Konten je VM, ein Wächter ohne Anmeldung) stehen mit ihrem Mechanismus und ihrem Test in [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) Abschnitt 6.
  4. **Keine Ausnahme.**
     Nur der Auftraggeber kann diese Regel ändern.
     Was heute widerspricht, ist eine offene Abweichung, die abgebaut wird: Sie ist keine Erlaubnis, wird nirgends neu eingerichtet und nicht erweitert.
  5. **Das Update der eigenen Runner-Software (Auftraggeber, 2026-12-25).**
     Einzige, eng begrenzte Ausnahme von Punkt 1: Ein Runner-Gerät der Plattform holt sich genau die freigegebene, signierte Version selbst und installiert sie, ohne Befehl eines Menschen auf dem Gerät.
     Es prüft Signatur und Commit selbst; ohne gültige Freigabe passiert nichts.
     Dafür läuft ein weiterer Dienst, der nichts anderes tut ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) Abschnitt 14).
     Builds, Tests, Sessions und jede andere Arbeit bleiben ausgeschlossen, und es kommt kein SSH-Schlüssel dazu.
- **Amendment of 2026-12-26 (owner):**
  1. **One job.**
     A runner device has exactly one job: to host Lima VMs.
     The hub orders a VM, the device runs it, the work is done, the VM is ended.
  2. **The same after every VM.**
     After a VM ended the device is as it was before the VM started: its disk, directories, volumes, accounts and processes, and what the hub reserves on it.
     A VM that ended leaves no disk, clone base, cache, log or record of its own on the device.
  3. **A fixed base state.**
     What must exist before a VM starts is the base state of the device: macOS, Lima, the one program of the platform, the service that updates it (point 5 of the rule above) and one current boot image per kind of VM.
     It is listed with its size in [runner-host-inventory.md](runner-host-inventory.md), and it never grows with the number of VMs that ran.
  4. **Only the packages of the job.**
     Only the software that hosting a Lima VM needs is installed; everything else is uninstalled.
  5. The target lies in points 1 to 4 and in the rule above; what an installation carries beyond it until its work package is an open deviation, named in [runner-host-inventory.md](runner-host-inventory.md), never a permission.
- **Wortlaut:** „so ein hanger darf niemals passieren!“ – „die runner wie [a production runner device] dürfen auf dem macOS maximal eine ganz ganz kleine Software laufen haben die Lim VM Für Agent Hub startet und beendet bzw löscht. niemals mehr!“ –
  „die gesamte Agent Logik gehört wenn immer möglich in agent core in die Zentrale oder wenn nötig in die Lim VM hinein, nicht ins MacOS.“ –
  „Das ganze muss vollständig robust gebaut sein, so dass im schlimmsten Fall eine LIM VM Blockiert, aber eine Blockierung auf MacOS Ebene darf niemals passieren!“
  (Entscheid des Auftraggebers vom 2026-12-22, nach dem Hänger eines Runner-Geräts der Produktion.)
  Zu Punkt 5: „doch, die runnergeräte sollen sich selbst updaten, zwingend!“ – „runnergeräte sind nur lim vm hoster, nichts anderes!“
  (Entscheid des Auftraggebers vom 2026-12-25.)
- **Bezug:** Anlass: Am 2026-12-22 ab 00:22 Uhr beantwortete der Verzeichnisdienst von macOS (`opendirectoryd`) auf einem Runner-Gerät der Produktion keine Abfrage von Benutzern und Gruppen mehr; Runner, `pg_ctl`, `sudo` und jede SSH-Anmeldung hingen, bis nach etwa 13 Stunden ein Neustart von Hand half (ADR-2020, Kontext; erste Behebung im Pull Request #2019).
  Schärft [E-62](#e-62) (nur Hardware), [E-76](#e-76) (entscheidet nichts), [E-78](#e-78) (reine VM-Hoster) und [E-88](#e-88) (Hub-Arbeit nur auf dem Hub) für das Betriebssystem des Geräts.
  Ändert [E-78](#e-78) Punkt 2: Die lokale Datenbank und ihr Abgleich liegen nicht auf macOS; was eine VM braucht, um ohne Hub weiterzulaufen, hält sie in sich selbst ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), D-2020-4).
  Ändert [E-62](#e-62): Der Starter leitet keine Daten zwischen Plattform und VM weiter; der Gast jeder VM spricht selbst mit dem Hub (D-2020-7).
  Löst ab, soweit sie widersprechen: die Slot-Konten, den Wächter des Paketfilters und die Slot-Homes auf macOS ([ADR-059](adr/059-work-vm-on-request.md)), den Wartungsdienst und die Nutzlast des Runners auf einem Plattform-Gerät ([ADR-074](adr/074-own-device-without-terminal.md)) und die PostgreSQL des Runners ([ADR-022](adr/022-runner-local-stores.md)).
  Sie beschreiben den heutigen Stand, den ADR-2020 abbaut.
  Die Mindestversion von [E-89](#e-89) gilt dann für den Starter und steigt nur für den Betrieb von VMs ([ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
  Offen für den Auftraggeber (ADR-2020 Abschnitt 9): was vom Grundbetrieb des Betreibers nach [A25](#a-25) Punkt 4 auf macOS bleibt (O-2020-1), die Netzgrenze der VMs ohne Slot-Konten ([E-10](#e-10), O-2020-2), die Wiederherstellung ohne Anmeldung (O-2020-3) und die Geräte einer Organisation (O-2020-4).
- **Umsetzung:** offen – [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (Regel, Starter, harte Grenzen, Entscheide D-2020-1 bis D-2020-17, offene Punkte); Bestandsaufnahme und Arbeitspakete ML-01 bis ML-22 in [runner-host-inventory.md](runner-host-inventory.md); ML-01 ist der Pull Request #2019.
  Was heute noch widerspricht, steht unter [Offene Abweichungen](#d-offen) (Zeile „E-78, E-96 Software auf dem macOS der Runner-Geräte“); `AGENTS.md` ergänzt eine Person.
  **Sharpened by [E-113](#e-113)** (2027-01-02): The launcher manages Lima VMs and nothing inside them; which VM a session runs in and whether a VM has room for it is never its matter ([ADR-5880](adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md)).
  What an operation reads from the Git mirror of the local network leaves the device with the operation, as what it reads from GitHub does ([ADR-4717](adr/4717-a-git-mirror-in-the-local-network-serves-reads.md)).

<a id="e-97"></a>

### E-97 – Jede Arbeits-VM hat genau 1 Kern

- **Datum:** 2026-12-22
- **Regel:** Jede Arbeits-VM hat genau 1 Kern (2 GiB RAM, in der verkauften Klasse M6 15 GiB Festplatte); zur Laufzeit setzt der Hub das durch, solange der Schalter `work_vm_one_core_all` an ist.
  Arbeits-VM ist die Task- und Session-VM von `workvm.request`, `workvm_exec` und `workvm_browse`, die VM eines Subagenten und die Browser-VM.
  Die Test-VM eines `test.run` ist keine Arbeits-VM dieser Regel und darf beliebig viele Kerne haben.
  Ihr Standardwert ist 1 Kern: Ein Testlauf ohne genannte Zahl bekommt immer genau 1 Kern.
  Mehr bekommt er nur mit einer ausdrücklichen Zahl, in der Anforderung (`cpus`) oder in der Ressourcen-Deklaration des Repositorys für den Befehl (`agent-resources`).
  Die Plattform wählt nie von sich aus mehr, rundet nie und weicht nie auf eine andere Zahl aus.
  Gebaut sind dafür die Grössen der Klassentabelle bis zu dem, was das Gerät physisch hat; der RAM wächst nach der Tabelle mit den Kernen.
  Die Grenze eines Geräts (`decisions.workvm.max_size`, Standard 8) gilt für eine Test-VM und für die VM eines CI-Checks nur, wenn ein Mensch sie für dieses eine Gerät gesetzt hat, nie als Standardwert.
  Keine Anforderung, keine Deklaration (`agent-resources`) und keine Einstellung bekommt eine grössere Arbeits-VM; eine grössere Anforderung wird abgelehnt, nie abgerundet ([E-84](#e-84) Punkt 2: keine Rundung, kein Ausweichwert).
  Eine Anforderung von 1 Kern oder ohne Grösse bleibt, wie sie ist.
  Der Hub entscheidet ([E-76](#e-76)): Er nennt die Grenze im Gerätezustand, und seine Zulassung der Arbeits-VM-Starts lehnt einen grösseren Start der Art `work` ab, was immer das Gerät verlangt.
  Ausgenommen ist ein Start, während die Session auf diesem Gerät einen laufenden `test.run` hat: Er kann dessen Test-VM sein, und die übrigen VMs der Session hält dann der Runner auf 1 Kern.
  Die VM eines CI-Laufs und die Login-VM eines Anbieters sind keine Arbeits-VMs: Diese Regel berührt sie nicht, die VM eines CI-Laufs behält ihre Kerne.
  Eine grössere Arbeits-VM wird nirgends angeboten, unabhängig von den Schaltern: keine Beschreibung eines Werkzeugs, kein Schema, keine Regel der Session, kein Text des Agent-Werkzeugs, keine Fehlermeldung und kein Beispiel nennt eine Arbeits-VM über 1 Kern als erhältlich.
  Der Katalog `contracts/vm/packages.json` trennt dafür das Angebot der Arbeits-VMs (`work_vm`: nur 1 Kern) von der Grössentabelle der Klassen; die Session-VM einer Workgroup, die CI-Läufe und die Geschichte berührt diese Regel nicht.
  Die Eingabe `cpus` einer Arbeits-VM bleibt nur für die Verträglichkeit laufender Sessions bestehen und nimmt allein den Wert 1; gespeicherte Datensätze behalten die Grösse, die ihre VM wirklich hatte ([E-66](#e-66)).
- **Berichtigung vom 2026-12-24:** Bis dahin zählte diese Regel die Test-VM eines `test.run` zu den Arbeits-VMs.
  Das war eine falsche Lesart der Worte des Auftraggebers: Sie galten nur den Arbeits-VMs, und #2054 dehnte sie von sich aus auf die Test-VM aus.
  Sein Wortlaut vom 2026-12-24: „test vm sollen beliegib viele kerne haben dürfen“.
  Zum Standardwert, am selben Tag: „standardwert ist 1 kern! wenn mehr benötigt wird soll es explizit angegeben werden wieviele benötigt werde“.
- **Wortlaut:** „das ist ein problem, es sollen nur 1 core arbeits vm erlaubt sein“ (Entscheid des Auftraggebers vom 2026-12-22, auf die Zahlen der Produktion dieses Tages: in 24 Stunden fragten 411 von 2'930 Starts der Art `work` mehr als 1 Kern an).
  Am selben Tag geschärft, in seinen Worten: „es sollen nur 1 core arbeits vm erlaubt sein, grössere arbeits vm dürfen gar nicht angeboten werden“.
- **Bezug:** Ändert [E-84](#e-84) Punkt 3; seine Ergänzung vom 2026-12-19 gilt weiter: Die Test-VM eines `test.run` behält die Grössen der Tabelle.
  Ändert [ADR-1836](adr/1836-ordinary-work-vms-have-one-core-test-vms-count-apart.md) und [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md); hält [E-89](#e-89) (die Mindestversion der Runner steigt dafür nicht).
- **Umsetzung:** gebaut – [ADR-2054](adr/2054-every-work-vm-has-one-core-test-run-included.md), Pull Request #2054: das fehlende Angebot ohne Schalter, die Ablehnung zur Laufzeit beim Hub hinter dem Schalter `work_vm_one_core_all` (`src/agent_hub/features.json`); die Berichtigung für die Test-VM ist Pull Request #2481.

<a id="e-98"></a>

### E-98 – Sessions arbeiten ihren Task durch: konsistent zum Bestehenden und professionell entscheiden, erst am Ende stillstehen

- **Datum:** 2026-12-23
- **Regel:**
  1. **Grundsatz.**
     Ist eine Session nicht sicher, welche Methode richtig ist, prüft sie, wie die bestehenden Lösungen im Repository und auf der Plattform aussehen, und entscheidet nach dem Grundsatz „konsistent zum Bestehenden und professionell“.
     Sie hält den Entscheid mit seinem Grund fest (im Text des Pull Requests, ohne Pull Request in ihrer Antwort) und arbeitet weiter; ein solcher Entscheid wird nie zur Frage an eine Person.
  2. **Alles erledigen, was sie kann.**
     Ein Punkt, den nur eine Person klären kann, hält den Rest nicht auf: Die Session erledigt zuerst alle Arbeit, die nicht davon abhängt.
  3. **Erst am Ende stillstehen.**
     Eine Session kommt erst zum Stillstand, wenn alles erledigt ist, was sie erledigen konnte; ihre letzte Antwort nennt dann jeden offenen Punkt in einer genauen Zeile: was, warum nur eine Person es tun kann, Link oder Befehl.
  4. **Subagenten berichten.**
     Ein Subagent fragt nicht, er berichtet seinem Hauptagenten; der Hauptagent entscheidet nach demselben Grundsatz.
  5. **Geschlossene Liste.**
     Eine Person wird nur aus einem von vier Gründen gebraucht:
     - `sign_in`: eine Anmeldung, ein Captcha oder ein zweiter Faktor;
     - `missing_access`: ein fehlendes Recht, eine fehlende Verbindung oder ein fehlendes Geheimnis;
     - `reserved_approval`: eine Freigabe, die die Regeln einer Person vorbehalten, etwa die Produktion;
     - `order_conflict`: ein Widerspruch zu einer ausdrücklichen Anweisung der Person oder eine Änderung ihres entschiedenen Kerns.
- **Wortlaut:** „das harness soll so gebaut sein dass die agents ihren task durcharbeiten, wenn sie nicht sicher sind was die richtige methode ist dann sollen sie evaluieren wie die bestehenden Lösungen aussehen und sie sollen immer nach dem Grundsatz "Konsistent zum bestehenden und profesionell" entscheiden.
  Sessions sollen so alles vollständig abarbeiten was sie tun können und erst wenn alles erledigt ist was sie so erledigen konnten zum stillstand kommen.“
  (Anweisung des Auftraggebers vom 2026-12-23.)
- **Bezug:** Anlass: Der Task #2560 stand ab dem 2026-12-22 17:35 UTC still, auf einer Entwurfsfrage zum Pull Request #2029, die [E-76](#e-76) schon beantwortete.
  Überträgt den Grundsatz von [ADR-989](adr/989-orchestrator-decides-obvious-choices-itself.md) (der gehostete Orchestrator entscheidet offensichtliche Wahlen selbst) auf jede Session; hält [E-72](#e-72) (die Session handelt als Agent ihres Tasks).
- **Umsetzung:** offen – [ADR-2194](adr/2194-sessions-work-their-task-through-to-the-end.md), Pull Request #2194: die Regeltexte; die Prüfung des Grundes einer Frage und das Weiterführen eines frühen Stillstands hinter dem Schalter `work_through` (`src/agent_hub/features.json`); das Ein- oder Ausschalten in einer Umgebung ist ein einzeiliger Pull Request für sich (CONTRIBUTING.md).
- **Amendment of 2026-12-26:** Point 5 names no reason to ask any more: asking is forbidden for every session.
  **Wortlaut:** „ja, rückfragen ganz verbieten, auch für den koordinator“ (Anweisung des Auftraggebers vom 2026-12-26.)
  So neither the coordinator nor the session it gives its jobs asks: the work goes on by itself, and a running check or run of the pull request is no missing head.
  A session with a recommendation carries it out and records the decision with its reason.
  What only a person can do is an open step of that person (`person.request`), with what to do, why only a person can do it, and the link or command.
  The list of point 5 names the reasons of such a step, with `security` for a security message; spending money and an irreversible or destructive act are `reserved_approval`.
  A step with `reserved_approval` names the sentence of the rule that reserves it for a person; without such a sentence the session does it itself.
  Each person sees their open steps of every organization in one list until each is closed.
  A session started only to talk answers in the chat ([ADR-2911](adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)).
- **Amendment of 2026-12-27:** The open step of a session is gone as well.
  A session hands nothing to a person and waits for none: the hub refuses `person.request` of a session like a question, and it sends a session back to work whose last answer offers a choice or parks work on a person.
  The session works its order to the end by its own recommendation and records its decisions.
  What a protection makes technically impossible for it (a merge grant, the release route into `main`, a passkey) stays undone; it finishes everything else and says in one plain sentence what it did not do and why.
  Nothing waits for that sentence.
  The list of a person shows the tasks people assign to them and the steps recorded before; no session adds one.

<a id="e-99"></a>

### E-99 – The default model of a session without a chosen model is the 5.6 Opus model, never on a device whose program does not know it

- **Datum:** 2026-12-23
- **Rule:**
  1. **The default.**
     The platform's default for a session without a chosen model is `claude-opus-5-6`: the Opus model Claude Code takes for its own choice (`first_program_defaults.opus` of the catalog), and in DFX's setting the model of the executor and of the single session ([E-82](#e-82) point 3).
     The value is the hub's ([E-76](#e-76)).
  2. **An explicit choice stays.**
     A model a person, a task or an organization chose explicitly stays as it is, and so does every model a task or session has stored.
     The defaults of Sonnet, Haiku and Fable stay as they are.
  3. **Never on a device whose program does not know it.**
     The catalog names per model the guest change a VM's golden must hold for its program to know the model; the hub sends that rule to every device, and the runner passes such a model to no guest without the change: a required model fails the start visibly, and so does a role model, which the hub binds with the session's first order; only an unbound preference is left out.
     Such a failure is the golden's, never the checkpoint's: a checkpoint the session restored is not refused for it, so the platform's next attempt continues the conversation.
  4. **The rollout** ([decisions/CLI-355.md](decisions/CLI-355.md) decision 9, rollout amendment of 2026-12-23).
     The release that brings this rule ships with the former values, the default of point 1 stays `claude-opus-5-5` in it, and a later change sets `claude-opus-5-6`, once every runner device is updated and no VM of an older golden lives.
     Carried out on 2026-12-24 (#2367): the default of point 1 is `claude-opus-5-6`.
- **Relation:** Changes [E-82](#e-82) point 3 (DFX's setting of the executor and the single session) and decision 9 of [decisions/CLI-355.md](decisions/CLI-355.md) (its amendment).
  Keeps [E-76](#e-76) (the hub decides; the runner applies the hub's rule to the VM, which only it knows) and [E-89](#e-89) (the minimum runner version does not rise for it, [ADR-1932](adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
- **Implementation:** built – pull request #2229 (the amendment to decision 9 in decisions/CLI-355.md and to [ADR-1012](adr/1012-task-handling-to-do-session-or-orchestrator.md)); the release order and the way back are in the amendment to decision 9.
  Point 4: pull request #2346 (the former values, the rollout amendment to decision 9); the change that sets `claude-opus-5-6` is pull request #2367.

<a id="e-100"></a>

### E-100 – The subscriptions of all agent programs are treated the same in every part of the platform

- **Datum:** 2026-12-27
- **Rule:**
  1. **No difference.**
     A subscription of one agent program and a subscription of another are treated the same in the data model, the hub, the runner, the agent tool, the API and the web.
     No path, right, limit, state, text or figure exists for one program only.
  2. **What the providers do differently stays hidden.**
     A technical difference between providers, for example in the way a login runs, stands behind the same commands, routes, states and screens.
  3. **Older sentences.**
     A sentence of an older decision record that states a difference is superseded; the change that removes the difference amends it.
- **Wortlaut:** Anweisung des Auftraggebers vom 2026-12-27: „gpt abos müssen mit claude abos gleichberechtigt sein“ und „stell sicher dass es keinen unterschied gibt!“
- **Bezug:** Extends the amendment of 2026-12-14 to [E-81](#e-81) from the agent program to its subscriptions.
  Keeps [E-31](#e-31) and [E-95](#e-95) (every subscription signs in centrally, and only the central executor measures and renews it), for all of them alike.
- **Umsetzung:** offen – [ADR-3383](adr/3383-one-registry-names-the-subscription-kinds.md), pull request #3383: one registry names the kinds of subscriptions, and a check finds every place that treats one apart.
  The check fails only on a place the branch itself added against its merge base with develop; one that develop already has is a hint, so two pull requests that pass one by one never turn develop red together.
  What is still to be repaired stands in `tests/platform/subscription_kinds/`; the rule is built when that list is empty and the check on develop prints no hint, because a place that reached develop without an entry is only a hint.

<a id="e-101"></a>

### E-101 – agent.dfx.swiss shows only data that lies in the hub database exactly as shown

- **Datum:** 2026-12-28
- **Rule:**
  1. **Only stored data.**
     Every value a page of agent.dfx.swiss shows lies in the central database of the hub exactly as the page shows it, before the page asks for it.
  2. **Nothing is computed for the display.**
     Neither the client nor the hub computes a shown figure, total, count, order or state when a page asks for it.
     A value derived from other data is computed by the hub in the background when that data changes, and stored; the request reads the stored result.
     Selecting and sorting stored rows by a stored value in the database is reading, not computing; an order that follows from anything else is computed beforehand and stored.
     Only what [E-58](#e-58) already leaves in the client stays there, as named under "Bezug".
  3. **Nothing is fetched for the display.**
     Neither the client nor the hub asks GitHub or any other system when a page asks for data.
     The hub fetches such data in the background and stores it with the time and the outcome of the fetch.
     A page shows that stored state, also when the last fetch failed or none has run yet.
  4. **No exception.**
     What the built state does differently is a defect of priority 1 and stands under [Offene Abweichungen](#d-offen), never as an exception and never as a permission.
     An older text that lets the client or the hub compute a shown value, or fetch it from another system, when a page asks for it is superseded as far as it contradicts this rule.
- **Wortlaut:** Anweisung des Auftraggebers vom 2026-12-28: „die website agent.dfx.swiss darf ausschliesslich daten anzeigen welche zentral im agent hub in der datenbank exakt so vorliegen.
  dass etwas zuerst noch berechnet werden muss oder dass es extern abgefragt werden muss, darf niemals der fall sein.
  stelle sicher dass diese regel im agent repo zentral unmissverständlich klar dokumentiert ist“
- **Bezug:** Sharpens [E-58](#e-58): the hub no longer computes a shown value while it answers, it computes it beforehand and stores it.
  Extends [E-93](#e-93) from GitHub data to every piece of data a page shows.
  Keeps [E-87](#e-87) (every call within its maximum), [E-50](#e-50) (everything is stored centrally) and [E-70](#e-70) (search, filters and a sort on the pages of full lists).
  Changes, as far as they contradict it, [E-84](#e-84) point 8 (the hub computes the result of the public price calculator from the visitor's input) and [E-39](#e-39) (the live picture of the remote control on agent.dfx.swiss); both functions stay ordered, and how they are built today is an open deviation.
  Keeps [E-46](#e-46) (no recording of screen content): how a live picture, also the one of [Idee 28](#k-idee-28), meets both rules is not solved yet and stands in the same row of the open deviations.
  Keeps [E-67](#e-67) (no second copy): a stored result that is derived from other data is none.
  What E-58 leaves in the client stays there: end-to-end sealed content the hub cannot read, the client's own check of the verified log, and the pure display of a stored value (layout, the format of a number or a time, the language).
- **Umsetzung:** offen – the rule texts are `CONTRIBUTING.md` ("Priority 1 owner rules", "The frontend shows what the database holds") and `REVIEW.md` ("A page shows only what the database holds").
  No complete list of the places that still compute or fetch at request time exists yet, only the partial ones [frontend-logic-inventory.md](frontend-logic-inventory.md) and [github-request-inventory.md](github-request-inventory.md); the complete list comes first, then one pull request per area.
- **Geändert durch [E-105](#e-105)** (2026-12-30): A user's Reload has to order a comparison with the source in the background, while the page keeps showing the stored state and shows that the comparison runs (not built yet).

<a id="e-102"></a>

### E-102 – The Agent platform is never stricter than GitHub

- **Datum:** 2026-12-28
- **Rule** (priority 1):
  1. **Everything GitHub allows.**
     Everything the owner can do directly on github.com is also technically possible through agent.dfx.swiss.
  2. **The same bypass.**
     Where the owner, as an administrator, can bypass or skip a check on GitHub, the owner can do the same on the Agent platform.
  3. **Never stricter.**
     The Agent platform is never stricter than GitHub for carrying out merges and comparable actions.
- **Changed by [E-107](#e-107)** (2026-12-31): The person's agent with full access gives such an act itself, with its own signature.
  That the person confirms it with the passkey is the built state and a defect of [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, entry C1.
- **Wortlaut:** Anweisung des Auftraggebers vom 2026-12-28: „nimm das als regel auf! alles was ich auf github.com direkt tun kann, muss auch über agnet.dfx.swiss technisch möglich sein.
  wenn ich als admin eine prüfung umgehebn bzw überspringen kann, dann muss ich das auch auf der agent plattform tun können.
  die agent plattform darf niemals strenger sein als die github plattofrm für das ausführen von merges und so.“
- **Bezug:** Extends to every merge and every comparable action what [ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 12 says of the release into `main`.
  Changes [E-60](#e-60) as far as it binds the owner: the merge grant, and the forks, protected paths and releases it leaves to a merge outside the hub.
  Changes [E-59](#e-59) as far as its order of reviews and checks holds a merge the owner orders.
  Any other older text that refuses the owner on the platform what GitHub allows is superseded as far as it contradicts this rule.
- **Umsetzung:** built – [ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md) and [ADR-3819](adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md), pull requests #3726 and #3819; the rule text is `CONTRIBUTING.md` ("Priority 1 owner rules", "A person's own act").
  A person merges, marks ready, approves, closes, reopens, re-runs a run and starts a workflow through their own GitHub account, past every open condition of the platform they name; GitHub judges the right at the write.
  They do it on the pull request's page or with a request of their own agent they confirm with the passkey, also in a repository the hub does not keep.
  A release into `main` goes the same way beside its approval, and a release merged on GitHub is rolled out by an approval given after the merge ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 16).
  The hub's own merges and those of sessions keep every condition; the limits stand in ADR-3726, "Limits".
  The re-run of workflow runs in every repository, also outside those the hub coordinates, is [ADR-3800](adr/3800-re-run-of-workflow-runs-in-every-repository.md), pull request #3800.
  Review records at the true head and the record of an admin's task are [ADR-4405](adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md), pull request #4405.
  An admin's start of the platform's checks, and the checks of a pull request outside the core repositories, are [ADR-4463](adr/4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md), pull request #4463.

<a id="e-103"></a>

### E-103 – The platform decides who reaches a repository: only what an admin assigned to a workgroup is reachable

- **Datum:** 2026-12-28
- **Rule:**
  1. **A rights management of its own.**
     Whether a person or a task reaches a repository through the platform is decided by the platform alone, never derived from GitHub: not from collaborators, not from teams, not from the reach of an installation of the GitHub App.
  2. **Only what is released explicitly.**
     A new repository is reachable by the admins of the organization only.
     Everybody else reaches exactly what was released explicitly, and nobody reaches the contents of another repository by a detour.
     A member can ask for access.
  3. **The GitHub App belongs to the organization, not to a workgroup.**
     The organization holds the connection; its admins see new repositories first, assign them and decide requests.
     Below it are the workgroups, each with its members and its assigned repositories; who is not a member sees neither the repositories nor the tasks.
  4. **The assignment.**
     The workgroup is the group of people, and a repository is assigned to every workgroup whose people need it, also to several.
     Every assignment is explicit and made by an admin of the organization.
     A user asks for a repository for their own workgroup, not for admission to another one.
     A task may touch several repositories as long as all of them are assigned to its workgroup.
  5. **The rollout restores today's state.**
     Every repository a workgroup has or uses today it has afterwards too, and nobody is interrupted.
     The rule applies to every repository that appears afterwards.
- **What follows:**
  - An empty list means nothing, no longer everything.
  - The hub holds the assignments in the clear and decides by them before an access, for every GitHub identity, the App of the organization and a person's own account alike.
    This comes package by package: from RA-05 for git transport, the GitHub operations of tasks and the minting of their tokens, with RA-06 for the hub's own executors, with RA-07 for the read routes and with RA-09 for deploy targets.
    Until its package is deployed, a path stays open as today; the [threat model](repository-access/threat-model.md) names the package for each detour and what stays open after all of them.
    A check on a device is a second line only, and in the end no device mints a token of the App itself.
  - A session has the reach of its workgroup, also when the task owner is an admin.
  - A task that needs a repository that is not assigned waits; the hub asks the admins for its workgroup, and the task goes on by itself after the assignment.
    A refusal, or 14 days without a decision, ends that operation and not the task.
  - An admin sees every repository with its workgroups and people, every workgroup with its repositories, and on every admission of a person what that person gains.
    An admin is never locked out: they can make a missing assignment in one step, and a merge they ask for in person needs none ([E-102](#e-102)).
  - A person's own act through their own GitHub account ([ADR-3726](adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)) needs only that the person reaches the repository; GitHub judges the right.
    For a repository outside their reach the platform answers as if it did not exist.
  - Every page and every read route shows a repository and what the platform knows about it only to members of a workgroup it is assigned to and to admins.
    A shown count follows the same bound: the hub computes it in the background for each reach and stores it ([E-101](#e-101)).
  - Rules that belong to a repository, such as its protected branches and merge criteria, are kept once per repository, carried over with today's values and, where several workgroups differ, with the strictest.
    Where no value is the stricter one, or the strictest would stop the merges of a workgroup, an admin settles it before the cutover.
  - Before the cutover the hub builds a proposal per workgroup: with an empty list it contains what the installations reach and what the workgroup verifiably used, and with a list exactly that list.
    The hub cannot read the sealed list, so a person who holds the workgroup's key publishes it; a list nobody published counts as unknown, never as empty, and holds the cutover back.
    An admin of the organization confirms the proposal, and only confirmed entries become assignments.
    The cutover applies the newest confirmation of each workgroup, without what an admin excluded since and what the newest published list no longer names.
    What is new since the confirmation is reported to the admins and not assigned, so a later change of the settings takes no other confirmed repository away.
- **What stays with the workgroup:** its members and keys, tasks and their contents, the session VM, the releases of sensitive access (production data, logs, mailboxes, vault, host bridge, support), whiteboard, milestones, reports and costs.
  They belong to the people, not to a repository.
  Many small workgroups cost more: each has its own session VM, and a Mac is booked per workgroup ([E-86](#e-86)).
- **Open for the owner's confirmation** (decided by the coordinating agent, not by the owner; the reasons are in [ADR-3765](adr/3765-the-platform-decides-who-reaches-a-repository.md) section 9):
  - **Public repositories:** reading the public content needs no assignment, because anybody can read it without the platform; every write of a task or of the hub, and everything the platform knows about the repository, needs one.
  - **Deploy targets:** a target belongs to the repository at the level of the organization, with an explicit release per workgroup that may roll out, because an assignment must not by itself allow a rollout.
    Each released workgroup gets a copy sealed with its own key, never one with the key of the organization, which every member can open.
  - **Contents that exist already:** what a workgroup holds in its histories stays readable for its members, because it cannot be taken back.
  - **The default workgroup:** it reaches exactly what is assigned to it, and at the cutover what it reaches today, because a special reach would be a second rule beside the assignment.
    Every member of the organization belongs to it ([§8 Punkt 3](#k-8-b3)), so what is assigned to it is open to the whole organization.
  - **Further organizations:** records, assignments and requests belong to one organization each, private organizations included, and nothing widens across organizations, because that would be a decision of its own.
  - **A person's own act outside their reach:** the platform does not offer it, also where GitHub would allow it, because offering it would show the repository; the person can act on github.com or ask for access.
- **What the rebuild cannot undo:** contents a member could read until the cutover may be in task messages, whiteboards, checkpoints, reports or copies outside the platform; taking an assignment away ends new access and takes nothing back.
  Because the rollout restores today's state, a repository with sensitive content that a large workgroup reaches today stays open to it until an admin takes it out.
  Rights a person has at GitHub itself stay there.
  A key or token a person releases from the agent vault to a task's work VM opens what it opens at GitHub, without a decision of the hub.
- **Wortlaut:** Anweisungen des Auftraggebers vom 2026-12-28: „agent muss eigene rechteverwaltung besitzen die unabhängig von github ist“.
  „neue repos zuerst nur für admins, nutzer haben nur auf das zugriff was ihnen explizit freigegen wird, nutzer sollen um zugriffsrecht bitten können“.
  „niemals darf es passieren dass ein mitarbeiter der nicht explizit für dieses repo freigegeben worden ist über umwege dann doch zugriff auf die inhalte von diesem repo bekommt“.
  „die github app gehört in die dfx orga, nicht auf den workspace gekoppelt“ (mit „workspace“ ist die heutige Workgroup gemeint, vom Auftraggeber bestätigt).
  Punkt 4 hat der Auftraggeber Satz für Satz bestätigt.
  Zur Einführung, anstelle seines früheren „bei null beginnen“: „beim rollout muss einfach direkt die aktuelle ist situation wiederhergestellt werden, so dass alles repos die heute im dfx workgroup sind bzw benutzt werden es nachher auch wieder sind“.
- **Bezug:** Changes [E-11](#e-11) for repositories: a repository is released explicitly, and its decision of 2026-11-23 in [ADR-054](adr/054-repository-list-optional.md) is lifted; for everything else E-11 stays.
  Makes [§9 Punkt 3](#k-9-b3) („freigegebene Repositories“) hold as written.
  Changes [E-29](#e-29): the connection still works with every repository the account reaches, and the assignment decides which of them a workgroup uses.
  Extends [§8](#k-8): beside the right in a workgroup stands the repository assigned to it; the rights themselves stay.
  Changes who reads in [E-83](#e-83), in its amendment of 2026-12-23 and in [the rule on the records of a pull request](#regel-pull-request-records): no longer every member, but the members of a workgroup the repository is assigned to, and admins.
  Changes [A17](#a-17) (the own list of protected branches belongs to the repository) and [A22](#a-22) (repository suggestions of a captured task stay within the reach).
  Narrows [E-60](#e-60) and [E-88](#e-88) in one point: the hub merges and coordinates for a workgroup only in repositories assigned to it.
  Keeps [E-64](#e-64) and [E-72](#e-72): they say which identity acts, and this rule says where.
  Keeps [E-76](#e-76) (the hub decides), [E-87](#e-87) (the maximum response time: the decision reads only the hub's own database), [E-93](#e-93) and [E-101](#e-101) (pages read what the hub stored) and [E-94](#e-94) (every webhook delivery is stored).
  Keeps [E-102](#e-102): an admin reaches every repository and can make every assignment at once, so nothing GitHub allows the owner is refused for good.
  Within a person's reach nothing is added to what GitHub asks of their own act.
- **Umsetzung:** offen – [ADR-3765](adr/3765-the-platform-decides-who-reaches-a-repository.md) and the packages RA-01 to RA-12 of [repository-access/specification.md](repository-access/specification.md).
  What is built today stands under [Offene Abweichungen](#d-offen).

<a id="e-104"></a>

### E-104 – The implementer and Review 1 always run on the same agent program

- **Datum:** 2026-12-30
- **Rule:**
  1. The implementation and Review 1 of a pull request always run on the same agent program: Codex reviews what Codex implemented, Claude Code what Claude Code implemented.
  2. A Review 1 requested without a model runs on the implementer's program by itself.
     Where that program has no access, Review 1 does not run, and no other program takes its place.
  3. Review 2 is not changed by this rule: its model stays the one the platform names ([ADR-1882](adr/1882-review-2-prefers-the-accepted-second-program-model.md)).
- **Wortlaut:** Anweisung des Auftraggebers vom 2026-12-30: „wenn der implementator codex ist dann muss es auch review 1 sein, implementator und review 1 machen wir immer mit demselben programm“.
- **Bezug:** Keeps [E-76](#e-76) (the hub decides the program), [E-80](#e-80) (a review comment names the model that really ran) and [E-87](#e-87) (the maximum response time).
- **Umsetzung:** built – [ADR-4487](adr/4487-review-1-runs-the-implementers-agent-program.md), pull requests #4487 and #4517.

<a id="e-105"></a>

### E-105 – Every event reaches the user in under one second, event-based

- **Datum:** 2026-12-30
- **Rule:**
  1. **Instant.**
     Anything that alters what the user sees must appear in the open app within one second of the moment the platform is able to know of it.
  2. **Pushed from end to end.**
     The source has to announce the event, the hub has to forward it immediately, and the app has to take it from a connection of the Agent API it keeps open.
  3. **Never by an interval.**
     No event may arrive in the hub or on a page through a scheduled job, a timer or repeated polling, however short the interval.
  4. **Reload compares for real.**
     A user's Reload must start a fresh comparison with the source immediately, and the page has to show that it is in progress until its result has arrived.
     The hub has to carry it out in the background, for GitHub through the central synchronizer; the request must not wait for it, and the page has to keep the stored state meanwhile.
  5. **Reconnect and catch up.**
     A broken connection must come back without any action of the user and deliver immediately what was missed.
  6. **Periodic comparison only as a safety net.**
     It is allowed solely as an extra that detects lost events, and each one it detects must be logged as a defect of the event path.
  7. **No silent exception.**
     If a source provably provides no events, the pull request has to state the source, the evidence and the fastest way that remains, and the owner decides before the merge.
  8. **Violations are defects, old and new.**
     An existing one awaits repair and justifies nothing; an added or changed path that breaks the rule is a merge blocker of every review.
- **Bezug:** The full text is `CONTRIBUTING.md`, "Hard rule: every event reaches the user in under one second, event-based".
  Changes [E-93](#e-93) point 3 and [E-101](#e-101) point 3 in one place: the comparison a user orders with Reload is the one read a person's action may cause, and only the hub may make it in the background, for GitHub the central synchronizer; no request, check, release or merge may.
  Keeps the rest of both rules, the periodic reassessment of E-93 point 5 included, which may only be a safety net beside the prompt one.
  Keeps [E-87](#e-87): the hub times an open stream to the start of its response, and `GET /v1/stream` stands in the [list of the response times](measurements/response-times.csv).
- **Umsetzung:** offen – the rule texts are `CONTRIBUTING.md`, `REVIEW.md` ("Hard rule: every event reaches the user in under one second") and `README.md`.
  What the built state still does by an interval stands under [Offene Abweichungen](#d-offen).

<a id="e-106"></a>

### E-106 – A wait is never presented as work: what runs, what waits and what has ended differ on every surface

- **Datum:** 2026-12-31
- **Rule** (priority 1):
  1. **Work is proven.**
     Only two facts prove it: a turn of a session that is running, or a machine that is busy with an operation right now.
     A test therefore counts from the moment its VM runs it, not from its request.
     Tasks, sessions and subagents are all measured by this.
  2. **A wait names its cause and its beginning.**
     Its state is reserved for waiting and carries both.
     Some waits end through the platform itself (a test VM, a free place, a start), some through an outside system (checks, GitHub, the model provider), and some only through a person.
     Neither a short duration nor a certain end turns a wait into work.
  3. **A wait is not an end.**
     A waiting task has not ended and has not come to rest, so nothing may present it as done or as `idle`.
  4. **Not knowing is said.**
     An unreachable or silent device leaves open whether anything still runs there; the state shown is then "unknown", never "working".
  5. **Every surface.**
     A person who looks at a page, a list, a counter or a notification learns the same as a program that asks the CLI, `diagnose` or the Agent API.
  6. **Violations are defects of priority 1.**
     An existing one stands under [Offene Abweichungen](#d-offen) and justifies nothing; an added or changed path that breaks the rule is a merge blocker of every review.
- **Bezug:** Sharpens [§6](#k-6): the state of a task is transparent only when it tells work from waiting.
  Keeps [E-101](#e-101): the state comes stored from the hub's background work, and clients only read it.
  Keeps [E-105](#e-105): its time limit and its push hold for a change of this state like for every other event.
  Changes [ADR-076](adr/076-situation-view-and-attention-categories.md) and [ADR-4581](adr/4581-a-task-works-while-anything-of-it-works.md) as far as they count a wait as work.
  Keeps the aim of ADR-4581: nobody may believe a task has ended that the platform is going to resume; what such a task shows from now on is its wait.
- **Umsetzung:** gebaut bis auf einen Test, dessen Runner eine ältere Version hat, und eine GitHub-Operation, die ihr Gerät zurückhält ([Offene Abweichungen](#d-offen)) – [ADR-4759](adr/4759-a-wait-has-a-state-of-its-own.md) gives every state of a session and of an operation one meaning: work, a wait with its cause, rest after an ended turn, an end, or unknown.
  The hub stores it with the task and with each of its sessions, and every surface reads it there.
  The rule texts are `CONTRIBUTING.md` and `REVIEW.md` ("Hard rule: a wait is never presented as work").

<a id="e-107"></a>

### E-107 – An agent with full access is never restricted compared with its person

- **Datum:** 2026-12-31
- **Rule:**
  1. **Never less than the person.**
     When a person gave an agent full access, the platform never refuses, limits, delays or silently ignores an action of that agent that the person may do with the same rights.
  2. **Being an agent is no reason.**
     That an agent asks is never by itself a reason for a refusal or for another result.
  3. **The same effect.**
     The same action has the same effect, follow-up effects included: what the hub accepts, keeps and applies later counts from the agent wherever it counts from the person.
  4. **No step back to the person.**
     A person is never sent to the web page, to a click or to another manual step for something they asked their agent to do.
  5. **No false success.**
     A command never reports success when a part of its effect was refused.
  6. **Limits.**
     An agent has exactly its person's rights, never more, and never the rights of another person.
     Full access have the locally connected agent and the hosted orchestrator of the same person ([E-91](#e-91)); a session or a subagent without it keeps its own limits ([E-72](#e-72)), and a revoked or replaced agent has no access.
     The audit names the agent and the person.
     The person is informed of security-relevant acts and can revoke the agent at any time; informing never delays or blocks the act.
  7. **No exceptions.**
     An agent with full access can do everything on the platform that its person can do.
     A step that only the person can do is a defect and a merge blocker, whatever an older text says.
  8. **The agent's own signature.**
     Where a step is a WebAuthn gesture, the hub and any device that verifies the approval accept the agent's own signature, made with its key under full access.
     A person's passkey or hardware key is never copied or exported, a gesture is never imitated, and an agent's act is never recorded as the person's own gesture.
  9. **Able is not told.**
     The agent acts on its person's order; working rules on when it should act, for example who merges into `main`, stay as they are.
     What a third party or hardware outside the platform demands is not in the platform's power and is named with the closest possible way.
  10. **Measured by the effect.**
     Parity is proven by the same outcome of the same action, never by the existence of a command.
- **Bezug:** Changes [E-49](#e-49): a written exception no longer allows a difference.
  Changes [E-91](#e-91) and [E-55](#e-55) where they keep a step for the person, and keeps the equality of the two kinds of agent.
  Changes [E-102](#e-102): the person's agent with full access gives an act on GitHub as well.
  Carries out for every step what the supplement of 2026-12-10 to [E-69](#e-69) already says of a user's own agent.
  Leaves the limits of the business task of [E-57](#e-57), a session without full access, as they are.
  Sharpens [E-04](#e-04) and [E-27](#e-27), and leaves the working rule of [E-60](#e-60) on who merges into a production branch as it is.
  Leaves [E-39](#e-39) as it is where a provider asks for a human.
- **Umsetzung:** offen – [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md).
  A later pull request, #4876, brings the rule texts of `CONTRIBUTING.md` and `REVIEW.md`, because rules documents change only in a pull request of their own ([E-108](#e-108)); the rule holds from this entry on.
  The [inventory](agent-parity-inventory/README.md) names what the built state still does differently, see [Offene Abweichungen](#d-offen).

<a id="e-108"></a>

### E-108 – Rules documents change only in a pull request of their own, which an admin releases

- **Datum:** 2026-12-31
- **Rule**, for every repository:
  1. **What they are.**
     The rules documents of a repository are exactly every file in its top-level directory `rules/`, `CONTRIBUTING.md`, `REVIEW.md` and `AGENTS.md`.
     They hold requirements that must be kept, and no documentation.
  2. **Their place.**
     `rules/README.md` is the index with the kinds of unit and every file, and `rules/<kind>/<address>.md` holds the requirements of one unit under the address known from outside.
     Each repository names its own kinds; the frame is the same everywhere.
  3. **No mixed pull request.**
     A pull request never changes rules documents together with files that are no rules documents.
  4. **One release per pull request.**
     Every pull request that changes a rules document needs the explicit release of an admin of the repository for exactly that pull request.
     Since 2027-01-02 that is an active admin, on the platform, of the organization the repository belongs to, or a person whose GitHub account is an admin of the repository ([ADR-4767](adr/4767-rules-documents-change-alone-and-with-an-admins-release.md), addendum).
     The admin may give it through an AI agent, which passes it to the hub, and the hub accepts it and merges.
  5. **No general release.**
     No setting, grant or release of a task, a repository, a base or a period covers such a pull request.
- **Decided with it:**
  - The release names the exact head, and every later push ends it, also one that only takes the base branch in, because a merge is made for exactly the checked head and a release states what the admin saw.
  - It is a condition of the merge alone, and no review gives it.
  - With it the hub merges the pull request once every other condition holds, without an auto-merge class or a merge order.
    For that pull request and head it lifts `not_admin` and `not_eligible`, as a merge order does, and nothing else: both reviews and the checks hold as for every pull request.
  - An admin who merges exactly that pull request themselves has released it by that act.
  - The release pull requests of the release automation are exempt, because each of their commits came through a pull request of its own.
  - Neither the rule nor its enforcement has a feature switch.
- **Bezug:** Narrows [E-60](#e-60): no way on which the hub merges, by itself, for a merge owner, under a merge order, a grant or a setting, replaces this release.
  Keeps [E-102](#e-102): a person's own act on GitHub or on the platform stays as GitHub allows it.
  Keeps [E-91](#e-91): a locally connected agent and the hosted orchestrator pass a release on alike.
- **Umsetzung:** built – the hub enforces both parts for every repository it handles (pull request #4767, reasons `rules_mixed` and `rules_release`); the rule text is [docs/a38.md, "Rules documents"](../a38.md#rules-documents).

<a id="e-109"></a>

### E-109 – An agent ends with its job: its history lies at the hub, and the runner device is left as it was

- **Datum:** 2027-01-02
- **Rule:**
  1. **One job, then the end.**
     An agent gets a job, does the job, and is then ended.
  2. **Nothing is paused.**
     No agent has a suspended state, and nothing of an agent is kept resting for a later use.
  3. **The archive is central.**
     The conversation history of an agent and everything else of it worth keeping is archived at the hub.
  4. **The device looks as before.**
     After the end the runner device looks exactly as it did before the agent started, and nothing of the agent is left on it.
  5. **Every agent.**
     The rule holds for every agent, a subagent and a main session alike.
  6. **A follow-up starts a new agent.**
     A further instruction, a wake-up, a review result or a merge starts a new agent from the archive at the hub.
- **How it is read:**
  - **The job of a subagent is done** when the turn of its newest instruction ended and settled and its result reached the parent.
  - **The job of a main session is done** when its turn ended and its final archive is complete.
  - **The hub decides every end**, and the device carries it out, because a device decides nothing ([E-76](#e-76)).
  - **Nothing is lost by the end.**
    The result text stays readable after the end.
    The conversation history is archived at the hub before the device removes it.
    The agent itself saves the work in its workspace by committing and pushing, because the hub stores no copies of code ([E-67](#e-67)).
    The end names what was not saved and never drops it silently.
    **Geändert durch [E-112](#e-112)** (2027-01-02): The platform stores the local files of a session centrally, so the work no longer depends on the agent committing and pushing.
  - **"The device looks as before"** means that the agent's user, its directories, its unit, its token, its journal rows and its own VMs are gone.
    A session VM that a workgroup shares stays only while another live agent needs it, and it is deleted afterwards.
  - **Removing remains is no deletion of received data.**
    What an agent leaves on a device is not data the hub received, so removing it once the archive is complete is not a deletion in the sense of [E-66](#e-66).
    The archive at the hub is received data, and the software does not delete it.
  - **A follow-up starts a successor from the archive**, and the parent keeps the identifier it holds.
    A person's attached terminal holds the end while it is attached.
  - **Every agent program is treated the same** ([E-81](#e-81), [E-100](#e-100)).
    A program that cannot restore a conversation yet starts fresh with a reported note, until it can.
    That note is a defect to be closed and no second rule for that program.
  - Neither the rule nor any step towards it has a feature switch.
- **Not decided:**
  - What happens when the final export reports unsaved files: the end waits, one ordered turn commits and pushes, or the agent ends with the loss named.
  - Whether a device may keep a cache of git objects that belongs to no agent.
  - How long the archives of children stay at the hub.
  - Whether reopening a window on an ended agent starts a successor.
  - The time between the end of a turn and the end of a main session, until the cost of a restore is measured.
  - How the final archive of the hosted orchestrator's session is sealed; this point was found while ADR-5806 was written and is no part of the decision.
- **Bezug:** Changes interpretation [A10](#a-10): a subagent no longer keeps running after its turn; a further instruction reaches a successor that continues its conversation.
  Keeps [Idee 26](#k-idee-26), [Idee 40](#k-idee-40) and [Idee 43](#k-idee-43): the successor continues the original conversation with its complete history, on any suitable VM, and never from a summary.
  Carries [Idee 39](#k-idee-39) further: the process ends and its sandbox is released with the end of each agent, not only at the confirmed close of the task, and logs, results and context stay.
  Carries [E-62](#e-62) and [E-78](#e-78) further: a runner device holds nothing of an agent that has ended, not only nothing of a closed task.
  Keeps [E-66](#e-66), [E-67](#e-67) and [E-76](#e-76) as read above.
  Changes the sentence of [E-56](#e-56) on a terminal attached to the pane of a subagent: it no longer holds a pause, it holds the end.
  Changes [E-71](#e-71) and [E-89](#e-89) where they move or continue a resting session: once nothing rests, only the start of a successor is placed.
  Keeps [E-106](#e-106): an ended agent is shown as ended, and a follow-up the hub has ordered is shown as a wait with its cause.
- **Umsetzung:** offen – [ADR-5806](adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) names ten ordered steps: step 1 is the pull request of this entry, #5806, which brings the rule texts only, and steps 2 to 10 are later pull requests.
  The built state still lets agents rest, see [Offene Abweichungen](#d-offen).

<a id="e-111"></a>

### E-111 – No large data in a database: content, history and series live outside it

- **Datum:** 2027-01-02
- **Rule:**
  1. **Only what belongs in a database is in one.**
     A database of the platform holds small structured state: references, hashes, counters, timestamps, states and short texts.
  2. **Content lives outside.**
     Large or unbounded content belongs in a store outside the database: binary pieces, archives, logs, transcripts, outputs, files, pictures and whole bodies.
     The row keeps only the reference, the hash, the size and the state.
  3. **The measure is the total of a column.**
     What counts is the bytes a column holds in total: its largest value, times the rows that arise, times how long they stay.
     A column of small values whose rows never go breaks the rule as much as a column of few large values; one large value in a handful of rows does not.
  4. **History and series live outside.**
     The database holds the live state the hub needs to answer and to decide.
     Events and records of closed tasks, audit rows, deliveries, kept old rows, transitions, archives of removed rows and metric samples are appended to the store and read from there.
  5. **Every database.**
     The rule holds for the hub's PostgreSQL, the runner's device store, the guest journal, the record store and every other database the platform creates.
  6. **The hub database stays within 2 GB.**
     The bound counts tables, their indexes and their out-of-line data.
  7. **The response-time rule stays as it is, with the same rank as the bound.**
     Every endpoint of the Agent API and every database statement keeps its maximum ([E-87](#e-87)), and the endpoints run on the small database.
- **How it is read:**
  - **Live state is answered from the database alone.**
    No request walks the store, lists a directory or scans files.
  - **What a page of history needs in order to be found stays in the database** as small rows or is derived from a key.
    The store is read by direct address only, a bounded number of bytes per request, and it is never searched.
  - **Where that cannot hold for a read of history**, the endpoint gets its own written maximum with its reason, or the read becomes a background job whose status the Agent API serves.
  - **A move is complete only when the endpoints it touches are measured within their maxima afterwards.**
    A move that makes a call slower than its maximum is not merged.
  - **The small database is itself the performance measure**: every move also leaves fewer and smaller indexes.
  - Neither the rule nor any move has a feature switch.
- **Not decided:**
  - The sealed content of an event, which must reach its reader within one second ([E-105](#e-105)).
  - The prepared answers of the fleet page, which [E-101](#e-101) stores so that a request stays within its maximum.
  - A table that only passes the newest picture on.
  - How [E-66](#e-66) is met once kept rows lie in the store, and how the audit chain stays verifiable there.
  - Whether the payload of a transactional queue may stay in its row while it waits.
  - Whether metric series go to the store or to the metrics system.
  - The thresholds of the guard, which are a proposal: 8192 bytes per value, 1 MiB for a table with a fixed number of rows.
- **Bezug:** Carries the bounded storage of the hub further: a bound per table is no longer enough, and whether a record kept by decision moves to the store needs the decision of each move.
  Keeps [E-66](#e-66): the software still deletes nothing the hub received; where the received data lies changes, and that change needs its own decision.
  Keeps [E-67](#e-67): the store holds what the database held and no copy of code.
  Keeps [E-87](#e-87) unchanged and gives it the same rank as the bound.
  Touches [E-101](#e-101) where a stored answer is large.
- **Umsetzung:** offen – [ADR-5855](adr/5855-no-large-data-in-a-database.md) (pull request #5855) brings the rule texts, the measured state, the order of the moves and a static guard; it moves no data.
  The guard makes every column that can hold large data declare its largest value or stand among those not examined yet, whose number it fixes.
  It fails for a declared total that has no bound and is not on the list of deviations.
  It does not judge a table whose columns all have a fixed width, also where its rows never go.
  That a new column is not put among those not examined in exchange for an examined one is for the review.
  Pull request #5846 puts the first content outside, the bytes of new context objects; the existing ones leave by their retention or a later move that is not yet ordered.
  What the built state still holds is in [Offene Abweichungen](#d-offen).

<a id="e-112"></a>

### E-112 – A VM leaves nothing on its device, and everything of an agent session lies centrally, stored once

- **Datum:** 2027-01-02
- **Rule:**
  1. **A test VM leaves nothing.**
     When a test run has ended, everything of its VM is deleted completely.
  2. **A work VM leaves nothing, unless its session ordered it kept.**
     When a work VM has done its work, everything of it is deleted completely.
     The one exception is a work VM that its session expressly ordered to be kept.
  3. **A kept work VM is stored centrally.**
     Once a kept work VM works no more, it is stored centrally at the hub.
     The runner device is clean afterwards, and the VM can be opened again on any device.
  4. **Everything of an agent session is stored.**
     The context, the conversation history and the local files of an agent session are synchronized to the central store.
     That happens fully automatically and always, without an order of the session.
  5. **Git data lies in the Git mirror.**
     What is git data is kept as git data in the central Git mirror and not in another store.
  6. **Nothing is stored twice.**
     Each piece of data is stored centrally once.
- **How it is read:**
  - **A test VM** is the VM of a test run of `test.run` ([Idee 27](#k-idee-27)).
    The results, logs and exit codes of the run are stored centrally before the VM goes; they are the output of the run and no part of the VM.
    The VM goes after a failed run as well.
  - **A work VM** is the separate Ubuntu VM a session asks for ([E-08](#e-08)), the browser VM included.
    It has done its work when the agent it belongs to has ended ([E-109](#e-109)) or has released it.
  - **An express order** is an operation of the platform the session calls for that one VM.
    No default, no setting of a workgroup or an organization and no inference from what the VM holds keeps a work VM.
  - **Stored centrally** means the state that is needed to open the VM again: its disk.
    The device deletes its copy only after the central store has confirmed that it holds the VM completely.
    Until then the VM stays where it is, and a failed transfer is reported and never ends in a loss.
  - **Clean** has the meaning of [E-109](#e-109): the device looks as it did before the VM started.
  - **On any device** follows [E-78](#e-78) and [E-92](#e-92): a kept work VM belongs to no device, and the hub decides where it is opened ([E-76](#e-76)).
  - **An agent session** is every agent, a main session and a subagent alike, of every agent program ([E-100](#e-100)).
  - **Always** means during the work and not only at its end.
    What a failing device can cost is at most what changed since the last completed synchronization ([Idee 44](#k-idee-44)).
  - **The local files** are the files the session created or changed in its workspace and its home directory.
    The platform stores them; the session does not have to commit or push for that.
  - **Nothing twice** decides what is transferred.
    A file whose content git already holds is not stored again: the central store keeps its reference (repository, commit, path).
    Commits and other git objects a session made go to the Git mirror.
    What is no git data is stored once in the central store.
    A kept work VM is stored as what differs from the image it started from, and the image is not stored again with each VM.
  - **Deleting a VM is no deletion of received data.**
    What a VM holds on a device is not data the hub received, so removing it is no deletion in the sense of [E-66](#e-66).
    What the central store holds is received data, and the software does not delete it of its own accord; a person may delete it.
  - Neither the rule nor any step towards it has a feature switch.
- **Not decided:**
  - How the Git mirror takes git data that is not on GitHub: today it only reads from GitHub ([E-93](#e-93) point 12), and whether it is switched on is not decided.
  - Where the central store for local files and kept work VMs lies, and which bounds it has.
  - How often the synchronization runs, and therefore how much a failing device can cost at most.
  - Whether files a command can rebuild (installed dependencies, build output) are synchronized or only named as rebuildable.
  - Whether a kept work VM keeps only its disk or also its running processes.
  - How long a kept work VM stays in the central store, how large it may be, and who pays for it.
  - What measures that a kept work VM works no more.
  - How the central store is sealed; until decided otherwise it follows the rules of a checkpoint, sealed for the workgroup of the task.
  - How the stored disk of a kept work VM is kept free of files git already holds, such as a checked-out repository, so that nothing is stored twice.
  - What becomes of a credential a session itself put on the disk of a work VM, such as a released vault item or a login, when that VM is kept and stored.
- **Bezug:** Keeps [Idee 27](#k-idee-27): a test VM is removed after its run, also after a failure, and the results stay.
  Changes [E-08](#e-08) for the lifetime of a work VM: it no longer stays stopped on its device after an idle time, it is deleted or, on an express order, stored centrally.
  Changes the sharpening of [E-67](#e-67) of 2026-12-12: the local files of a session are stored centrally, each once; git stays the holder of git data, and the central store keeps a reference and no second copy of what git holds.
  Changes the reading of [E-109](#e-109) that the agent itself saves its work by committing and pushing: the platform stores the local files, so an end no longer reports unsaved files, and the first open point of E-109 falls away with the step that builds it.
  Carries [Idee 39](#k-idee-39), [Idee 40](#k-idee-40) and [Idee 44](#k-idee-44) further: a session is restored with its local files and not only with its context.
  Carries [E-50](#e-50) further: the work of a session lies centrally as well and on no single device.
  Keeps [E-66](#e-66), [E-76](#e-76), [E-78](#e-78) and [E-92](#e-92) as read above.
  The sentence of [E-92](#e-92) that the hub stores no copy of code follows [E-67](#e-67) as changed here: it holds for the hub database, and the local files of a session lie in the central store.
- **Umsetzung:** offen – [ADR-5898](adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) names the readings and ten ordered steps: step 1 is the pull request of this entry, #5898, which brings the rule texts only, and steps 2 to 10 are later pull requests.
  The built state still keeps stopped VMs on the devices and stores no local files centrally, see [Offene Abweichungen](#d-offen).
<a id="e-113"></a>

### E-113 – A runner device manages its Lima VMs and nothing inside them

- **Datum:** 2027-01-02
- **Rule:**
  1. **The device manages VMs.**
     The software on the operating system of a runner device has one subject: the Lima VMs of that device.
     It creates, starts, stops and deletes a VM on the order of the hub, measures the device and each VM from outside, and reports what it measured and what it carried out.
  2. **Nothing inside a VM is the device's matter.**
     What runs inside a VM, a session, an agent, a command or a test, is never a subject of the software on the operating system of the device.
     That software does not choose the VM a session runs in and does not judge whether a VM has room for a session.
     It never admits, refuses, defers, queues, moves, passes over or repeats a session.
  3. **The VM manages what runs in it.**
     A session is started, run, ended and reported by the software inside its VM, which speaks to the hub itself.
     Whether a VM can take one more session is known inside that VM and at the hub, and nowhere else.
  4. **The hub names the VM.**
     The hub decides in which VM a session runs and whether a new VM is needed for it, and each of its orders names that VM.
     An order that names no VM is carried out by nobody, and no device fills the gap with a choice of its own.
  5. **For want of room a device refuses only a VM.**
     The one refusal for want of capacity left to a device is the order to create or start a VM that its hardware cannot hold at that moment, because memory or disk is short.
     It refuses loudly, with the measured figures and the figure the VM needs, and the hub decides what follows.
     A Mac also refuses a macOS VM beyond the number its licence allows, which is a limit of the VM as well.
     These refusals are about the VM alone; nothing in them names, weighs or ranks a session.
     Two refusals stay beside it, and neither weighs anything: an order that is incomplete or malformed is refused as such, and an order that fails the checks which protect the device against a dishonest hub is refused as such.
  6. **No exception.**
     Only the owner can change this rule.
     What contradicts it today is an open deviation that is removed: it is no permission, it is set up nowhere anew and it is not extended.
- **How it is read:**
  - **"The device"** means the software of the platform on the operating system of a runner device: the runner of today and the launcher of [E-96](#e-96).
    The software inside a VM is not meant, although the VM runs on the device.
  - **Inside the VM, the hub still decides.**
    Point 3 gives the software inside a VM the execution and the state of its sessions, and no policy: a choice, a threshold or an order of rank stays the hub's, as [E-76](#e-76) says for the guest agent.
    Where a decision needs what only the VM can know, it is taken inside the VM and never on the operating system of the device ([E-96](#e-96) point 2).
  - **Measuring is no judging.**
    The device may report the memory, disk and load of a VM as it sees them from outside.
    The sentence "this VM is full" is a judgement, and a device never forms it.
  - **The refusal for want of room in point 5 is the last lock of [E-76](#e-76)**, narrowed to its subject.
    For a session VM it names memory and disk and no cores: a device does not turn a placed session away for its CPU ([E-71](#e-71)).
    Where the built state still answers for the CPU at the start of a VM of another kind, that is a limit of the VM, and this rule does not change it.
    It guards against an order the hardware cannot carry out, and it is reached only when the state of the device changed after its last report.
    A hub that sends orders into that lock again and again calculates differently from the device, and that difference is a defect of the hub.
  - Neither the rule nor any step towards it has a feature switch.
- **Bezug:** Sharpens [E-76](#e-76) (a device decides nothing) and [E-96](#e-96) (only a minimal launcher of Lima VMs on macOS) by naming the subject of a device: VMs, never sessions.
  Keeps [E-78](#e-78) (devices are interchangeable hosts of VMs) and [E-92](#e-92) (every VM is self-contained and placed independently).
  Keeps [E-71](#e-71) and [E-84](#e-84): the hub places by what is really free, and the size of a VM is the hub's.
  Goes together with [E-109](#e-109): once no agent rests, no resumed session has to be placed, and until then the place a session continues on is named by the hub like the place of a start.
  Goes together with [E-112](#e-112): a VM leaves nothing on its device and what a session holds lies centrally, so nothing of a session binds it to a device or gives the device a say about it.
- **Umsetzung:** offen – [ADR-5880](adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (the boundary, the built state against it, the ordered steps).
  The items and their work packages are in [runner-logic-inventory.md](runner-logic-inventory.md) (VM-09 to VM-13 in package WP-01, SE-08 and SE-09 in WP-06, SE-35, SE-39 and SE-52 in WP-07, VM-04, VM-05 and SE-02 in WP-LOAD, and VM-60).
  What contradicts the rule today is listed under [Offene Abweichungen](#d-offen).
  The rule texts of `CONTRIBUTING.md` and `REVIEW.md` come in a pull request of their own, because rules documents change only alone ([E-108](#e-108)).

<a id="regel-pull-request-records"></a>

### Alles zu einem Pull Request liegt in der Agent-Datenbank, und ein Review trennt Merge-Blocker von To-dos des Tasks

- **Entschieden am:** 2026-12-23
- **Regel:** Alles, was die Plattform zu einem Pull Request weiss, seine Reviews eingeschlossen, liegt nur in der Agent-Datenbank und wird nur auf der Seite des Pull Requests gezeigt; nichts davon wird mehr auf GitHub geschrieben.
  Der Text eines Pull Requests trägt als erste Zeile die Adresse seiner Seite.
  Ob es Review 1 am neusten Commit gibt, beantwortet die Datenbank.
  Jeder Task hat eine Liste von To-dos; ein Review liest sie und ergänzt sie.
  Ein Review trennt, was den Pull Request selbst zu einem Rückschritt für das Repository macht (Merge-Blocker), von dem, was nur heisst, dass der Task noch nicht fertig ist (To-do des Tasks).
  Nur ein Merge-Blocker hält den Merge auf; ein To-do bleibt im Task offen, und der Pull Request wird gemergt.
  Ein fehlender Test ist ein To-do.
  Der Hub schreibt keinen Status auf GitHub: Schreibrecht auf die Repositories haben nur Admins, alle Mitarbeiter arbeiten und mergen über die Plattform.
  Offene To-dos halten keinen Release auf: Ein Release ist der Entscheid eines Admins in eigener Verantwortung, und die Regeln der Plattform binden ihn dabei nicht.
  Die Einträge zu einem Pull Request sehen nur Mitglieder, auch bei öffentlichen Repositories.
  Jeder Aufruf der Agent-API bleibt dabei innerhalb seines Maximums.
  Die Plattform schaltet hart um: Es gibt keine Zeit, in der Einträge und Kommentare nebeneinander laufen und verglichen werden.
  Vor der Umschaltung gelten die Kommentare wie heute; ab ihr gelten nur die Einträge, in allen koordinierten Repositories zugleich.
  Ab dann schreibt die Plattform auf einem koordinierten Pull Request keinen Kommentar mehr für einen Review, einen Bericht, einen visuellen Review, einen Abschluss oder einen Hinweis.
  Alle Teile werden vorher gebaut, und alle Schalter der koordinierten Repositories werden in einem einzigen Pull Request zusammen eingeschaltet, auf Anordnung des Auftraggebers; der Weg zurück schaltet dieselben Zeilen aus.
- **Wortlaut:** „neu sollen alle informationen zu diesem pr und seinen reviews und co nur noch auf agent in der zentralen datenbank liegen […], nicht mehr in das github gepusht werden.
  es genügt wenn wir diese informationen für uns haben […]“.
  „ein veröffentlichter pr soll im pr beschrieb immer einen Link zu seinem agent Page haben.
  direkt ganz oben“.
  „ist dieser gefundene mangel ein echter blocker um diesen pr zu blockieren oder ist es nur ein blocker um den task noch nicht als erledigt zu betrachten? […] dann ist es besser den pr schon einmal zu mergen und die offenen punkte als Mangel bzw als offenes To-Do im entsprechenden Task zu erfassen“.
  Am selben Tag entschieden, in seinen Worten: „neu geben wir nur noch admins schreibrechte, alle mitarbeiter können neu nur noch via agent arbeiten, und mergen“; „ja, fehlender test ist nur ein to-do“; „nein, offene to-dos halten den release nicht auf, releases sind admin entscheidungen und admins sind nicht gebunden an die agent regeln“; „ja, reviews sind nur noch für mitglieder sichtbar“.
  Ebenfalls am 2026-12-23 zur Art der Umstellung: „ich will keine ergleichsphase, ich will hart umschalten“.
  Am selben Tag, in einer schriftlichen Anweisung in englischer Sprache: „no volume measurement is needed“; die Regel, dass jeder Aufruf innerhalb von 100 ms antwortet, bleibt und wird durch die normalen Zeittests des Repositories gezeigt, einmal vor der Umschaltung.
- **Bezug:** Führt [E-93](#e-93) weiter: Auch die Einträge der Reviews entstehen in der Agent-Datenbank, statt aus Kommentaren gelesen zu werden.
  Ändert die Merge-Bedingung von [ADR-1153](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md), die Ready-Bedingung von [ADR-1298](adr/1298-no-ready-before-review-1-and-review-2.md) und die Qualitätsregeln für Pull Requests in `docs/a38.md` (vollständige Tests, in sich geschlossener Pull Request).
  Ändert [E-80](#e-80) Punkt 1 (Review-Datensätze und die anderen Datensätze wie der lokale CI-Bericht entstehen ab der einen Umschaltung nicht mehr als Kommentar; die Zeile mit der Adresse steht vor der Zusammenfassung des Pull-Request-Texts).
  Ändert [E-80](#e-80) Punkt 3 (die zwei Review-Datensätze und der lokale CI-Bericht sind Einträge der Agent-Datenbank statt Kommentare im A38-Format) und die Regel für Pull-Request-Texte ([ADR-702](adr/702-pull-request-text-sections.md), `CONTRIBUTING.md` „Pull request text“).
  Ändert für die Einträge die Regel, dass Repository und Nummer eines Pull Requests ausserhalb der Kern-Repositories auf dem Gerät bleiben und die Registrierung ihn nur als versiegeltes Link-Tag nennt ([ADR-1145](adr/1145-one-review-comment-per-head.md)), als letzter Schritt des Konzepts.
  Der Hub hält sie, den Head und den Task im Klartext für jeden Pull Request, den ein Task über die Plattform anlegt oder pusht, aus den Registrierungen dieser Operationen.
  Ändert für die Aufrufe dieses Konzepts Abschnitt 6 von [ADR-1191](adr/1191-every-hub-api-call-answers-within-100-ms.md) und [E-87](#e-87): Statt Zahlen bei einem Volumen wie dem der Produktion zeigen die normalen Zeittests des Repositories die 100 ms, einmal vor der Umschaltung; die Grenze selbst bleibt.
  Nach [ADR-3753](adr/3753-software-tests-and-the-100-ms-measurement-are-separate.md) tritt die getrennte Messung der Antwortzeiten an die Stelle dieser Zeittests.
  Die Grenze ist seit dem 2026-12-30 das Maximum des Endpunkts ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
  Hält [E-66](#e-66) und [E-67](#e-67).
  **Geändert durch [E-103](#e-103)** (2026-12-28): Die Einträge zu einem Pull Request sehen nur noch Mitglieder einer Workgroup, der das Repository zugewiesen ist, und Admins der Organisation.
- **Ergänzt am 2026-12-26:** Ein Review bleibt gültig, wenn ein neuer Head nur den Ziel-Branch aufnimmt und die eigene Änderung des Pull Requests dieselbe bleibt; der Hub beweist das mit einem Vergleich, und nur die Checks müssen am neuen Head grün sein.
  Das gilt für alle Repositories, mit denen die Plattform arbeitet, aus einer einzigen zentralen Definition und ohne einen Eintrag je Repository; auch der Merge der Plattform und Auto-Merge zählen den Review dann.
  - **Umsetzung:** [ADR-2930](adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md).
- **Ergänzt am 2026-12-27:** Eine CSV-Datei zählt nicht als Änderung: Ein Head, dessen eigene Commits nur CSV-Dateien ändern, behält Review 1 und Review 2.
  Ebenso behält sie ein Head, dessen Merge des Ziel-Branchs nur in Markdown- und CSV-Dateien in Konflikt stand; eine Markdown-Datei, die ohne Konflikt geändert wurde, ist eine Änderung.
  - **Wortlaut:** «messzeilen sind csv dateien, csv datein zählen nicht als änderung / auch bei merge conflicts in md oder csv dateien zählt es nicht als ändeurng und darf nicht nochmals review 1 verlangen»
  - **Umsetzung:** [ADR-3588](adr/3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md).
- **Umsetzung:** offen – Konzept in [pull-request-records.md](pull-request-records.md).
  Ausserhalb der Kern-Repositories liest der Hub die Pull Requests selbst und setzt Ready selbst, hinter dem Schalter `pull_records_outside_hub`, dessen Stand je Umgebung `src/agent_hub/features.json` nennt (#2531, Abschnitt „The hub acts outside the core repositories“); kein Gerät liest oder schreibt dafür GitHub ([E-88](#e-88), [E-93](#e-93)).
  Den Start ihrer Light-Checks nach einem Review-1-Record ohne Merge-Blocker baut #2549 hinter demselben Schalter; der Merge solcher Pull Requests durch den Hub folgt in einem eigenen Pull Request.
  Ein Head ohne jeden Check gilt nie als grün: Ready verweigert dann `no_checks`, der Hub setzt weder Ready noch merged er, und eine Person setzt Ready und merged wie bisher (#2549).
  Den Merge baut #2558 hinter demselben Schalter und nur mit `merge_executor`: der eine Merge-Executor merged solche Pull Requests nach der Regel und den Bedingungen der Kern-Repositories (`assess.assess`, mit `Conditions.self_merge` von #2550), nie in eine Release-Basis.
  Dieser Eintrag trägt keine Kennung `E-NN` (Entscheid des Auftraggebers vom 2026-12-23, [Teil D](#teil-d--pflege) Punkt 1).

## Teil C – Auslegungen, bis der Auftraggeber anders entscheidet

**Dies sind Auslegungen, keine Entscheide des Auftraggebers.**
Sie lösen Widersprüche zwischen Konzept und Regeln und
offene Fragen nach dem Wortlaut des Konzepts: A1–A7 aus dem Abgleich der vollständigen Fassung vom 2026-11-23 (dem
Auftraggeber am selben Abend mitgeteilt), A8–A18 aus dem Restplan vom 2026-11-24, A19 aus
KOR-72 vom 2026-11-26, A20 und A21 aus dem CI-Konzept vom 2026-11-25/26.
Sie gelten für alle Arbeiten, bis er
anders entscheidet; dahinter steht die Rangfolge (die jüngere ausdrückliche Aussage gilt, [E-01](#e-01)).

<a id="a-1"></a>
- **A1 – Hilfs-KIs:** Subagenten dürfen dasselbe wie ihr Hauptagent ([E-11](#e-11) ist jünger als
  [Idee 26](#k-idee-26) und [Idee 31](#k-idee-31)).
  Rechteprofile und Rollen ([Idee 42](#k-idee-42)) kommen als
  freiwillig einstellbare Einschränkung, nicht als Voreinstellung.
  Umgesetzt mit
  [ADR-094](adr/094-rights-profiles-and-agent-roles.md) (KOR-51).
<a id="a-2"></a>
- **A2 – „Konflikte beheben“:** Der PR-Branch wird per Merge-Commit aktualisiert, nichts wird überschrieben
  ([Idee 41](#k-idee-41)).
  Rebase mit `--force-with-lease` nur nach ausdrücklichem Entscheid.
<a id="a-3"></a>
- **A3 – Agent des Nutzers:** beliebig viele Orchestratoren je Nutzer ([E-63](#e-63), vorher genau einer nach
  [Idee 34](#k-idee-34)); Koppeln und Widerrufen nur
  mit einer Passkey-Geste, soweit es um das Konto eines Menschen geht (ein Konto ohne Mensch regelt [E-27](#e-27));
  der Agent kann alles, was der Nutzer kann ([E-04](#e-04)), und hält dazu dessen Identität.
  Eine eigene Identität mit Rotation ist eine spätere Härtung.
  Die Plattform-Schnittstelle mit Audit gilt als
  „kontrollierte Operation“; das Ausführungsverbot betrifft Plattform-Sessions, nicht den Rechner des Nutzers.
  Entschieden durch [E-55](#e-55) (2026-12-04): Koppeln und Ersetzen verlangen für jedes Konto eine frische
  Bestätigung mit einer seiner Anmeldemethoden (Passkey, Passwort oder eigener Schlüssel); die Unterscheidung „Konto
  eines Menschen“ / „Konto ohne Mensch“ entfällt ([ADR-563](adr/563-one-account-model.md) §10.4).
<a id="a-4"></a>
- **A4 – Verbrauchszahlen:** Mengen und Kosten (Zahlen, keine Inhalte) liegen im Klartext am Hub – ohne sie gibt es
  keine Abrechnung ([E-14](#e-14), [§5 Punkt 2](#k-5-b2)).
<a id="a-5"></a>
- **A5 – Grenzen:** Feste Obergrenzen (Subagenten je Task, Tiefe, Sessions je VM, Tageslimit) werden Einstellungen
  mit großzügiger Voreinstellung; das Tageslimit wird durch den Saldo ersetzt ([Idee 47](#k-idee-47)); bei erreichter
  Grenze kommt eine klare Meldung ([E-02](#e-02)).
<a id="a-6"></a>
- **A6 – Ausführung:** Die Arbeits-VM bleibt frei ([E-08](#e-08)).
  Seit [E-90](#e-90) (2026-12-18) laufen die Tests eines Agenten nicht mehr in ihr, sondern in den Testläufen.
  Zusätzlich kommen Testläufe in Wegwerf-VMs und
  Browserwerkzeuge mit Live-Bild als Plattformoperationen ([Idee 27](#k-idee-27), [Idee 28](#k-idee-28)); Ergebnisse,
  Logs und Exit-Codes werden außerhalb der VM gespeichert.
<a id="a-7"></a>
- **A7 – Hinweis, kein Entscheid:** Läuft eine Aufgabe auf einem DFX-Gerät, liegt ihr Inhalt dort im Klartext
  (technisch zwingend, [§5 Punkt 4](#k-5-b4)).
  Die Support-Freigabe ([Idee 29](#k-idee-29)) ist etwas anderes und
  kommt als eigenes Paket.
<a id="a-8"></a>
- **A8 – Datensatz je Ausführung:** Befehle in der Arbeits-VM sind keine protokollierten Operationen im Sinne von
  [§11 Punkt 1](#k-11-b1) ([E-09](#e-09)).
  Ein Testlauf ist eine eigene Operation mit Datensatz, Ergebnis, Exit-Code
  und verschlüsseltem Log ([Idee 27](#k-idee-27), [A6](#a-6)).
<a id="a-9"></a>
- **A9 – Testläufe:** Jeder Testlauf bekommt eine eigene Wegwerf-VM, auch wenn das langsamer ist
  ([Idee 27](#k-idee-27)); die Startzeit wird gemessen und berichtet.
<a id="a-10"></a>
- **A10 – Subagenten laufen weiter:** Ein Subagent bekommt Folge-Anweisungen seines Hauptagenten und läuft weiter,
  statt nach einem Turn zu enden ([Idee 26](#k-idee-26) „vollwertige Claude-Code-Session“, [E-11](#e-11),
  [A1](#a-1)).
  **Geändert durch [E-109](#e-109)** (2027-01-02): A subagent is ended once its job is done; a further instruction starts a successor that continues its conversation from the archive at the hub.
<a id="a-11"></a>
- **A11 – Lesen über Workgroups:** Eine Session liest so weit, wie **sowohl** der Besitzer der Aufgabe **als auch**
  der Mensch lesen darf, dessen Anweisung sie gerade bearbeitet ([§8 Punkt 5](#k-8-b5), [Idee 43](#k-idee-43)).
  Fremde Workgroups ohne Recht bleiben unsichtbar („Keine pauschale Einsicht in fremde Workgroups“).
  Entschieden durch
  [E-72](#e-72) (2026-12-05, Punkt 2C): Eine Session liest nur ihre eigene Workgroup und die Ebene der Organisation.
<a id="a-12"></a>
- **A12 – Support:** „DFX-Support“ ([Idee 29](#k-idee-29)) sind Menschen mit einer Plattformrolle – ein eigener
  Prinzipal, der eine Workgroup nur nach deren Freigabe liest oder schreibt.
  Das Ausführungsgerät ist Technik, kein
  Support (ergänzt [A7](#a-7), [§5 Punkt 4](#k-5-b4)).
<a id="a-13"></a>
- **A13 – Default-Workgroup:** Schreiben ist dort Voreinstellung ([§8 Punkt 3](#k-8-b3) „standardmässig“), keine
  Unveränderlichkeit: Admins können einzelne Mitglieder auf Lesen setzen; neue Mitglieder bekommen weiter Schreiben
  ([E-11](#e-11)).
<a id="a-14"></a>
- **A14 – Keine festen Grenzen:** Alle verbleibenden festen Werte werden Einstellungen; Meldegrenzen dürfen die
  Überwachung nie blind machen (ergänzt [A5](#a-5), [E-02](#e-02)).
<a id="a-15"></a>
- **A15 – Gemeinsame Sessions:** Jede Anweisung trägt den verifizierten Menschen, der sie gegeben hat, und ihre
  Folgen gehören ihm: Jede Operation daraus nennt ihn im Audit („ausgelöst durch“), der Verbrauch wird weiter der
  Organization belastet ([Idee 36](#k-idee-36), [Idee 37](#k-idee-37)).
  Mit welcher GitHub-Identität ein Schritt
  handelt, regelt seit dem 2026-12-04 [E-64](#e-64) ([§9 Punkt 3](#k-9-b3)).
  Entschieden durch [E-72](#e-72): der Agent
  handelt als Agent seines Tasks; GitHub-Aktionen laufen mit den Identitäten des Tasks und mit dem freigegebenen
  eigenen Konto seines Besitzers, der anweisende Mensch wird nur im Audit genannt.
<a id="a-16"></a>
- **A16 – Mittelbare Ausführung:** Workflow-Dateien im Ziel-Repository werden nicht gesperrt; ein Workflow läuft mit
  den Rechten, die der verbundene GitHub-Account dort hat ([E-08](#e-08), [E-11](#e-11), [§9 Punkt 5](#k-9-b5)).
<a id="a-17"></a>
- **A17 – Geschützte Branches:** Die Plattform setzt keine Voreinstellung; maßgeblich ist der Branch-Schutz des
  Repositories, und eine Workgroup kann freiwillig eine eigene Liste setzen ([E-11](#e-11),
  [Idee 42](#k-idee-42)).
  Überschrieben wird weiterhin nichts ([A2](#a-2) bleibt).
  **Geändert durch [E-103](#e-103)** (2026-12-28): Die eigene Liste gehört zum Repository, nicht mehr zur Workgroup.
<a id="a-18"></a>
- **A18 – Blockierter Versuch:** Jede abgelehnte Aktion, die eine Session beantragt oder ein Hook abfängt, wird
  protokolliert ([§10 Punkt 8](#k-10-b8)).
  Ablehnungen einzelner Systemaufrufe durch den Kernel sind die zweite
  Schutzschicht ([§10 Punkt 5](#k-10-b5)) und werden gezählt, nicht einzeln protokolliert.
<a id="a-19"></a>
- **A19 – Grundfunktionen sind keine Arbeitsweisen:** Was ein lokaler Baustein nur ablegt, anzeigt oder weckt
  (Ledger und Session-Store, `knock`, Dashboard, alter Hub), geht in Grundfunktionen der Plattform auf, die es ohne
  Wahl schon gibt (Tasks, Sessions, Operationen, Pings, Oberfläche, Lagebild); sie ändern keine Arbeitsweise und
  werden nicht wählbar ([E-32](#e-32)).
  Spine, Checklisten und Done-Gates des Werkzeugs werden nicht nachgebaut, ihre
  Wirkung tragen Operationen, Prüfurteile, Merge-Kriterien und die Treiber der Arbeitsweisen.
  Umgesetzt mit
  [ADR-098](adr/098-working-modes.md).
<a id="a-20"></a>
- **A20 – Eine VM je CI-Job:** Jeder selbst gehostete GitHub-Actions-Job ([E-34](#e-34)) läuft in einer frischen VM,
  die danach gelöscht wird – Empfehlung der Recherche vom 2026-11-25 und GitHubs Empfehlung für Einmal-Runner, nicht
  Wortlaut des Auftraggebers.
  Diese Auslegung betrifft nur „eine VM je Job“.
  Läufe, die das Gerät selbst ändern oder
  prüfen (gerätegebundene Läufe), erfasst sie nicht: Eine VM ohne Freigaben sieht das Gerät nicht, und ein Rückweg aus
  der VM auf das Gerät höbe die Trennung auf
  ([spec/16-ci-runners.md §1](spec/16-ci-runners.md#1-purpose-and-scope)).
  Ob sie ausserhalb der Plattform laufen
  dürfen, ist offen (Entscheid D-1, [offene Abweichungen](#d-offen)).
<a id="a-21"></a>
- **A21 – Runner als VM aus dem gemeinsamen Pool:** Ein über die Plattform bezogener Runner ([E-35](#e-35)) ist eine
  VM, und sie läuft auf denselben Geräten, aus demselben Pool wie die Arbeits-VMs.
  Die VM folgt aus [A20](#a-20) (eine
  VM je Job); dass sie auf denselben Geräten läuft, ist entschieden durch [E-36](#e-36) (2026-11-26) und gilt
  seither als Regel, nicht mehr als Auslegung ([Teil D](#teil-d--pflege) Punkt 4); der Anker bleibt für Verweise
  ([spec/16-ci-runners.md §6.6](spec/16-ci-runners.md#66-shared-capacity)).
<a id="a-22"></a>
- **A22 – Einzelheiten der erfassten Tasks:** Zu [E-41](#e-41), nicht Wortlaut des Auftraggebers.
  Zuständig sein kann
  jedes Mitglied der Organization, auch ein Agenten-Konto ([E-26](#e-26)).
  Themen sind eine einfache Liste je
  Organization, beim Erfassen anlegbar.
  GitHub-Organisation und Repository kommen aus den verbundenen GitHub-Zugängen
  ([E-29](#e-29)) und sind optional.
  **Geändert durch [E-103](#e-103)** (2026-12-28): Vorgeschlagen werden nur Repositories, die der Workgroup des Tasks zugewiesen sind.
  Die Dringlichkeit hat vier Stufen: niedrig, normal (voreingestellt), hoch,
  dringend.
  Ein laufender Agenten-Task steht auf inProgress, ein geschlossener auf completed.
<a id="a-23"></a>
- **A23 – Was „in etwa gleich wie dfx.swiss“ heisst:** Zu [E-42](#e-42), nicht Wortlaut des Auftraggebers.
  Aufbau und
  Erscheinungsbild wie dfx.swiss: Kopfzeile mit Logo und Login oben rechts, Abschnitte, Footer mit den Einträgen von
  dfx.swiss (etwa Impressum, Datenschutz, Haftungsausschluss, Bedingungen, Support, Status, GitHub, Brand Kit), die auf
  die bestehenden DFX-Seiten verweisen.
  Der Inhalt handelt von agent.dfx.swiss, in Deutsch und Englisch, mit nur wahren
  Aussagen über Vorhandenes.
  Ist der Browser angemeldet, führt der Button statt zum Login in die App; bestehende Wege
  wie Einladungen und Links in eine Organization bleiben.
<a id="a-24"></a>
- **A24 – Produktionslogs über den Hub:** Ausnahme zu [§5 Punkt 2](#k-5-b2) und [§5 Punkt 4](#k-5-b4), nicht
  Wortlaut des Auftraggebers: Entscheid des CEO vom 2026-12-07, dass Sessions der Plattform die Produktionslogs lesen
  dürfen ([ADR-775](adr/775-production-logs-through-the-hub.md)).
  Der Hub hält dafür den einzigen Lese-Login am
  Log-Speicher, führt jede Abfrage selbst aus und reicht das Ergebnis nur im Speicher an die Session weiter; er sieht
  es also im Klartext, legt aber keine Logzeile ab.
  Im Klartext behält er nur den Abfragetext (LogQL) und die
  Metadaten jeder Abfrage.
  Gilt nur für Workgroups, die ein Admin der Organization freigegeben hat, und nur für
  Sessions auf einem Anthropic-Zugang ([E-31](#e-31), [E-62](#e-62)).

<a id="a-25"></a>
- **A25 – Reichweite der Regel über Runner-Geräte:** Zu [E-78](#e-78), nicht Wortlaut des Auftraggebers und ihm
  vorgelegt. (1) „Agent Hub“ heisst die zentrale Seite der Plattform: die Hub-Anwendung und der zentrale
  Ausführungsdienst von [E-62](#e-62).
  Schlüssel, mit denen man Inhalte lesen kann, liegen beim Ausführungsdienst;
  die Hub-Anwendung bleibt blind ([§5 Punkt 2](#k-5-b2)), bis der Auftraggeber anders entscheidet.
  **Geändert durch [E-83](#e-83)** (2026-12-14): Für die Pull Requests der Core-Repositories ist die Hub-Anwendung nicht mehr blind; sie liest sie selbst mit dem Schlüssel einer nur lesenden GitHub App und hält ihren Zustand im Klartext ([ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
  **Geändert durch [E-94](#e-94)** (2026-12-21): Für jedes Repository sieht die Hub-Anwendung jede gespeicherte Webhook-Meldung von GitHub im Klartext, mit allen Texten und Code-Ausschnitten, die sie trägt ([ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md)). (2) Ein Gerät
  braucht einen Schlüssel, um sich beim Hub anzumelden.
  Er verletzt E-78 Punkt 4 und 5 nicht, solange er nur zeigt,
  dass es ein Gerät der Plattform ist, nichts öffnet und jederzeit ohne Verlust neu ausgestellt werden kann.
  Dass der
  heutige Geräteschlüssel auch Schlüssel von Inhalten empfängt, ist eine offene Abweichung.
  Schlüssel, die in
  einer VM entstehen und mit ihr enden, sind keine Schlüssel des Geräts. (3) E-78 gilt für
  die Geräte der Plattform.
  Für eigene Geräte einer Organisation bleiben bis zum Entscheid D-538-1 nur ihre Zuordnung
  zur Organisation und die Funktionen der Zeile „E-62 Geräte einer Organisation“ in Teil D erlaubt; alles Übrige gilt
  auch dort.
  Für Abos gilt seit [E-95](#e-95) (2026-12-21) auch dort: Sie misst, erneuert und entschlüsselt (Abos einer Organisation) nur der zentrale Ausführer. (4) Der Grundbetrieb eines Rechners gehört nicht zum Verbotenen, solange er auf allen Geräten derselbe
  ist: Betriebssystem, Fernzugang (auch der des
  Release-Befehls, bis ein Gerät sein Release selbst holt) und Überwachung durch den Betreiber.
  Er führt keine Arbeit der Plattform aus und
  öffnet keinen Zugang einer Person, Organisation oder eines angebundenen Dienstes.
  Neues kommt darunter nicht dazu.
  (5) Zu [E-79](#e-79): Das Minimum meint Kerne und RAM eines M6 Mac Mini mit 32 GB; ältere Chips sind möglich, wenn
  das Gerät beides hat.
  Was auf ihn „passt“, rechnet den RAM ab, den sein Betriebssystem und die VM selbst neben dem
  RAM des Kunden brauchen.

## Teil D – Pflege

1. **Zuerst hier.**
   Every new rule of the client comes into this file first, on the same day.
   Its entry has a new ID (the next free number `E-NN`, never reused), the date (and the time where known), the rule in one clear sentence, the reference (`Bezug`: which idea or paragraph it replaces or amends, with its anchor) and the implementation (`Umsetzung`: package, ADR; „offen“ while it is not built).
   The rule is stated in English in the writer's own words: a new entry has no field `Wortlaut` and quotes nobody, also when the order asks for it ([A38, "Language"](../a38.md#language)).
   Ausnahme: Die Regel [zu den Einträgen eines Pull Requests](#regel-pull-request-records) trägt auf Entscheid des Auftraggebers vom 2026-12-23 keine Nummer, sondern einen Anker mit Namen; sie nennt ihr Datum als „Entschieden am“ und hat keine Zeile im Block R-E.
   Die vergebenen Kennungen bleiben.
2. **Dann Spezifikation und Code.** [spec/01-requirements.md](spec/01-requirements.md) bekommt eine Zeile im Block
   R-E; neue ADRs und Entscheidungsnotizen verweisen mit einem Link auf den Anker (`KONZEPT.md#e-NN`), nicht mit
   einer bloßen Abschnittsnummer.
   Ändert eine Regel
   eine frühere, wird die frühere nicht gelöscht, sondern unter „Bezug“ der neuen genannt; nur wenn der
   Auftraggeber es ausdrücklich verlangt, wird sie ganz entfernt.
   Ihre Nummer bleibt vergeben.
3. **Kein Widerspruch.**
   Nichts in Spezifikation, ADRs oder Code darf einer Regel hier widersprechen.
   Eine bekannte,
   noch nicht umgesetzte Abweichung steht in der Liste unten als „offen“, mit dem Paket, das sie schließt; ist sie
   geschlossen, wird die Zeile entfernt und die Regel auf „gebaut“ gesetzt.
4. **Teil A bleibt Wortlaut.**
   Das Konzept wird nicht umgeschrieben; Änderungen kommen als Regel in Teil B.
   Auslegungen (Teil C) entfallen, sobald der Auftraggeber entscheidet – sein Entscheid wird eine Regel in Teil B.
5. **Nichts Internes.**
   Das Repository ist öffentlich: keine Gerätenamen, Adressen, Konten, Personen oder lokalen
   Pfade.
   Den Arbeitsablauf der Entwicklung (wer mergt, welche Geräte, Zeitpläne) enthält diese Datei nicht.
6. **Geprüft** durch `tests/platform/test_konzept.py` (Kennungen eindeutig und datiert, jeder Link aus
   `spec/01-requirements.md` und den ADRs auf diese Datei trifft einen Anker, jede Anforderungszeile verweist auf
   einen Anker, die Abschnittsnummern der ADRs 001–056 lassen sich über die Zuordnung in Teil A auflösen, neue ADRs
   nennen das Konzept nur per Link)
   und `tests/platform/test_hygiene.py` (keine internen Namen).

<a id="d-kuerzungen"></a>

### Kürzungen

- [§3 Punkt 8](#k-3-b8): Die beiden Servernamen der initialen Serverzuordnung sind durch „[…]“ ersetzt.
  Gemeint ist:
  ein DFX-Server betreibt den Hub (`agent-core`), ein anderer die DFX-Cloud-Sessions (in der Spezifikation „hub
  device“ und „runner device“).
- [§7 Punkt 3](#k-7-b3) und [§14 Punkt 3](#k-14-b3): Name und Link des privaten Server-Repositorys von DFX sind durch
  eine neutrale Beschreibung ersetzt (Entscheid des Auftraggebers vom 2026-12-11: „KONZEPT.md lines 123 and 196:
  reword neutrally (no private repository name, no link to it), adjust the pinning test, new PR with both reviews“).
  Gemeint ist weiterhin dasselbe Repository mit dem bewährten Monitoring-Stack.
- In Teil B sind interne Namen in den Zitaten von [E-06](#e-06), [E-10](#e-10) und [E-14](#e-14) gekürzt; im Zitat
  der Entscheide von [E-55](#e-55) die Namen von Repositories anderer Produkte.
- Die Zitate von [E-70](#e-70), [E-71](#e-71) und [E-73](#e-73) sind Auszüge aus längeren gesprochenen Anweisungen; jede Auslassung
  ist mit „[…]“ gekennzeichnet.
- Die Zitate von [E-78](#e-78) und [E-79](#e-79) sind Auszüge aus gesprochenen Anweisungen; „lim-VM“ steht für „Lima-VM“, „Agent“ für agent.dfx.swiss.
  Jede Auslassung
  ist mit „[…]“ gekennzeichnet; ausgelassen sind unter anderem die Namen der Geräte.
- Die Zitate von [E-84](#e-84) sind schriftliche Anweisungen, mit ihren Tippfehlern; „LIM VM“ steht für „Lima-VM“.
  Die Zahlen der Herleitung des Preises (Punkt 7) stehen in der Schreibweise des Auftrags.
  Gekürzt ist nur der Name eines Geräts in den beiden Zitaten zum Ausblick (Punkt 13), jeweils als „[…]“; gemeint ist der Mac Studio mit 512 GB.
  Im Wortlaut ist das Zitat zur Klasse M5 mit „[…]“ verkürzt, weil Punkt 11 es vollständig wiedergibt.
- Die Zitate des Entscheids vom 2026-12-16 in der Umsetzung von [E-62](#e-62) sind schriftliche Anweisungen mit ihren Tippfehlern; der Name des Hub-Hosts ist durch „[…]“ ersetzt, gemeint ist der Hub-Host.
- Die Zitate von [E-96](#e-96) sind schriftliche Anweisungen mit ihren Tippfehlern; im zweiten ist der Name eines Runner-Geräts durch „[a production runner device]“ ersetzt, gemeint ist das Runner-Gerät der Produktion, das am 2026-12-22 hing.
  „Lim VM“ und „LIM VM“ stehen für Lima-VM, „agent core“ und „die Zentrale“ für den Hub.
- Die Zitate der Regel [zu den Einträgen eines Pull Requests](#regel-pull-request-records) sind Auszüge aus schriftlichen Anweisungen, mit ihren Tippfehlern; jede Auslassung ist mit „[…]“ gekennzeichnet und verbirgt keinen Namen.
- Das Zitat von [E-77](#e-77) ist ein Auszug aus einem längeren schriftlichen Auftrag in englischer Sprache; jede
  Auslassung ist mit „[…]“ gekennzeichnet, und das Zitat folgt der Reihenfolge des Auftrags.
  Nicht wiedergegeben ist
  die Auszeichnung des Auftrags (Überschriften, Fettdruck, Aufzählungszeichen).
  Ausgelassen sind, Teil für Teil:
  der Titel und der Teil über die Rolle des beauftragten Agenten ganz; vom Teil „Repository and rules“ alles ausser
  dem Satz zu den Schaltern (ausgelassen sind
  Repository und Basis-Branch, die zu lesenden Dokumente und Anleitungen, die Aufzählung der Regeln des
  Auftraggebers – der Hub löscht nicht, ruhige Seiten, vollständige Testabdeckung mit echtem PostgreSQL,
  Migrationen, die CI-Startregel – und der Auftrag, ADRs und Spezifikationen zu schreiben); vom Teil „Goal“ der
  Satz mit der Aufzählung dessen, was die Plattform heute schon hat; vom Teil „Scope“ in Punkt 1 die Bezeichnung
  „(Jira board)“ und der Inhalt einer Karte, in Punkt 3 die Stufen der Hierarchie mit Elternwahl, Kinderliste,
  Fortschritt, Epic-Farbe und Epic-Abzeichen, in Punkt 4 die Backlog-Ansicht, die Schritte eines Sprints und das
  Board des aktiven Sprints, in Punkt 5 das Ziehen der Daten und die Zoomstufen, in Punkt 6 die Bestandteile der
  Abfragesprache, ihre Verwendungsorte und ihr Platz neben den einfachen Filtern, die Namen der Berichte und
  Gadgets, das Schema „trigger → condition → action“ mit den Beispielregeln, die Felder der Zeiterfassung und die
  einzelnen Tastenkürzel; vom Teil „Design“ alles ausser dem Stück zur Seitenleiste und dem Satz zur Marke
  (ausgelassen sind die Einleitung „Familiar to Jira users in layout and flow“, obere Leiste, Task-Seite, Lozenges,
  Icons und Avatare; eigener Name, offenes Icon-Set und eigene Tokens und der Satz „The look must be close in
  structure, not a clone of the trade dress.“; die Ansprüche an Abstände, Typografie, Dichte, flüssiges Drag and
  Drop, Leerzustände, hellen und dunklen Modus, Telefon und Barrierefreiheit und der Satz „Follow `DESIGN.md` and
  extend its tokens where needed.“; der Design-Abnahmeschritt mit Screenshots, den die Reviewer prüfen); der Teil
  „Working rules for every package“ ganz; vom Teil „Acceptance“ alles ausser dem letzten Satz (ausgelassen sind der
  erste Punkt – alle sechs Punkte umgesetzt, getestet, dokumentiert, in Web, CLI und API erreichbar und durch beide
  Reviews – und der zweite – die Abläufe, die ein Jira-Nutzer ohne Erklärung kann, mit ihrem Nachweis durch
  End-to-End-Tests und Screenshots); der Teil „Report“ ganz.
  Keine Auslassung verbirgt einen Namen, eine Adresse, ein Konto
  oder eine Person: Was hier als ausgelassen genannt ist, fehlt, weil das Zitat ein Auszug ist.

<a id="d-offen"></a>

### Offene Abweichungen

Stand 2026-12-11.
Was hier steht, widerspricht dem gebauten Stand noch und wird vom genannten Paket geschlossen, oder
ist eine erfasste Ausnahme mit ihrem Grund.

- Regel / Stelle: [E-11](#e-11) übrige Freigaben
  - Gebauter Stand heute: Team-Organisationen brauchen für DFX-Geräte weiter die Freigabe und Plattform-Einladungen die Rolle `inviter`, bis der Auftraggeber nennt, welche Schalter umgelegt werden (gebaut, [ADR-079](adr/079-no-approval-as-precondition.md); ein Startguthaben gibt es nicht, [E-14](#e-14), entschieden 2026-11-25);
    welche Organisationen die Betreiber-Abos nutzen, entscheidet er (Liste im Plattform-Log); das Betreiber-GitHub-Konto bleibt beim Betreiber
  - Schließt: Entscheid des Auftraggebers, KOR-47
- Regel / Stelle: [E-103](#e-103) Zuweisung der Repositories
  - Gebauter Stand heute (`develop` 9daef3ca): Die Liste der Repositories einer Workgroup liegt versiegelt in `settings.workgroup`, der Hub kann sie nicht lesen, und nur das Gerät prüft sie; eine leere Liste erlaubt jedes Repository, das die GitHub-Verbindung erreicht ([ADR-054](adr/054-repository-list-optional.md)).
    Die Lese-Routen zu Pull Requests, Repositories und GitHub-Eigentümern verlangen nur die Mitgliedschaft in der Organisation, auch für private Repositories.
    Geschützte Branches, Merge-Kriterien und die übrigen Regeln eines Repositorys liegen je Workgroup, und ein Deploy-Ziel gehört einer Workgroup.
    Im Klartext hat der Hub heute schon eine veröffentlichte Kopie der Merge-Kriterien, der Funktionstrennung und der geschützten Branches je Workgroup (`hub.wg_merge_constraints`).
    Workgroup und Repository stehen zudem im Klartext unter anderem in `hub.pr_link_pull`, `hub.pull_record_pull`, `hub.merge_request`, `hub.merge_grant` und `hub.ci_start`.
    Nichts davon ist eine Zuweisung.
    Geräte öffnen den Schlüssel der GitHub App und stellen Tokens selbst aus, und die Tokens der Lese-App des Hubs und des CI-Controllers sind nicht auf ein Repository begrenzt.
    Die vollständige Liste steht in [repository-access/inventory.md](repository-access/inventory.md)
  - Schließt: die Pakete RA-01 bis RA-12 von [repository-access/specification.md](repository-access/specification.md).
    Ab RA-05 entscheidet der Hub über Git-Transport, GitHub-Operationen der Aufgaben und deren Tokens, mit RA-06 folgen seine eigenen Ausführer, mit RA-07 die Lese-Routen, mit RA-09 die Deploy-Ziele, RA-11 begrenzt die weiten Tokens, und mit RA-12 stellt kein Gerät mehr selbst Tokens der App aus
- Regel / Stelle: [E-105](#e-105) Events in under one second
  - Gebauter Stand heute (`develop` 1a6cb8b0): Many pages of the web client read the hub again by an interval of 1 second to 5 minutes, some beside a live frame and some without one, and several jobs of the hub move a state the user sees by an interval, among them `webhooks.relay` and `pulls.read` with a pass every second.
    Since pull request #4657 the commit of a stored delivery wakes `webhooks.relay` by a database notification, and its pass every second is only the safety net (ADR-4518 section 2); `pulls.read` is unchanged.
    A Reload reads what the hub stored last and orders no comparison with the source.
    A periodic comparison does not log an event it finds as a defect of the event path everywhere.
    [spec/06-web.md](spec/06-web.md) section 1 marks the reads by an interval that document describes.
    [spec/03-api.md](spec/03-api.md), [spec/05-runner.md](spec/05-runner.md), [spec/13-work-vm.md](spec/13-work-vm.md) and [spec/16-ci-runners.md](spec/16-ci-runners.md) mark theirs with one sentence near the top and at individual places, `README.md` the poll of `agent knock`.
    `AGENTS.md` does not name the rule yet
  - Schließt: one pull request per area that gives its events a live frame and leaves the interval as a safety net only; a person adds the rule to `AGENTS.md`
- Regel / Stelle: [E-106](#e-106) A test of an older runner
  - Gebauter Stand heute: A runner of a version before [ADR-4759](adr/4759-a-wait-has-a-state-of-its-own.md) does not report whether a test it carries out on its own device waits for its VM or runs.
    While the hub has no live attempt of the test, it therefore shows such a task as unknown with the cause `test_unreported`, neither as waiting nor as working, although the test may run
  - Schließt: every runner on the version of ADR-4759 or a later one
- Regel / Stelle: [E-106](#e-106) A GitHub operation held on its device
  - Gebauter Stand heute: A `github.*` operation that waits for the task owner to connect GitHub or to give access is held by its device for at most 15 minutes and reaches the hub only afterwards ([ADR-4759](adr/4759-a-wait-has-a-state-of-its-own.md) section 3).
    The hub therefore never shows this operation as work, but it cannot name this wait, its cause or its beginning either; the task shows what the rest of it does
  - Schließt: the operation is registered before its device holds it, or the device reports the hold and its end to the hub
- Regel / Stelle: [E-69](#e-69) Token im Gespräch
  - Gebauter Stand heute: Seit 2026-12-10 verbindet der eigene Agent des Nutzers den Bot selbst und nimmt das Token auch aus dem Chat entgegen (Nachtrag zu E-69, Regel des Auftraggebers zum eigenen Agenten); die Plattform bringt es weiterhin in kein Gespräch und kein Log
  - Schließt: Bestätigung des Auftraggebers, dass der Nachtrag den Satz „dürfen nicht in Gesprächskontexten … erscheinen“ für ein Token, das der Nutzer selbst in den Chat schreibt, ersetzt
- Regel / Stelle: [E-78](#e-78), [E-88](#e-88) Koordination auf den Runner-Geräten
  - Gebauter Stand heute (`develop` 6bb135b): Die Runner-Geräte koordinieren noch selbst.
    Sie überwachen die Pull Requests und lesen die Fakten des Auto-Merge (`github/watch.py`, `github/automerge.py`), mergen, markieren bereit und starten das CI-Gate, prüfen den Text der Pull Requests und halten die Branches aktuell (`github/keeper.py`).
    Die Prüfung verschobener Ziele läuft seit ADR-1316 P9b auf dem Hub (`agent_hub.movedtarget`, Notizen der Art `moved_target`); der Runner liest und schreibt `runner.moved_target` nicht mehr.
    Sie führen das Approval-Gate aus, melden Ergebnisse und Pflichten gemergter Pull Requests, koordinieren im CI-Controller, liefern Notizen an Sessions aus und betreiben die Treiber der Arbeitsweisen und die Telegram-Brücke.
    Die vollständige Liste mit Klassen steht in [runner-coordination-inventory.md](runner-coordination-inventory.md); die Prüfung `tests/platform/test_runner_coordination.py` hält sie fest
  - Schließt: die Arbeitspakete P1 bis P12 von [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) Abschnitt 8; P1 ist mit Pull Request #1317 erledigt, P2 mit Pull Request #1318.
    Die Entscheide D-2 bis D-7 hat der Orchestrator am 2026-12-15 (22:15 MEZ, jeweils die empfohlene Option) getroffen, im Auftrag des Auftraggebers vom 2026-12-15 (alle offenen Pull Requests fertigstellen, allein entscheiden); der Auftraggeber kann jeden davon rückgängig machen, ADR-1316 Abschnitt 9.
    D-1 hat der Auftraggeber am 2026-12-18 für den Merge entschieden und am 2026-12-19 festgelegt (P6: die eine bestehende App von DFX Agent über den gemeinsamen Credential-Provider des Hubs, keine eigene Merge-App, ADR-1660);
    P11a und P11b sind mit seinem Auftrag vom 2026-12-30 gebaut (#4534: CI-Steuerung und Warteschlange laufen auf dem Hub); P10 wartet weiter auf ihn, und dafür entsteht kein Code, keine App und kein Schlüssel.
    Am 2026-12-21 hat der Auftraggeber D-1 auf die Schreibvorgänge des Pull-Request-Prozesses im Arbeitsmodus `coordinator` erweitert: Review-Kommentare, Label `ci`, Abschlusskommentar und Ready ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md) Abschnitt 6).
    Die folgende Empfehlung zu D-1 vom 2026-12-15 ist durch den Entscheid des Auftraggebers vom 2026-12-19 abgelöst (die eine App von DFX Agent, keine zweite App).
    Empfehlung zu D-1: Eine zweite GitHub App, die nur der Hub hält, mit genau den nötigen Schreibrechten (Inhalte und Pull Requests für Merge und Bereit-Markieren, Actions für den Start des Gates, Checks und Commit-Status); ihr Schlüssel läge wie der der lesenden App in der Dienstumgebung des Hubs, Anlegen und Installieren wäre ein Schritt des Betreibers.
    D-2: Die Koordination des Hubs umfasst jedes Repository, in dem die Apps des Hubs installiert sind; der Hub hält Repository und Nummer jedes verknüpften Pull Requests im Klartext, wie ADR-1137 für die Core-Repositories.
    D-3: Alles am zentralen Ausführer von ADR-538, was Koordination ist (Approval-Gate, Messen von Kontingenten und Abos, Audits von Webhooks und Apps), wandert in den Prozess des Hubs; die Verwahrung der Zugangsdaten für Sessions (Modell-Relay, Logins) bleibt bei ADR-538 P4 bis P6.
    D-4: Der Hub erkennt und weist nur an; jeden Commit macht die Session selbst mit ihren eigenen Operationen, und der Branch-Keeper schreibt keinen Commit.
    D-5: Für die Textprüfung des verschobenen Ziels wendet der Gast eine Regel an, die der Hub schickt (ADR-820 D-820-5); ihr GitHub-Teil kommt aus dem Zustand des Hubs.
    D-6: Der Hub reiht die CI-Jobs ein und stellt je Job ein kurzlebiges Lese-Token für ein Repository aus, das nur die CI-VM des Jobs erhält; ein Image-Build pusht ebenso mit einem Registry-Token je Job.
    Für Image-Builds eingeschränkt am 2026-12-16 durch [ADR-538](adr/538-a-runner-is-only-hardware.md) Abschnitt 4c Punkt 6 (Pull Request #1396): die Build-VM erhält kein Token; der zentrale Ausführer holt den Code und pusht.
    D-7 (neu): Die Bedingung `criteria` des Auto-Merge (Merge-Kriterien der Workgroup, getrennte Pflichten, geschützte Branches und dass der Mergende weder Autor noch Committer noch Reviewer ist) prüft nur die Prüfung vor dem Merge unter der Merge-Sperre unmittelbar vor dem Merge-Aufruf; ein Verstoß ist eine laute Ablehnung, die die Regel nennt, und alle übrigen Fakten bildet der Hub selbst.
- Regel / Stelle: [E-81](#e-81) Weitere Agentenprogramme
  - Gebauter Stand heute: Nur Claude Code läuft; Codex und `agy` sind hinter dem Schalter `multi_agent` gebaut (Pull Request #1027), und das zentrale Modell-Relay von ADR-538 §3 ist mit #1030 auf `develop` (nach #1028 und #1029).
    Den Host des zentralen Ausführers hat der Auftraggeber am 2026-12-16 entschieden: den Hub-Host (D-538-2, geändert).
    Offen sind die Bereitstellung des zentralen Ausführers, das Abnahme-Gate von `agy` (`images/atk-gate.json`: `codex_app_server` seit [ADR-1911](adr/1911-the-gate-record-needs-no-committed-run-report.md) `passed` true, `antigravity_cli` `passed` false) und der Abo-Zugang von Google (Entscheid des Owners).
    Seit dem Nachtrag vom 2026-12-14 soll Codex genau wie Claude Code laufen (Datensätze unter `CK`, doppelter Weg, ChatGPT-Plan-Login erlaubt, alle Session-Arten ausser dem Fenster); gebaut ist das noch nicht
  - Schließt: [ADR-1027](adr/1027-agent-programs-provider-families-and-access-kinds.md) (Pull Request #1027, Nachtrag vom 2026-12-14 mit Pull Request #1069); Bereitstellung nach D-538-2, Gate nach ADR-021, Abo-Zugang von Google nach ADR-1027 Abschnitt 12 b; Gleichstellung von Codex: die Pull Requests nach #1069
- Regel / Stelle: [E-91](#e-91) Gleichstellung lokaler Agenten und des gehosteten Orchestrators
  - Gebauter Stand heute (`develop` d5b9c6c): Der gehostete Orchestrator und ein lokal verbundener Agent desselben Nutzers sind noch nicht gleichgestellt.
    Der Hub verweigert ihm die Schritte von [ADR-1528](adr/1528-the-hosted-orchestrator-may-do-what-its-user-may.md) Abschnitt 3, die ein lokaler Agent macht (`ORCHESTRATOR_EXCEPTIONS`), sein Werkzeug jeden Pfad einer Option (`PATH_OPTIONS`; die Datei selbst trägt der MCP-Aufruf, Lücke G2).
    Its session has only the operations of [ADR-2807](adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 2.
    Point 4 (the same mission) is built: each duty of [orchestrator-mission.md](orchestrator-mission.md) has its rights.
    Der Text des Harness-Blocks „Hosted orchestrator“ beschreibt noch gebaute Grenzen, und `AGENTS.md` nennt die Regel noch nicht.
    Geschlossen ist G4: Abschnitt 11a von [11-agent-access.md](spec/11-agent-access.md) und die Zeilen `telegram-unlink` und `telegram-disconnect` von [agent-parity.md](agent-parity.md) beschreiben den gebauten Stand.
    Geschlossen sind G3 (die Inventur der Operationen findet keine offene Lücke), G6 (`tests/platform/hub/agents/test_local_hosted_parity.py` hält die Gleichstellung fest) und die Merge-Steuerung des gehosteten Orchestrators ([ADR-1750](adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) Abschnitt 5).
    G1 ist hinter dem Schalter `step_confirmation` geschlossen (Entscheid vom 2026-12-19 in ADR-1750 Abschnitt 5): jeder Agent eines Nutzers mit Passkey, lokal oder gehostet, macht diese Schritte nur mit der einmaligen Bestätigung der Person per frischer Passkey-Assertion für genau diese Anfrage; ohne den Schalter bleibt der gebaute Stand.
    Von G1 offen bleiben `recovery new`, `vnc` (öffnet das VNC-Programm auf dem Computer der Person, den eine Session nicht hat), die Befehle des KAS-Zugangs der Organisation
    (`credentials show-kas`, `reveal-kas`, `move-kas`, `delete-kas`, `set-kas`, solange `org_kas` und `org_subscriptions` beide eingeschaltet sind, und `subscriptions org-rotate` einer Organisation mit KAS-Zugang; ADR-418 in der Fassung vom 2026-12-23: nie an eine Session) und die Abo-Optionen `--vnc`, `--click` und `--from-kas` des Werkzeugs.
    Gap G8 is open: the hosted orchestrator writes a note about a pull request with `pull.note`, and a local agent has no command for it ([ADR-2925](adr/2925-notes-about-a-pull-request-stay-on-the-platform.md)).
  - Schließt: die Lücken G1 bis G8 von [ADR-1750](adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) Abschnitt 4, je mit einer eigenen Änderung, die keine Bestätigung und keinen hardwaregestützten Nachweis abschwächt; für einen Agenten mit Vollzugriff tritt seit [E-107](#e-107) seine eigene Signatur an die Stelle der Bestätigung; `AGENTS.md` ergänzt eine Person
- Regel / Stelle: [E-107](#e-107) An agent with full access is never restricted compared with its person
  - Gebauter Stand heute: The hub, the agent tool, the web client and the runner still treat such an agent differently from its person in many places; the [inventory](agent-parity-inventory/README.md) lists them as "unintended" or "kept for the person today, to be opened".
    [ADR-4749](adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4 names every step still kept for the person with its group.
  - Schließt: the repair of every place the inventory calls "unintended", the guards of ADR-4749 section 3, and one pull request per group A to D of its section 4
- Regel / Stelle: [E-109](#e-109) An agent ends with its job
  - Gebauter Stand heute: An agent outlives its job.
    A subagent keeps running after its turn, is suspended when idle and is resumed by the next instruction, and a main session rests on its VM between two prompts.
    The hub ends only a finished review subagent, and only where it leads the pull requests.
    Subagents have no archive at the hub, a device keeps stopped VMs and the directories of resting agents, and the states `suspended` and `resuming` and the refusal `vm_full` exist.
  - Schließt: the steps 2 to 10 of [ADR-5806](adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), each a pull request of its own and none behind a feature switch
- Regel / Stelle: [E-111](#e-111) No large data in a database
  - Gebauter Stand heute: The hub database measured 141 GB on 2027-01-02, against a bound of 2 GB; 52.8 GB of it are indexes.
    Content lies in columns, and each of them grows in its own way.
    `event.ct` has one row per event and is kept with the conversation; its table holds 44.6 GB.
    `context_chunk.ct` and its archive have one row per piece of a checkpoint, archive or log and hold 23.5 GB.
    `github_delivery_raw.body` has one row per delivery, about 85,000 a day, is never removed and took 17 GB of bodies in 13 days.
    `row_history.old_values` has one row per deleted or overwritten row, is never removed and holds 4.2 GB.
    `access_decision.candidates` (0.8 GB) and `job_memory.samples` (0.5 GB) have one row per decision and per job run and are never removed.
    `attachment_chunk.ct` has one row per piece as long as the attachment exists and holds 95 MB.
    History and series in tables whose rows never go: `audit` (one row per audited act; 44.3 GB, 32.9 GB of it indexes), the archives `<table>_removed`, the transitions, and the series (metric samples, rollups and hourly counts; together 8.0 GB).
    Smaller content, replaced or per request: the sealed parts of monitor runs and checks, the envelopes of device requests and responses, the sealed answers of host requests, the pictures of `browser_live` and `request_picture`, and the prepared answers of `fleet_answer`.
    In the runner store: the bodies of `outbox` and `outbox_held`, the local copies of sealed events, the parameters, results and answers of `operation`, the file lists of `git_tree`, `orchestrator_state.ct` and `central_kept_copy`; in the guest journal: `journal.body`.
    What the guard finds is listed in `tests/platform/column_deviations.json`: 45 columns and 160 tables of the hub and 21 columns of the runner store.
    Not listed are 22 more tables of the hub whose rows never go and whose columns all have a fixed width; they fall under the rule, and the guard does not judge them.
    446 columns of the hub and 194 of the runner store are not examined yet, and the growth of the runner's tables is not verified.
    Nothing measures the bytes of a column, and the guest journal, the record store and the local store of the agent tool have no guard.
  - Schließt: #5846 for new context objects only; not yet ordered for the existing ones and every other column and table, in the order of [ADR-5855](adr/5855-no-large-data-in-a-database.md) section 11; the cases of its section 8 and the rules of its section 9 need the owner's decision first; the measurement per column and the alert at the bound are pull requests of their own (section 10)
- Regel / Stelle: [E-112](#e-112) A VM leaves nothing, and everything of an agent session lies centrally
  - Gebauter Stand heute: An idle work VM is stopped and stays on its device with its disk, and a stopped VM of a workgroup stays with the sessions that rest on it.
    A session cannot order a work VM kept, and no VM is stored centrally or opened again on another device.
    The hub stores the conversation of a session as checkpoints and no local files; what git does not hold is lost with the VM and is named to the continued session.
    The Git mirror is built and not switched on, and it only reads from GitHub.
  - Schließt: the steps 2 to 10 of [ADR-5898](adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md), each a pull request of its own and none behind a feature switch
- Regel / Stelle: [E-78](#e-78), [E-113](#e-113) A runner device manages its Lima VMs and nothing inside them
  - Gebauter Stand heute (`develop` 170e69b4): The runner on the operating system of a device chooses the VM of a session on five ways (start, start set up again, resume, subagent start and terminal wake), all of which end in `VmManager.ensure_vm` (`src/agent_runner/vm/lifecycle.py`).
    It judges from the guest's figures whether one more session fits into a VM and passes VMs over (`src/agent_runner/vm/room.py`), and it holds a resume back with `vm_full`.
    The hub sends only a preference for a VM (`vm_id_pref`); the device may take another VM, and the hub learns the VM only afterwards, with the report that it is ready.
    The hub asks for less memory for a new session VM than the device's last lock does, so a device refuses starts the hub had just placed on it.
    The device refuses a placed start for three more reasons of its own: it ranks the requests that compete on it and turns one away for its turn (`turn`, item SE-02), it gives up after waiting 30 seconds behind another start of the workgroup (`workgroup_busy`, item VM-60, which the inventory still lists as staying), and it has no ready image (`golden`).
    Two further refusals carry a reason they did not measure: a start that waited 30 seconds for its turn to give room back is refused as `memory` without a new measurement (item VM-60), and a session whose preferred VM the device passed over is refused as `room` when the hub named no size.
    This list names the paths found on 2027-01-02 and is not closed: every refusal of a placed start by the device that is no measured shortage of memory or disk, no licence limit, no CPU answer for a VM that is no session VM and no invalid order falls under the rule
  - Schließt: the steps 3 to 6 of [ADR-5880](adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (package WP-01 of [runner-logic-inventory.md](runner-logic-inventory.md) and the items of this rule in its packages WP-06, WP-07 and WP-LOAD, among them VM-04, VM-05 and SE-02), none behind a feature switch
- Regel / Stelle: [E-92](#e-92) In sich geschlossene VMs und unabhängige Platzierung
  - Gebauter Stand heute (`develop` 0e570ae): Die VMs einer Session hängen an deren Gerät: die Arbeits-VM (ihr Spiegel kommt vom Gerät der Session), die Browser-VM und, solange es nicht stärker belegt ist, der Subagent; eine Arbeits-VM, die dort nicht passt, kommt nur auf ein anderes Gerät, wenn die ganze Session umzieht, sonst bleibt sie auf dem Gerät der Session.
    Den `test.run` platziert der Hub auf dem am wenigsten belasteten geeigneten Gerät ([ADR-1776](adr/1776-placed-test-runs.md)), solange der Schalter `placed_test_runs` an ist (`src/agent_hub/features.json`); solange er aus ist, läuft der `test.run` wie bisher auf dem Gerät der Session.
    Ein CI-Check läuft auf dem Gerät seines Controllers, die Zugangsdaten eines Builds kommen aus dem Secrets-Socket eines Geräts, ein Checkpoint über der Grössengrenze des Hubs bleibt auf seinem Gerät, und nur für den `test.run` vergleicht ein Test einen Lauf auf einem Gerät mit einem auf zwei Geräten (`tests/platform/hub/stream/test_run_placed_end_to_end.py`, ohne echte VMs).
    Nachtrag (ML-17, Lücke V5 teilweise, wieder aufgenommen aus Pull Request #1845, den #2036 zurückgenommen hatte): Solange der Hub-Schalter `child_anywhere` an ist (`src/agent_hub/features.json`), folgt die erste Platzierung eines Subagenten der einen Reihenfolge aller Kandidaten, das Gerät des Elternteils ohne eigenen Vorzug.
    Bedingung, den Schalter dort einzuschalten, wo er aus ist, ist die Abnahme nach ADR-1774 Abschnitt 6.
    Ohne geeignetes Gerät mit Platz wartet der Subagent dann ohne Gerät mit Grund oder wird abgelehnt, nie auf einem vollen oder ungeeigneten Gerät; solange der Schalter aus ist, gilt der Stand oben.
    Offen bleiben ein später platzierter Subagent (nächster Versuch, wartender Subagent) auf dem Gerät des Elternteils (Protokoll des Runners), die geteilte Task-VM einer Testgruppe, der dedizierte Mac und ältere Runner ohne `capacity.move` (ADR-1774 Abschnitt 5, V5).
    Nachtrag (Pull Request #4288, Lücke V5 (d) geschlossen): Ein Review-Subagent mit eigenem Programm ([ADR-1882](adr/1882-review-2-prefers-the-accepted-second-program-model.md), zweiter Nachtrag vom 2026-12-29) kommt auf das Gerät des Elternteils wie auf jedes andere, für beide Programme.
    Beim zweiten Programm gilt das, sobald dessen Runner `child.program` gemeldet hat, denn die Antwort der Registrierung nennt das Programm nur einem solchen Runner.
    Beobachtet am 2026-12-19 (Pull Request #4234 eines DFX-Repositorys): zwei VMs mit je 50 GiB füllten die Quote von 100 GiB des Geräts der Session, frische Test-VMs mit 1 und 2 Kernen passten dort nicht, zwei Starts endeten vor dem Start mit einer Zeitüberschreitung, und eine unabhängige Platzierung gab es nicht.
    Ob ein bestimmtes anderes Gerät in diesem Moment für die Aufgabe geeignet war und Platz hatte, belegen die Aufzeichnungen nicht; andere Runner führten andere Tests von DFX aus.
    `AGENTS.md` nennt die Regel noch nicht.
  - Schließt: die Lücken V1 bis V10 von [ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md) Abschnitt 5, je mit einer eigenen Änderung, die keine Kopie von Code am Hub speichert, keine Zugangsdaten verschiebt und die Abnahme von ADR-1774 Abschnitt 6 zeigt; Paket noch nicht vergeben; `AGENTS.md` ergänzt eine Person.
    V2, V3 und V9 (`test.run`) schließt [ADR-1776](adr/1776-placed-test-runs.md), sobald sein Schalter `placed_test_runs` an ist (`src/agent_hub/features.json`); offen bleiben V1, V4 bis V8 und V10.
- Regel / Stelle: [E-93](#e-93) Nur die zentrale Synchronisierung liest GitHub
  - Gebauter Stand nach Teil 1 von ADR-1869 (#1869): Die Regel ist teilweise umgesetzt, und was folgt, ist eine Lücke, keine Ausnahme.
    Die Hintergrundsynchronisierung der Core-Repositories ([E-83](#e-83)) gibt es, aber nicht jede Lesung bei GitHub läuft über sie.
    Die Fakten des Auto-Merge und der Prüfung vor dem Merge-Aufruf werden nach [ADR-695](adr/695-auto-merge-per-task-and-pull-request.md) Abschnitt 3 teils frisch bei GitHub gelesen, und der Merge-Executor von [ADR-1660](adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) liest vor einem wiederholten Schreiben und bei einem Blick auf einen eingereihten Auftrag, ob GitHub gemergt hat.
    Nach einer Ablehnung liest er nichts mehr bei GitHub (Review 2 von #4187 bei 515e2272): Eine Ablehnung, hinter der kein Merge stecken kann, wird sofort festgehalten; eine, hinter der einer stecken kann, entscheiden allein die synchronisierten Daten des Hubs (`hub.core_pull` und `hub.gh_pull`), und bis dahin wartet der Auftrag mit `merge_unconfirmed`.
    Zeigen sie den Merge nach 10 Minuten nicht, endet er `failed` mit `merge_unconfirmed`, nie `refused` (Review 1 von #4332 bei c75779de): Der Hub kennt nur die Zeit, zu der er die Daten schrieb, nicht die, zu der er GitHub fragte, also schliesst kein Lesestand einen Merge aus; Auto-Merge zählt das als unklar gegen den Head und fragt den offenen Head erneut an, höchstens `MAX_REFUSALS`-mal.
    Geräte und Sessions lesen GitHub in einzelnen Wegen der Koordination ([runner-coordination-inventory.md](runner-coordination-inventory.md)), und Module des Hubs, der Runner und der Werkzeuge rufen die GitHub-API selbst auf; die Bestandsaufnahme jeder Anfrage steht in [github-request-inventory.md](github-request-inventory.md) ([ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md)).
    Die Messläufe von [ADR-2852](adr/2852-the-hub-measures-develop-every-night.md) lesen GitHub in zwei Hintergrundjobs des Hubs selbst.
    `measuring.publish` liest vor dem Schreiben die beiden Zweige, den offenen Pull Request und die geänderten Listen mit dem Verzeichnis, in dem jede steht.
    Steht der Commit eines Laufs, dessen Pull Request noch fehlt, nach einem abgebrochenen Durchgang schon am Zweig, liest er auch diesen einen Commit.
    Ist der offene Pull Request in Konflikt, liest er dasselbe ohne einen Commit erneut, höchstens alle zehn Minuten und 72 Stunden lang; den Konflikt und den eigenen Head kennt er aus den synchronisierten Daten des Hubs.
    Fehlt nur noch der Text zu einem Commit des Hubs, liest er nichts bei GitHub: Commit und Text hat der Hub behalten, Pull Request und Head synchronisiert.
    `measuring.source` holt je Repository einer Mess-VM den kurzlebigen Link zum Herunterladen des Commits; er ist kein gespeicherter Stand von GitHub, und auf diesem Weg erreicht kein Code den Hub.
    `cicontrol.links` holt für eine platzierte leichte Prüfung solche Links, den ihres Heads und den seiner Merge-Basis (#5140).
    Die Merge-Basis selbst liest die zentrale Synchronisierung einmal je Head und erneut nach jedem neuen Start einer Prüfung (`pulls.ready`, `hub.ci_head.base_sha`); `cicontrol.links` nimmt sie aus der Datenbank.
    `pulls.skips` lädt nach einem neuen Commit, höchstens alle drei Stunden, das Archiv eines Core-Repositorys und zählt die im Code übersprungenen Tests ([ADR-3234](adr/3234-ignored-measurements-and-tests-per-repository.md)).
    Der Code geht dabei nur durch den Arbeitsspeicher; gespeichert werden Pfad, Zeile und Art ([E-67](#e-67)).
    Der Git-Spiegel im lokalen Netz ([ADR-4717](adr/4717-a-git-mirror-in-the-local-network-serves-reads.md)) liest GitHub neben der zentralen Synchronisierung.
    Since the decision of 2027-01-02 this is no gap ([E-93](#e-93) point 12).
    Er holt die Git-Objekte und Refs der abgedeckten Repositories beim Start, nach einem Signal des Hubs, im regelmässigen Abgleich und für einen fehlenden Commit.
    Ist eine App konfiguriert, fordert er je abgedecktem Repository ein Installations-Token an.
    Er liest, solange sein Dienst läuft, auch nachdem der Hub seine Adresse nicht mehr nennt; ohne laufenden Dienst liest er nichts.
    The runners' reads of whole commits at GitHub remain a gap.
    Die Lesung ganzer Commits durch die Runner bei GitHub bleibt daneben bestehen: als Rückfall, und als einziger Weg für nicht abgedeckte Repositories, für Geräte einer Organisation und für einen Hub ohne Adresse des Spiegels.
    Gebaut ist [ADR-1869](adr/1869-e93-agent-db-authority-implementation.md) Teil 1: die gespeicherte Entscheidung je offenem Pull Request der koordinierten Core-Repositories und ihre periodische Neubewertung aus der Agent-Datenbank, nur hinter dem Schalter `e93_agent_db_authority` (seine Umgebungen stehen in `src/agent_hub/features.json`).
    Sie bewertet die Regeln des Pull Requests und die hubweiten Sperren des Merge-Executors, nicht die Bedingungen eines einzelnen Merge-Auftrags (Herkunft des Auftrags, eigene Merge-Kriterien der Arbeitsgruppe, Berechtigung, Sperre, gebundener Commit).
    Kein Verbraucher liest sie, die Agent-API bietet sie nur hinter dem Schalter `pull_decision_read` an, und die Repositories nur der Übersicht haben keine.
  - Schließt: die Arbeitspakete S0 bis S12 von [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md), je ein eigener Pull Request, der keine Kontrolle schwächt und die Grenzen von [E-87](#e-87) hält (die Zuordnung der offenen Punkte von Teil 1 steht in ADR-1869 Abschnitt 4), und das Einschalten des Schalters `e93_agent_db_authority` durch eine Person
- Regel / Stelle: [E-93](#e-93) Punkt 9, Prüfungen eines Commits aus dem Spiegel der Webhook-Meldungen
  - Gebauter Stand nach #3107: Die Fakten eines Merges nehmen die Prüfungen des Heads und des Merge-Commits von GitHub aus dem Spiegel (`agent_hub.ghmirror.ci.head_checks`, `agent_hub.automerge.mirrored`), und was folgt, ist eine Lücke, keine Ausnahme.
    Der Hub speichert eine Meldung einer Prüfung, kann sie aber nicht einarbeiten, wenn ihr Inhalt kein JSON-Objekt ist oder keinen lesbaren Commit oder keine lesbare Repository-ID nennt.
    Eine solche Meldung macht keinen Commit `unknown`: Die eine Prüfung fehlt an ihrem Commit, bis eine neuere Meldung von ihr eintrifft.
    Am Head zeigt der Vergleich mit den Zahlen des Pull-Lesers die fehlende Prüfung, und der Bau fragt GitHub; einen fehlenden Workflow-Lauf ohne eigene Prüfung zeigen diese Zahlen nicht.
    Diese Zahlen zeigen auch keine fehlgeschlagene Prüfung, die eine neuere bestandene gleichen Namens verdeckt.
    Zeigt das Meldungsbuch, dass eine Meldung einer Prüfung verloren ging, liest der Bau die Prüfungen des Heads bei GitHub und beurteilt die Zeilen des Spiegels daneben (`mirrored._lost`, `hubfacts.check_lists`, #4451).
    Auch ein Ready fragt das Meldungsbuch danach, bevor es die Fakten des Entwurfs behält (`mirrored.doubtful`, #4477).
    Bevor das Meldungsbuch danach gesehen hat, bleibt die fehlgeschlagene Prüfung an einem Head mit dem Eintrag der leichten Prüfungen unbemerkt.
    Gesucht wird ab drei Tagen vor der ältesten gespeicherten Prüfung des Heads (auch einer inzwischen ersetzten), oder vor dem Öffnen des Pull Requests, wenn das früher liegt (`mirrored.BEFORE_S`); ein Verlust noch davor bleibt unbemerkt.
    Am Merge-Commit zeigt sie nur eine Zeile in `hub.core_check`, die der Spiegel nicht hat; kennt auch der Hub die Prüfung nicht, bleibt sie unbemerkt, bis ein Bau GitHub fragt.
  - Schließt: Paket S6 von [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md) (eine Lesung bei GitHub gleicht den Spiegel ab)
- Regel / Stelle: [E-94](#e-94) Jede Webhook-Meldung annehmen und speichern
  - Gebauter Stand nach W1 (#1964): Die Regel ist teilweise umgesetzt, und was folgt, ist eine Lücke, keine Ausnahme.
    Gebaut: Der Hub nimmt jedes Ereignis an, auch eines mit Ziffern im Namen (`projects_v2_item`) und eines, das der Code nicht kennt (`deliveries.EVENT_RE`), und speichert jede angenommene Meldung vollständig, unverändert und im Klartext: Kopfzeilen samt Signatur, Inhalt Byte für Byte, Größe und SHA-256 (`hub.github_delivery_raw`, nur Anfügen).
    Der Feed der Plattform-Geräte, der Pull-Leser und der Hinweis an die Geräte bekommen eine Meldung erst nach dem Speichern, außerhalb der Anfrage (Job `webhooks.relay`); ein Fehler dort verliert keine Meldung.
    Offen (W2): Eine Meldung für einen GitHub-Besitzer ohne eigenen Hook lehnt der Hub weiter ab (Grund `owner`), auch die des App-Webhooks; die Abonnements bei GitHub sind noch nicht auf alle Ereignisse gestellt (Handlungen des Auftraggebers, ADR-1937 Abschnitt 6).
    Offen (Abschnitt 4.6): Eine Meldung über 1 MiB lehnt er weiter ab (`413`); die Grenze steigt erst nach den Messungen von W1 ([measurements/github-webhooks.md](measurements/github-webhooks.md)), und eine größere Meldung braucht das Schreiben in Teilen.
    Offen (W3): Was GitHub nicht zustellen konnte, holt nichts nach.
    Offen (W4): Die Bytes je Tag und der Platz auf der Platte sind nicht gemessen und lösen keinen Alarm aus.
  - Schließt: [ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md), Pakete W2 bis W4 und die Grenze von Abschnitt 4.6
- Regel / Stelle: [E-95](#e-95) Jedes Abo nur beim zentralen Ausführer
  - Gebauter Stand heute (`develop` b426e32): Die Regel ist noch nicht umgesetzt, und was folgt, ist eine Lücke, keine Ausnahme.
    Die Wahl des messenden Geräts nimmt für eine Organisation jedes Gerät, das ihren Schlüssel hält, und für eine Person ohne geeigneten zentralen Ausführer die Wahl von vorher (`agent_hub.usage.polling`).
    Unter den Geräten liest jedes einer Arbeitsgruppe der Organisation zugeordnete Gerät ihren Schlüssel (Regel W2), und ein Abo einer Organisation geht nur an eine Session, deren eigenes Gerät ihn hält (`eligible_owners`).
    Seit dem Entscheid des Auftraggebers vom 2026-12-23 („das von mir hinterlegte gpt abo muss gleich hinterlegt sein wie die 77 claude abos“, [ADR-1882](adr/1882-review-2-prefers-the-accepted-second-program-model.md), Nachtrag vom 2026-12-23) gilt das auch für das ChatGPT-Abo einer Organisation.
    Es teilt diese Lücke mit ihren Claude-Abos (eine Regel, `access.released_owners`), statt E-95 vor Gate 3 allein zu folgen; beide wechseln mit Gate 3 gemeinsam.
    Auch das Lesen der Kontingente teilt die Lücke, für Personen wie Organisationen: Beide Anbieter haben eine Wahl des messenden Geräts und eine Regel für seine Berichte (`agent_hub.usage.polling.polls_for`), das gewählte Gerät misst und erneuert die Abos beider Anbieter, auch die eigene Hauptanmeldung einer Person.
    Ohne geeigneten zentralen Ausführer ist das ein Gerät, das den Schlüssel des Owners nach der bestehenden Regel schon hält; kein weiteres Gerät bekommt dafür einen Schlüssel.
    Mit einem geeigneten zentralen Ausführer misst und erneuert kein anderes Gerät eines der beiden; beide verlassen die Lücke gemeinsam.
    Auf dem Hub-Host läuft noch kein zentraler Ausführer.
  - Schließt: die Pull Requests von Gate 3 aus central-executor.md §13.1, dann die Aktivierung nach §13
- Regel / Stelle: [E-87](#e-87) Grenzen und Timeouts des Hubs, die der Regel widersprechen
  - Gebauter Stand heute: Eine Anweisung einer Aufgabenabfrage darf 10 s dauern (`agent_hub.tasks.query.STATEMENT_TIMEOUT_MS`, [03-api.md Abschnitt 4.6](spec/03-api.md#46-tasks-and-sessions), [ADR-906](adr/906-work-management.md) §6).
    Der Pool des Hub-Prozesses hat 10 Verbindungen (die Voreinstellung `max_size` von `agent_hub.db.pool.open_pool`), und eine Anfrage wartet bis zu 30 s auf eine (`agent_hub.app.POOL_OPEN_TIMEOUT_SECONDS`, als `timeout` an `open_pool` übergeben).
    Eine wiederholte Lesung wartet bis zu 30 s, bis die erste Zeile ihres Schlüssels im Leseprotokoll steht (`agent_hub.http.readlog.FIRST_WAIT_SECONDS`); `GET /v1/health` wartet bis zu 2 s auf eine Verbindung (`agent_hub.health.routes.PROBE_TIMEOUT_SECONDS`).
    Beratende Sperren (`pg_advisory_xact_lock`, 55 Stellen im Python-Code von `src/agent_hub` und zwei Trigger) warten ohne Grenze, denn kein Anfrageweg setzt einen `lock_timeout`; die Audit-Sperre `AUDIT_LOCK` (`agent_hub.audit.chain.append_audit`) nimmt jede schreibende Anfrage; alle Stellen stehen in ADR-1191 Abschnitt 9.
    Die erste Lesung jedes Schlüssels im Leseprotokoll nimmt sie seit #1653 nur, wenn sie frei ist (`pg_try_advisory_xact_lock`), und wartet sonst nicht (ADR-063 Abschnitt 3, Nachtrag vom 2026-12-18).
    Aus demselben Grund wartet eine Anfrage ohne Grenze auf jede Zeilensperre (`SELECT ... FOR UPDATE`/`FOR SHARE` ohne `NOWAIT` oder `SKIP LOCKED`, ein widersprechendes `UPDATE` oder `DELETE`); nur die Anweisungen einer Aufgabenabfrage enden bei beiden Sperren nach ihrer Zeitgrenze von 10 s.
    Während die Speicherbereinigung des Betreibers (`agent-hub storage-cleanup`, [Runbook](runbooks/hub-storage.md)) einen Stapel löscht, warten die Verschiebungen des Hubs in dieses Archiv und jede aufbewahrte Änderung einer Tabelle mit Verlauf auf die Sperre dieser Tabelle, gemessen bis zu 1,3 s.
    Während `agent-hub storage-reclaim` ohne `--plain` eine Tabelle kopiert ([Runbook](runbooks/hub-storage.md) Abschnitt 4, ACCESS-EXCLUSIVE-Sperre, etwa eine Minute je GB), warten alle Leser und Schreiber dieser Tabelle mit je einer Verbindung des Pools; bei `context_chunk` dauert das 40 Minuten oder mehr, und die wartenden Anfragen können den Pool erschöpfen und den ganzen Hub anhalten.
    Während `agent-hub rebuild-projections`, auch mit `--check`, bei laufendem Hub neu berechnet ([Runbook](runbooks/export-restore.md) Abschnitt 4, `agent_hub.backup.rebuild`), hält es eine EXCLUSIVE-Sperre auf jeder nicht nur anhängenden Tabelle, und jede schreibende Anfrage auf diese Tabellen wartet ohne Grenze.
    PERF-06 in [07-testing.md](spec/07-testing.md) lässt für die Gesundheitsprüfung des Hubs 1 s als p95 zu.
    Tests mit Zeitgrenzen über dem Maximum der gemessenen Aufrufe: `tests/platform/hub/mainagents/test_volume.py` und `tests/platform/hub/starts/test_volume.py` (5 s).
    Dazu `tests/platform/hub/models/test_subscription_summary_rules.py` (0,5 s, 2 s und 2,5 s für die Berechnung von `GET /v1/me/subscriptions/summary`).
    Ebenso die End-to-End-Prüfungen `perf-05-parallel-vms.spec.ts` und `perf-06-device-capacity.spec.ts` (`GET /v1/health` in 1 s als p95).
    Die Liste dieser Stellen am Stand `fc514f6` steht in ADR-1191 Abschnitt 9; welche davon seit dem 2026-12-30 noch widersprechen, sagt [ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md) Abschnitt 9.
    Diese Zeile führt Stellen, offen als Stellen, bis ihre Reparatur gemergt ist oder der Auftraggeber entscheidet.
    Was ein Pull Request zeigen muss, der einen Aufruf berührt, steht in ADR-1191 Abschnitt 6.
    Die Dauer jeder Anfrage und jeder Anweisung misst der Hub seit Pull Request #1199 (`agent_hub.http.timing`).
    Alarm und Ansicht für den Betreiber sind seit Pull Request #1379 die Alarmregeln `agent-hub-request-over-budget` und `agent-hub-statement-over-budget` und das Dashboard `agent-platform-hub` ([08-monitoring.md Abschnitt 3.1](spec/08-monitoring.md#31-durations-of-hub-requests-and-statements)).
    Das Verzeichnis der bekannten Verstösse, das ADR-1191 Abschnitt 7 verlangt, ist [hub-call-inventory.md](hub-call-inventory.md): jede Route des Hubs mit ihrem Stand, jeder gemessene Verstoss mit Zahlen, Quelle und reparierendem Pull Request.
    `tests/platform/hub/volume/test_hub_calls_at_volume.py` (`make platform-volume`, seit Pull Request #1382) meldet seit Pull Request #3763 jede Anfrage und jede Anweisung, die bei einem Volumen wie in Produktion länger als ihr Maximum braucht, am Ende seiner Ausgabe und schlägt dafür nicht fehl.
    Sein JSON-Bericht hält je Aufruf und Zelle die Zahl der Überschreitungen und ihr Maximum; das Maximum beurteilt nach ADR-3753 allein die Messung der Antwortzeiten.
    Ein Lauf dieses Tests in CI auf einem eigenen Runner ist nicht mehr geschuldet: nach ADR-3753 tritt die getrennte Messung der Antwortzeiten an die Stelle des CI-Tests von ADR-1191 Abschnitt 7.
    Die getrennte Messung muss auch die Routen ausserhalb der Testtabelle, die Aufrufe in `KNOWN_OVER`, kalte Zellen mit leerem Seitencache und die Tabellen erfassen, die der Test leer lässt.
    Ebenso fehlt eine Grenze für gleiche teure Arbeit, die gleichzeitig mehrfach läuft.
    Ebenso fehlen ein Statement-Timeout und Pool-Einstellungen, die zur Regel passen (der Pool des Hubs wartet bis 30 s auf eine Verbindung, ein Statement-Timeout setzt nur `agent_hub.tasks.query` mit 10 s), und eine Grenze für jedes Warten auf eine Sperre in einer Anfrage (ein `lock_timeout` setzt nur `agent_hub.autofix.store`).
  - Schließt: je ein Bugfix-Pull-Request mit Zahlen vorher und nachher nach ADR-1191 Abschnitt 6 oder ein Entscheid des Auftraggebers
- Regel / Stelle: [E-87](#e-87) `POST /v1/device/outbox` mit einem Übergang `idle` einer Session, deren Task `move_after_turn` trägt: ganz kalt über dem Maximum
  - Gebauter Stand heute: Gemessen am 2026-12-15 mit #1190 nach ADR-1191 Abschnitt 2, am echten Hub über HTTP, bei 4'010'980 Audit-Zeilen und 1'966'128 Übergängen; warm und Audit kalt höchstens 86 ms.
    Ganz kalt (PostgreSQL und der Hub neu gestartet, der Seiten-Cache des Betriebssystems geleert): 386 ms, p95 552 ms, schlechteste 769 ms von 20 Anfragen; das Maximum des Endpunkts ist 500 ms.
    Seit #1341 (gespeicherte Starts des Routings) ist diese Zelle nicht neu gemessen; der Übergang `idle` ohne `move_after_turn` braucht seither ganz kalt höchstens 157 ms.
    Die Ursache der kalten Zelle ist nicht bestimmt, denn keine ihrer Anfragen ist profiliert.
  - Schließt: eine neue Messung der Zelle innerhalb des Maximums oder ein eigener Bugfix-Pull-Request mit Zahlen vorher und nachher nach ADR-1191 Abschnitt 6
- Regel / Stelle: [E-34](#e-34), [A20](#a-20) CI-Runner
  - Gebauter Stand heute: Kein CI-Dienst; selbst gehostete GitHub-Actions-Läufe laufen nicht über agent.dfx.swiss
  - Schließt: Paket noch nicht vergeben (Entscheide [spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions))
- Regel / Stelle: [E-35](#e-35), [E-36](#e-36) Gemeinsame Kapazität ([A21](#a-21))
  - Gebauter Stand heute: Runner laufen auf eigenen Rechnern neben der Plattform; die Kapazität der Plattform zählt nur RAM
  - Schließt: Paket noch nicht vergeben (Entscheide [spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions); [§6.6](spec/16-ci-runners.md#66-shared-capacity))
- Regel / Stelle: [E-34](#e-34), [E-35](#e-35) gerätegebundene Läufe
  - Gebauter Stand heute: Gerätegebundene Läufe (Deploy) laufen heute auf einem Runner ausserhalb der Plattform; das widerspricht E-34 und E-35, und [A20](#a-20) erfasst sie nicht.
    Entschieden am 2026-11-27 (D-1 (c), [spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)): signiertes Pull-Deployment – der Zielserver holt sein Update selbst, kein Runner auf ihm
  - Schließt: Signiertes Pull-Deployment nach D-1 (c); Paket noch nicht vergeben
- Regel / Stelle: [E-50](#e-50) Release der Plattform-Geräte ([ADR-618](adr/618-platform-release-in-minutes.md))
  - Gebauter Stand heute: Der Release-Befehl des Betreibers erreicht jedes Plattform-Gerät über SSH als Administrator mit `sudo` ohne Passwort.
    Dieser Zugang (Schlüssel, sudoers-Regel) wird einmal je Gerät bei der Installation eingerichtet ([runbooks/runner-installation.md](runbooks/runner-installation.md) §3 Schritt 5); der Schlüssel, die Geräteliste und die Einstellungen des Release liegen beim Release-Befehl auf dem Arbeitsplatz des Betreibers, nicht auf agent.dfx.swiss.
    Ein Release selbst braucht keinen Handgriff auf einem Gerät.
    Für die Produktion holt und prüft das Gerät sein Release seit dem 2026-12-25 selbst ([ADR-1821](adr/1821-one-step-production-release-of-dfxswiss-agent.md) Abschnitt 14), sobald ein Release-Befehl den Dienst dafür einmal eingerichtet hat; der Zugang bleibt für diese Einrichtung und für Störungen
  - Schließt: Signiertes Pull-Deployment nach D-1 (c) ([spec/16-ci-runners.md §13](spec/16-ci-runners.md#13-open-decisions)): offen sind die Geräte von DEV und STG und der Wegfall des Zugangs; Paket noch nicht vergeben
- Regel / Stelle: [A13](#a-13) Default-Workgroup
  - Gebauter Stand heute: Das Schreibrecht in der Default-Workgroup lässt sich nicht herabsetzen
  - Schließt: KOR-55
- Regel / Stelle: [E-32](#e-32) Arbeitsweisen
  - Gebauter Stand heute: Werkzeug `agent`, alter Hub und die Werkzeuge, mit denen die Plattform gebaut wird, laufen lokal; es gibt keine wählbare Arbeitsweise; A38 kann die Slots nicht auf Programme verschiedener Anbieter legen (nur Claude Code, [§4 Punkt 6](#k-4-b6))
  - Schließt: Pakete nach [ADR-098](adr/098-working-modes.md) §9
- Regel / Stelle: [E-50](#e-50) Zugangsdaten eines Benutzers auf einem neuen Gerät
  - Gebauter Stand heute: teils – Plattform-Geräte: jeder `CK`, den irgendein Plattform-Gerät hält, wird für den Plattform-Schlüssel eingepackt, und jedes zertifizierte Plattform-Gerät öffnet ihn sofort ([ADR-470](adr/470-platform-key.md), [spec/04-crypto.md](spec/04-crypto.md) §4.15).
    Offen: `CK` einer Person, den noch kein Plattform-Gerät hält, packt erst der Browser bzw. das Agent-Werkzeug der Person ein (ADR-470 §6 b); Geräte einer Organisation bekommen `CK` weiter nur über einen Halter (W2)
  - Schließt: ADR-470 Schritt b
- Regel / Stelle: [E-50](#e-50) ohne Zustimmung keine Zugangsdaten
  - Gebauter Stand heute: teils – entschieden und gebaut für Plattform-Geräte: Die Zustimmungsregel von [ADR-060](adr/060-direct-admission-of-existing-accounts.md) Punkt 3 gilt nur noch für Geräte einer Organisation (eigene Hardware eines Kunden; Begründung [ADR-470](adr/470-platform-key.md));
    Plattform-Geräte öffnen den `CK` jeder Person über den Plattform-Schlüssel, auch per `admit` Aufgenommener.
    Das wirkt, sobald ein Plattform-Gerät den `CK` der Person hält; sonst erst mit ADR-470 Schritt b (Browser bzw. Agent-Werkzeug der Person)
  - Schließt: ADR-470 Schritt b
- Regel / Stelle: [E-50](#e-50) Geheimnisse des Betreibers auf der Platte eines Geräts
  - Gebauter Stand heute: Die Betreiber-Abos liegen zentral: Eine Token-Datei ist seit 2026-12-27 kein Abo und kein Zugang mehr ([ADR-538](adr/538-a-runner-is-only-hardware.md) Abschnitt 5a); alte Dateien löscht der Betreiber.
    Das Betreiber-GitHub-Token ist eine Datei (`OPERATOR_GITHUB_TOKEN_FILE`, [ADR-053](adr/053-operator-github-account.md), [ADR-078](adr/078-github-identities.md) §7), die Schlüssel des Modell-Zugangs sind Dateien (`OPENROUTER_KEY_FILE`,
    `AGENT_RUNNER_OPENROUTER_MANAGEMENT_KEY_FILE`, [ADR-081](adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md); [spec/05-runner.md](spec/05-runner.md) §2).
    Jedes Plattform-Gerät braucht sie von Hand kopiert.
    Der Plattform-Schlüssel, unter dem sie zentral liegen werden, steht ([ADR-470](adr/470-platform-key.md))
  - Schließt: ADR-470 Schritt c
- Regel / Stelle: [E-50](#e-50) Kopplung und Schlüssel eines lokalen Agenten
  - Gebauter Stand heute: Die Kopplung und die privaten Schlüssel eines Agenten liegen nur auf seinem Rechner (`~/.agent-platform` oder Schlüsselbund, [spec/11-agent-access.md](spec/11-agent-access.md) §8.1).
    Ein anderer Rechner oder ein neuer Agent beginnt ohne sie und muss neu gekoppelt werden; bei einem Widerruf löscht das Werkzeug sie
  - Schließt: Entscheid des Owners (eigener Schlüssel je Agent oder zentral), dann Paket
- Regel / Stelle: [E-50](#e-50) Token der lokalen CLI-Brücke
  - Gebauter Stand heute: Die Brücke `agent cli-bridge` des Werkzeugs `agent` legt ihr Token beim Start selbst an und hält es nur in `$AGENT_HOME/cli-bridge.token` auf ihrem Gerät ([DESIGN.md](../../DESIGN.md) §17); auf diesem Gerät braucht es keinen Handgriff.
    Ein Prozess des Besitzers hinter einem Präfix aus `runtime-targets.json` bekommt es nur, wenn ihm `AGENT_CLI_BRIDGE_TOKEN` von Hand gesetzt wird, wie heute schon `AGENT_CLI_BRIDGE`
  - Schließt: Entscheid des Owners (Übergabe an solche Prozesse ohne Handgriff oder bleibende Ausnahme), dann Paket
- Regel / Stelle: [E-50](#e-50), [E-63](#e-63) Konten der Organisation hängen am eintragenden Agenten
  - Gebauter Stand heute: Ein Firmen-Datensatz (GitHub-Konto mit Signierschlüssel; seit [ADR-681](adr/681-github-app-company-identity.md) die GitHub App der Organisation mit ihrem privaten Schlüssel) gilt nur, solange sein Verfasser ein aktiver Admin oder ein nicht widerrufener Agent eines aktiven Admins ist ([spec/04-crypto.md](spec/04-crypto.md) §4.4, [ADR-078](adr/078-github-identities.md),
    `src/agent_runner/credentials/identities.py` `_author_key`).
    Eine neue Kopplung ersetzt seit [ADR-432](adr/432-any-number-of-orchestrators.md) keinen Agenten mehr; ungültig wird ein solcher Datensatz nur noch durch den ausdrücklichen Widerruf seines Verfassers (oder dessen Austritt), und Web und Werkzeug nennen ihn dann „nicht prüfbar“ mit dem einen Schritt zur Behebung
  - Schließt: Ersetzen behoben ([ADR-432](adr/432-any-number-of-orchestrators.md)); Datensätze, die den Widerruf ihres Verfassers überdauern: Paket noch nicht vergeben
- Regel / Stelle: [E-55](#e-55) Ein Kontomodell
  - Gebauter Stand heute: Nur der Passkey meldet im Browser an, ein Passkey ohne PRF wird abgewiesen ([E-12](#e-12)); es gibt weder E-Mail noch Passwort; ein Schlüssel meldet nur über das Agenten-Werkzeug an;
    ob ein Konto einen aktiven Passkey hat, unterscheidet heute Konten von Menschen und Konten eines Agenten allein (Wiederherstellung zu einem neuen Agenten, Ersetzen des Hauptorchestrators, alte Bestätigungsform; [ADR-071](adr/071-agent-own-account.md) §4, [ADR-082](adr/082-agent-own-identity.md) §9.10)
  - Schließt: AUTH-02 … AUTH-08 ([ADR-563](adr/563-one-account-model.md) §16)
- Regel / Stelle: [E-57](#e-57) Inhaltsfreie Nachrichten nach aussen und der Telegram-Kanal
  - Gebauter Stand heute: E-57 nennt die Tages-E-Mail des Business-Agenten die einzige geschriebene Ausnahme davon, dass Nachrichten an Personen ausserhalb der Plattform inhaltsfrei sind ([ADR-098](adr/098-working-modes.md) §5).
    Der Telegram-Kanal des gehosteten Orchestrators ([ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md), Abschnitt „What this amends“) spiegelt jeden Text des Orchestrators in die Telegram-Chats der Konten, die seine Person ausdrücklich verknüpft hat, und macht deren Texte zu Prompts; Telegram sieht diese Texte.
    ADR-706 ändert E-57 nicht und nennt die Frage offen: ob das eine zweite Ausnahme neben E-57 ist, entscheidet der Auftraggeber (die Vorgabe selbst: [E-69](#e-69))
  - Schließt: Entscheid des Auftraggebers zu E-57 und ADR-706
- Regel / Stelle: [E-58](#e-58) Berechnungen im Client
  - Gebauter Stand heute: Der Web-Client und das Agentenwerkzeug berechnen noch fachliche Grössen, Zustände und Regeln selbst aus Rohwerten des Hubs (Liste mit Stellen und Zielfeldern in [frontend-logic-inventory.md](frontend-logic-inventory.md));
    Spezifikationstexte, die eine solche Berechnung im Browser beschreiben, gelten bis zu ihrem Umzug (die Zahlen der Seite „Abos“ sind umgezogen: der Hub berechnet sie, [ADR-091](adr/091-subscriptions-at-a-glance.md) §3e)
  - Schließt: Die Pull Requests je Bereich in frontend-logic-inventory.md
- Regel / Stelle: [E-101](#e-101) Computing and fetching when a page asks
  - Gebauter Stand heute: The hub still computes shown values while it answers a request, for example the figures of the AI value overview ([ADR-1164](adr/1164-ai-value-overview.md)) and of the cost monitoring ([ADR-1010](adr/1010-cost-monitoring.md)), which their records describe as computed or summed in SQL from one snapshot of the request.
    The hub computes the estimate of the public price calculator from the visitor's input while it answers ([E-84](#e-84) point 8, `GET /v1/public/vm-offers` in [03-api.md](spec/03-api.md)).
    The live picture of the platform browser ([13-work-vm.md](spec/13-work-vm.md) section 13.6, [Idee 28](#k-idee-28)) reaches the hub only while a page watches it; the relay table `hub.browser_live` holds only the newest frame.
    The picture of a check for humans in a subscription login ([E-39](#e-39), [ADR-100](adr/100-parallel-subscription-logins.md)) reaches the hub only while its login request is active; the relay table `hub.request_picture` holds only the newest one.
    [E-46](#e-46) forbids a recording of either, so their repair needs a way that meets both rules.
    Repaired since 2026-12-29: the open pull requests of the page "Pull Requests" (`open-counts`, `open-all`, `open-list`, `open-history`), whose states, figures and chart the hub stores in the background ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 13).
    The tasks that took part in a pull request lie stored with their order and number per key epoch of a workgroup (migration `20270102011538_pr_task_part`); a request that names several of these places with tasks still merges their stored rows and counts each task once (`agent_hub.contexts.took_part`).
    This is an open deviation: the hub cannot see from the tags alone that they are one pull request, but devices and clients already name tags that belong together (`agent_hub.contexts.same`), and no order and number per pull request is stored from that yet.
    The other organizations with tasks "Finished today" are an open deviation too: they are counted while the hub answers (`of=done` of `GET /v1/me/attention/organizations`, `agent_hub.attention.organizations`), because their day begins at the local midnight of the asking browser, which the hub does not store.
    The numbers of every other situation are stored (migration `20270102011540_attention_org_total`).
    No complete list of such places exists yet.
    Since #4393 every fact and every figure of the list of a workgroup's linked pull requests is stored ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 14).
  - Schließt: A list of every place that computes or fetches at request time, then one pull request per area
- Regel / Stelle: [E-101](#e-101) The former pull request pages while `pulls_one_page` is off
  - Gebauter Stand heute: The pages that stand only while the feature is off still compute in the client, because the hub stores no order, filter or total for the reads they use ([ADR-1516](adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 15):
    `web/src/ui/screens/pulls/PullsScreen.tsx` orders its rows by "needs action first";
    `web/src/ui/screens/pulls/PullsAllScreen.tsx` filters and orders the loaded links and counts them;
    `web/src/ui/screens/pulls/PullsObligationsScreen.tsx` counts the loaded links;
    `web/src/ui/screens/pulls/PullsPeopleScreen.tsx` orders the persons by name and counts them;
    `web/src/ui/screens/open-pulls/RepoPullsScreen.tsx` orders by the oldest number and by the last change (its one number is the count of the hub).
    With the feature on, the hub filters, orders and counts in their place.
  - Schließt: the removal of these pages with the switch, which the owner orders
- Regel / Stelle: [E-62](#e-62) Ein Runner ist nur Hardware
  - Gebauter Stand heute: Der Runner-Dienst auf jedem Plattform-Gerät hält den Plattform-Schlüssel und die `CK` aller Personen, öffnet jede Zugangsdaten-Aufzeichnung, gibt Modell-Zugangsdaten im Klartext an das Gateway der VM, meldet Claude-Abos an (Setup-Token über Claude Code auf dem Gerät, Postfach-Automation mit Chromium), erneuert und misst sie, führt jede GitHub-,
    Postfach- und `dfx.debug`-Operation mit Zugangsdaten aus und liest Dateien des Betreibers (`OPERATOR_GITHUB_TOKEN_FILE`, `OPENROUTER_KEY_FILE`, `OPENROUTER_MANAGEMENT_KEY_FILE`); auf einem Mac-Controller ruft er mit dem Konnektor `MAC_MDM_COMMAND` die Programmierschnittstelle des MDM mit dem Zugang des Betreibers auf;
    der CI-Controller `agent-ci` eines Pool-Geräts hält den privaten Schlüssel der GitHub App „agent CI“ und ruft GitHub damit auf; er hält die Schlüssel der Organisationen und öffnet damit Prompts und Sitzungsdaten, die er nur weiterleiten soll;
    auch ohne diese Schlüssel liest er in seinem Prozess, was seine Sitzungen durch ihn schicken: die Antworten der Lese-Werkzeuge der Plattform, Parameter und Ergebnisse der Operationen, die er auf seinen VMs ausführt (`workvm.*`, `test.run`, `browser.*` mit dem dort getippten Text, auch Passwörtern, und den Aufzeichnungen `browser.action` und `browser.state`,
    dem Live-Bild des Browsers und dem Bildschirm von `vnc.open` der Art `session`, `subagent.*`), den Text der Aufgaben-Operationen sowie von `review.verdict` und `security.report`, die Protokolle der Testläufe und Work-VM-Jobs, den gespiegelten Workspace und, auf einem dedizierten Mac, Befehle, Ausgabe und Workspace von `mac.*` und dessen Bildschirm.
    Seit 2026-12-14 breiter: Entscheid A, den der Orchestrator des Auftraggebers wählte und mit dessen Worten „entscheide das selbst“ in der von der Plattform bestätigten Anweisung des Auftraggebers vom 2026-12-14 (10:05 UTC) berichtete ([E-78](#e-78), Nachtrag vom 2026-12-14), erweitert die Abweichung auf die Familie `openai`:
    die Datensätze `openai_api_key` und `openai_subscription` unter dem `CK` des Owners, die der Runner auf dem direkten Weg öffnet und dem Gateway der VM gibt, und Login und Erneuerung von OpenAI auf den Wegen von Claude Code (gebaut mit #1071 auf der Seite des Hubs und #1070 auf der Seite von Runner und Gast; nur bis P6 und unter den vier Bedingungen des Nachtrags)
  - Schließt: [ADR-538](adr/538-a-runner-is-only-hardware.md), Pakete P1–P7 (P7 erst mit seinen letzten Schritten, §4a und §7); dedizierte Macs: eigener Schritt nach P7, den der Auftraggeber bestellt (§4a)
- Regel / Stelle: [E-62](#e-62) Geräte einer Organisation
  - Gebauter Stand heute: Ausnahme bis zum Entscheid: Geräte einer Organisation (eigene Hardware eines Kunden, auch der eigene Mac von [ADR-074](adr/074-own-device-without-terminal.md)) behalten auch nach P6 die `cred`-Schlüssel, die sie mit der Zustimmung von [ADR-060](adr/060-direct-admission-of-existing-accounts.md) bekommen, die Zugangsdaten-Funktionen, die sie heute ausführen,
    und die Programme dafür ([ADR-538](adr/538-a-runner-is-only-hardware.md) §6).
    Ziel von [E-95](#e-95) (offen, Zeile „E-95 Jedes Abo nur beim zentralen Ausführer“): Abos misst und erneuert kein solches Gerät, sobald ein zentraler Ausführer misst, und den Schlüssel der Abos einer Organisation liest es nicht mehr
  - Schließt: Entscheid D-538-1 des Auftraggebers ([ADR-538](adr/538-a-runner-is-only-hardware.md) §9), dann Paket
- Regel / Stelle: [E-62](#e-62) Registry-Token des CI-Controllers
  - Gebauter Stand heute: Offene Abweichung; die Ausnahme vom 2026-12-09 ist durch [E-78](#e-78) aufgehoben (kein Token wird mehr eingerichtet).
    Gebaut ist: Der CI-Controller `agent-ci` auf einem Pool-Gerät hält je Registry ein Token, das an der Registry auf die Image-Repositories seiner Build-Regeln beschränkt ist (nur Lesen und Schreiben), in einer Datei seines eigenen Kontos (0600), und veröffentlicht damit die Images der Köpfe konfigurierter Zweige (`develop`, `staging`, nie Produktion), die seine CI-VMs bauen.
    Das Token gelangt in keine VM, das Konto des Runners kann es nicht lesen, und keine Pull-Request-Prüfung bekommt es ([ADR-538](adr/538-a-runner-is-only-hardware.md) §6, „Registry token of the CI controller“)
  - Schließt: Paket P4 von [ADR-538](adr/538-a-runner-is-only-hardware.md) (der zentrale Ausführungsdienst hält das Token und schiebt die Images), Neuausstellung mit P6
    Geändert am 2026-12-16 durch [ADR-538](adr/538-a-runner-is-only-hardware.md) Abschnitt 4c (Pull Request #1396): der zentrale Ausführer erhält ein eigenes neues Token; das Token eines Pool-Geräts wird beim Rollout von Abschnitt 4c Punkt 9, spätestens mit P6, widerrufen und nicht neu ausgestellt.
- Regel / Stelle: [E-62](#e-62) Telegram-Brücke des gehosteten Orchestrators
  - Gebauter Stand heute: Der Runner des Geräts, auf dem die neueste Haupt-Session mit einem Gerät des gehosteten Orchestrators einer Person läuft, öffnet ihren Datensatz `telegram_bot` mit ihrem `CK`, hält das Bot-Token im Klartext im Speicher, ruft Telegram damit auf (`getMe`, `getUpdates`, `sendMessage` und `deleteWebhook`, Letzteres nur, um einen anderswo gesetzten Webhook zu entfernen;
    seit [ADR-835](adr/835-telegram-voice-messages-and-files.md) auch `getFile` und den Download einer Sprachnachricht, seit [ADR-908](adr/908-telegram-pictures-and-files-as-attachments.md) auch eines Bildes oder einer Datei;
    seit ADR-706 §11 und §12 auch `sendChatAction`, `setMessageReaction` und `setMyCommands`), liest die Texte der verknüpften Chats im Klartext, lädt deren Sprachnachrichten (seit ADR-908 auch Bilder und Dateien) herunter und trägt den Ton (bei einem Bild oder einer Datei deren Bytes) (im Speicher, nur für die Übergabe) zum Gast der VM des Orchestrators, der ihn transkribiert,
    und spiegelt die Antworten des Orchestrators im Klartext dorthin; er beantwortet auch die Geräteanfrage `telegram.link` und schreibt dabei neue Versionen des Datensatzes.
    Benannt in [ADR-706](adr/706-telegram-channel-of-the-hosted-orchestrator.md), Abschnitt „Deviation from E-62 / ADR-538 (open owner decision)“.
    Seit dem Entscheid vom 2026-12-15 (Variante A) ist das eine benannte, offene Abweichung, keine erteilte Ausnahme.
    Varianten: (A) eine benannte, offene Abweichung für die Telegram-Brücke, bis der zentrale Ausführungsdienst sie betreibt, spätestens bis P6 von ADR-538, und ihr Paketschritt (eine Zeile in §2 und ein Eintrag in P4) in ADR-538; (B) Abfragen, Senden und Verknüpfen zurückhalten, bis der zentrale Ausführungsdienst besteht, und nur die Teile ohne Token ausliefern
  - Schließt: Entscheid getroffen am 2026-12-15: Variante A, vom Orchestrator entschieden im Auftrag des Auftraggebers vom 2026-12-15 (alle offenen Pull Requests fertigstellen, allein entscheiden), vom Auftraggeber umkehrbar (Pull Request #1320).
    Die Brücke ist eine benannte, offene Abweichung, bis der zentrale Ausführungsdienst sie betreibt, spätestens bis P6; ihr Paketschritt steht in ADR-538 (eine Zeile in §2 und ein Eintrag in P4).
    Das Verschieben des laufenden Bot-Tokens ist davon ausgenommen (ein laufender Zugang).
    [ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md) P12 zählt die Brücke zur Koordination; ob ein Teil, der das Token hält, auf den Hub geht, ist dort D-3.
    [ADR-538](adr/538-a-runner-is-only-hardware.md) ordnet die Brücke, ihr Token und `telegram.link` schon dem zentralen Ausführungsdienst zu (Summary, §1, §4: jede Funktion, die einen Zugang hält oder öffnet, und jede Geräteanfrage dieser Art; seine Listen sind Beispiele); ihr Paketschritt (eine Zeile in §2 und ein Eintrag in P4) steht seit dem 2026-12-15 dort (Pull Request #1320).
    P0 gilt auch („nothing new is moved onto a runner device“), und die Abweichung endet spätestens mit P6: der Strip entfernt den Credential-Cache, über den die Brücke den Datensatz liest, und die Scope-Schlüssel `cred` und `platform` von den Runner-Geräten.
    Die Texte der Session, die der Runner dabei liest, deckt ADR-538 §4a mit P7 schon ab: nach P7 liest oder versiegelt der Runner keinen Session-Inhalt mehr, und die Liste in §4a ist eine Bestandsaufnahme, keine Definition (wer sie dann versiegelt, ist D-538-3); dafür braucht es keine Ergänzung
- Regel / Stelle: [E-62](#e-62) Kompromittierter Hub-Host
  - Gebauter Stand heute: Seit dem Entscheid D-538-2 vom 2026-12-16 läuft der zentrale Ausführer auf dem Hub-Host, nie auf einem Runner-Gerät ([ADR-538](adr/538-a-runner-is-only-hardware.md) §9); in der Produktion ist noch keiner installiert.
    Wer den Hub-Host beherrscht, erreicht damit die Schlüssel des zentralen Ausführers – den zentralen Plattform-Schlüssel, jeden `CK` und die Schlüssel jeder Organisation mit Plattform-Zugang – und jede Zugangsdaten-Aufzeichnung, die sie öffnen: dieselbe Reichweite wie ein kompromittierter zentraler Ausführer ([ADR-538](adr/538-a-runner-is-only-hardware.md) §8, „Compromised hub host“).
    Getrennt bleiben die Hub-Anwendung und der Ausführer als Prozesse unter eigenen Konten ohne gemeinsamen Schlüssel; die Grenze des Hosts trennt sie nicht mehr.
    Root auf dem Hub-Host oder ein Prozess, der aus dem Hub, aus dem Ausführer oder aus der Sandbox eines Logins (dem Container pro Login von [ADR-538](adr/538-a-runner-is-only-hardware.md) §2; er teilt den Kernel des Hub-Hosts) auf den Host ausbricht, erreicht beide.
    Dieser Container-Modus ist vom Orchestrator am 2026-12-19 nach der stehenden Regel des Auftraggebers bestätigt und als Opt-in-Einstellung gebaut, ungenutzt bis eine Person die Aktivierung auf dem Hub-Host freigegeben hat.
    Das Null-Wissen gegenüber dem Hub ([§5](#k-5)) gilt damit für die Hub-Anwendung, nicht gegen den, der den Hub-Host beherrscht.
  - Schließt: Eine erfasste Ausnahme mit ihrem Grund, kein Paket: der Auftraggeber hat den Ausführer am 2026-12-16 trotz dieser Reichweite dorthin gelegt; ändern kann das nur ein neuer Entscheid des Auftraggebers zu D-538-2.
    Bis dahin mindern die Härtung des Hub-Hosts und die Entzertifizierung des Ausführers mit den Rotationen von ADR-538 §8 den Schaden
- Regel / Stelle: [E-66](#e-66) Der Hub löscht nicht – bewusst nicht geänderte Stellen (Stand 2026-12-08; alle übrigen Stellen der Liste vom 2026-12-07 sind umgesetzt, [ADR-111](adr/111-bounded-hub-storage.md) §7)
  - Gebauter Stand heute: **(a) Geheimes Material:** Challenge und `hub_value` einer Zeremonie (die Zeremonie-Zeile bleibt ohne sie; der Export nimmt die Zeremonien der Benutzer der Organisation mit 32 Null-Bytes als Challenge, einem Null-Platzhalter statt eines gesetzten `hub_value` und `expires_at` höchstens zur Exportzeit mit, so dass eine wiederhergestellte Zeremonie nie abschliesst;
    Zeremonien ohne Benutzer gehen mit dem Benutzer oder der Session ihres Pairings oder mit der Organisation ihrer Einladung, die einer Plattform-Einladung in jeden Export, alle übrigen in keinen, siehe (f)); privater Schlüssel von `push_key`;
    versiegeltes Schlüsselmaterial in erhaltenen Zeilen (Identitäts-Bundles, Agenten-Bundles, Schlüssel-Wraps, Einladungspakete, DFX-Schlüsselumschläge, Wraps von Community-Beitrittsanfragen, Plattform-Wraps von `CK`, Inhalte von Zugangsdaten ausser persönlichen Regeln, Push-Schlüssel;
    der Push-Endpunkt bleibt nur als `endpoint_sha256`) und das Zurücksetzen abgelaufener Agenten-Übergaben – die Metadaten bleiben, das Geheimnis nicht. **(b) Datenschutzversprechen:** Inhalt gelöschter Community-Nachrichten – [ADR-069](adr/069-community-chat.md) verspricht, dass eine Löschung ihn tilgt;
    Metadaten bleiben, Inhalt nicht. **(c) Widerspruch zu [E-46](#e-46) und REVIEW.md „Text only“:** Live-Bilder des Browsers (`browser_live`) und Zwischenbilder im Speicher;
    das Bild einer Prüfung für Menschen eines Logins in der ungeloggten Tabelle `hub.request_picture` (Migration `20261212144627_request_pictures`, [ADR-100](adr/100-parallel-subscription-logins.md) Nachtrag vom 2026-12-12):
    der Hub reicht nur das neueste je Anfrage weiter und löscht es mit der nächsten Antwort nach seinem `verify`, mit dem Ende der Anfrage, mit dem Ausmustern ihres Geräts und nach ihrem Ablauf (`agent_hub.requests.store`:
    `drop_picture`, `drop_ended_pictures`, `fail_device`, `add_response`) – ein Bild, das der Hub nach dem Entscheid des Auftraggebers vom 2026-12-12 nicht speichern darf, keine informative Information; offener Punkt für den Auftraggeber;
    abgewiesene `session.terminal`-Ereignisse, das Entfernen gespeicherter `session.terminal`- und `browser.action`-Ereignisse (`hub.prune_terminal`, `hub.prune_browser`, `agent-hub storage-cleanup --apply --class terminal` und `--apply --class browser-pictures`, ohne `--apply` nur gemessen;
    die damalige Phase `browser` hat am 2026-12-12 auf dem Produktions-Hub alle 19 155 gespeicherten `browser.action`-Ereignisse, 1,13 GB, entfernt;
    für DEV und STG ist kein Lauf festgehalten). **(d) Zur Laufzeit abgeleitet, Information anderswo gespeichert:** die Projektionen (`orgs/projection.py` mit `org.platform_access_grant`, `platform/projections.py`, `whiteboards/projection.py`, Support-Freigaben und `support_person`;
    neu aufgebaut aus den Logs `membership_entry`, `platform_entry`, `event` und `audit`, die nur wachsen), ebenso Schlüssel, Zustand und `certified_seq` eines Plattform-Geräts (das Plattform-Log hält sie; die übrigen Spalten des Geräts sind erhalten); von Migrationen vorbelegte Zeilen (`metric_rollup_cursor`, `prompt_steps_by_time`, `market_price`);
    der Restore (schreibt nur in eine leere Datenbank; sein einziges `DELETE` entfernt vorbelegte Zeilen; aus mehreren Exportdateien übernimmt er je Zeile nur die neueste Fassung, die älteren Fassungen kommen im Export als `row_history` mit); Leases der Browser-Beobachtung (Audit `read.stream.browser`); `schema_version` (Kopf des Exports);
    Cursor (`metric_rollup_cursor`, `event_audit_cover`, `scope_head`, `device_stream`, `task_counter`, `prompt_steps_by_time`); additive Zähler (`usage_model_counter`, `usage_daily`, `reservation_counter`, `charge_daily`, `charge_person_daily`, `metric_total`; die Buchungen stehen in `charge` und `credit_entry`); `credit_account`; `platform_policy`;
    `dedupe_slot` (die Operation behält `dedupe_epoch`/`dedupe_tag` und `operation_transition`); `task_attention`. **(e) Frühere Migrationen:** die einmaligen Datenänderungen von 0022, 0054, 0065, 0076, 0089, 0092 und `0102_github_delivery_sealed` (entfernt Klartextspalten, die 04-crypto.md §7 dem Hub nicht erlaubt) bleiben, wie sie sind;
    künftige Migrationen folgen E-66. **(f) Exportausnahme:** Zeilen ohne jeden Bezug zu einem Eigentümer in Tabellen mit Personendaten oder Daten anderer Organisationen – offene Agenten-Pairings ohne Benutzer und Session, Zeremonien ohne Benutzer, Pairing und Einladung,
    ihre Zeilen in `row_history` (`sel_kind` `none`) und die Anfrage-Nonces eines solchen Schlüssels (`owner_kind` `none`) – bleiben erhalten, gehen aber in keinen Export: sie gehören zu keiner Organisation, tragen eine Netzadresse oder IDs einer anderen Organisation und bleiben nur in der Datenbank des Hubs;
    ebenso geht `device_presence.inbox_drained` in keinen Export (live als NULL, in den Zeilen von `row_history` ohne den Schlüssel): die Spalte nennt Arbeitsgruppen anderer Organisationen, die ein Plattform-Gerät bedient, wird nur gelesen, solange das Gerät verbunden ist, und jedes Verbinden setzt sie zurück (reine Laufzeitbuchhaltung,
    im Hub selbst samt Verlauf erhalten) (`hub` bleibt den Tabellen vorbehalten, die ausdrücklich hubweit sind: Community-Mitglieder, -Moderatoren und -Beitrittsanfragen sowie Plattform-Einladungen und ihre Zeremonien).
    Ergänzt am 2026-12-15: Das Entfernen gespeicherter Ereignis-Inhalte von vor dem 2026-12-14 (`session.tool`, `operation.result`, `workvm.run`, `session.file` über 8192 Byte versiegelt;
    `hub.prune_event_contents`, `agent-hub storage-cleanup --apply --class event-contents-2026-12`, mit Platzhalter in `hub.event_removed`) ist keine offene Abweichung: der Auftraggeber hat es entschieden ([E-66](#e-66), Ergänzung vom 2026-12-15).
    **No deviation since 2027-01-01, because a person triggers it with a command** (recorded by WM-12, pull request #1834, [ADR-906](adr/906-work-management.md) §7):
    `agent-hub reports-reset` löscht die Projektionstabellen der Berichte `report_task`, `report_topic`, `report_sprint_series`, `report_sprint`, `report_scope_wg` und `report_worklog` (`reports/projection.py`, abgeleitet aus `audit`, das nur wächst) und setzt ihren Cursor `report_cursor` zurück; der Job berechnet sie danach aus dem Audit neu.
    No request and no job deletes there.
    **Speicher:** ohne Löschen wächst die Datenbank (Quellen: ADR-111, `tests/platform/hub/storage/test_measured_sizes.py`); erwartet je Tag (Zeilen = Takt × Anzahl, Bytes = Zeilen × Zeilengrösse aus der Spaltenliste; jede Zahl mit Quelle in ADR-111 §7): `outbox_receipt_removed` etwa 514 000 Zeilen / 98 MB und `metric_sample_removed` etwa 575 000 Zeilen / 242 MB (Messung vom 1. Dezember;
    mit der CPU-Gesundheit von `20261210090918_cpu_health` bis etwa 259 MB), `metric_rollup_removed` ab Tag 90 etwa 28 800 Zeilen / 12 MB, mit der CPU-Gesundheit bis etwa 16 MB (rund 100 Messobjekte × 288 Fünf-Minuten-Fenster), `request_nonce_removed` etwa 0,2 KB je signierte Anfrage, für immer, exportiert mit dem Eigentümer ihres Schlüssels (die Zahl der Anfragen nennt das Repository nicht),
    die Kontext-Archive höchstens etwa 19 GB (0,8 GB/h am 30. November, seither kleiner, ohne Zahl im Repository – das Hauptrisiko); in `row_history` je Session, die den ganzen Tag Anfragen stellt, bis 8 640 Zeilen / 2,9 MB (`usage_counter`, ein Eintrag je 10 s), je Gerät bis 5 760 Zeilen / 2,9 MB (Kapazität, Herzschlag alle 15 s) und bis 115 MB bei voller,
    sich mit jeder Messung ändernder VM-Startwarteschlange, je Abo etwa 0,06–0,1 MB (Lesungen alle 900 s) und ab Tag 90 weitere 0,09 MB (Abo-Verlauf); die Zahl der Sessions, Geräte und Abos nennt das Repository nicht; vor dem Rollout misst der Betreiber die Tagessumme der Grössen von `session.context_saved` im Audit, diese Anzahlen und den freien Platz und bemisst die Platte.
    Ergänzt am 2026-12-14 (Entscheid B, Migration `20261214164822_narrow_archives`, [E-66](#e-66)): `outbox_receipt_removed` und `request_nonce_removed` wachsen nicht mehr, `metric_sample_removed` nur noch um Rohmesswerte ohne Rollup, `context_chunk_removed` nur noch um die Chunks des letzten Checkpoints jeder Session, von Protokollen und Uploads.
    Ergänzt am 2026-12-26 ([E-66](#e-66), [ADR-3022](adr/3022-what-the-hub-stops-keeping.md)): `context_chunk_removed` behält 72 Stunden, die Ereignisse `session.hook` und `platform.read` bleiben 14 Tage; beides ist keine offene Abweichung, sondern in der Ergänzung vom 2026-12-26 geregelt.
    Ergänzt am 2026-12-15 (zweiter Entscheid, [E-66](#e-66)): Fünf Klassen von `agent-hub storage-cleanup` (`checkpoint-oversized` bis `log-archive`) entfernen von Hand Live-Checkpoints über 32 MiB, versiegelt vor dem 2026-12-11, und Protokolle, angenommen vor dem 2026-12-13, beide von Tasks, an denen keine Session arbeitet, mit ihren archivierten Chunks.
    Added on 2027-01-01 ([E-66](#e-66), supplement of that day): (b) is no deviation any more, because a person triggers the deletion of a community message.
  - Schließt: (a), (d), (e) and (f) stay for the reason given; (b) is settled by the supplement of 2027-01-01; (c) needs a decision between E-46 and E-66; storage needs the measurement before the rollout
- Regel / Stelle: [E-66](#e-66) point 2 – deletions by a person that the software does not really carry out (as of 2027-01-01)
  - Gebauter Stand heute: what a person deletes leaves the live tables or the view, and a copy or the original stays stored.
    The copies in `hub.row_history` never hold the sealed content of a credential, a login or a key; three of the marked rows below do keep their secret.
    - **Copied into `hub.row_history`:** the trigger `hub.keep_row()` copies the row a person deletes, without its secrets (`agent_hub.storage.history.HISTORY`, migration `20261210092540_row_history`).
      This concerns, among others, credential records, subscriptions with their readings, mailboxes, GitHub identities, agent profiles, links of tasks, links of pull requests, push subscriptions and an unfinished registration.
      Records that are a user's own text and no secret - personal rules and the `orchestrator_*` records - stay there as a whole, sealed.
      No API answers with these rows, but the export of an organization carries those that belong to it, its workgroups, tasks and sessions, its users and its devices.
      The copies selected by the user (`sel_kind` `user`) of a withdrawn unfinished registration are in no export of an organization when the user was never a member: the withdrawal takes the user from the invitation, so these rows stay in the hub alone.
      The history of the invitation itself keeps the former `registered_user` and `registered_at` and is exported: with its organization, or with every organization for an invitation of the platform.
      That withdrawal (`agent_hub.auth.jobs.USER_ROWS`) names neither `hub.vault_item` nor `hub.central_credential`.
      A personal item of the vault would stay live with its `ct`, and a model credential would stop the withdrawal, because it refers to `hub.principal`; whether an unfinished account can have such a row is not checked.
    - **Moved into an archive `hub.<table>_removed`:** the classes `checkpoint-oversized`, `checkpoint-oversized-idle` and `log-stored` of `agent-hub storage-cleanup`, which the operator applies by hand, delete live objects.
      The metadata of each object stays in `hub.context_object_removed` without a limit.
      The chunks the trigger archives stay in `hub.context_chunk_removed` until 72 hours have passed or the operator applies the matching archive class.
      The attachment archives get nothing from a person's deletion today, because no function lets a person delete a stored attachment.
    - **Only marked, and the secret stays:** the row stays in its live table with its secret and gets a mark.
      - A model credential: `DELETE /v1/me/model-credentials/{kind}` only sets `removed_at` on `hub.central_credential`, and the sealed content `ct` stays (`agent_hub.model_credentials.store.remove`).
      - An item of the agent vault: a person can only revoke it, which sets `revoked_at` on `hub.vault_item`, and its sealed content `ct` stays ([ADR-101](adr/101-agent-vault.md)).
      - A GitHub webhook: retiring it sets `retired_at` on `hub.github_hook`, and its `secret` stays.
    - **Only marked, without a secret:** the row stays in its live table and gets a mark.
      This concerns, among others, a removed passkey (`removed_at`), a retired approval passkey (`retired_at`), a removed Telegram bot (`removed_at`), a removed checklist item of a milestone (`ended_at`), a voided work log (`voided_at`),
      an ended task pin (`unpinned_at`), an ended task watch (`ended_at`), a removed repository watch and a removed pull request ignore (both `removed_at`).
    - **Whiteboard entries:** a deletion adds the event `whiteboard.delete`; the earlier events of the entry stay in `hub.event`, and the hub still lists the entry with `deleted: true`.
    - **No function to delete:** among others, a direct message ([ADR-1050](adr/1050-direct-messages.md)), a task with its messages, a stored attachment, a finished account (`DELETE /v1/me/registration` takes only an unfinished one) and, as named above, an item of the agent vault.
  - Schließt: no package yet; what the software does in each of these places needs an order of its own
- Regel / Stelle: [E-66](#e-66) Der Hub löscht nicht – gefaltete GitHub-Budgetberichte ([ADR-1914](adr/1914-every-github-quota-wait-is-a-defect.md) Lücke G6)
  - Gebauter Stand heute: Der Job `github_budgets.fold` löscht jede Zeile von `hub.github_budget_report` in der Transaktion, die sie in die Stunden, die Limitwechsel, die Aufschlüsselung und das Mangelsignal faltet (`agent_hub.github_budgets.store.FOLDED`); ein gescheiterter Durchlauf löscht nichts.
    Nur diese Zeilen; der Writer darf auf dieser Tabelle löschen (Migration `20261221151506_github_capacity`), `agent_hub.storage.history.EXEMPT` führt sie in der Klasse `owner-exception`.
    Die Tests `test_the_request_keeps_the_report_and_the_job_folds_it_once` und `test_a_failed_pass_neither_folds_nor_deletes_its_reports` (`tests/platform/hub/monitoring/test_github_capacity.py`) und das Recht des Writers in `tests/platform/hub/test_schema.py` halten sie fest.
  - Schließt: Eine erfasste Ausnahme mit ihrem Grund, kein Paket: der Auftraggeber hat sie am 2026-12-22 ausdrücklich entschieden (Option 1, [E-66](#e-66), Ergänzung vom 2026-12-22); ändern kann sie nur ein neuer Entscheid des Auftraggebers
- Regel / Stelle: [E-66](#e-66) Der Hub löscht nicht – Abo-Datensätze ohne abgeschlossenen Login ([ADR-1892](adr/1892-subscriptions-owned-by-an-organization.md) §6e)
  - Gebauter Stand heute: Der Job `subscriptions.unfinished` entfernt sie 30 Minuten nach dem Speichern (`agent_hub.subscriptions.unfinished`); ohne Meldung des messenden Geräts über genau die gespeicherte Version löscht er nichts.
    Die Tests in `tests/platform/hub/usage/test_subscription_unfinished.py` halten es fest.
  - Schließt: Eine erfasste Ausnahme mit ihrem Grund, kein Paket: Anweisung des Auftraggebers vom 2026-12-27 ([E-66](#e-66), Ergänzung vom 2026-12-27)
- Regel / Stelle: [E-70](#e-70) Ruhige Seiten
  - Gebauter Stand heute: Ausser den vier umgebauten Seiten (`/subscriptions`, `/subscriptions/usage`, `/subscriptions/manage`, `/platform/fleet`) und den Task-Seiten des Arbeitspakets WP-1 (`/o/:org`, `/o/:org/tasks`, `/o/:org/w/:wg` mit ihren Unterseiten `/o/:org/situation`, `/o/:org/people`, `/o/:org/tasks/all`, `/o/:org/w/:wg/all`) ist keine Route der Web-App an den Kriterien C1–C14 umgebaut.
    Elf Routen bestehen die Prüfung der Kriterien C2, C3, C7, C8, C9 und C12 schon heute (`*`, `/app`, `/login`, `/invite`, `/recover`, `/connect`, `/o/:org/workgroups`, `/o/:org/skills`, `/o/:org/monitoring`, `/settings/preferences`, `/settings/connections`); ihre übrigen Kriterien gehören zu ihren Arbeitspaketen.
    Bei den anderen (Stand 2026-12-08, gemessen mit einer grossen echten Organisation bei 1470 × 923 px): Seiten sind beim Aufruf viele Bildschirmhöhen lang (Pull Requests 15, Einträge ohne Gerät im Monitoring 13, Audit 11, Konto und Sicherheit 9, Session 8,5, Benachrichtigungen 4,2, Workgroup-Einstellungen 3,5); Zeiten stehen mit Millisekunden;
    Zustände, Operationstypen und Audit-Aktionen stehen als roher Code; IDs stehen statt Namen; ein Befehl ist an mehreren Stellen der einzige Weg; Anrede, Begriffe und Schreibweise wechseln.
    Jede Route, die die Prüfung noch nicht besteht, steht in der Ausnahmeliste `web/e2e/volume/calm-allow.ts` mit ihrem Arbeitspaket; eine Route, die sie besteht, steht nicht darin (sonst schlägt der Lauf fehl), und die Liste wird nur kürzer.
    Das Kriterium C15 (Erklärtexte hinter dem i-Symbol, seit 2026-12-26) ist auf den bestehenden Seiten, auch den umgebauten, noch nicht überall umgesetzt; das geschieht in eigenen Pull Requests.
    Die Telefongrösse und die drei Support-Seiten sind im Browser noch nicht angesehen.
    Die Änderung vom 2026-12-26 (höchstens 10 Einträge je Liste neben anderem Inhalt, Listenseiten laden beim Scrollen, kein Bedienelement für weitere Einträge) ist festgelegt, aber noch nicht gebaut
  - Schließt: für die Änderung vom 2026-12-26 die Pull Requests der einzelnen Bereiche; Arbeitspakete WP-2 … WP-8 in [calm-pages-work-packages.md](calm-pages-work-packages.md); für Anrede und Begriffe (WP-7, WP-8) vorher die Entscheide D-796-1 und D-796-2 des Auftraggebers ([ADR-796](adr/796-calm-pages.md))
- Regel / Stelle: [E-71](#e-71) Eine Auslastung je Gerät
  - Gebauter Stand heute: Die Regel ist umgesetzt.
    Als einzige alte Form nimmt der Hub in einem Heartbeat noch die beiden entfernten Zähler `cpu_load_pct` und `cpu_load_max_pct` an und verwirft sie (nicht gespeichert, nicht gelesen, nicht ausgeliefert), damit ein Gerät mit dem Runner vor E-71 verbunden bleibt; ein solches Gerät meldet keine Messung und bekommt bis zu seiner Aktualisierung keine neue Session.
    Die Auslegungen der Umsetzung (unter anderem: der grössere der beiden Werte als Auslastung) stehen als offene Entscheidungen des Auftraggebers in [ADR-819](adr/819-one-load-score-per-device.md)
  - Schließt: Folgeschritt, sobald jedes Gerät eine Auslastung meldet: die beiden Zähler entfallen aus Vertrag und Hub ([ADR-819](adr/819-one-load-score-per-device.md), Abschnitt 9, Schritt 2)
- Regel / Stelle: [E-76](#e-76) Ein Gerät entscheidet nichts
  - Gebauter Stand heute: Runner und Gast-Agent entscheiden heute noch an vielen Stellen selbst: Wahl und Rangfolge (VM, Konto, Golden, Grösse;
    das Modell auf dem vom Hub vorgegebenen Zugang), Zulassung nach eigener Regel, Ausweich- und Wiederholungsregeln, Zeitpläne, die Wahl des messenden Geräts und Fristen und Schwellen aus Konstanten und Einstellungen des Geräts (Liste mit Stelle, Urteil und Risiko in [runner-logic-inventory.md](runner-logic-inventory.md))
  - Schließt: Die Arbeitspakete in runner-logic-inventory.md ([ADR-820](adr/820-a-device-decides-nothing.md)); gebaut sind die Wahl des Abos durch den Hub ([E-73](#e-73), [ADR-818](adr/818-the-hub-chooses-the-subscription-of-a-session.md)) und ein Lastwert je Gerät ([ADR-819](adr/819-one-load-score-per-device.md))
- Regel / Stelle: [E-77](#e-77) Arbeitsmanagement wie in Jira
  - Gebauter Stand heute: Gebaut ist der Stand von [E-41](#e-41): erfasste Tasks mit drei festen Status, Dringlichkeit, Person, Thema, Labels, eigenen Feldern, Verknüpfungen, Liste, Tabelle, Board der Task-Übersicht, gespeicherten Ansichten, Verlauf und Import ([ADR-107](adr/107-captured-tasks.md), [ADR-108](adr/108-task-dashboard.md), [ADR-455](adr/455-jira-like-tickets.md)).
    Es fehlen: eigene Status und Workflows, Vorgangstypen, Hierarchie und Schlüssel, Rang und Statusboard, Sprints und Backlog, Start- und Fälligkeitsdatum mit Zeitachse, Abfragesprache, Berichte und Dashboards, Automatisierungsregeln, Beobachter, Zeiterfassung, Sammelbearbeitung, Tastenkürzel, der dunkle Modus.
    Festgelegt sind die Entscheide und die Grenzen der Pakete; gebaut und spezifiziert ist davon nichts
  - Schließt: Pakete WM-01 … WM-26 in [work-management-work-packages.md](work-management-work-packages.md) ([ADR-906](adr/906-work-management.md)); vorher die Entscheide D-906-1 … D-906-11 des Auftraggebers (ADR-906 Abschnitt 14), je mit Empfehlung, nach der gebaut wird, solange er nichts anderes entscheidet; darunter D-906-6: die Bestätigung des Eintrags E-77 selbst, die angefragt ist
- Regel / Stelle: [E-78](#e-78) Runner-Geräte sind austauschbare VM-Hoster
  - Gebauter Stand heute: Runner-Geräte sind nicht austauschbar: Der CI-Dienst `agent-ci` läuft noch als eigener Dienst auf einem bestimmten Gerät, bis er dort nach [ci-controller.md §8.1](runbooks/ci-controller.md#81-hand-the-controller-over-to-the-hub-and-switch-the-device-off) entfernt ist;
    der Hub übernimmt seine Aufgaben von selbst, sobald er schweigt (#4534), und Prüfungen, Image-Builds und Messläufe nimmt jedes Gerät;
    scheitert der Start einer Arbeits-VM oder einer Kind-Session, gibt der Hub sie keinem anderen Gerät (der Fehlstart zählt aber für das Gerät);
    scheitert das Fortsetzen einer Session, die schon gearbeitet hat, mit einem Grund, den der Runner selbst meldet, gibt der Hub sie keinem anderen Gerät und zählt es nicht;
    beendet dagegen der Watchdog des Hubs ein Fortsetzen, das nicht zurückkommt (`stalled`), geht der nächste Versuch an ein anderes Gerät, ohne dass es zählt ([ADR-371](adr/371-stuck-tasks-the-platform-repairs-itself.md), Nachtrag vom 2026-12-22, `health.STALLED_RESUME`)
    (sonst geht nur der nächste Versuch einer Haupt-Session, deren Start scheiterte, bevor sie je arbeitete, an ein anderes Gerät, und ein Gerät mit wiederholt gescheiterten Starts bekommt keine neue Arbeit, solange ein anderes sie nehmen kann);
    neun Merkmale meldet ein Runner nur unter einer Bedingung seines Geräts (Konfiguration, Anmeldeprogramm, Beleg des Golden Image), sie stehen mit Ziel und Paket in `tests/platform/runner_features/device_local.json`, und die Plattform-Übersicht nennt jedes abweichende Gerät (`feature_difference`);
    ein Gerät, das dedizierte Macs steuert, hat eine eigene Rolle; Geräte sind einzelnen Organisationen und Workgroups zugeteilt und halten deren Schlüssel, eine Aufgabe läuft nur auf einem zugeteilten; der Geräteschlüssel dient nicht nur der Anmeldung, sondern empfängt auch Schlüssel von Inhalten ([A25](#a-25));
    ein Checkpoint einer Session über der Grössengrenze des Hubs (32 MiB, [ADR-111](adr/111-bounded-hub-storage.md)) bleibt nur auf seinem Gerät, und die lokale Datenbank des Runners wird nicht vollständig mit dem Hub abgeglichen (etwa `runner.orchestrator_state`, [ADR-320](adr/320-hosted-orchestrator.md), und `runner.ping`);
    der gehostete Orchestrator bleibt auf seinem Gerät – seit dem Entscheid des Owners vom 2026-12-22 ([ADR-940 §7](adr/940-monitor-mode.md), Nachtrag) auch bis zu 24 Stunden nach dem Ende seiner Hauptsitzung,
    damit die nächste Hauptsitzung derselben Aufgabe auf demselben Gerät sein Pairing ohne neue Freigabe übernimmt ("sealed under his credential key, the same way a VM switch already works");
    ein Gerät, das vor dem Strip von [ADR-538](adr/538-a-runner-is-only-hardware.md) installiert wurde, trägt mehr als eines danach; die Runner-Software enthält mehr als das Minimum an Logik und hält Schlüssel von Diensten und Personen (dazu die Zeilen zu [E-62](#e-62) und [E-76](#e-76) sowie die zu [E-50](#e-50) über die Geheimnisse des Betreibers auf der Platte eines Geräts);
    ein CI-Check läuft auf dem Gerät seines Controllers, kein anderes Gerät übernimmt ihn, weil der Hub keine Kopie des Arbeitsverzeichnisses mehr speichert (seit c3d31e6, [ADR-631](adr/631-a-task-moves-off-a-device-short-of-room.md), Nachtrag vom 2026-12-12); die VM eines `test.run` platziert der Hub selbst, ohne Kopie am Hub,
    solange der Schalter `placed_test_runs` an ist ([ADR-1776](adr/1776-placed-test-runs.md); `src/agent_hub/features.json`)
  - Schließt: Weitergabe von Testläufen und CI-Checks an ein Gerät mit Platz: Entscheid des Auftraggebers zwischen einer Weitergabe durch den Hub ohne Speichern und dieser Bindung (offener Punkt 1A/1B des Nachtrags zu ADR-631), danach Paket noch nicht vergeben –
    entschieden am 2026-12-19 durch [E-92](#e-92): die Bindung wird nicht hingenommen, die Weitergabe kommt ohne Kopie am Hub (Lücken V2 und V6 von [ADR-1774](adr/1774-every-vm-is-self-contained-and-placed-independently.md)); V2 für `test.run`: [ADR-1776](adr/1776-placed-test-runs.md);
    für Arbeits-VM, Testlauf, Browser-VM, CI-Check und Kind-Session die Pakete ML-18, ML-19, ML-20 und ML-17 von [runner-host-inventory.md](runner-host-inventory.md), gleich nach ML-01 vor allen anderen (Schärfung von E-78 vom 2026-12-22),
    mit dem Arbeitsverzeichnis nach [ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-13 (Abschnitt „Placement of work on any device“, mit den Zahlen vom 2026-12-22);
    die Daten zwischen zwei Geräten laufen seit [ADR-4674](adr/4674-data-between-two-devices-passes-a-process-of-its-own.md) (Entscheid des Auftraggebers vom 2026-12-31) über den Vermittler, einen eigenen Prozess des Hubs, statt durch den Hauptprozess;
    CI-Dienst und Veröffentlichung der Images weg von den Geräten: Paket P4 von [ADR-538](adr/538-a-runner-is-only-hardware.md) in der Fassung von E-78, vorgezogen; vollständiger Abgleich der lokalen Datenbank und der gehostete Orchestrator: Paket noch nicht vergeben; Builds auf jedem Gerät und Übernahme durch ein anderes: Paket noch nicht vergeben;
    Arbeits-VM und Kind-Session nach gescheitertem Start auf einem anderen Gerät: ML-18 und ML-17; eine Session nach einem gescheiterten Fortsetzen, das der Runner selbst meldet, auf einem anderen Gerät: Paket noch nicht vergeben;
    Zuteilung an Organisationen und Workgroups und Checkpoints über der Grössengrenze: Pakete noch nicht vergeben; der Rest mit [ADR-538](adr/538-a-runner-is-only-hardware.md) P5–P7 und [ADR-820](adr/820-a-device-decides-nothing.md)
- Regel / Stelle: [E-78](#e-78), [E-96](#e-96) Software auf dem macOS der Runner-Geräte
  - Gebauter Stand heute (`develop` 5c5a013): Auf dem macOS jedes Runner-Geräts läuft der ganze Runner (LaunchDaemon `swiss.dfx.agent-runner`, 42 Aufgaben, seine eigene PostgreSQL), dazu der Wartungsdienst als root alle 15 Minuten, der Update-Dienst als root einmal je Minute (erlaubt nach E-96 Punkt 5), der Wächter des Paketfilters als root alle 2 Sekunden, auf einem Pool-Gerät der CI-Controller.
    Dazu kommen bis zu 250 Slot-Konten mit ihrer Gruppe, zwei sudo-Regeln mit ihren Wrappern, das APFS-Volume `AgentWorkVM` mit seinem Eintrag in `/etc/fstab`, die Anmeldeprogramme und der Profiler.
    Code auf dem Host fragt Benutzer und Gruppen ab (`id -u`, `pwd`, `grp`, `dscl`) und startet Prozesse als andere Konten (`sudo -n -u`); die vollständige Liste mit Stelle und Ziel steht in [runner-host-inventory.md](runner-host-inventory.md).
  - Schließt: die Arbeitspakete ML-01 bis ML-22 von [runner-host-inventory.md](runner-host-inventory.md) ([ADR-2020](adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md)); ML-01 ist der Pull Request #2019, ML-02 der Pull Request #2031; ML-07 wartet auf den Entscheid O-2020-2, ML-13 auf O-2020-3, und was vom Grundbetrieb bleibt, entscheidet O-2020-1
- Regel / Stelle: [E-79](#e-79), [E-84](#e-84) Mindesthardware und Preis
  - Gebauter Stand heute: Seit [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md) (Pull Request #1085) hat jede Lima-VM des Hubs eine Grösse aus der Tabelle ihrer Klasse (M6: 1, 2, 4, 8, 12 Kerne; M5: 1, 2, 4, 8, 16); die einzige Grössenangabe einer Anforderung sind die Kerne, ohne sie 1 Kern ([E-84](#e-84) Punkt 2).
    Die Session-VM hat die Kerne ihrer Workgroup (`session_vm_cpus`), und die CI dieses Repositorys nennt ihre Kerne (`cpus`, Pull Request #1173: `platform` 8, `legacy` 8, `static` 4, `web` 8; Grössen, die jede Klasse anbietet, sodass jeder Check auf jeder Geräteklasse läuft, E-78).
    Kein Gerät wird auf die Mindesthardware geprüft (E-79 Punkt 3); der Preis hängt nicht von der Chip-Generation ab (E-79 Punkt 5).
    Die Preisliste vom 2026-12-14 (0,072 USD je Paket und Stunde) ist nicht in Kraft, und die Abrechnung ist nicht eingeschaltet (E-84 Punkt 5).
    Die 12-Kern-VM der Klasse M6 bekommt 24 GiB statt allen RAM des Geräts und belegt es nicht allein (E-84 Punkt 12); die öffentliche Route `GET /v1/public/vm-offers` nennt für 12 Kerne deshalb 24 GiB, den RAM des ganzen Geräts erst mit dem Nachfolgepaket.
    Ein Gerät der Klasse M6 kann mehr Kerne vergeben, als es hat (E-84 Punkt 6 und Punkt 11 g): Die Zulassung zählt RAM und Festplatte, nicht die Kerne.
    Die beiden Mac Studio der Klasse M5 sind auch anderen Organisationen zugewiesen; der Scheduler bedient dort nur noch die Workgroups der Organisation, der sie gehören, sobald der Hub-Schalter `vm_classes` an ist (E-84 Punkt 11, [ADR-1085](adr/1085-vm-sizes-are-cpu-packages.md) D12).
    Die Grössentabelle der Klasse M5 hat die lokale Session im Auftrag des Auftraggebers festgelegt (E-84 Punkt 11); die 48 GiB der Grösse 16 werden noch geprüft (die Platte: 15 GiB je Kern, Nachtrag 2026-12-19 zu ADR-1085)
  - Schließt: Prüfung der Mindesthardware: Paket noch nicht vergeben; Preis je Generation: Entscheid des Auftraggebers; Tabelle der Klasse M5: Prüfung, Änderung nur durch den Auftraggeber; Abrechnung: eigener Auftrag des Auftraggebers;
    12-Kern-VM mit allem RAM: Paket noch nicht vergeben (eigene Zulassung im Runner); keine Kerne über die des Geräts in der Klasse M6: Paket noch nicht vergeben (Zählung der Kerne in der Zulassung); Zuweisungen an die Geräte der Klasse M5: Änderung am laufenden Hub durch den Auftraggeber, danach Einschalten des Schalters `vm_classes` (eine Zeile in `src/agent_hub/features.json`)
- Regel / Stelle: Ideen 27–47, §16
  - Gebauter Stand heute: Stand je Idee in [spec/01-requirements.md](spec/01-requirements.md) Block R-16
  - Schließt: dort genannt
- Regel / Stelle: [Einträge eines Pull Requests](#regel-pull-request-records) – Reviews, Merge-Bedingung und To-dos
  - Gebauter Stand heute: Ein Review ist ein Kommentar auf GitHub, den der Hub liest (`agent_hub.pulls.a38_reviews`).
    Welche Reviews der Schritt aus dem Draft ([ADR-1298](adr/1298-no-ready-before-review-1-and-review-2.md)) und ein Merge ([ADR-1153](adr/1153-a-merge-never-waives-review-2-or-its-fixes.md)) brauchen, steht allein in [der A38-Methode](../a38.md#which-reviews-ready-and-a-merge-need).
    Die Qualitätsregeln in `docs/a38.md` verlangen, dass ein Merge-Blocker im Pull Request selbst behoben wird.
    Ein Task hat keine Liste von To-dos.
    Die Texte der Pull Requests tragen keine Zeile mit der Adresse ihrer Seite.
    Der lokale CI-Bericht, der visuelle Review, der Release-Datensatz, der Abschlusskommentar und die Hinweise werden weiter auf GitHub gepostet.
    Review-Kommentare in öffentlichen Repositories sieht jeder.
  - Schließt: das Konzept in [pull-request-records.md](pull-request-records.md), Schritt für Schritt hinter seinen Schaltern gebaut und für die koordinierten Repositories in einer einzigen Umschaltung eingeschaltet, zuletzt für alle anderen; bis dahin bleibt der Review eines Pull Requests ausserhalb der Kern-Repositories ein Kommentar auf GitHub (in öffentlichen Repositories für jeden sichtbar)
