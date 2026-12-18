# WoW Key Sequence (wow1key)

A small Windows key-macro tool: it sends a sequence of keys to the current foreground window, and each step lets you control the hold time, the wait time, a random jitter and how many times that single step is sent (1–10000).

The UI is built with [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) and supports dark / light / follow-system themes. Input injection, global hotkeys and the mouse hook still call the Windows API directly, so it starts fast and stays light.

![UI preview](preview.png)

## Features

- **Modern UI**: CustomTkinter card layout, dark / light / follow-system, HiDPI aware and centered on screen
- **One bar for run + profile**: the first row of the window is a single full-width panel with everything on one line — *Run* status on the left, then the *Profile* selector (`Farm   [F1, F2 / Stop F10]`) with *+ Add Profile / Delete* and *Profile Settings*. There are no Start / Stop buttons: the keys shown in the selector are the live ones. The name, the target window and the stop key belong to the profile and live in the *Profile Settings* popup, where every change applies immediately (OK just closes the popup)
- **Profiles → sequences**: a profile (character, account, context, ...) is the top level — it holds its own name, stop key, target window and one or more sequences. Only the profile selected in the *Profile* selector is live: its start keys are the ones registered, so two profiles may reuse the same key without clashing. Switching the selector swaps the whole key set, settings included. Everything is saved automatically
- **One start key per sequence**: *+ Add Sequence* only asks for a name; *Sequence Settings* then edits that sequence's name, start key and its own run timing — rounds, loop gap and start delay. The window walks the profile like the step editor does (*← Prev* / *Next →*, *New*, *Delete*) and writes every field as it changes, so switching sequences never loses an edit. Inside one profile the start keys must be unique and must differ from the stop key — a clash is refused as soon as it is picked. Different profiles may reuse the same key: uniqueness only ever applies to the live profile. All sequences share the single stop key
- **Move steps between sequences**: the list shows every sequence of the profile in order, each with its own header (start key, name, step count) and its own *+ Add Step* / *Delete Step*. Drag a step onto another sequence to move it, or pick a different *Sequence* in the step editor. Dragging shows a translucent chip that follows the pointer and an accent line marking the exact drop position; the list also scrolls when you drag near its top or bottom edge
- **The list follows the run**: while a sequence runs, the highlighted row moves to the step being sent (and is scrolled into view), so the list always shows where the run is. It stands still while the step editor or *Sequence Settings* is open, so those dialogs keep the item they are showing selected
- **Key HUD + click to toggle**: a small translucent, always-on-top overlay shows the latest key sent and the profile's stop key while a sequence runs (also over fullscreen games). Every step refreshes it and restarts a 5-second timeout. **A single click on the HUD flips Start ↔ Stop** — while running it stops, otherwise it starts the last sequence that ran (the first one if there is no history yet). **A click that stops a run pins the HUD on screen** (showing `STOPPED`) so it stays put until the next click starts again — press the Stop hotkey to dismiss it. A run stopped by the hotkey (or finished on its own) instead holds `STOPPED` for 5 seconds then fades. Clicking never takes the game's focus. The HUD starts in the top-right corner and can be dragged anywhere — the position is remembered in `ui.json`, and dragging is never mistaken for a click
- **Optional window binding**: leave *Target* unbound and the keys go to whatever window has focus, or bind a window **title** (e.g. the game). The binding is saved by title, not by window handle, so closing and reopening the app needs no rebinding; `*` matches any characters for titles that change (`*World of Warcraft*`). A bound run pauses the moment another window comes to the front and continues where it left off when a matching window returns — nothing is sent to the wrong window, and the wait time of the current step is frozen while paused
- **Global hotkeys**: every start key and the stop key are set the same way a step key is — a *Key* drop-down plus a *Modifier* drop-down (Ctrl / Alt / Shift / Win and their combinations), no “press a key” recording step. That covers `F10` and every other key Windows keeps for itself, and the mouse middle / side buttons are in the same list. The sequence header only *shows* the key it is bound to; the key itself is edited in *Sequence Settings*, the stop key in *Profile Settings*
- **Close to real input**: keys are injected as scan codes (`SendInput`); every step can set hold time, wait time, random jitter and a repeat count (1–10000 sends of that step before the next one)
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

