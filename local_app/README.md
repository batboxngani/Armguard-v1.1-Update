# ARMGUARD Local 2.0 — the full ARMGUARD app on an armory PC

ARMGUARD Local now runs **the same ARMGUARD application as the server** on the PC — same
Dashboard, Personnel, Inventory, Transaction Logs, New Transaction form, TR/PAR printing,
discrepancy reports and Settings screens — with its own database. It works with **no network**.

```
                 server reachable                         server down
  ┌──────────────────────────────┐          ┌──────────────────────────────┐
  │ ARMGUARD Local (this PC)     │          │ ARMGUARD Local (this PC)     │
  │  save Withdrawal/Return ─────┼─push────►│  save Withdrawal/Return      │
  │                              │  server  │  → applied here immediately  │
  │  mirror ◄────────────────────┼─pull─────│  → queued ("waiting to sync")│
  └──────────────────────────────┘          └──────────────────────────────┘
                 │                                     when the server is back:
                 ▼                                     queue is pushed (oldest first),
        ARMGUARD server = record of truth              then the mirror is refreshed
```

* **Every transaction saved on the PC** is applied to the local database straight away (stock,
  issued status, logs, TR) and put in the **sync queue**.
* Every 15 seconds the app checks the server. When it's reachable it **pushes** the queue — the
  server applies each transaction with exactly the web app's rules — and then **pulls** a fresh
  copy of the server's data (personnel, inventory, users, settings, purposes, transactions, logs,
  discrepancies) so the PC matches the server, including work done on other PCs and the web app.
* A transaction the server refuses (e.g. the firearm was issued elsewhere meanwhile) is marked
  **rejected** with the reason, and the PC is refreshed from the server.
* The mirror is never replaced while transactions are still waiting, so offline work can't be lost.
* **Records are owned by the server.** On the PC you record Withdrawals and Returns (including PAR
  uploads and discrepancy reports); changes to personnel, inventory, users or settings are made on
  the server and arrive here with the next sync.
* Users sign in with their **normal ARMGUARD account** (mirrored from the server). The server
  keeps 2-factor sign-in; the local app is reachable only from the PC itself (127.0.0.1).

A status pill (bottom right) shows **Server online / offline** and how many transactions are
waiting. **Local Sync** in the sidebar shows the full queue, *Sync now* and connection settings.

## Security (unchanged)
API key (stored encrypted with Windows DPAPI), approved **app hash**, **MAC allow-list**,
HMAC-signed requests with timestamp + one-time nonce, HTTPS in production, access log in
Django Admin. See *Django Admin → Local App (offline sync)*.

## Build the installer (once)
1. Install Inno Setup (`innosetup-7.1.1-x64.exe` in this folder).
2. Double-click **`build_installer`**. It installs ARMGUARD's requirements into a separate
   `build_env`, bundles the whole app, and creates **`dist\ARMGUARD_Local_Setup_2.0.0.exe`**.
   The new **App hash** is printed and saved to `dist\APP_HASH.txt`.

## Install & connect (each PC)
1. Run `ARMGUARD_Local_Setup_2.0.0.exe`, open **ARMGUARD Local**.
2. The **Connect** page shows the PC's MAC and App hash. In ARMGUARD on the server:
   *Django Admin → Local App clients* → add the App hash and MAC, set a *Service user*, save, copy
   the API key.
3. Enter the server URL + API key → **Connect & download data**. Then sign in with your ARMGUARD
   account.

Data lives in `%LOCALAPPDATA%\ARMGUARD Local` (database, uploaded files, logs) and is kept on
uninstall/update.

## Try it from source (no build)
`start_local_app.bat` runs it with the project venv (installs `waitress` once).

## Tests
```
..\venv\Scripts\python.exe -m pip install waitress
..\venv\Scripts\python.exe manage.py test armguard.offline armguard.apps.localsync --settings=armguard.settings.local_test
```
