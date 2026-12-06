#!/usr/bin/env bash
# Sicheres Einrichten der Samsung SSD 950 PRO (476,9G, aktuell NTFS UUID=A86ABFE96ABFB304)
# als dediziertes Agent-Scratch-Laufwerk unter /mnt/agent-scratch.
set -euo pipefail

PART_UUID="A86ABFE96ABFB304"
DEV="/dev/disk/by-uuid/$PART_UUID"

if [ ! -e "$DEV" ]; then
  echo "Partition UUID=$PART_UUID nicht gefunden. Bitte 'lsblk -f' pruefen." >&2
  exit 1
fi

REAL_DEV="$(readlink -f "$DEV")"
echo "Gefundenes Device: $REAL_DEV (UUID=$PART_UUID)"

TMP_MNT="/mnt/check-950pro"
sudo mkdir -p "$TMP_MNT"
sudo mount -o ro "$REAL_DEV" "$TMP_MNT"
echo "=== Inhalt auf $REAL_DEV (nur lesend) ==="
ls -la "$TMP_MNT"
sudo umount "$TMP_MNT"
sudo rmdir "$TMP_MNT"

echo ""
read -r -p "WARNUNG: Alle Daten auf $REAL_DEV werden geloescht! Als ext4 unter /mnt/agent-scratch einrichten? [ja/NEIN] " ans
if [ "$ans" != "ja" ]; then
  echo "Abgebrochen — nichts geaendert."
  exit 0
fi

sudo mkfs.ext4 -L agent-scratch "$REAL_DEV"
NEW_UUID="$(sudo blkid -s UUID -o value "$REAL_DEV")"
sudo mkdir -p /mnt/agent-scratch
sudo mount "$REAL_DEV" /mnt/agent-scratch
sudo chown -R "$USER:$USER" /mnt/agent-scratch

if ! grep -q "/mnt/agent-scratch" /etc/fstab; then
  echo "UUID=$NEW_UUID /mnt/agent-scratch ext4 defaults,noatime 0 2" | sudo tee -a /etc/fstab
fi

echo "Fertig! /mnt/agent-scratch ist gemountet und gehoert $USER."
