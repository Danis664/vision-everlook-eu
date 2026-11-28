# Vision: automatische Charakterlevel

**Stand: 28. November 2026. Fertig vorbereitet und getestet, noch nicht auf vision-eu.de veröffentlicht.**

Dieser Branch ergänzt die bereits veröffentlichte Website aus `roster-guides-2026-11-11` um eine kleine Levelspalte. Die automatische Erfassung benötigt eine Änderung an der vorhandenen Python-API. SentinelX hat deren Schreibtest mit `path_not_allowed` abgewiesen; die produktiven Dateien wurden deshalb für diese Erweiterung noch nicht geändert.

## Ansicht

Direkt hinter dem Charakternamen steht eine 54 px breite Spalte **Lvl** mit dem WoW-Levelsymbol. Auf kleinen Bildschirmen erscheint das Level unter dem Rang. Der Charaktername behält seine bisherige Gewichtung. Die Spalte ist auch im Bearbeitungsmodus schreibgeschützt und wird nicht im Roster gespeichert.

Die Screenshots zeigen die getestete lokale Vorschau mit einem echten, zuvor abgerufenen Quellensnapshot. Sie zeigen keine bereits veröffentlichte Änderung.

![Desktop-Vorschau](review/levels-desktop.jpg)

![Mobile Vorschau](review/levels-mobile.jpg)

## Daten und Aktualisierung

- Die API ruft die öffentliche EU-Gilden-Armory von Vision ab. Ein Abruf enthält alle Gildenmitglieder; der Cache wird bei Nutzung des Rosters etwa alle 15 Minuten erneuert.
- Jeder eindeutig zugeordnete vollständige Name wird zusätzlich über die öffentliche Forever-Charaktersuche von Wowhead verglichen. Anfragen laufen nacheinander mit Pause, begrenztem Umfang und Wiederholungsabstand bei Fehlern oder Begrenzungen.
- Das angezeigte Level stammt aus Blizzard. Ein abweichender Wowhead-Wert überschreibt es nicht. Ein fehlender Wowhead-Treffer wird als nicht verfügbar angezeigt und niemals als Level 0 behandelt.
- Wowhead importiert ebenfalls Blizzard-Armory-Daten. Der Vergleich prüft die beiden dort sichtbaren Datenstände; er ist keine zweite unabhängige Messung im Spiel. Änderungen erscheinen erst, wenn die Quellen sie veröffentlicht haben, typischerweise nach dem Ausloggen.
- Im sichtbaren Browser wird der API-Stand jede Minute aktualisiert. Solange der erste Abruf noch läuft, wird nach fünf Sekunden erneut geprüft. Versteckte Tabs pausieren. Bei Fehlern verlängert sich der Abstand.
- Die Levelanzeige wird direkt aktualisiert. Das Roster wird dabei nicht neu aufgebaut; Fokus und Eingaben bleiben bestehen.
- Letzte bestätigte Werte können bei Quellenausfällen als veraltet angezeigt werden. Nach 24 Stunden ohne Bestätigung verschwinden die Zahlen. Als veraltet markierte Blizzard-Daten verlängern die Bestätigung nicht.

### Eindeutige Zuordnung

Am 28. November enthielt die Gilden-Armory 87 Mitglieder. Von den 109 vorhandenen Roster-Einträgen waren **48 durch Vor- und Nachnamen exakt zuordenbar**. Bei den übrigen **61 Einträgen** wird zunächst `—` angezeigt.

Die Zuordnung normalisiert Unicode, Groß-/Kleinschreibung und Leerzeichen. Nachgestellte Klammernotizen werden für die Suche entfernt. Es gibt keine automatische Ergänzung fehlender Nachnamen und keine unscharfe Namenssuche. Ein vollständiger Name außerhalb der aktuell abgefragten Gilde erhält ebenfalls keinen geratenen Wert. Der Tooltip erklärt fehlende Namen, fehlende Gildentreffer, veraltete Werte und den Wowhead-Vergleich getrennt.

## Dateien

| Datei | Zweck |
| --- | --- |
| `vision-eu-site/index.html` | Vollständige vorbereitete Website |
| `vision-eu-site/update.patch` | Website-Differenz zum veröffentlichten Stand vom 11. November |
| `vision-api/server.py` | Bestehende API mit zusätzlichem `GET /api/levels` |
| `vision-api/levels.patch` | Backend-Differenz zum gelesenen produktiven Stand |
| `vision-api/test_levels.py` | 25 gezielte Offline-Tests |
| `vision-api/blizzard_guild_levels.fixture.json` | Reduzierte öffentliche Armory-Testdaten |
| `vision-api/roster-names.json` | Reduzierte Namen/IDs für den Zuordnungstest, keine Realnamen |
| `vision-eu-site/SOURCES.json` | Quellen und Prüfergebnisse dieser und der bisherigen Änderungen |
| `vision-eu-site/review/wowhead-research.json` | Beobachtetes Wowhead-Protokoll und erfolgreiche Quellenproben |

Die Quellendaten aus den Tests sind keine produktive Leveldatenbank. Der laufende Dienst liest den aktuellen Roster und hält Level ausschließlich im Arbeitsspeicher. Benutzer-, Passwort- und Rosterdateien werden durch die Levelerfassung nicht geschrieben. Bestehende Anmeldung und Rosterbearbeitung bleiben erhalten.

## Verifikation

