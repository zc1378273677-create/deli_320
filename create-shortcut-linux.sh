#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec python3 - <<'PY'
from pathlib import Path
import os, subprocess

root = Path.cwd()
try:
    desktop = Path(subprocess.check_output(['xdg-user-dir', 'DESKTOP'], text=True).strip())
except (OSError, subprocess.CalledProcessError):
    desktop = Path.home() / 'Desktop'
applications = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share') / 'applications'

def value(path):
    return str(path).replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')

entry = f'''[Desktop Entry]
Type=Application
Name=标签工坊
Comment=得力 DL-320 标签编辑和打印
Exec=python3 print_helper.py
Path={value(root)}
Icon={value(root / 'icons/label.png')}
Terminal=true
Categories=Utility;
StartupNotify=false
'''
# GNOME may not display desktop files, so also create a user-only application entry.
for folder in (applications, desktop):
    if not folder.is_absolute() or folder == Path.home():
        continue
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'deli-320-label-studio.desktop'
    if path.is_symlink():
        raise SystemExit('无法更新快捷方式：' + str(path))
    path.write_text(entry, encoding='utf-8')
    path.chmod(0o755)
    print('已创建：', path)
PY
