# easyeda2kicad and complib

[easyeda2kicad](https://github.com/uPesy/easyeda2kicad.py) converts parts from LCSC/EasyEDA into KiCad symbols, footprints and 3D models. It supports KiCad 6 and newer.

`complib.py` wraps it so you can add and remove parts in one library.

## 1. Install Python

You need Python 3.9 or newer.

| System | How |
|---|---|
| Windows | Install from https://www.python.org/downloads/ and tick **Add python.exe to PATH** |
| macOS | `brew install python`, or the python.org installer |
| Ubuntu/Debian | `sudo apt install python3 python3-venv` |

Check with `python3 --version` (Windows: `py --version`).

## 2. Get easyeda2kicad

**If you use `complib.py`, skip this step.** It installs easyeda2kicad for you on the first `add`, in a private environment under `~/.local/share/complib`.

To install it by hand for direct use, a virtual environment keeps it away from your system Python.

Linux and macOS:

```bash
python3 -m venv ~/e2k-env
~/e2k-env/bin/pip install --upgrade easyeda2kicad
~/e2k-env/bin/easyeda2kicad --help
```

Windows (PowerShell):

```powershell
py -m venv $HOME\e2k-env
& $HOME\e2k-env\Scripts\pip install --upgrade easyeda2kicad
& $HOME\e2k-env\Scripts\easyeda2kicad --help
```

Direct use looks like this (`C2040` is the LCSC part number shown on the LCSC or JLCPCB product page):

```bash
~/e2k-env/bin/easyeda2kicad --full --lcsc_id C2040
```

## 3. Use complib

```bash
python3 complib.py
```

On Windows use `py complib.py`. No arguments are needed; choose from the menu:

```
  1. Add parts
  2. Remove parts
  3. List parts
  4. Check library
  5. Update easyeda2kicad now
  6. Change library folder
  7. Turn automatic updates on/off
  0. Quit
```

- **Add** asks for LCSC numbers, or the path to a text file of them (`#` starts a comment). If a part is already there, it asks whether to download it again.
- **Remove** shows a numbered list. Enter list numbers (`1 3-5`) or LCSC numbers, then confirm.
- **Ctrl+C** cancels the current action and returns to the menu. At the menu it quits.

The library is created in `lib/` next to `complib.py` unless the `COMPLIB_DIR` environment variable is set. Option 6 picks a different folder. Your folder and update choices are remembered in `~/.local/share/complib/settings.json`.

## 4. Connect it to KiCad (once)

Add at least one part first so the files exist. Then:

1. **Preferences → Configure Paths**: add `COMPLIB_DIR` with the full path of the library folder.
2. **Preferences → Manage Symbol Libraries**: add `${COMPLIB_DIR}/complib.kicad_sym`, nickname `complib`.
3. **Preferences → Manage Footprint Libraries**: add `${COMPLIB_DIR}/complib.pretty`, nickname `complib`.

The nickname must be exactly `complib`, or symbols will not find their footprints.

**Close the KiCad symbol and footprint editors before adding or removing parts.** Saving from an open editor can overwrite the changes.

## Updates and new parts

- Part data is downloaded live from EasyEDA each time, so **newly listed parts do not require an update**. A part is only available if EasyEDA has CAD data for it.
- Updating the tool gets you bug fixes and keeps it working if EasyEDA changes its service. Adding parts checks at most once every 24 hours; option 7 turns this off.
- If you are offline during the check, the installed version is kept. If a new release fails a basic start-up test, the previous version is reinstalled.
- To pick up a corrected symbol or footprint for a part you already have, add it again and answer **y** when asked. This overwrites your manual edits to that part.

## Edge cases handled

| Situation | What happens |
|---|---|
| Lowercase, repeated or comma-separated numbers | Cleaned up and processed once |
| Invalid or unknown number, network failure | Reported; other parts continue |
| Part already present | Asks whether to download it again |
| Download only partly succeeds | Nothing from that part enters the library |
| No 3D model | Part is added with a warning |
| Several parts use the same footprint | Shared, and deleted only when the last user is removed |
| Same name, different symbol, footprint or model | New one gets the LCSC number as a suffix |
| Parts you drew by hand in this library | Kept; remove them by symbol name |
| Another symbol is derived from the one being removed | Removal is refused |
| Damaged library file | Left untouched, with an error |
| Mistyped selection when removing | Nothing is removed |
| Two runs at once | The second one stops |

## Backups and recovery

Before changing or deleting a file, complib copies it to `.backups/<date-time>/` inside the library folder. The last 10 changes are kept. To undo one, copy the files from that folder back over the library, then run **Check library**.

## Before you manufacture

Converted parts are not guaranteed to be correct. Check pin numbers, pad sizes, pin 1 orientation and the 3D model against the manufacturer's datasheet, especially for battery, charger and protection ICs.
