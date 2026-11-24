# WoW Key Sequence (wow1key)

A small Windows key-macro tool: it sends a sequence of keys to the current foreground window, and each step lets you control the hold time, the wait time and a random jitter.

The UI is built with [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) and supports dark / light / follow-system themes. Input injection, global hotkeys and the mouse hook still call the Windows API directly, so it starts fast and stays light.

![UI preview](preview.png)

## Features

- **Modern UI**: CustomTkinter card layout, dark / light / follow-system, HiDPI aware and centered on screen
- **One bar for run + profile**: the first row of the window is a single full-width panel — *Run* status and Start / Stop on the left, the profile selector (New / Save As / Rename / Delete) on the right, and the run parameters (rounds, loop gap, start delay) underneath
- **Multiple profiles**: keep several key sequences (leveling, fishing, dungeons, ...), switch from the dropdown in the header, changes are saved automatically
- **Global hotkeys**: the start / stop keys are customizable; keyboard combos, mouse middle button and side buttons are all supported
- **Close to real input**: keys are injected as scan codes (`SendInput`); every step can set hold time, wait time and random jitter
- **Elevation**: asks for administrator rights on start so it works with games running elevated too
- **Few dependencies**: only `customtkinter` (plus `darkdetect` and `packaging`) at runtime — no Qt, no Electron

## Requirements

