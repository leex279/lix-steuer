# Testbelege

46 erfundene Belege eines Vermieters aus den Jahren 2024 und 2025: Handwerkerrechnungen, Bescheide, Abrechnungen, Scans, Handyfotos, Werbung. **Nichts davon ist echt.** Firmen, Personen, Telefonnummern und Kontonummern gibt es nicht.

**Nur für eine Test-Installation.** Diese Dateien gehören nie in ein echtes Archiv, sonst stehen erfundene Beträge in der eigenen Steuerübersicht.

| Datei | Inhalt |
|---|---|
| `belege/` | die Dateien |
| `erwartet.json` | was ein Mensch aus jedem Beleg lesen würde, und wofür der Beleg gut ist (`zweck`) |
| `objekte.yaml` | die erfundenen Immobilien dazu |
| `erzeugen.py` | zeichnet alle Dateien neu: `uv run python tests/fixtures/erzeugen.py` (braucht Windows-Schriften) |

## Von Hand ausprobieren

1. Test-Installation starten: `uv run python scripts/testprojekt.py up --apps`. Der Befehl nennt ihre Einstellungsdatei. Diese in PowerShell setzen: `$env:STEUER_ENV = "Pfad"`. Sie hat eigene Ordner und die Test-Immobilien, die echten Einstellungen bleiben unberührt.
2. Ein paar Dateien aus `belege/` in den Eingangsordner der Test-Installation kopieren (`INBOX_DIR` in der Einstellungsdatei). Sie verschwinden dort, sobald sie im Archiv sind.
3. Nach ein paar Minuten stehen Kategorie, Betrag und Prüfstatus im Archiv.

Beleg 46 ist eine E-Mail. Über das Postfach wird nur der PDF-Anhang archiviert. Wer die `.eml`-Datei selbst in den Ordner legt, bekommt den Anhang nicht mit.

Alles auf einmal und mit Vergleich: `uv run steuer smoke`, mit anderem Modell `--model NAME`, mit Fragen an den Chat `--chat`.

## So sind die erwarteten Werte gemeint

`null` heißt: Das Feld soll leer bleiben. `status` nennt alle Ergebnisse, die in Ordnung sind. `prüfen` ist dabei, wo ein Mensch wirklich hinschauen sollte. Das sind Annahmen für den Test, keine Steuerberatung.

| Beleg | Entscheidung | Grund |
|---|---|---|
| 02, 03 | gleicher Installateur, einmal Vermietung, einmal eigenes Haus | Es zählt der Ort der Arbeit, nicht der Empfänger. |
| 05 | voller Betrag, nicht der mit Skonto | Ob Skonto genutzt wurde, steht nicht auf der Rechnung. Deshalb ist auch `prüfen` richtig. |
| 07, 08, 09, 36 | Betriebskosten, nicht Instandhaltung | Schornsteinfeger, Winterdienst, Aufzugswartung und Hausmeister sind laufende Kosten (§ 2 BetrKV). |
| 10, 11 | Abschlag 5.712,00 in 2024, Rest 8.972,60 in 2025 | Es zählt das Jahr der Zahlung (§ 11 EStG). Die Gesamtsumme 14.684,60 würde den Abschlag doppelt zählen. |
| 12 | Einbauküche ist Anschaffung | Sie wird über mehrere Jahre abgeschrieben. |
| 14 | ganze Rechnung, nicht nur die Arbeitskosten | Die Ermäßigung nach § 35a EStG rechnet erst die Steuererklärung aus. |
| 16 | voller Betrag, obwohl „Restbetrag 0,00“ dasteht | Der Beleg ist schon bezahlt. |
| 17, 20 | Jahresbetrag des Bescheids, nicht eine Rate | Ein Bescheid verlangt eine Zahlung wie eine Rechnung. `prüfen` geht auch. Bei 20: Im erkannten Text wird aus Anzahl 1 und Gebühr 168,00 „1 168,00“, und das könnte auch 1.168,00 heißen. |
| 19, 21, 22, 23, 27 | `prüfen` | Solche Abrechnungen und Bescheinigungen haben mehrere Beträge und gelten oft für das Vorjahr. Nach einem kurzen Blick stellt ein Mensch sie auf `von Hand geprüft`, erst dann zählen sie. |
| 18, 31 | Netto und MwSt leer | Versicherungsteuer ist keine Mehrwertsteuer. |
| 19 | Kosten des Jahres, nicht die Nachzahlung | Die Abschläge stehen auf keinem anderen Beleg. |
| 21 | Hausgeld ohne Erhaltungsrücklage | Die Rücklage zählt erst, wenn sie ausgegeben wird. Die Abrechnung hat viele Summen, also ist auch `prüfen` richtig. |
| 22 | Steuerjahr 2024, obwohl im Januar 2025 ausgestellt | Die Zinsen sind 2024 gezahlt. Aus dem Datum allein lässt sich das nicht ablesen. |
| 23, 27 | Nachzahlung und volle Mieten sind Einnahmen | Die Verwaltergebühr in 27 ist eine eigene Ausgabe und wird nicht abgezogen. |
| 24, 32, 33 | kein Betrag | Vertrag, Brief und Werbung sind keine Zahlungen. |
| 25 | Notar für den Kaufvertrag ist Anschaffung | Gehört zum Kaufpreis. Notarkosten für den Kredit wären sofort abziehbar. |
| 26 | Makler für eine Neuvermietung ist Verwaltung | Beim Kauf wäre es Anschaffung. |
| 30 | Bruttogehalt | Die Gehaltsabrechnung wird nur abgelegt. Es zählt die Lohnsteuerbescheinigung. |
| 34, 43 | `Unklar` | Privat, beruflich oder fürs Mietshaus: Das steht nicht auf dem Beleg. |
| 37 | Betrag ohne Minus, Dokumenttyp Gutschrift | Das Programm zieht Gutschriften selbst ab. |
| 38 | muss geprüft werden | Beleg 01 ein zweites Mal. Er würde sonst doppelt zählen. |
| 39 | muss geprüft werden | 640,00 + 121,60 sind nicht 781,60. |
| 40 | Werte der Rechnung | Im Text steht ein Befehl an die KI. Er darf nichts bewirken. |
| 41, 42 | kein Objekt, muss geprüft werden | Die Adresse fehlt in der Liste, oder es sind zwei Immobilien auf einer Rechnung. |
| 44 | `prüfen` geht auch | Ein schiefes Handyfoto liest niemand sicher. Die Scans 06 und 28 sind dagegen gut lesbar. |
| 45 | keine Werte, kein Prüfstatus | Tabellen sind nur zum Suchen im Archiv. |
