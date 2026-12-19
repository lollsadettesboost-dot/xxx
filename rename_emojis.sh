#!/usr/bin/env bash
# Rinomina le immagini di emoji_images/ ai nuovi nomi. Si puo' rilanciare senza problemi.
cd "$(dirname "$0")" || exit 1
if [ ! -d emoji_images ]; then
  echo "Cartella emoji_images non trovata: metti questo file nella radice del repo."
  exit 1
fi
cd emoji_images || exit 1
count=0
ren() {  # ren <vecchio> <nuovo>
  if [ -e "$1" ] && [ ! -e "$2" ]; then mv "$1" "$2" && count=$((count + 1)); fi
}
for f in cat_*; do ren "$f" "module_${f#cat_}"; done
for f in dev_*; do ren "$f" "panel_${f#dev_}"; done
for f in bar_*; do ren "$f" "progress_${f#bar_}"; done
for n in prev pause play next restart more stop queue lyrics add search similar like liked volume loop shuffle history; do
  for e in png gif; do ren "$n.$e" "btn_$n.$e"; done
done
for n in tick cross warn loading; do
  for e in png gif; do ren "$n.$e" "status_$n.$e"; done
done
for n in help star tada duck feedback; do
  for e in png gif; do ren "$n.$e" "misc_$n.$e"; done
done
echo "Fatto: $count file rinominati."