- Windows 10 / 11 (x64)
- [uv](https://docs.astral.sh/uv/) 0.4 or newer (uv provides Python itself, **no need to install Python**)

## 1. Install uv

Pick one of the three. After installing, **open a new terminal** and check that `uv --version` prints a version.

```powershell
# Option 1: official installer (recommended, PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```powershell
# Option 2: winget
winget install --id=astral-sh.uv -e
```

```powershell
# Option 3: if Python is already installed
pip install uv
```

> If `uv` is not found afterwards, PATH has usually not been refreshed yet: reopen the terminal or sign out once.
> You can also call the executable directly: `%USERPROFILE%\.local\bin\uv.exe`.

## 2. Install straight from GitHub (uv tool)

No clone, no manual Python, no virtualenv to babysit — uv builds the package from the repository and puts a single `wow1key` command on your `PATH`:

```powershell
uv tool install git+https://github.com/go66/wow1key.git
```

Then start it from any directory:

```powershell
wow1key
```

Notes:

- This is the quickest way to *use* the tool. The `uv sync` route in the next section is for hacking on the code.
- `wow1key` is installed as a **GUI script** (`[project.gui-scripts]`), so it starts with `pythonw.exe` and the command returns immediately — no console window is left behind.
- The launcher shim lives in `%USERPROFILE%\.local\bin`. If `wow1key` is not recognized right after installing, run `uv tool update-shell` and open a new terminal.
- Upgrade / pin / uninstall:

```powershell
uv tool upgrade wow1key                                                  # latest main
uv tool install --force "git+https://github.com/go66/wow1key.git@<tag-or-sha>"   # a tag or commit
uv tool uninstall wow1key
```

- Run it once without installing anything: `uvx --from git+https://github.com/go66/wow1key.git wow1key`.
- **Where the profiles live**: with a tool install the code sits inside uv's managed environment, so `profiles.json` falls back to `%APPDATA%\wow1key\profiles.json`. Because `uv tool upgrade` throws that environment away, pin a fixed data folder to keep your profiles safe:

```powershell
# persistent, survives upgrades (new terminals only)
setx WOW1KEY_HOME D:\my-macros
```

## 3. Install and run from source (uv)

Go to the project directory (the one with `pyproject.toml`):

```bat
cd path\to\wow1key

:: 1. install: create .venv, install from uv.lock, register the wow1key command
uv sync

:: 2. run
uv run wow1key
```

A few notes:

- **`uv run wow1key` alone is enough**: uv syncs automatically when the environment is missing.
- `uv sync` restores the exact versions from `uv.lock`, so another machine gets the same environment. Use `uv sync --frozen` to skip re-resolving.
- The only dependency is `customtkinter` (with `darkdetect` and `packaging`).
- On the first `uv sync`, uv downloads Python 3.12 into its own directory if needed (the version is pinned in `.python-version`), so **you never install Python yourself**.

### No console window

Nothing here opens a terminal any more:

1. **Double-click `wow1key.vbs`** (or `run.bat`, which now just hands over to it): the launcher prepares the venv silently on the first run and starts the UI with `pythonw.exe`;
2. `uv run wow1key` is a **GUI entry point** (`[project.gui-scripts]`), so uv starts it with `pythonw.exe` too — no terminal, and the command returns immediately;
3. when the app elevates itself it relaunches through `pythonw.exe` as well, so the UAC prompt does not leave a black window behind.

If you need the setup output (first install, troubleshooting), run `run.bat --console`; that is the old visible path.

```bat
.venv\Scripts\pythonw.exe gui.py
```

> The first start shows a UAC prompt — that is what allows sending keys to elevated game windows. Clicking "No" still works, but some games may ignore the keys.

## 4. Using it

1. **Edit steps**: in the *Key Steps* card click *Add Step*, select a row, then fill in key, modifier (Ctrl/Alt/Shift combos), hold ms, wait ms, jitter ±ms and a note on the right; click *Save Changes*.
   Switching the selected row saves automatically, no need to click the button every time.
2. **Reorder**: *Duplicate / Delete / Up / Down* below the list; changes are written to disk immediately.
3. **Hotkeys**: click a button such as *Start: F9*, then press any key (or the mouse middle / side button) to record it; `Esc` or right-click cancels.
   While recording, registered hotkeys are released so the pressed key is not swallowed.
4. **Run parameters**: in the run bar at the top — rounds, loop gap and start delay (time to switch back to the game window).
5. **Run**: click *Start* or press the hotkey, then switch back to the game right away; press the stop key at any time to interrupt.
   Set the start delay to `0` while tuning a sequence so it begins immediately.
6. **Profiles**: switch with the dropdown in the run bar; *New / Save As / Rename / Delete* next to it.
7. **Theme**: the *Theme* dropdown at the right of the header switches between System / Light / Dark; the choice is stored in `ui.json`.

## Project layout

```
wow1key/
├── gui.py            # CustomTkinter UI: window, cards, profile management, hotkey recording
├── engine.py         # key injection (SendInput), sequence runner thread, hotkey plumbing
├── keys.py           # key name <-> virtual-key code (VK) mapping
├── pyproject.toml    # uv / PEP 621 project definition and the wow1key GUI entry point
├── uv.lock           # dependency lock file (committed with the code)
├── .python-version   # pins Python 3.12 (read by uv)
├── wow1key.vbs       # double-click launcher — starts the UI with no console window
├── run.bat           # hands over to wow1key.vbs; `run.bat --console` shows the setup output
├── profiles.json     # profile data (created / updated at runtime)
├── ui.json           # UI preferences (theme, created at runtime)
├── preview.png       # screenshot of the UI
└── .venv/            # virtual environment created by uv sync; delete and re-sync anytime
```

## Where the data lives

Profile data uses `profiles.json` in the project directory; if that directory is not writable (for example a read-only install location) it falls back to `%APPDATA%\wow1key\profiles.json`. The `WOW1KEY_HOME` environment variable pins a fixed directory:

```bat
set WOW1KEY_HOME=D:\my-macros
uv run wow1key
```

With a `uv tool install` there is no project directory to write to, so profiles go straight to `%APPDATA%\wow1key\profiles.json` — set `WOW1KEY_HOME` there so an upgrade cannot lose them.

A legacy single-profile `config.json` is migrated automatically on first run into a profile named `Default`.

## FAQ

**Q: `uv` is not recognized / `'uv' is not recognized as an internal or external command`?**
A: Reopen the terminal so PATH takes effect, or use the absolute path `%USERPROFILE%\.local\bin\uv.exe sync`. With the winget install you may need to restart Explorer once.

**Q: `wow1key` is not recognized after `uv tool install`?**
A: The shim directory `%USERPROFILE%\.local\bin` is not on PATH yet. Run `uv tool update-shell`, open a new terminal, then `uv tool list` should show `wow1key`. You can also start it directly: `%USERPROFILE%\.local\bin\wow1key.exe`.

**Q: `uv sync` hangs or downloads very slowly?**
A: Switch to a mirror (PyPI mirror and Python download mirror, set both):

```bat
set UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
set UV_PYTHON_INSTALL_MIRROR=https://ghproxy.net/https://github.com/astral-sh/python-build-standalone/releases/download
uv sync
```

**Q: The window opens but is blank, or `No module named tkinter`?**
A: Rare, usually a self-compiled Python. Delete `.venv` and run `uv sync --python 3.12 --reinstall` so uv uses the official build.

**Q: Can I change the Python version?**
A: Edit `.python-version` (for example `3.13`) and re-run `uv sync`, or run `uv sync --python 3.13` once.

**Q: How do I uninstall it completely?**
A: Delete the project directory (the environment and dependencies live in `.venv`, nothing is written to the system). To clear the cache too: `uv cache clean`.
A `uv tool install` is removed with `uv tool uninstall wow1key`; delete `%APPDATA%\wow1key` (or your `WOW1KEY_HOME`) as well to drop the profiles.

**Q: The game ignores the keys completely?**
A: 1) Make sure the tool runs as administrator (a game started elevated requires the same level on both sides); 2) set the game to *Windowed (Fullscreen)* — injected keys are often dropped in exclusive fullscreen.

**Q: Hotkey registration fails / is taken?**
A: That combo is already registered by another program; pick a different one. The log pane reports it.

**Q: Antivirus or SmartScreen flags it?**
A: The tool only calls system APIs such as `SendInput` and `RegisterHotKey`, but it is still an input-simulation tool and may be flagged. Add it to your whitelist; running from source rules out tampering.

## Disclaimer

This tool exists to study Win32 input injection and UI programming. Using key macros in online games may violate the game's terms of service; you are responsible for any consequences.

## Changelog

- `1.2.0`: the run panel moved to the first row of the window and now spans the full width; the whole UI (and the code) switched to English; fixed window sizing on HiDPI screens (125% / 150% / 200%).
- `1.1.0`: UI rewritten with CustomTkinter (card layout, dark/light themes, HiDPI support, scrollable side column); step list supports click-to-select and highlighting; profile names use a custom dialog.
- `1.0.0`: managed and launched with uv; added the pyproject definition and the `wow1key` entry point; configurable data directory.
