#!/bin/bash
# Backup job of the service `sicherung`. It starts only the exporter, never a second Paperless.
#   sicherung.sh         look every 30 minutes and back up when the last success is older than 20 hours
#   sicherung.sh jetzt   back up once (`steuer backup`)
# Messages contain no file names, because they end up in the container log.
set -euo pipefail

# Files must belong to the same user as in Paperless. Without an own entrypoint the image would do this itself.
if [ "$(id -u)" = 0 ]; then exec gosu paperless bash "$0" "$@"; fi

target=/sicherung
success=$target/letzte-sicherung.txt
media=/usr/src/paperless/media
state=/usr/src/paperless/data # Docker volume, so it disappears together with the database

due() {
  [ -s "$success" ] || return 0
  local last age
  last=$(date -d "$(head -n 1 "$success")" +%s) || return 0
  age=$(($(date +%s) - last))
  [ "$age" -lt 0 ] || [ "$age" -gt $((20 * 3600)) ]
}

if [ "${1:-}" != jetzt ]; then
  trap 'exit 0' TERM
  while true; do
    # After a start of the PC, Paperless needs a moment and may still change its database.
    until curl -fsL -o /dev/null http://paperless:8000/; do sleep 10 & wait $!; done
    if due; then bash "$0" jetzt & wait $! || true; fi
    sleep 1800 & wait $!
  done
fi

fail() {
  echo "Die Sicherung hat nicht geklappt. $*"
  exit 3
}

[ -n "${BACKUP_PASSPHRASE:-}" ] || fail "Das Kennwort für die Sicherung fehlt. Bitte start.cmd ausführen."
# Without the drive, Docker shows an empty folder inside its own virtual machine.
[ -e $target/steuer-sicherung.txt ] ||
  fail "Der Sicherungsordner ist nicht erreichbar. Bitte das Laufwerk anschließen und start.cmd ausführen."

exec 9>>$state/steuer-sicherung.lock
flock -n 9 || { echo "Es läuft schon eine Sicherung. Diese hier wartet, bis sie fertig ist." && flock 9; }

# The exporter deletes what the archive no longer has. A new, empty installation must never do that to an old backup.
[ -s $state/steuer-sicherung.id ] || cat /proc/sys/kernel/random/uuid >$state/steuer-sicherung.id
id=$(cat $state/steuer-sicherung.id)
if [ -s $success ] && ! grep -qxF "$id" $success; then
  fail "Im Sicherungsordner liegt die Sicherung einer früheren Installation. Sie bleibt unverändert." \
    "Zurückholen geht mit: uv run steuer restore ORDNER. Sonst bitte einen leeren Sicherungsordner einstellen."
fi

# Paperless insists on writing to its media folder, but the archive is mounted read-only. So the exporter gets a
# private folder with a link to the documents, and the real lock, which Paperless also takes, is held here.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ln -s $media/documents "$work/documents"
if [ -e $media/media.lock ]; then
  exec 8<$media/media.lock
  flock 8
fi

# The exporter overwrites and deletes files while it works, so an interrupted run would damage the previous export.
# Therefore two folders take turns, and the success marker names the complete one.
next=stand-a
if [ -s $success ] && [ "$(sed -n 3p $success)" = stand-a ]; then next=stand-b; fi
mkdir -p $target/$next/archiv
if ! PAPERLESS_MEDIA_ROOT=$work PAPERLESS_DATA_DIR=$work python3 manage.py document_exporter $target/$next/archiv \
  --delete --use-folder-prefix --use-filename-format --no-progress-bar \
  --passphrase="$BACKUP_PASSPHRASE" >/dev/null 2>"$work/error"; then
  # Only the kind of error, because the whole text can contain file names.
  kind=$(grep -oE '^[A-Za-z_.]+(Error|Exception|Timeout)' "$work/error" | tail -n 1) || kind=unbekannt
  hint="Bitte prüfen, ob Platz frei ist und das Archiv läuft. (Art: $kind)"
  if [ "$kind" = FileNotFoundError ]; then
    hint="Im Archivordner fehlt eine Datei. Wurde dort etwas gelöscht oder umbenannt? Bitte wieder zurücklegen."
  fi
  if [ -s $success ]; then hint="Die letzte gute Sicherung bleibt gültig. $hint"; fi
  fail "$hint"
fi

rm -rf $target/$next/einstellungen
cp -r /steuer-config $target/$next/einstellungen
if [ -e /daten/excel-verbindungen.json ]; then cp /daten/excel-verbindungen.json $target/$next/einstellungen/; fi

printf '%s\n' "$(date -u +%FT%TZ)" "$id" "$next" >$success.neu
sync $success.neu
mv $success.neu $success
echo "Die Sicherung ist fertig."
