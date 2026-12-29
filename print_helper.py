"""Local-only DL-320 label bridge. No dependencies outside Python 3.8+."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(32)
LOCK = threading.Lock()


def win_spool():
    import ctypes as ct
    from ctypes.wintypes import DWORD, HANDLE, LPWSTR, BOOL
    dll = ct.WinDLL('winspool.drv', use_last_error=True)
    P = ct.c_void_p
    signatures = {
        'EnumPrintersW': [DWORD, LPWSTR, DWORD, P, DWORD, P, P],
        'OpenPrinterW': [LPWSTR, P, P], 'ClosePrinter': [HANDLE],
        'StartDocPrinterW': [HANDLE, DWORD, P], 'EndDocPrinter': [HANDLE],
        'WritePrinter': [HANDLE, P, DWORD, P], 'AbortPrinter': [HANDLE],
        'StartPagePrinter': [HANDLE], 'EndPagePrinter': [HANDLE],
    }
    for name, args in signatures.items():
        f = getattr(dll, name)
        f.argtypes = args
        f.restype = DWORD if name == 'StartDocPrinterW' else BOOL
    return dll


def checked(value):
    if not value:
        import ctypes as ct
        raise ct.WinError(ct.get_last_error())
    return value


def queues():
    if sys.platform == 'win32':
        import ctypes as ct
        from ctypes.wintypes import DWORD, LPWSTR

        class Printer(ct.Structure):
            _fields_ = [('name', LPWSTR), ('server', LPWSTR), ('attributes', DWORD)]

        api = win_spool()
        size, count = DWORD(), DWORD()
        api.EnumPrintersW(6, None, 4, None, 0, ct.byref(size), ct.byref(count))
        if not size.value:
            return []
        buf = ct.create_string_buffer(size.value)
        checked(api.EnumPrintersW(6, None, 4, buf, len(buf), ct.byref(size), ct.byref(count)))
        arr = ct.cast(buf, ct.POINTER(Printer))
        names = [arr[i].name for i in range(count.value)]
    else:
        r = subprocess.run(['lpstat', '-p'], capture_output=True, timeout=5,
                           env={**os.environ, 'LC_ALL': 'C'})
        names = re.findall(r'^printer (\S+)', r.stdout.decode(errors='replace'), re.M)
    # Don't send raw label commands to unrelated office printers.
    return [n for n in names if re.search(r'dl[ _-]?320(?!\d)', n, re.I)]


def spool(queue, data):
    if sys.platform != 'win32':
        r = subprocess.run(['lp', '-d', queue, '-n', '1', '-o', 'raw', '-t', 'Label Studio'],
                           input=data, capture_output=True, timeout=15)
        if r.returncode:
            raise OSError(r.stderr.decode(errors='replace').strip() or 'CUPS 拒绝任务')
        return r.stdout.decode(errors='replace').strip()
    import ctypes as ct
    from ctypes.wintypes import DWORD, HANDLE, LPWSTR
    api = win_spool()
    handle, written = HANDLE(), DWORD()
    checked(api.OpenPrinterW(queue, ct.byref(handle), None))
    try:
        info = (LPWSTR * 3)('Label Studio', None, 'RAW')
        job = checked(api.StartDocPrinterW(handle, 1, info))
        try:
            checked(api.StartPagePrinter(handle))
            checked(api.WritePrinter(handle, data, len(data), ct.byref(written)))
            if written.value != len(data):
                raise OSError('打印数据未完整传输')
            checked(api.EndPagePrinter(handle))
            checked(api.EndDocPrinter(handle))
        except Exception:
            api.AbortPrinter(handle)
            raise
        return str(job)
    finally:
        api.ClosePrinter(handle)


def build_job(data):
    """Accept a packed monochrome bitmap, never arbitrary TSPL or shell input."""
    def number(key, lo, hi):
        v = data[key]
        if type(v) not in (float, int) or not lo <= v <= hi or round(v, 1) != v:
            raise ValueError('只支持 80 × 60 mm，请检查尺寸、间隙和份数')
        return v
    w, h, gap = number('w', 80, 80), number('h', 60, 60), number('gap', 0, 10)
    copies = number('copies', 1, 100)
    if type(copies) is not int:
        raise ValueError('请输入整数份数')
    stride, rows = (round(w * 8) + 7) // 8, round(h * 8)
    bitmap = base64.b64decode(data['bitmap'], validate=True)
    if len(bitmap) != stride * rows or all(b == 255 for b in bitmap):
        raise ValueError('位图为空或尺寸错误')
    pre = (f'SIZE {w:g} mm,{h:g} mm\r\nGAP {gap:g} mm,0 mm\r\nDIRECTION 1,0\r\n'
           f'REFERENCE 0,0\r\nCLS\r\nBITMAP 0,0,{stride},{rows},0,')
    return pre.encode('ascii') + bitmap + f'\r\nPRINT 1,{copies}\r\n'.encode('ascii')


# No request-supplied filesystem paths. Scan only regular files immediately below templates/.
MAX_FILES = 100
MAX_BYTES = 12_000_000
MAX_TOTAL = 24_000_000


def template_files(previous=None):
    folder = ROOT / 'templates'
    folder.mkdir(exist_ok=True)

    def is_link(info):
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)

    if is_link(folder.lstat()):
        raise ValueError('templates 需要是普通文件夹，不能是链接')
    files = []
    for path in folder.iterdir():
        if path.name.startswith('.') or path.suffix.lower() != '.json':
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue  # An editor may have just replaced this file.
        if not is_link(info) and stat.S_ISREG(info.st_mode):
            files.append((path, info.st_size, info.st_mtime_ns, info.st_ino))
    files.sort(key=lambda f: f[0].name.casefold())
    tag = '"' + hashlib.sha256(repr(files).encode()).hexdigest() + '"'
    if previous == tag:
        return tag, None
    entries = []
    total = 0
    for path, size, _, inode in files[:MAX_FILES]:
        entry = {'name': path.name}
        entries.append(entry)
        if size > MAX_BYTES or total + size > MAX_TOTAL:
            entry['error'] = '超出单文件 12 MB 或总计 24 MB 限制'
            continue
        try:
            # Reject swapped files and symlinks between listing and opening.
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
            with os.fdopen(os.open(path, flags), 'rb') as src:
                opened = os.fstat(src.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_ino != inode:
                    raise OSError('file changed')
                raw = src.read(size + 1)
            if len(raw) != size:
                raise OSError('file changed')
            total += size
            entry['text'] = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            entry['error'] = '文件编码必须为 UTF-8'
        except OSError:
            entry['error'] = '无法读取或文件正在写入，请刷新'
    if len(files) > MAX_FILES:
        entries.append({'name': 'templates/', 'error': f'仅加载前 {MAX_FILES} 个文件'})
    return tag, entries


class Handler(BaseHTTPRequestHandler):
    def valid_host(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def reply(self, data, status=200, mime='application/json; charset=utf-8', etag=None):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        if etag:
            self.send_header('ETag', etag)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; connect-src 'self'")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if not self.valid_host():
            return self.reply({}, 403)
        if self.path in ('/', '/index.html'):
            self.reply((ROOT / 'index.html').read_bytes(), mime='text/html; charset=utf-8')
        elif self.path == '/api/templates':
            try:
                tag, entries = template_files(self.headers.get('If-None-Match'))
            except (OSError, ValueError) as exc:
                return self.reply({'error': str(exc)}, 503)
            if entries is None:
                self.send_response(304)
                self.send_header('ETag', tag)
                self.end_headers()
                return
            self.reply({'files': entries}, etag=tag)
        elif self.path == '/api/printers':
            try:
                self.reply({'queues': queues(), 'token': TOKEN})
            except (OSError, subprocess.SubprocessError) as exc:
                self.reply({'error': str(exc)}, 503)
        elif self.path == '/favicon.ico':
            self.reply(b'', 204)
        else:
            self.reply({}, 404)

    def do_POST(self):
        if (not self.valid_host() or self.path != '/api/print' or
                self.headers.get('Origin') != 'http://' + self.headers.get('Host', '') or
                self.headers.get('X-Label-Token') != TOKEN or
                self.headers.get('Content-Type') != 'application/json'):
            return self.reply({}, 403)
        try:
            length = int(self.headers['Content-Length'])
            if not 0 < length <= 230000:
                return self.reply({}, 413)
            params = json.loads(self.rfile.read(length))
            raw = build_job(params)
            with LOCK:
                if params['printer'] not in queues():
                    raise ValueError('未找到指定 DL-320 队列，请刷新')
                job = spool(params['printer'], raw)
            self.reply({'job': job})
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            self.reply({'error': str(exc)}, 400)
        except (OSError, subprocess.SubprocessError) as exc:
            self.reply({'error': str(exc)}, 503)


def studio_running():
    # Do not open an unrelated service if another program uses this port.
    conn = http.client.HTTPConnection('127.0.0.1', 18320, timeout=2)
    try:
        conn.request('GET', '/')
        response = conn.getresponse()
        return response.status == 200 and '<title>标签工坊 · DL-320</title>'.encode() in response.read(1024)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main():
    url = 'http://127.0.0.1:18320/'
    try:
        server = ThreadingHTTPServer(('127.0.0.1', 18320), Handler)
    except OSError:
        if '--no-browser' not in sys.argv and studio_running():
            print('打印助手已运行：' + url)
            webbrowser.open(url)
            return 0
        print('端口 18320 已占用，请检查打印助手是否已运行。')
        return 1
    print('标签工坊  |  ' + url + '  |  Ctrl+C 退出', flush=True)
    if '--no-browser' not in sys.argv:
        threading.Timer(.3, webbrowser.open, [url]).start()
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