1. **Edit steps**: every sequence header carries *+ Add Step* and *Delete Step*, both scoped to that sequence — *+ Add Step* inserts directly below the step selected inside it (or appends when the selection is elsewhere) and opens the step editor straight away, and double-clicking any row edits it. The three buttons at the right of the **Key Steps** title bar work on sequences instead: *+ Add Sequence* only asks for a name, *Sequence Settings* edits the name, start key, rounds, loop gap and start delay of the sequence holding the selection, and *Delete Sequence* removes that sequence after a confirmation. The *Sequence* drop-down at the top shows which sequence the step belongs to — picking another one moves the step there, the same move the drag does. The popup holds key, modifier (Ctrl/Alt/Shift combos), hold ms, wait ms, jitter ±ms, *Repeat ×* (1–10000) and a note — edits are applied as you leave a field (no *OK* / *Cancel*), so `Enter`, `Esc` or the close box just dismiss the window.
   The same popup walks the whole list: *← Prev* / *Next →* (or `Alt+←` / `Alt+→`) switch steps without closing it — the fields you were just editing are kept — while *New* inserts a step right after the current one and *Delete* removes it (only after you confirm).
   *Sequence Settings* walks the sequences the same way — *← Prev* / *Next →* (`Alt+←` / `Alt+→`) move across the profile, *New* adds a sequence right after the current one and *Delete* drops it (a running sequence is refused). Its fields are live too, so there are no *Save* / *Cancel* / *Close* buttons: `Enter`, `Esc` or the close box dismiss it. The main window follows along while it is open — the highlight moves to the sequence on screen and the header names, step counts and start keys update as you pick.
   It opens centred on the main window and can be dragged aside by its caption (or the Windows title bar) when you want to keep an eye on the step list behind it.
   The target window and hotkeys still have no Save button: the fields in the *Profile Settings* popup are written to the profile automatically.
2. **Reorder / remove**: there are no per-row buttons under the list — it keeps the whole card height for steps. Remove the selected step with *Delete Step* in its sequence header (or *Delete* inside the popup); to move one between sequences, drag it onto the other sequence or pick a different *Sequence* in the popup. Changes are written to disk immediately.
3. **Profile Settings popup**: the *Profile Settings* button at the right end of the run bar opens one small window holding what is configured once in a while — the profile name, the target window and the stop key. The name field is also where a profile gets renamed (the run bar has no *Rename* button): it applies as soon as the field loses focus or you press `Enter`, and a duplicate keeps the old name and says why. Edits are live, so there is no *OK* / *Cancel*; `Esc` or the close box dismisses it. It can stay open while a run is going.
   The stop key is two labelled drop-downs: the modifier on the left (`None`, `Ctrl`, `Alt`, `Shift`, `Win` and their combinations) and the key on the right (`F10`, `F11`, a letter, a digit, `Mouse Middle`, …). Picking a pair applies it at once; a key that another sequence of the same profile already uses is refused, the old pair stays on screen and the log says which sequence holds it. *Not set* clears the stop key.
   The sequence start keys are edited exactly the same way in *Sequence Settings*; the chip on each sequence header only displays the key it is bound to. A start key picked in the dialog is registered and written to `profiles.json` immediately — the old key stops triggering right away, you do not have to close the window first.
4. **Run parameters — per sequence**: rounds, loop gap and start delay are set in *Sequence Settings* for each sequence separately, so one sequence can loop forever while another runs once. The sequence header shows them at a glance (e.g. `4 steps · ×10 · gap 100 ms · delay 1000 ms`).
   *Rounds*: set it to `0` or any negative number (optionally `∞`) to repeat the sequence until you press the stop key; a positive number (up to 99999999) runs exactly that many rounds.
   *Loop gap* is the pause between two rounds (ms); *delay* is how long to wait before the first key, so you have time to switch back to the game.
   *Repeat ×* is per step, not per sequence: `3` sends that key three times (each with its own hold, wait and jitter) before moving to the next row. The list shows it as `×3`; `1` is the default and means one send.
5. **Run**: press the start key of the sequence you want — the profile selector shows them, e.g. `Farm   [F1, F2 / Stop F10]` — then switch back to the game right away. Pressing another sequence's start key switches to it (the running one is stopped first); the profile's stop key interrupts whatever is running. hotkeys are the primary trigger; you can also **single-click the key HUD to flip Start / Stop** — while a run is active the click stops it and **keeps the HUD pinned on screen** as a persistent button; click again to start the most recently run sequence (the first sequence if none has run yet). Press the Stop hotkey to dismiss the pinned HUD. A run stopped by hotkey (or finished on its own) holds `STOPPED` for ~5 seconds then hides. The HUD never steals focus from the game.
   Set the sequence's start delay to `0` while tuning it so it begins immediately.
