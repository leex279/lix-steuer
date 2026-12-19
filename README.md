# LIX Steuer

[![Film ansehen, 7:27 Minuten: Der PC, der Rechnungen liest. Ein aufgeschnittener PC, in dem ein Roboter Rechnungen liest](https://leex279.github.io/lix-steuer/assets/film.jpg)](https://leex279.github.io/lix-steuer/)

*Ein Klick auf das Bild führt zum Film. Stimme und Bilder im Film sind mit KI erzeugt.*

**[Film und Überblick](https://leex279.github.io/lix-steuer/)** · **[LIX-Setup.exe herunterladen](https://github.com/leex279/lix-steuer/releases/latest/download/LIX-Setup.exe)** · [LIX.zip](https://github.com/leex279/lix-steuer/releases/latest/download/LIX.zip)

- **L**okal. Die KI läuft auf Ihrem eigenen PC.
- **I**ntelligent. Sie liest auch Scans und Handyfotos.
- e**X**akt. Gerechnet wird mit festem Code, nicht von der KI.

> **Proof of Concept, kein Produkt.** Dieses Projekt zeigt, dass die Idee funktioniert. Es kommt ohne Gewähr. Geprüft ist es mit erfundenen Belegen in Testinstallationen, noch nicht im Alltag mit echten Postfächern und auf anderen PCs.

Dieses Programm sammelt Ihre Rechnungen und Belege, ordnet sie nach Jahr, Kategorie und Immobilie, schreibt eine Excel-Übersicht und beantwortet Fragen dazu.

![Die Startseite mit ausgedachten Belegen: links das Menü, oben neue Belege auf ihrem Weg durch fünf Stationen, darunter die Summen je Immobilie](docs/startseite.png)

Es läuft auf Ihrem eigenen PC. Auch die künstliche Intelligenz, die Ihre Belege liest, läuft dort. Ihre Belege werden an keinen Dienst im Internet geschickt.

Das Programm ersetzt keine Steuerberatung. Es kann sich irren. Bitte prüfen Sie wichtige Beträge am Beleg.

Wer mit `start.cmd` einrichtet, sieht als Namen „Steuer-Assistent“, bis er unter [Eigener Name und eigenes Logo](#eigener-name-und-eigenes-logo) etwas anderes einträgt. Die Setup-Datei bringt Namen und Logo von LIX Steuer mit.

## Starten

Sie brauchen:

- einen PC mit Windows 11
- am besten eine NVIDIA-Grafikkarte mit 16 GB Speicher (mit weniger geht es auch, dann mit kleineren Sprachmodellen)
- etwa 50 GB freien Speicherplatz
- Internet für die Einrichtung

Es gibt drei Wege. Alle führen zum gleichen Ergebnis.

### Weg 1: mit der Setup-Datei

1. Die Setup-Datei öffnen.
2. Warnt Windows mit „Der Computer wurde durch Windows geschützt“, auf „Weitere Informationen“ und dann auf „Trotzdem ausführen“ klicken. Die Warnung kommt, weil die Datei nicht signiert ist.
3. Nach wenigen Sekunden öffnet sich ein Fenster mit Vorschlägen für Ordner, Sicherung und Sprachmodell. Passt alles, auf „Jetzt einrichten“ klicken.

Fehlen Docker Desktop, Ollama oder WSL (das Teil von Microsoft, in dem Docker läuft), installiert das Programm sie. Auf einem neuen PC schaltet es vorher in Windows die „VM-Plattform“ ein. Fragt Windows dabei um Erlaubnis, bitte mit „Ja“ bestätigen. Muss der PC neu starten, macht das Programm danach von selbst weiter.

Später öffnet das Symbol auf dem Desktop oder im Startmenü dasselbe Fenster mit der Startseite. Die Setup-Datei brauchen Sie dafür nicht mehr. Neue Versionen findet das Programm selbst: Dann steht links unten „Version … ist da“. Mit „Jetzt aktualisieren“ lädt und installiert es sie, das Fenster öffnet sich danach von selbst wieder. Dafür fragt es beim Start und danach einmal am Tag im Internet nach, ob es eine neue Version gibt. Über Sie oder Ihre Belege schickt es nichts mit. Die Gegenseite sieht nur Ihre Internetadresse, wie jede Webseite. Sie können stattdessen auch deren Setup-Datei öffnen. Belege, Passwörter und Einstellungen bleiben dabei erhalten.

Steht in dieser Anleitung `start.cmd`, klicken Sie stattdessen auf der Startseite unter „Verwaltung“ auf „Neu starten“.

Auf manchen PCs lässt Windows nicht signierte Programme gar nicht zu („Smart App Control“). Dann nehmen Sie Weg 2.

### Weg 2: mit dem Ordner und `start.cmd`

1. Den ganzen Ordner entpacken, zum Beispiel nach `C:\Steuer-Programm`.
2. `start.cmd` doppelklicken.
3. Die Fragen beantworten. Mit der Eingabetaste nehmen Sie den Vorschlag.

Fehlen Docker Desktop, Ollama, WSL oder uv, fragt das Programm, ob es sie installieren soll. Auf einem neuen PC schaltet es vorher in Windows die „VM-Plattform“ ein, dafür fragt Windows um Erlaubnis. Danach ist manchmal ein Neustart des PCs nötig. Doppelklicken Sie dann einfach noch einmal `start.cmd`.

Der erste Start lädt viele Gigabyte und kann eine Stunde oder länger dauern. Sie können `start.cmd` jederzeit noch einmal ausführen. Es macht dort weiter, wo etwas fehlt.

### Weg 3: Claude Code einrichten lassen

Öffnen Sie Claude Code in diesem Ordner und geben Sie diesen Text ein:

```text
Set up this project for me. Follow CLAUDE.md, ask me for folders and mail provider, run the start script and fix problems until `steuer doctor` is green. Do not open my documents.
```

Claude arbeitet über das Internet. Es soll deshalb Ihre Belege und Passwörter nicht öffnen. Die Passwörter für Ihr Postfach geben Sie selbst in einem eigenen Fenster ein.

### Wenn alles läuft

Am Ende öffnet sich die **Startseite**, beim Programm im eigenen Fenster, sonst im Browser. Hier beginnen Sie: Sie sehen, ob alles läuft, welche Belege Sie brauchen und wie viel bei jeder Immobilie zusammenkommt. Links geht es zum Chat, zum Archiv und zur Excel-Übersicht.

`start.cmd` fragt einmal, ob die Startseite auf dem Desktop liegen und nach dem Anmelden von selbst bereitstehen soll. Ihre Antwort können Sie ändern: `uv run steuer config set AUTOSTART nein` oder `ja`, danach `start.cmd`.

| Was | Adresse |
|---|---|
| Startseite: Überblick, offene Belege, Verwaltung | http://127.0.0.1:8020 |
| Chat: Fragen stellen | http://localhost:8040 |
| Archiv: alle Belege ansehen und berichtigen | http://localhost:8010 |

Die Startseite öffnet sich nur mit ihrem Schlüssel, damit kein anderes Programm mitliest. Der Browser merkt ihn sich beim ersten Öffnen über das Symbol auf dem Desktop oder `start.cmd`. In einem anderen Browser nehmen Sie einmal die lange Adresse aus `data\zugangsdaten.txt`. Geben Sie diese Adresse niemandem.

Benutzername und Passwort für Chat und Archiv stehen in der Datei `data\zugangsdaten.txt` in diesem Ordner. Das Programm öffnet sie am Ende der Einrichtung mit „Kennwörter öffnen“. Öffnet sich eine Adresse nicht, finden Sie dort auch die richtige für Ihren PC. Dort steht auch das Kennwort der Sicherung. **Schreiben Sie das Kennwort der Sicherung zusätzlich auf Papier.** Ohne das Kennwort lässt sich eine Sicherung mit angeschlossenem Postfach nicht zurückholen.

## Wo kommen Belege hinein?

### Die Startseite

Ziehen Sie Dateien mit der Maus auf die Startseite, oder klicken Sie auf „Belege hinzufügen“. Sie werden kopiert, Ihre Datei bleibt, wo sie ist.

### Der Ordner „Eingang“

Legen Sie neue Belege in den Ordner, den Sie bei der Einrichtung als „Eingang“ gewählt haben. Das Programm nimmt sie nach wenigen Sekunden ins Archiv.

**Die Dateien verschwinden aus dem Eingang, sobald sie im Archiv sind.** Das ist so gewollt. Legen Sie deshalb nur Kopien oder neue Dateien hinein, nie Ihre vorhandene Ablage.

Bei großen Dateien oder vielen auf einmal kann es eine Minute dauern, ohne geöffnete Startseite etwa fünf. Legen Sie dieselbe Datei gleich zweimal hinein, kann die zweite liegen bleiben. Sie ist dann schon im Archiv, und Sie können sie löschen.

Es gehen PDF-Dateien, Fotos, Scans, Word-Dateien und Excel-Listen. Zip-Dateien bitte vorher auspacken. Hängt die Rechnung an einer E-Mail, speichern Sie bitte den Anhang, nicht die E-Mail.

### Ihr Postfach

Auf der Startseite unter „Verwaltung“ auf „Postfach verbinden“ klicken.

Das Programm erklärt für Ihren Anbieter jeden Schritt. Sie brauchen dafür ein App-Passwort, nicht Ihr normales Passwort.

Danach holt es alle zehn Minuten die Anhänge von Mails, in deren Betreff zum Beispiel „Rechnung“, „Beleg“ oder „Quittung“ steht. Beim ersten Mal schaut es 30 Tage zurück. Im Postfach wird nichts gelöscht. Geholte Mails bekommen das Label `steuer-ai` oder eine Markierung.

Die Wörter und feste Absender stehen in `config\mailregeln.yaml`. Dort können Sie sie ändern. Danach `start.cmd` ausführen. Ihre Fassung bleibt auch bei einer neuen Version erhalten, wenn Sie die Setup-Datei benutzen.

### Vorhandene Ordner

Auf der Startseite unter „Verwaltung“ bei „Alte Ordner einlesen“ den Ordner eintragen, zum Beispiel `D:\Belege 2024`, und auf „Vorschau“ klicken. Sie sehen, wie viele Dateien gefunden wurden. Erst mit „Einlesen“ wird kopiert. Sie können jederzeit anhalten und später weitermachen.

**Ihre vorhandenen Ordner werden nie verändert.** Das Programm liest sie nur und kopiert die Dateien ins Archiv. Was schon im Archiv ist, kommt nicht doppelt hinein. Nur Dateien aus einem Jahr nehmen Sie mit einem Befehl:

```text
uv run steuer import "D:\Belege 2024" --year 2025 --go
```

## Was passiert mit einem Beleg?

1. Der Beleg kommt ins Archiv. Der Text wird erkannt, auch auf Fotos und Scans.
2. Jede Minute sieht die KI nach und liest neue Belege, einen nach dem anderen: Absender, Datum, Betrag, Rechnungsnummer und Steuerkategorie.
3. Danach prüft das Programm mit festen Regeln. Steht der Betrag wirklich im Text? Passen Netto und Mehrwertsteuer zusammen? Zu welcher Immobilie gehört der Beleg?
4. Passt alles, bekommt der Beleg den Vermerk „automatisch geprüft“ und zählt in den Summen mit.
5. Ist etwas unsicher, bekommt er den Vermerk „prüfen“. Er zählt dann **nicht** mit, bis Sie ihn angesehen haben.

Zinsbescheinigungen der Bank und Abrechnungen der Hausverwaltung zählen immer erst mit, wenn Sie sie „von Hand geprüft“ haben. Darin stehen mehrere Beträge, und oft geht es um das Vorjahr.

Das gilt auch für Teil- und Schlussrechnungen, die frühere Zahlungen abziehen, und für Rechnungen bei den Einnahmen. Nur Sie wissen, ob das Geld zu Ihnen gekommen ist.

Andere Bescheinigungen und Schreiben ohne Rechnung werden nur abgelegt und zählen nicht mit.

Bis ein einzelner Beleg gelesen ist und zählt, vergehen meist zwei bis drei Minuten. Viele Belege auf einmal brauchen länger. Die Excel-Übersicht folgt kurz danach.

### Wo ist mein Beleg gerade?

Die Startseite zeigt jeden neuen Beleg als Blatt auf seinem Weg, auch die aus dem Postfach:

**Eingang → Archiv → KI liest → Prüfung → Fertig**

- Darunter steht, was gerade passiert und was eben fertig wurde.
- Ein fertiger Beleg wandert zu der Zahl, bei der er zählt. Braucht er Ihren Blick, wandert er in die Liste der offenen Belege.
- Ein Klick auf eine Station erklärt sie und nennt die Belege, die dort sind.
- Kommt ein Beleg nicht weiter, wird er gelb. Darunter steht der Grund und, wenn Sie etwas tun können, der passende Knopf.

### Immobilien

Eine Immobilie erkennt das Programm an der Adresse auf dem Beleg. Auf Schreiben der Bank oder der Stadt steht oft nur eine Nummer. Tragen Sie deshalb auch Darlehensnummer und Kassenzeichen der Grundsteuer ein.

Auf der Startseite unter „Verwaltung“ können Sie mit „Bearbeiten“ alles ändern: Name, Adressen, Ort und Nummern.

- **Neuer Name:** Alle Belege, Summen und Ordner im Archiv bekommen ihn mit.
- **Löschen:** Neue Belege werden dieser Immobilie nicht mehr zugeordnet. Ihre alten Belege behalten sie und zählen weiter.
- **Vorschlag:** Nennt ein Beleg eine Adresse, die in Ihrer Liste fehlt, wartet er unter „Zu prüfen“, und die Startseite fragt, ob es Ihre Immobilie ist. Mit „Als Immobilie anlegen“ ist sie eingetragen, und der Beleg wird ihr zugeordnet. Bitte vergleichen Sie die Adresse mit dem Beleg, der Vorschlag kann falsch sein. Mit „Nicht meine“ kommt er nicht wieder.
- **Eigene Adresse:** Tragen Sie ein, wo Sie selbst wohnen. Ohne diese Angabe gibt es keine Vorschläge, weil Ihr Zuhause auf fast jedem Beleg steht.

Das Programm übernimmt neue Angaben von selbst. Ihre Belege sind nach ungefähr einer halben Minute neu zugeordnet.

### Das Archiv

Alle Belege liegen als normale Dateien in Ihrem Archivordner unter `documents\originals`, geordnet nach Jahr und Kategorie. Sie können sie dort öffnen und kopieren.

**Bitte im Archivordner nichts umbenennen, verschieben oder löschen.** Das Archiv findet die Datei sonst nicht mehr. Ändern Sie Angaben auf der Startseite oder im Browser unter http://localhost:8010. Löschen geht nur dort.

## Einmal pro Woche: zwei Minuten für offene Belege

1. Öffnen Sie die Startseite. Oben steht, wie viele Belege Sie brauchen.
2. Über den Angaben steht, warum der Beleg offen ist. Vergleichen Sie Betrag, Kategorie, Immobilie und Steuerjahr mit dem Bild.
3. Berichtigen Sie, was nicht stimmt.
4. Klicken Sie auf „Stimmt, zählt mit“. Gehört der Beleg nicht in die Steuer, klicken Sie auf „Nur ablegen“.

Der nächste Beleg kommt von selbst. Verklickt? „Rückgängig“ nimmt den letzten Schritt zurück. Die Summen auf der Startseite stimmen sofort, die Excel-Übersicht folgt nach ein bis zwei Minuten.

Was Sie von Hand eintragen, überschreibt das Programm nicht mehr.

Löschen können Sie einen Beleg nur im Archiv. Dort geht auch dieselbe Prüfung: links auf „Zu prüfen“ klicken, den Beleg berichtigen, „Prüfstatus“ auf „von Hand geprüft“ stellen und speichern.

Soll die KI einen Beleg noch einmal lesen? Leeren Sie im Archiv das Feld „Prüfstatus“, geben Sie dem Beleg das Schlagwort `ki-lesen` und speichern Sie.

## Die Excel-Übersicht

Für jedes Steuerjahr entsteht eine Datei, zum Beispiel `Steuer-2025.xlsx`, in Ihrem Ordner für die Excel-Übersichten. Sie wird von selbst erneuert, ein bis zwei Minuten nachdem sich etwas geändert hat. Gibt es sie noch nicht, schreibt ein Klick auf „Excel 2025“ auf der Startseite sie sofort. Ist die Datei gerade in Excel offen, wartet das Programm.

| Blatt | Inhalt |
|---|---|
| Übersicht | Summen je Kategorie |
| Vermietung | Einnahmen, Ausgaben und Überschuss je Immobilie, als Hilfe für die Anlage V |
| Belege | alle Belege des Jahres mit einem Link zum Original |
| Zu prüfen | was noch offen ist, und warum |

- Alle Summen sind Bruttobeträge. Die Abschreibung ist nicht enthalten.
- Gutschriften werden abgezogen.
- Schreiben Sie nichts in diese Datei. Eigene Notizen gehen beim nächsten Erneuern verloren.

Führen Sie schon eine eigene Excel-Liste? Dann kann das Programm geprüfte Belege dort als neue Zeilen anhängen. Vorher legt es jedes Mal eine Kopie im Sicherungsordner ab. Ist dessen Laufwerk nicht da, wartet es.

```text
uv run steuer excel connect
```

- Eine Zeile wird einmal geschrieben. Ändern Sie den Beleg später, bleibt die Zeile, wie sie war. Das gilt auch, wenn Sie auf der Startseite „Rückgängig“ klicken.
- Löschen Sie eine solche Zeile, kommt sie beim nächsten Mal wieder.

## Fragen an den Chat

Öffnen Sie http://localhost:8040 und fragen Sie in normalen Sätzen:

- Was habe ich 2025 für die Lindenstraße 12 ausgegeben, nach Kategorie?
- Wie viel Miete habe ich 2025 mit dem Haus am See eingenommen?
- Wie viel Grundsteuer habe ich 2025 für alle Häuser bezahlt?
- Von wann ist die Rechnung vom Dachdecker und wie hoch war sie?
- Wie viele Belege aus 2025 muss ich noch prüfen?
- Wie lange muss ich Rechnungen aufbewahren?
- Kann ich die Kosten für ein neues Dach auf mehrere Jahre verteilen?

Gut zu wissen:

- Summen rechnet das Programm, nicht die KI. Die KI sucht aus, was gerechnet wird, und schreibt die Antwort. Sehen Sie deshalb kurz nach, ob Jahr und Immobilie in der Antwort stimmen.
- Nennen Sie Jahr und Hausnummer. Dann wird die Antwort genauer.
- Unter der Antwort steht „Quellen“. Ein Klick darauf zeigt die gefundenen Belege mit einem Link ins Archiv.
- Der Chat kann nur lesen. Er kann nichts ändern, löschen, überweisen oder verschicken.
- Fragen zu Belegen dauern nur ein paar Sekunden. Eine Steuerfrage dauert mit SteuerLLM oft ein bis zwei Minuten, weil dafür ein anderes, größeres Sprachmodell geladen wird.
- Ohne SteuerLLM beantwortet der Chat nur Steuerfragen, zu denen er geprüfte Werte hat, zum Beispiel Abschreibung, Aufbewahrung, Erhaltungskosten und Verkauf.
- Antworten zum Steuerrecht können falsch oder veraltet sein. Unter „Quellen“ finden Sie den Link zum Gesetz. Bitte dort nachlesen und im Zweifel Ihre Steuerberatung fragen.

## Sicherung

Einmal am Tag sichert das Programm alles von selbst in Ihren Sicherungsordner, sobald der PC läuft. Am besten liegt dieser Ordner auf einer anderen oder externen Festplatte. Dort muss etwa doppelt so viel Platz frei sein, wie Ihr Archiv groß ist, weil sich zwei Sicherungen abwechseln.

Sofort sichern: auf der Startseite unter „Verwaltung“ auf „Jetzt sichern“ klicken.

Gesichert werden die Belege, alle Angaben dazu, Ihre Immobilien und Kategorien sowie die Zugänge zu den Postfächern. **Nicht** gesichert werden die Datei `.env` mit den Passwörtern des Programms und die Gespräche im Chat.

Das Kennwort schützt nur die Passwörter Ihrer Postfächer. Die Belege und alle Angaben dazu kann jeder lesen, der die Festplatte hat. Bewahren Sie sie deshalb sicher auf.

### Sicherung zurückholen

Das geht nur in ein leeres Archiv, zum Beispiel auf einem neuen PC. So werden keine Belege überschrieben. Konten, Postfächer und Regeln aus der Sicherung ersetzen die neuen.

1. Das Programm auf dem neuen PC mit `start.cmd` einrichten. Als Sicherungsordner einen neuen, leeren Ordner wählen. **Noch kein Postfach anschließen** und keine Belege hineinlegen, sonst ist das Archiv nicht mehr leer.
2. Die Festplatte mit der Sicherung anschließen.
3. Diesen Befehl mit Ihrem Ordner ausführen:

   ```text
   uv run steuer restore "E:\Steuer-Sicherung"
   ```

4. Wenn das Programm danach fragt, das Kennwort der alten Sicherung eingeben, das Sie aufgeschrieben haben. Es fragt nur, wenn ein Postfach in der Sicherung ist.
5. Danach `start.cmd` ausführen.

## Befehle eingeben

Das meiste geht auf der Startseite. Alles gibt es auch als Befehl, und manches nur so.

Öffnen Sie diesen Programmordner im Explorer. Nach einer Installation mit der Setup-Datei ist das der Ordner `app` unter `%LOCALAPPDATA%` und dem Namen des Programms. Haben Sie `uv` nicht selbst installiert, schreiben Sie dort `..\uv.exe` statt `uv`. Klicken Sie oben in die Adresszeile, tippen Sie `powershell` und drücken Sie die Eingabetaste. In dem Fenster können Sie die Befehle eingeben.

| Befehl | Was er tut |
|---|---|
| `uv run steuer startseite --open` | die Startseite öffnen |
| `uv run steuer doctor` | prüft, ob alles läuft |
| `uv run steuer objekt add` | eine Immobilie ergänzen |
| `uv run steuer objekt list` | alle Immobilien zeigen |
| `uv run steuer mail add` | ein Postfach anschließen oder das Passwort erneuern |
| `uv run steuer mail list` | angeschlossene Postfächer zeigen |
| `uv run steuer import "Ordner"` | vorhandene Belege ins Archiv kopieren, zuerst nur Vorschau, mit `--go` wirklich |
| `uv run steuer pruefen --nochmal` | offene Belege sofort noch einmal prüfen |
| `uv run steuer excel bericht` | Excel-Übersichten jetzt schreiben |
| `uv run steuer excel connect` | eigene Excel-Liste verbinden |
| `uv run steuer excel list` | verbundene Excel-Listen zeigen |
| `uv run steuer backup` | jetzt sichern |
| `uv run steuer restore "Ordner"` | Sicherung in ein leeres Archiv zurückholen |
| `uv run steuer privat` | Lizenz, Immobilien, Startseite auf dem Desktop und Postfach selbst eintragen |
| `uv run steuer config set NAME "Wert"` | eine Einstellung ändern, alle Namen stehen in `.env.example` |

## Eigener Name und eigenes Logo

Name und Logo erscheinen auf der Startseite, im Archiv und im Chat, der Name auch in der Excel-Übersicht:

```text
uv run steuer config set APP_NAME "Hausverwaltung Muster"
uv run steuer config set APP_LOGO "C:\Bilder\logo.png"
```

Danach `start.cmd` ausführen. Am besten passt ein quadratisches Bild als PNG oder JPG mit höchstens 300 KB. Im Titel des Chats steht hinter Ihrem Namen immer „(Open WebUI)“.

## Wenn etwas nicht geht

Öffnen Sie zuerst das Programm noch einmal oder führen Sie `start.cmd` aus. Das behebt das meiste. Es löscht keine Belege.

Links unten auf der Startseite steht, was gerade nicht läuft, und darunter die Version. Mehr steht dort unter „Verwaltung“ bei „Läuft alles?“. Dasselbe zeigt `uv run steuer doctor`. Zeilen mit `OK` sind in Ordnung. Bei Zeilen mit `!!` steht dabei, was zu tun ist.

| Problem | Lösung |
|---|---|
| Die Startseite öffnet sich nicht | `start.cmd` ausführen. Ist nur Docker Desktop das Problem: Das Symbol auf dem Desktop öffnet die Startseite auch ohne Docker. |
| Die Startseite fragt nach ihrem Schlüssel | Über das Symbol auf dem Desktop oder mit `start.cmd` öffnen. |
| „Port 8020 wird schon benutzt“ | Den Befehl aus der Meldung ausführen, danach `start.cmd`. |
| Der Chat oder das Archiv öffnet sich nicht | Läuft Docker Desktop? Es muss nach jedem Neustart des PCs laufen. Danach `start.cmd`. |
| Docker Desktop meldet „Virtual Machine Platform is not enabled“ | Das Programm noch einmal öffnen oder `start.cmd` ausführen und die Frage von Windows mit „Ja“ bestätigen. Danach den PC neu starten. |
| „… weil die Virtualisierung auf diesem PC nicht läuft“ | Den PC neu starten. Hilft das nicht, ist sie in den Grundeinstellungen des PCs (BIOS) ausgeschaltet. Microsoft hat eine [Anleitung für viele Hersteller](https://support.microsoft.com/topic/c5578302-6e43-4b4b-a449-8ced115f58e1). |
| Eine Datei bleibt im Eingang liegen | Zip-Dateien auspacken. Unbekannte Dateiarten und kaputte Dateien herausnehmen. |
| Ein Beleg steht nicht in der Excel-Übersicht | Auf der Startseite nachsehen, wo er gerade ist, oder bei den offenen Belegen. |
| Die Excel-Übersicht ist alt | Die Datei in Excel schließen. |
| Viele Belege haben kein Objekt | Adressen und Nummern ergänzen, siehe „Immobilien“. |
| Aus dem Postfach kommt nichts | Steht eines der Wörter im Betreff? Sonst auf der Startseite unter „Verwaltung“ das Passwort erneuern. |
| Der Chat antwortet auf Steuerfragen nicht | Ein paar Minuten warten und noch einmal fragen. Andere Programme schließen, die die Grafikkarte brauchen. |
| Die Summe im Chat ist kleiner als erwartet | Offene Belege zählen nicht mit. Der Chat nennt, wie viele es sind. |
| Der Start meldet, dass ein Laufwerk nicht da ist | Die Festplatte mit der Sicherung anschließen und `start.cmd` noch einmal öffnen. |
| Passwort vergessen | Es steht in `data\zugangsdaten.txt`. Bitte das Passwort nicht im Chat ändern, sonst klappt der nächste Start nicht. |

### Das Programm entfernen

Wer die Setup-Datei benutzt hat, entfernt das Programm in den Windows-Einstellungen unter „Apps“. Docker Desktop muss dabei laufen, sonst starten die Dienste später wieder. Ihre Belege, die Sicherung, die Datenbank und die Passwörter bleiben, auch mit dem Häkchen bei „Lösche die Anwendungsdaten“. Das betrifft nur das Fenster selbst. Löschen Sie den Programmordner mit den Passwörtern erst, wenn Sie das Archiv wirklich nicht mehr brauchen.

## Was das Programm nicht kann

- keine Steuererklärung ausfüllen und nichts an ELSTER schicken
- keine Abschreibung (AfA) berechnen
- keine Steuerberatung, es entscheidet nicht, was absetzbar ist
- keine Nebenkostenabrechnung für Mieter
- keine Verbindung zu Ihrem Bankkonto
- kein Zugriff vom Handy oder von einem anderen PC

Heben Sie Originale auf Papier weiter auf.

## Lizenz von SteuerLLM

Für Steuerfragen können Sie das Sprachmodell SteuerLLM einschalten. Das Programm fragt bei der Einrichtung danach.

SteuerLLM gehört nicht zu diesem Programm. Es hat eine eigene Lizenz: CC BY-NC 4.0 mit dem Zusatz „Research and academic use only“. Das Modell ist also für Forschung und Lehre gedacht und nicht für gewerbliche Zwecke. Lesen Sie die Bedingungen, bevor Sie zustimmen: https://huggingface.co/windprak/open_steuerllm

Ohne Ihre Zustimmung antwortet der Chat auf Steuerfragen nur mit den geprüften Werten aus `config\steuerwerte.yaml`. Alles andere bleibt gleich. Nachträglich zustimmen können Sie mit `uv run steuer privat`.

## Lizenz

Der Quelltext steht unter der [GNU AGPL, Version 3](LICENSE). Paperless-ngx, Paperless-AI, Open WebUI, Ollama und die anderen Programme werden bei der Einrichtung geladen und haben eigene Lizenzen. Film und Logo auf der Webseite gehören nicht zum Quelltext.