```sh
python3 -m unittest discover -s vision-api -p test_levels.py -v
python3 -m py_compile vision-api/server.py
```

Alle 25 Tests bestanden. Geprüft wurden insbesondere Cachelaufzeit, parallele Leser, fehlgeschlagene Quellen, Wiederholungsabstände und HTTP 429, eindeutige Namen und Unicode, nachträgliche Namensänderungen, veraltete Werte, Ablauf nach 24 Stunden sowie fehlende und abweichende Wowhead-Treffer.

Die Browserprüfung deckte Desktop (1440/1638 px), Tablet (1024 px), Mobilansicht (390 px), alle 109 Einträge einschließlich Reserve und den Bearbeitungsmodus ab. Es gab keinen horizontalen Seitenüberlauf und keine JavaScript-Fehler. Ein simulierter Levelwechsel bei aktiver Bearbeitung behielt Eingabefokus und Cursorposition. Die echten Quellen lieferten unter anderem Zuku Vision mit Level 60 bei Blizzard und Wowhead; für Xano Veyr lieferte Blizzard Level 38, Wowhead keinen Treffer.

## Fehlende Serverfreigabe

Der einzige fehlende Dateischreibzugriff ist:

```yaml
# Zusätzlich in die bestehende Liste file_ops.paths aufnehmen:
- path: /srv/ashen-realms/vision-eu/app/server.py
  access: rw
```

Danach muss die geänderte SentinelX-Konfiguration geladen werden:

```sh
sudo systemctl restart sentinelx-cloud-core
```

Die Website-Datei besitzt bereits Schreibfreigabe. Die vorbereitete Erweiterung wird erst zusammen mit der funktionsfähigen API veröffentlicht. Ein bloßer HTML-Austausch aktiviert den Levelabruf nicht.

### Veröffentlichung nach der Freigabe

1. Produktiven Stand erneut lesen, unveränderte Ausgangsdateien prüfen und gegebenenfalls zwischenzeitliche Änderungen übernehmen. Backups der beiden geänderten Dateien anlegen.
2. `vision-api/server.py` über den freigegebenen SentinelX-Dateizugriff nach `/srv/ashen-realms/vision-eu/app/server.py` übertragen und Python-Syntax prüfen.
3. Nur den Dienst `vision-api` neu erzeugen, damit der atomar ersetzte Dateibindmount auf die neue Datei zeigt:

   ```sh
   sudo docker compose -f /srv/ashen-realms/vision-eu/docker-compose.yml up -d --no-deps --force-recreate vision-api
   ```

4. `GET /api/levels` sowie die vorhandenen API-Lesezugriffe prüfen und den ersten Quellenabruf abwarten. Das Neuerzeugen des Dienstes beendet bestehende, im Arbeitsspeicher gehaltene Anmeldesitzungen; Benutzer können sich anschließend wieder anmelden.
5. `vision-eu-site/index.html` nach `/srv/ashen-realms/assets/vision-eu-site/index.html` übertragen. Die vorhandene Caddy-Route für `/api/*` bleibt passend.
6. Die veröffentlichte Website, Leveldaten und mobilen Ansichten prüfen. Bei Problemen die gesicherten Dateien wiederherstellen und nur den API-Dienst erneut erzeugen.

Ausgangs-SHA-256 für den Vergleich:

```text
index.html  3d2617d80146d9a8cdda8f3ad6cf9c8bc1c93e3a0500ba4c5d9dfe4cbb84c4df
server.py   2ff5ecd00d736784702f3574a839ac5b328d3d173cd66723a3650dc750aec538
```

`vercel.json` deaktiviert automatische Vercel-Deployments für diesen Vorbereitungsbranch und dessen bisherigen Basisbranch. Der bestehende Produktivserver wird durch diesen Commit nicht verändert.

## Quellen und Grenzen

- [Blizzard: Vision-Gilden-Armory](https://worldofwarcraft.blizzard.com/de-de/forever/eu/armory/guild/vision)
- [Blizzard: Zuku Vision](https://worldofwarcraft.blizzard.com/de-de/forever/eu/armory/character/zuku-vision)
- [Wowhead: Entwicklerhinweise, Eintrag vom 19. November 2026](https://www.wowhead.com/latest-dev-updates/ArtemisGrimm)
- [Wowhead: beobachteter Clientcode der Forever-Suche](https://wow.zamimg.com/js/react/9697.55e0f528.js)
- [Wowhead: verwendetes Levelsymbol](https://wow.zamimg.com/images/wow/icons/small/achievement_level_60.jpg)

Es werden öffentliche Website-Endpunkte ohne Kontozugang verwendet. Ihre Schnittstellen sind nicht als dauerhaft stabile API zugesichert. Änderungen an Schema oder Blizzard-Abfragekennung werden als Quellenausfall behandelt. Wowhead wird mit dem ehrlichen Integrationsnamen `VisionGuildRoster/1.0 (+https://vision-eu.de)` und der Herkunft `https://vision-eu.de` angefragt; diese Kombination wurde erfolgreich vom Zielserver geprüft. Verfügbarkeit kann sich trotzdem ändern.

Quellenabrufe sind größenbegrenzt und haben ein Socket-Timeout. Der Batch hat außerdem ein Zeitbudget; ein sehr langsam streamender einzelner Abruf kann dieses Budget überschreiten. Netzwerkzugriffe halten keine Roster-Sperre und blockieren deshalb nicht die normale Roster-API.
