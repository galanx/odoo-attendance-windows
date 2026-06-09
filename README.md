# Odoo Attendance — Windows tray

Windows port of [esyon/odoo-attendance-gnome](https://github.com/esyon/odoo-attendance-gnome).
Lives in your system tray. Click to check in / check out of Odoo `hr.attendance`,
see worked hours today, and your current status.

## Requirements

- Windows 10/11
- Python 3.10+ (only for running from source or building the `.exe`)
- An Odoo 19 instance with the JSON-2 API enabled
- An Odoo API key (User → Preferences → Account Security → API Keys)

## Run from source

```cmd
python -m pip install -r requirements.txt
python odoo_attendance.py
```

On first launch a settings dialog opens. Fill in:

- **Odoo URL** — e.g. `https://my-company.odoo.com` (no trailing slash needed)
- **Login** — your Odoo login (username or email)
- **API key** — stored in Windows Credential Manager via `keyring`

## Build a single `.exe`

```cmd
build.bat
```

Produces `dist\OdooAttendance.exe` (windowed, no console).
Double-click to run; pin it to Startup if you want it on every boot:

1. `Win+R` → `shell:startup`
2. Drop a shortcut to `OdooAttendance.exe` in that folder.

## Where things live

| Thing            | Location                                              |
| ---------------- | ----------------------------------------------------- |
| URL + login      | `%APPDATA%\OdooAttendance\config.json`                |
| API key          | Windows Credential Manager (`odoo-attendance-windows`) |

## Tray menu

- Current status (checked in since HH:MM, or not checked in)
- Worked today: Xh YYm
- **Check in** / **Check out** (toggles based on state)
- **Refresh** (forces an immediate poll)
- **Settings…**
- **Quit**

Status auto-refreshes every 60 seconds.

## Caveats vs. the GNOME extension

- No live worked-hours ticker — the worked time updates on each poll, not every second.
- No recent-check-ins submenu yet. Easy to add if you want it.
- No notifications.

## License

GPL-2.0-or-later, same as the upstream extension.