6. **Target window** (optional): in the *Profile Settings* popup, *Target window* is blank by default (`(Any window)` placeholder) — the keys then go to whatever window has focus. Click *Select…*, select a window and click *OK* (or double-click it) to bind its title; or type a title pattern in the field and press `Enter` — the dialog's field accepts `*` too. *Any* unbinds again.
   With a bound title the run only injects keys while a window whose title matches is in the foreground: switching to another window pauses it (the status turns *Paused · waiting for the target window*, the log says so too) and switching back resumes at the same step. The binding is stored per profile as a title pattern, not a window handle — closing and reopening the application keeps the binding, and no rebinding is needed. `*` matches any run of characters, so a pattern like `*World of Warcraft*` keeps working when the title gains a character or patch suffix. If no matching window is open when you press the start hotkey, the run waits for one instead of refusing to start or sending keys elsewhere.

   The selector shows the keys of **every** profile, not just the live one — only the selected profile's start keys are registered, so this is where you look up which key starts what. Picking a new key updates the entry immediately.
   Keys are injected into the focused window, so with a bound target keep the cursor inside it as well if your steps contain mouse actions (clicks land wherever the pointer is).
7. **Profiles**: the *Profile* selector lists every profile, so picking one activates it — the whole key set plus that profile's own settings (target window, stop key). *+ Add Profile / Profile Settings / Delete Profile* act on the selected profile, and at least one profile always remains; renaming happens in *Profile Settings*. A new profile starts with one sequence and a fresh stop key; to copy an existing one by hand, duplicate its entry under `groups` in `profiles.json`.
8. **Theme**: the *Theme* dropdown at the right of the header switches between System / Light / Dark; the choice is stored in `ui.json`.

## Project layout

