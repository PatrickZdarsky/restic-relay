import base64
import hmac
import json
import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.getenv('DATA_DIR', '/data'))
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / 'runs.db'
STATIC = Path(__file__).parent / 'static'
ARGS = json.loads(os.getenv('RESTIC_ARGS', '[]'))
if not isinstance(ARGS, list) or not all(isinstance(arg, str) for arg in ARGS):
    raise ValueError('RESTIC_ARGS must be a JSON array of strings')
INTERVAL = int(os.getenv('INTERVAL_SECONDS', '21600'))
RETRIES = int(os.getenv('RETRIES', '2'))
RETRY_DELAY = int(os.getenv('RETRY_DELAY_SECONDS', '300'))
KEEP_RUNS = int(os.getenv('KEEP_RUNS', '100'))
if INTERVAL < 0 or RETRIES < 0 or RETRY_DELAY < 1 or KEEP_RUNS < 1:
    raise ValueError('Invalid scheduling or retention configuration')
PASSWORD = os.getenv('DASHBOARD_PASSWORD', '')
if not PASSWORD:
    raise ValueError('Set DASHBOARD_PASSWORD before starting')
PING = os.getenv('HEALTHCHECKS_URL', '').rstrip('/')
LOCK = threading.Lock()
CANCEL = threading.Event()
STOP = threading.Event()
worker = None
process = None


@contextmanager
def database():
    with sqlite3.connect(DB, timeout=15) as conn:
        conn.row_factory = sqlite3.Row
        yield conn


def setup_ssh():
    ssh = Path.home() / '.ssh'
    ssh.mkdir(mode=0o700, exist_ok=True)
    key = DATA / 'ssh_key'
    if not key.exists():
        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'restic-relay', '-f', str(key)], check=True)
    key.chmod(0o600)
    known = ssh / 'known_hosts'
    known.write_text(os.getenv('SSH_KNOWN_HOSTS', '').strip() + '\n')
    known.chmod(0o600)
    config = ssh / 'config'
    config.write_text(f'Host *\n    IdentityFile {key}\n    IdentitiesOnly yes\n    BatchMode yes\n    StrictHostKeyChecking yes\n    UserKnownHostsFile {known}\n    ConnectTimeout 20\n    ServerAliveInterval 30\n    ServerAliveCountMax 3\n')
    config.chmod(0o600)


def init():
    setup_ssh()
    with database() as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('''CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, started REAL NOT NULL, ended REAL,
            state TEXT NOT NULL, attempt INTEGER DEFAULT 1, code INTEGER,
            progress REAL, detail TEXT DEFAULT '', snapshot TEXT DEFAULT '')''')
        conn.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value REAL)')
        conn.execute("UPDATE runs SET state='interrupted', ended=? WHERE state='running'", (time.time(),))


def ping(suffix):
    if PING:
        try:
            with urllib.request.urlopen(PING + suffix, timeout=10):
                pass
        except Exception as exc:
            print('Healthchecks ping failed:', type(exc).__name__, flush=True)


def update(run_id, **values):
    with database() as conn:
        conn.execute('UPDATE runs SET ' + ', '.join(f'{key}=?' for key in values) + ' WHERE id=?', (*values.values(), run_id))


def log_path(run_id):
    return DATA / f'run-{run_id}.log'


def execute(run_id):
    global process
    code = None
    state = 'failed'
    try:
        ping('/start')
        with log_path(run_id).open('a', buffering=1) as log:
            for attempt in range(1, RETRIES + 2):
                if CANCEL.is_set():
                    break
                update(run_id, attempt=attempt, progress=None, snapshot='', detail='Starting Restic')
                log.write(f'--- Attempt {attempt} ---\n')
                env = os.environ.copy()
                env.setdefault('RESTIC_PROGRESS_FPS', '0.1')
                with LOCK:
                    if CANCEL.is_set():
                        break
                    process = subprocess.Popen(['restic', *ARGS], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                               text=True, errors='replace', env=env, start_new_session=True)
                    child = process
                for line in child.stdout:
                    line = line.rstrip()
                    if not line:
                        continue
                    log.write(line + '\n')
                    if match := re.search(r'(\d+(?:\.\d+)?)%\s+.*packs copied', line):
                        update(run_id, progress=float(match[1]), detail=line)
                    elif re.search(r'\bsnapshot\s+[a-f0-9]{8,64}', line, re.I):
                        update(run_id, progress=None, snapshot=line, detail=line)
                    else:
                        update(run_id, detail=line)
                code = child.wait()
                with LOCK:
                    process = None
                if code == 0 or CANCEL.is_set():
                    break
                if attempt <= RETRIES:
                    update(run_id, detail=f'Restic exited {code}; retry in {RETRY_DELAY}s')
                    if CANCEL.wait(RETRY_DELAY):
                        break
        state = 'cancelled' if CANCEL.is_set() else 'success' if code == 0 else 'failed'
    except Exception as exc:
        with log_path(run_id).open('a') as log:
            log.write(f'Runner error: {exc}\n')
        update(run_id, detail=str(exc))
    finally:
        ended = time.time()
        with database() as conn:
            conn.execute('UPDATE runs SET state=?, ended=?, code=? WHERE id=?', (state, ended, code, run_id))
            if state == 'success':
                conn.execute("INSERT OR REPLACE INTO metadata VALUES ('last_success', ?)", (ended,))
        ping('' if state == 'success' else '/fail')
        with database() as conn:
            old = conn.execute('SELECT id FROM runs ORDER BY id DESC LIMIT -1 OFFSET ?', (KEEP_RUNS,)).fetchall()
            for row in old:
                log_path(row['id']).unlink(missing_ok=True)
                conn.execute('DELETE FROM runs WHERE id=?', (row['id'],))


