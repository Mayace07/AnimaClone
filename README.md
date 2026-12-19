# AnimaClone

Clone libre d'Anima Engine : pose des animations (GIF, APNG, WebP, sprite sheets, vidéos) sur le bureau Windows,
dans des fenêtres transparentes, toujours au premier plan, que les clics traversent.

## Utilisation

Va dans \AnimaClone\animaclone_proj\dist\AnimaClone et lance le .exe

Puis mettre des gif dans l app

## Changer le code py

SAVE LES ANNIMES

Fermez le Gestionnaire des tâches ou l'icone en bas a droite, puis lancez ces deux commandes dans le terminal PyCharm pour effacer l'ancienne configuration et recompiler avec py :

aller dans le dossier AnimaClone avec le terminal puis m'etait sa:

Remove-Item "$env:APPDATA\AnimaClone\config.json" -ErrorAction SilentlyContinue
py -m PyInstaller --clean --noconfirm --noconsole --name "AnimaClone" run.py

ensuite r'ouvre le .exe 


OU 

( garde le save des annimes) toujours dans AnimaClone

taskkill /F /IM AnimaClone.exe 2>$null; if (Test-Path "dist\AnimaClone\animations") { Move-Item "dist\AnimaClone\animations" "animations_temp" -Force }; Remove-Item "$env:APPDATA\AnimaClone\config.json" -ErrorAction SilentlyContinue; py -m PyInstaller --clean --noconfirm --noconsole --name "AnimaClone" run.py; if (Test-Path "animations_temp") { Move-Item "animations_temp" "dist\AnimaClone\animations" -Force }; Start-Process ".\dist\AnimaClone\AnimaClone.exe"