```
wow1key/
├── gui.py            # CustomTkinter UI: window, cards, group management, hotkey pickers
├── engine.py         # key injection (SendInput), sequence runner thread, window binding gate, hotkey plumbing
├── keys.py           # key name <-> virtual-key code (VK) mapping
├── pyproject.toml    # uv / PEP 621 project definition and the wow1key GUI entry point
├── uv.lock           # dependency lock file (committed with the code)
├── .python-version   # pins Python 3.12 (read by uv)
├── wow1key.vbs       # double-click launcher — starts the UI with no console window
├── run.bat           # hands over to wow1key.vbs; `run.bat --console` shows the setup output
├── profiles.json     # profiles → sequences, under the JSON key `groups` (created / updated at runtime)
├── ui.json           # UI preferences (theme, key HUD position, created at runtime)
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

`profiles.json` is versioned (`"version": 6`) and only that shape is read: `groups` → each group has its own `settings` and `sequences`, every sequence carries its own `rounds` / `loop_gap_ms` / `start_delay_ms`, and every step carries `repeat` (1–10000). Files from earlier layouts are **not** converted — regenerate the configuration with the current version.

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

**Q: How do I bind a key like `F10`, which other programs seem to swallow?**
A: Hotkeys are not typed in, they are picked: choose the key in the left drop-down and the modifier in the right one. `F10` is therefore a normal entry in the list — Windows keeps it for menu activation and never hands it to the UI toolkit, which is exactly what made the old “press a key” recorder need a low-level keyboard hook. There is no such hook any more: what you pick is what gets registered with `RegisterHotKey`.

**Q: Hotkey registration fails / is taken?**
A: The combo is already registered by another program — or by a second copy of this tool (two instances fight over the same key). The log names the key and the sequence it belongs to. Overlays and launchers often hold function keys (Steam keeps `F12` for screenshots, remote-desktop and GPU tools take `Fn` keys), so try a free key or add `Ctrl` / `Alt`. Switching profiles is not the cause: the live profile's whole key set is released before the next one is claimed, which is why several profiles may share a key such as `F11` / `F12`.

**Q: Antivirus or SmartScreen flags it?**
A: The tool only calls system APIs such as `SendInput` and `RegisterHotKey`, but it is still an input-simulation tool and may be flagged. Add it to your whitelist; running from source rules out tampering.

## Disclaimer

This tool exists to study Win32 input injection and UI programming. Using key macros in online games may violate the game's terms of service; you are responsible for any consequences.

## Changelog

- `1.6.4`: the key HUD is now clickable — a single click toggles Start / Stop (stops the running sequence, or starts the last one that ran, falling back to the first). A click that stops a run pins the HUD on screen showing `STOPPED` until the next click starts again; a run stopped by hotkey or finished on its own holds `STOPPED` for ~5 seconds then hides. Press the Stop hotkey to dismiss the pinned HUD. Dragging still moves the HUD and is never mistaken for a click; clicking never takes the game's focus
- `1.6.3`: added a per-step *Repeat ×* count (1–10000, default `1`). A step is sent that many times before the next row, with each repetition keeping its own hold / wait / jitter and remaining stoppable; the count is shown in the step list, editable in *Edit Step* and saved in `profiles.json` (`repeat`)
- `1.6.2`: target windows are bound by **title pattern** instead of window handle, so closing and reopening the app keeps the binding. `*` matches any characters (e.g. `*World of Warcraft*`), and the title field is editable in both *Profile Settings* and the picker. A run started while no matching window is open now waits for one instead of asking to rebind; old `target_hwnd` + `target_title` profiles migrate to the exact title automatically
- `1.6.1`: added a compact always-on-top key HUD: the latest sent key and the profile's stop key are shown over fullscreen windows, refreshed on every step and hidden one second after the last one. The HUD is translucent, click-draggable, never steals focus, starts in the top-right corner, auto-fits its width to the current text and remembers its position in `ui.json`
- `1.6.0`: hotkeys are picked, not recorded. Every place that sets a key — the sequence start key in *Sequence Settings* and the profile stop key in *Profile Settings* — now uses the step editor's *Key* + *Modifier* pair of drop-downs instead of a “click, then press a key” recorder, so the same names apply everywhere and `F10` needs no special path (`Win` combinations are pickable too). The chip on a sequence header is read-only now: it shows the key that is bound (`No key` when unset) and no longer records anything. With the recorders gone the low-level keyboard hook and the whole capture plumbing were removed; the mouse hook stays, it still drives the middle / side-button hotkeys. A start key picked in *Sequence Settings* is registered and saved immediately instead of waiting for the dialog to close
- `1.5.0`: run timing moved down to the sequence — *Rounds*, *Loop gap ms* and *Delay ms* left the *Run Settings* popup (which now holds just the target window and the stop key) and are edited per sequence in *Sequence Settings*; the sequence header shows them at a glance (`4 steps · ×10 · gap 100 ms · delay 1000 ms`). Nothing changes for an existing file: a sequence that had no timing of its own adopts the numbers its group used to carry, so a v3 `profiles.json` migrates in place (the old file is kept as `profiles.v3.json`). The step list also follows a running sequence now: the selected row tracks the step being pressed and stays in view. Switching profiles releases the outgoing profile's key set before the new one is claimed (the log prints `Keys released […] → live […]`), so profiles may deliberately share keys such as `F11` / `F12`; a key that fails to register is now named in the log together with its sequence. `F10` is recordable again: recording now reads keys from a low-level hook (armed only while a recorder runs) because Windows treats `F10` as a menu-activation system key and never passes it to the toolkit — the sequence dialog and the stop-key recorder both go through it
- `1.4.0`: groups and sequences, and the profile level is gone — a group is now the top level and holds its own run settings, stop key, target window and one or more sequences. Every sequence has its own start hotkey; only the selected group is registered, so groups may reuse the same keys, while a duplicate start key inside a group is refused. The step list shows all sequences in order, each header carrying *+ Add Step* / *Delete Step*, and steps can be dragged between sequences (or moved with the *Sequence* drop-down in the editor). Sequence-level actions sit in the *Key Steps* title bar: *+ Add Sequence* (name only), *Sequence Settings* (name / start key / rounds) and *Delete Sequence*. `profiles.json` is migrated automatically; older files are kept as `profiles.v1.json` / `profiles.v2.json`
- `1.3.0`: optional target-window binding — pick a window in the run bar and the sequence only runs while it is in the foreground; switching away pauses the run (status + log) and switching back resumes at the same step, with the current step's remaining wait frozen. Unbound keeps the old global behaviour. The binding is saved per profile.
- `1.2.0`: the run panel moved to the first row of the window and now spans the full width; the whole UI (and the code) switched to English; fixed window sizing on HiDPI screens (125% / 150% / 200%).
- `1.1.0`: UI rewritten with CustomTkinter (card layout, dark/light themes, HiDPI support, scrollable side column); step list supports click-to-select and highlighting; profile names use a custom dialog.
- `1.0.0`: managed and launched with uv; added the pyproject definition and the `wow1key` entry point; configurable data directory.
