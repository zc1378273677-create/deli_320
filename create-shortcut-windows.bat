@echo off
setlocal
set "LABEL_STUDIO_DIR=%~dp0"
powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $dir=$env:LABEL_STUDIO_DIR; $name=-join [char[]](0x6807,0x7B7E,0x5DE5,0x574A); $desktop=[Environment]::GetFolderPath('DesktopDirectory'); $shell=New-Object -ComObject WScript.Shell; $link=$shell.CreateShortcut((Join-Path $desktop ($name+'.lnk'))); $link.TargetPath=Join-Path $dir 'start-windows.bat'; $link.WorkingDirectory=$dir; $link.IconLocation=(Join-Path $dir 'icons\label.ico')+',0'; $link.Description='DL-320 Label Studio'; $link.Save()"
if errorlevel 1 (
  echo Could not create shortcut.
  pause
  exit /b 1
)
echo Desktop shortcut created.
