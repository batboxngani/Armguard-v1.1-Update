"""
ARMGUARD Local — starts the full ARMGUARD app on this PC.

  * Same screens and rules as the ARMGUARD server (it IS the same Django app).
  * Own database in %LOCALAPPDATA%\\ARMGUARD Local — works with no network.
  * Every Withdrawal/Return is queued and sent to the server when it is reachable;
    the server applies it and its data is mirrored back to this PC.

Run:   python armguard_local_server.py            (opens http://127.0.0.1:8765)
       python armguard_local_server.py --no-browser
"""
import os
import sys
import threading
import urllib.request
import webbrowser

HERE = os.path.dirname(sys.executable if getattr(sys, 'frozen', False) else os.path.abspath(__file__))
if getattr(sys, 'frozen', False):
    sys.path.insert(0, getattr(sys, '_MEIPASS', HERE))
else:
    sys.path.insert(0, HERE)
    os.environ.setdefault('ARMGUARD_LOCAL_HASH_FILE', os.path.abspath(__file__))
os.environ['DJANGO_SETTINGS_MODULE'] = 'armguard.settings.local'

# The installed app has no console window (sys.stdout/stderr are None). Django's
# management commands and logging handlers crash writing to None, so point them at
# a log file in the user's data folder instead.
if sys.stdout is None or sys.stderr is None:
    _data = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'ARMGUARD Local')
    os.makedirs(_data, exist_ok=True)
    _out = open(os.path.join(_data, 'app_console.log'), 'a', encoding='utf-8', buffering=1)
    if sys.stdout is None:
        sys.stdout = _out
    if sys.stderr is None:
        sys.stderr = _out

PORT = int(os.environ.get('ARMGUARD_LOCAL_PORT', '8765'))
URL = f'http://127.0.0.1:{PORT}/'
_server = {'srv': None}


def _already_running():
    try:
        with urllib.request.urlopen(URL + 'local/alive/', timeout=2) as r:
            return r.read() == b'armguard-local'
    except Exception:
        return False


def stop_server():
    srv = _server.get('srv')
    if srv is not None:
        srv.close()
    os._exit(0)


def _port_busy():
    msg = (f'Port {PORT} is already in use by another program - most likely the OLD ARMGUARD Local (v1).\n\n'
           'Close it first:\n'
           '  * open http://127.0.0.1:8765 and click "Quit app", or\n'
           '  * Task Manager > Details > end "ArmGuardLocal.exe", or\n'
           '  * uninstall the old "ARMGUARD Local" in Windows Settings > Apps.\n\n'
           'Then start ARMGUARD Local again.')
    _log(msg)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, 'ARMGUARD Local', 0x30)
    except Exception:
        pass


def _log(msg):
    if sys.stdout:
        print(msg, flush=True)


def main():
    if _already_running():
        webbrowser.open(URL)
        return
    import django
    django.setup()
    from django.core.management import call_command
    call_command('migrate', interactive=False, verbosity=0)      # create/upgrade the local database

    from armguard.offline import sync
    sync.start_background_sync()

    from django.core.wsgi import get_wsgi_application
    from waitress import create_server
    app = get_wsgi_application()
    try:
        srv = create_server(app, host='127.0.0.1', port=PORT, threads=8, ident='ARMGUARD-Local')
    except OSError:
        _port_busy()
        return
    _server['srv'] = srv
    _log(f'ARMGUARD Local running at {URL}')
    _log(f'  MAC address : {sync.MAC}')
    _log(f'  App hash    : {sync._hash()}')
    _log('Keep this window open. Press Ctrl+C to stop.')
    if '--no-browser' not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(URL)).start()
    try:
        srv.run()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