def start():
    global worker
    with LOCK:
        if not ARGS or STOP.is_set() or (worker and worker.is_alive()):
            return False
        CANCEL.clear()
        with database() as conn:
            cursor = conn.execute("INSERT INTO runs (started,state) VALUES (?, 'running')", (time.time(),))
            run_id = cursor.lastrowid
        worker = threading.Thread(target=execute, args=(run_id,), daemon=True)
        worker.start()
        return True


def cancel():
    with LOCK:
        if not worker or not worker.is_alive():
            return False
        CANCEL.set()
        if process and process.poll() is None:
            child = process
            os.killpg(child.pid, signal.SIGTERM)
            def force_stop():
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
            threading.Thread(target=force_stop, daemon=True).start()
        return True


def status():
    with database() as conn:
        runs = [dict(row) for row in conn.execute('SELECT * FROM runs ORDER BY id DESC LIMIT ?', (KEEP_RUNS,))]
        success_row = conn.execute("SELECT value FROM metadata WHERE key='last_success'").fetchone()
        success = success_row[0] if success_row else None
    latest = runs[0] if runs else None
    next_run = None
    if ARGS and INTERVAL and (not latest or latest['state'] != 'running'):
        next_run = (latest['ended'] + INTERVAL) if latest and latest['state'] != 'interrupted' else time.time()
    return {'runs': runs, 'last_success': success, 'next_run': next_run, 'interval': INTERVAL,
            'configured': bool(ARGS), 'notifications': bool(PING),
            'public_key': (DATA / 'ssh_key.pub').read_text().strip()}


def schedule():
    while not STOP.is_set():
        due = status()['next_run']
        if due is not None and due <= time.time():
            start()
        STOP.wait(2)


class Handler(BaseHTTPRequestHandler):
    def authorized(self):
        expected = 'Basic ' + base64.b64encode(f'admin:{PASSWORD}'.encode()).decode()
        if hmac.compare_digest(self.headers.get('Authorization', ''), expected):
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Restic Relay"')
        self.end_headers()
        return False

    def reply(self, body, content_type='application/json', code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == '/':
            self.reply((STATIC / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        elif self.path == '/api/status':
            self.reply(status())
        elif match := re.fullmatch(r'/api/log/(\d+)', self.path):
            path = log_path(int(match[1]))
            if path.exists():
                with path.open('rb') as file:
                    file.seek(max(0, path.stat().st_size - 250_000))
                    self.reply(file.read(), 'text/plain; charset=utf-8')
            else:
                self.reply(b'', 'text/plain')
        else:
            self.reply({'error': 'Not found'}, code=404)

    def do_POST(self):
        if not self.authorized():
            return
        if self.headers.get('X-Relay-Request') != '1':
            self.reply({'error': 'Invalid request'}, code=403)
            return
        if self.path == '/api/start':
            result = start()
        elif self.path == '/api/cancel':
            result = cancel()
        else:
            self.reply({'error': 'Not found'}, code=404)
            return
        self.reply({'ok': result}, code=200 if result else 409)


if __name__ == '__main__':
    init()
    server = ThreadingHTTPServer(('0.0.0.0', 8080), Handler)
    def shutdown(*_):
        STOP.set()
        cancel()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    threading.Thread(target=schedule, daemon=True).start()
    server.serve_forever()
    if worker:
        worker.join(timeout=30)
