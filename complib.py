#!/usr/bin/env python3
"""complib: manage a KiCad component library built with easyeda2kicad.

Run it with no arguments and choose from the menu:

    python3 complib.py

Python 3.9+ and the standard library only. easyeda2kicad is installed into a
private virtual environment, so your system Python is never touched.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

LIB = "complib"            # KiCad library nickname and file stem
PATH_VAR = "COMPLIB_DIR"   # KiCad path variable used for 3D models
UPDATE_EVERY = 24 * 3600   # seconds between automatic update checks
PART_TIMEOUT = 180         # seconds allowed to download one part
KEEP_BACKUPS = 10
HOME = Path(os.environ.get("COMPLIB_HOME") or Path.home() / ".local/share/complib")
DEFAULT_DIR = Path(os.environ.get(PATH_VAR) or Path.home() / "Documents/Kicad/complib")


class Error(Exception):
    pass


def warn(msg):
    print(f"warning: {msg}", file=sys.stderr)


# ---------------------------------------------------------------- files

@contextmanager
def lock(path):
    """Stop two runs writing at once. The OS releases the lock if we crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as fh:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Error(f"another complib run is in progress (lock: {path})")
        yield


def atomic_write(path, data):
    """Write via a temp file so an interrupted run cannot leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode() if isinstance(data, str) else data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise Error(f"{path} is not valid UTF-8; restore it from .backups")


# ---------------------------------------------------------------- KiCad parsing

TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[()]')  # strings may contain brackets


def children(text):
    """(start, end) of every expression directly inside the outer expression."""
    depth, start, spans, closed = 0, 0, [], False
    for m in TOKEN.finditer(text):
        if m.group() == "(":
            if closed:
                raise Error("unexpected data after the end of a KiCad file")
            depth += 1
            if depth == 2:
                start = m.start()
        elif m.group() == ")":
            depth -= 1
            if depth < 0:
                raise Error("unbalanced brackets in a KiCad file")
            if depth == 1:
                spans.append((start, m.end()))
            closed = depth == 0
    if not closed:
        raise Error("a KiCad file is truncated or damaged; restore it from .backups")
    return spans


def prop(block, key):
    m = re.search(rf'\(property\s+"{re.escape(key)}"\s+"((?:\\.|[^"\\])*)"', block)
    return m.group(1) if m else ""


class Library:
    def __init__(self, root):
        self.root = root
        self.sym_file = root / f"{LIB}.kicad_sym"
        self.pretty = root / f"{LIB}.pretty"
        self.shapes = root / f"{LIB}.3dshapes"
        self.header = "(kicad_symbol_lib\n  (version 20211014)\n  (generator complib)\n"
        self.symbols = {}  # name -> text block, in file order
        if not self.sym_file.exists():
            return
        text = read(self.sym_file)
        if not text.lstrip().startswith("(kicad_symbol_lib"):
            raise Error(f"{self.sym_file} is not a KiCad symbol library")
        spans = children(text)
        header = []
        for a, b in spans:
            block = text[a:b]
            m = re.match(r'\(symbol\s+"((?:\\.|[^"\\])*)"', block)
            if m:
                self.symbols[m.group(1)] = block
            else:
                header.append("  " + block + "\n")
        self.header = "(kicad_symbol_lib\n" + "".join(header)

    def text(self):
        return self.header + "".join(f"  {b}\n" for b in self.symbols.values()) + ")\n"

    def find(self, key):
        """Match an LCSC number or an exact symbol name."""
        return [n for n, b in self.symbols.items()
                if n == key or prop(b, "LCSC Part").upper() == key.upper()]

    def footprint_of(self, name):
        ref = prop(self.symbols[name], "Footprint")
        return ref[len(LIB) + 1:] if ref.startswith(LIB + ":") else ""

    def models_of(self, footprint):
        path = self.pretty / f"{footprint}.kicad_mod"
        if not path.is_file():
            return set()
        return {Path(p).stem for p in re.findall(r'\(model\s+"([^"]+)"', read(path))
                if f"{LIB}.3dshapes" in p}


# ---------------------------------------------------------------- backups

class Backup:
    """Copies of every file about to be changed or deleted."""

    def __init__(self, root):
        self.root = root
        self.dir = root / ".backups" / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**9:09d}"

    def save(self, path):
        if path.is_file():
            dest = self.dir / path.relative_to(self.root)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)

    def prune(self):
        parent = self.dir.parent
        if parent.is_dir():
            for old in sorted(parent.iterdir())[:-KEEP_BACKUPS]:
                shutil.rmtree(old, ignore_errors=True)


# ---------------------------------------------------------------- easyeda2kicad

VENV_PY = HOME / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
STAMP = HOME / "last-update"


def run(cmd, timeout=600, **kw):
    try:
        return subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                              errors="replace", timeout=timeout, **kw)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def converter_version():
    r = run([VENV_PY, "-I", "-c",
             "from importlib.metadata import version; print(version('easyeda2kicad'))"])
    return r.stdout.strip() if r.returncode == 0 else ""


def converter_works():
    r = run([VENV_PY, "-I", "-m", "easyeda2kicad", "--help"])
    return r.returncode == 0 and all(
        f in r.stdout for f in ("--lcsc_id", "--full", "--output", "--overwrite"))


def pip(*args):
    return run([VENV_PY, "-I", "-m", "pip", "install", "--disable-pip-version-check",
                "--quiet", *args])


def ensure_converter(update="auto"):
    """Install easyeda2kicad if needed and keep it current.

    update is "auto" (at most once a day), "now" or "never".
    """
    with lock(HOME / "install.lock"):
        if run([VENV_PY, "-I", "-m", "pip", "--version"]).returncode != 0:
            print("Setting up a private Python environment (first run only)...")
            shutil.rmtree(HOME / "venv", ignore_errors=True)
            r = run([sys.executable, "-m", "venv", HOME / "venv"])
            if r.returncode != 0:
                shutil.rmtree(HOME / "venv", ignore_errors=True)
                raise Error("could not create a virtual environment. On Debian/Ubuntu:"
                            f" sudo apt install python3-venv\n{r.stderr or r.stdout}")
        old = converter_version()
        usable = bool(old) and converter_works()
        if usable:
            if update == "never":
                return
            if update == "auto" and STAMP.exists() \
                    and time.time() - STAMP.stat().st_mtime < UPDATE_EVERY:
                return
        with tempfile.TemporaryDirectory() as tmp:
            r = run([VENV_PY, "-I", "-m", "pip", "download", "--quiet", "--no-deps",
                     "--disable-pip-version-check", "-d", tmp, "easyeda2kicad"])
        if r.returncode == 0:
            r = pip("--upgrade", "easyeda2kicad")
        if r.returncode != 0:
            if usable and update != "now":
                warn(f"update check failed (offline?); using easyeda2kicad {old}")
                return
            raise Error(f"could not install easyeda2kicad:\n{r.stderr.strip()}")
        if not converter_works():
            if usable:
                pip("--force-reinstall", f"easyeda2kicad=={old}")
            if not (usable and converter_works()):
                raise Error("the newest easyeda2kicad does not run here (see its GitHub page)")
            warn(f"the newest easyeda2kicad is incompatible; kept {old}")
        STAMP.touch()
        new = converter_version()
        if new != old:
            print(f"easyeda2kicad {old or '(none)'} -> {new}")


# ---------------------------------------------------------------- add

def footprint_key(text):
    """What makes two footprints the same: geometry, not per-part metadata."""
    text = re.sub(r'\(property\s+"(LCSC Part|Manufacturer|MPN)"[^\n]*\n', "", text)
    text = re.sub(r'\(descr\s+"[^\n]*\n', "", text)
    return re.sub(r"\s+", "", text)


def free_name(name, lcsc, clashes):
    """name, or name_C123 (then _2, _3...) if something different already has it."""
    candidate, n = name, 1
    while clashes(candidate):
        candidate = f"{name}_{lcsc}" + (f"_{n}" if n > 1 else "")
        n += 1
    return candidate


def download(lib, lcsc, stage):
    """Convert one part into an empty staging folder; the real library is untouched."""
    out = stage / f"{LIB}.kicad_sym"
    # Seed with the library's format version so the new symbol matches it.
    version = re.search(r"\(version\s+(\d+)\)", lib.header)
    out.write_text("(kicad_symbol_lib\n  (version %s)\n  (generator complib)\n)"
                   % (version.group(1) if version else "20211014"), encoding="utf-8")
    r = run([VENV_PY, "-I", "-m", "easyeda2kicad", "--full", "--overwrite",
             "--lcsc_id", lcsc, "--output", out], timeout=PART_TIMEOUT, cwd=stage)
    log = (r.stdout + r.stderr).strip()
    staged = Library(stage)
    footprints = list(staged.pretty.glob("*.kicad_mod"))
    if r.returncode != 0 or len(staged.symbols) != 1 or len(footprints) != 1:
        lines = [l for l in log.splitlines() if "ERROR" in l] or log.splitlines()[-3:]
        raise Error("download failed (wrong number, no CAD data, or network):\n    "
                    + "\n    ".join(lines))
    return staged, footprints[0]


def add_part(lib, lcsc, replace):
    existing = lib.find(lcsc)
    if existing and not replace:
        print(f"{lcsc}: already present as {existing[0]}, skipped")
        return
    with tempfile.TemporaryDirectory(prefix="complib-") as tmp:
        staged, fp_file = download(lib, lcsc, Path(tmp))
        backup = Backup(lib.root)
        (name, block), = staged.symbols.items()
        footprint = read(fp_file)
        # A footprint can be shared by many parts, so it must not name just one.
        footprint = re.sub(r'[ \t]*\(property\s+"(LCSC Part|Manufacturer|MPN)"[^\n]*\n',
                           "", footprint)
        writes = {}
        old_footprints = {lib.footprint_of(n) for n in existing} - {""}
        old_models = set().union(*[lib.models_of(f) for f in old_footprints])
        kept = {lib.footprint_of(n) for n in lib.symbols if n not in existing}
        own_footprints = old_footprints - kept
        own_models = old_models - set().union(*[
            lib.models_of(p.stem) for p in lib.pretty.glob("*.kicad_mod")
            if p.stem not in own_footprints])

        # 3D models: reuse identical files, rename different ones with the same name.
        for stem in sorted({p.stem for p in staged.shapes.glob("*")}):
            files = sorted(staged.shapes.glob("*"))
            files = [f for f in files if f.stem == stem]
            target = free_name(stem, lcsc, lambda n: n not in own_models and any(
                (lib.shapes / (n + f.suffix)).is_file()
                and (lib.shapes / (n + f.suffix)).read_bytes() != f.read_bytes()
                for f in files))
            for f in files:
                writes[lib.shapes / (target + f.suffix)] = f.read_bytes()
            footprint = re.sub(
                rf'\(model\s+"[^"]*/{re.escape(stem)}(\.\w+)"',
                lambda m: f'(model "${{{PATH_VAR}}}/{LIB}.3dshapes/{target}{m.group(1)}"',
                footprint)

        # Never leave a footprint pointing at a model that was not downloaded.
        for a, b in reversed(children(footprint)):
            m = re.match(r'\(model\s+"([^"]+)"', footprint[a:b])
            if m and lib.shapes / Path(m.group(1)).name not in writes:
                step = lib.shapes / (Path(m.group(1)).stem + ".step")
                if step in writes:
                    footprint = footprint.replace(m.group(1), m.group(1).rsplit(".", 1)[0] + ".step")
                else:
                    footprint = footprint[:a] + footprint[b:]
        if not writes:
            warn(f"{lcsc}: no 3D model available")

        fp_name = free_name(fp_file.stem, lcsc, lambda n: n not in own_footprints and (
            (lib.pretty / f"{n}.kicad_mod").is_file()
            and footprint_key(read(lib.pretty / f"{n}.kicad_mod")) != footprint_key(footprint)))
        fp_path = lib.pretty / f"{fp_name}.kicad_mod"
        if replace or not fp_path.is_file():
            writes[fp_path] = footprint
        block = re.sub(r'(\(property\s+"Footprint"\s+")(?:\\.|[^"\\])*(")',
                       lambda m: f"{m.group(1)}{LIB}:{fp_name}{m.group(2)}", block, count=1)

        sym_name = free_name(name, lcsc, lambda n: n in lib.symbols and n not in existing)
        if sym_name != name:  # rename the symbol and its units (name_0_1, ...)
            block = re.sub(rf'(\(symbol\s+"){re.escape(name)}((?:_\d+_\d+)?")',
                           lambda m: m.group(1) + sym_name + m.group(2), block)

        for n in existing:
            del lib.symbols[n]
        lib.symbols[sym_name] = block

        # Files first, symbol file last: a crash leaves only unused files behind.
        backup.save(lib.sym_file)
        for path, data in writes.items():
            backup.save(path)
            atomic_write(path, data)
        atomic_write(lib.sym_file, lib.text())
        delete_unused(lib, old_footprints, old_models, backup)
        backup.prune()
        print(f"{lcsc}: added {sym_name} (footprint {fp_name})")
        print("    verify pins and pads against the datasheet before ordering boards")


# ---------------------------------------------------------------- remove

def delete_unused(lib, footprints, models, backup):
    """Delete the given footprints and models only if nothing else uses them."""
    used = {lib.footprint_of(n) for n in lib.symbols}
    for name in footprints - used:
        path = lib.pretty / f"{name}.kicad_mod"
        if path.is_file():
            backup.save(path)
            path.unlink()
    still = set().union(*[lib.models_of(p.stem) for p in lib.pretty.glob("*.kicad_mod")])
    for stem in models - still:
        for path in lib.shapes.glob("*"):
            if path.stem == stem:
                backup.save(path)
                path.unlink()


def remove_part(lib, key):
    names = lib.find(key)
    if not names:
        raise Error("not in the library")
    for other, block in lib.symbols.items():
        m = re.search(r'\(extends\s+"([^"]+)"', block)
        if m and m.group(1) in names and other not in names:
            raise Error(f"{other} is derived from {m.group(1)}; remove {other} first")
    footprints = {lib.footprint_of(n) for n in names} - {""}
    models = set().union(*[lib.models_of(f) for f in footprints])
    backup = Backup(lib.root)
    backup.save(lib.sym_file)
    for n in names:
        del lib.symbols[n]
    atomic_write(lib.sym_file, lib.text())
    delete_unused(lib, footprints, models, backup)
    backup.prune()
    print(f"{key}: removed {', '.join(names)}")


# ---------------------------------------------------------------- settings

SETTINGS = HOME / "settings.json"


def load_settings():
    settings = {"library": str(DEFAULT_DIR), "auto_update": True}
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
        if isinstance(saved.get("library"), str) and saved["library"].strip():
            settings["library"] = saved["library"]
        if isinstance(saved.get("auto_update"), bool):
            settings["auto_update"] = saved["auto_update"]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        warn(f"ignoring unreadable settings file {SETTINGS}")
    return settings


def save_settings(settings):
    atomic_write(SETTINGS, json.dumps(settings, indent=2))


# ---------------------------------------------------------------- menu

def ask(prompt):
    return input(prompt).strip()


def yes(prompt):
    return ask(f"{prompt} [y/N]: ").lower() in ("y", "yes")


def unquote(text):
    """Dragging a file into a terminal often wraps the path in quotes."""
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'" else text


def split_numbers(line):
    return [p for p in re.split(r"[,;\s]+", line) if p]


def menu_add(root, settings):
    text = unquote(ask("LCSC numbers (e.g. C2040 C25804), or path to a text file: "))
    if not text:
        return
    path = Path(text).expanduser()
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError:
            raise Error(f"{path} is not a text file")
        words = [w for line in lines for w in split_numbers(line.split("#")[0])]
    else:
        words = split_numbers(text)
    ids = []
    for word in words:
        if re.fullmatch(r"[Cc]\d{1,12}", word):
            ids.append(word.upper())
        else:
            warn(f"'{word}' is not an LCSC number (C followed by digits) or a file")
    ids = list(dict.fromkeys(ids))
    if not ids:
        return
    lib = Library(root)
    present = [i for i in ids if lib.find(i)]
    replace = bool(present) and yes(
        f"Already in the library: {', '.join(present)}. Download again"
        " (overwrites your edits to them)?")
    ensure_converter("auto" if settings["auto_update"] else "never")
    failed = []
    with lock(root / ".lock"):
        for lcsc in ids:
            try:
                add_part(Library(root), lcsc, replace)
            except (Error, OSError) as e:
                warn(f"{lcsc}: {e}")
                failed.append(lcsc)
    if failed:
        warn(f"failed: {', '.join(failed)}")


def show_parts(lib):
    """Print a numbered list and return the symbol names in the same order."""
    names = list(lib.symbols)
    if not names:
        print(f"The library at {lib.root} is empty.")
    for i, name in enumerate(names, 1):
        lcsc = prop(lib.symbols[name], "LCSC Part") or "-"
        print(f"{i:>4}. {lcsc:<12} {name:<32} {lib.footprint_of(name)}")
    return names


def select(lib, names, text):
    """Turn '1 3-5', LCSC numbers or a symbol name into symbol names."""
    exact = lib.find(text)  # first, because a name may contain spaces
    if exact:
        return exact
    chosen = []
    for piece in split_numbers(text):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", piece)
        if lib.find(piece):
            chosen += lib.find(piece)
        elif m and 1 <= int(m.group(1)) <= int(m.group(2) or m.group(1)) <= len(names):
            chosen += names[int(m.group(1)) - 1:int(m.group(2) or m.group(1))]
        else:
            raise Error(f"'{piece}' does not match any part; nothing was removed")
    return list(dict.fromkeys(chosen))


def menu_remove(root, settings):
    lib = Library(root)
    names = show_parts(lib)
    if not names:
        return
    text = ask("Remove which? (list numbers like 1 3-5, or LCSC numbers; Enter cancels): ")
    if not text:
        return
    chosen = select(lib, names, text)
    if not chosen or not yes(f"Remove {', '.join(chosen)}?"):
        print("Nothing removed.")
        return
    # Derived symbols go before the symbols they are derived from.
    chosen.sort(key=lambda n: "(extends" not in lib.symbols[n])
    with lock(root / ".lock"):
        for name in chosen:
            try:
                remove_part(Library(root), name)
            except (Error, OSError) as e:
                warn(f"{name}: {e}")


def menu_list(root, settings):
    show_parts(Library(root))


def menu_check(root, settings):
    lib = Library(root)
    problems = []
    used = {lib.footprint_of(n) for n in lib.symbols} - {""}
    have = {p.stem for p in lib.pretty.glob("*.kicad_mod")}
    problems += [f"missing footprint: {f}" for f in sorted(used - have)]
    problems += [f"unused footprint: {f}" for f in sorted(have - used)]
    for f in sorted(have):
        for p in re.findall(r'\(model\s+"([^"]+)"', read(lib.pretty / f"{f}.kicad_mod")):
            if f"{LIB}.3dshapes" in p and not (lib.shapes / Path(p).name).is_file():
                problems.append(f"missing 3D model: {Path(p).name}")
    print("\n".join(problems) or f"OK: {len(lib.symbols)} parts, nothing missing or unused")


def menu_update(root, settings):
    ensure_converter("now")
    print(f"easyeda2kicad {converter_version()} is up to date")


def menu_folder(root, settings):
    print(f"Current library folder: {root}")
    text = unquote(ask("New folder (Enter keeps the current one): "))
    if not text:
        return
    new = Path(text).expanduser().resolve()
    new.mkdir(parents=True, exist_ok=True)  # fails clearly if it is a file
    settings["library"] = str(new)
    save_settings(settings)
    print(f"Now using {new}. Existing parts were not moved;"
          f" update {PATH_VAR} in KiCad if you use this folder.")


def menu_auto_update(root, settings):
    settings["auto_update"] = not settings["auto_update"]
    save_settings(settings)
    print(f"Automatic updates are now {'on' if settings['auto_update'] else 'off'}.")


MENU = [
    ("Add parts", menu_add),
    ("Remove parts", menu_remove),
    ("List parts", menu_list),
    ("Check library", menu_check),
    ("Update easyeda2kicad now", menu_update),
    ("Change library folder", menu_folder),
    ("Turn automatic updates on/off", menu_auto_update),
]


def main():
    if len(sys.argv) > 1:
        print("complib takes no arguments; choose from the menu instead.")
    settings = load_settings()
    while True:
        root = Path(settings["library"]).expanduser().resolve()
        print(f"\nLibrary: {root}")
        print(f"Automatic updates: {'on' if settings['auto_update'] else 'off'}\n")
        for i, (label, _) in enumerate(MENU, 1):
            print(f"  {i}. {label}")
        print("  0. Quit")
        try:
            choice = ask("Choose: ")
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if choice.lower() in ("0", "q", "quit", "exit"):
            return
        if not (choice.isdigit() and 1 <= int(choice) <= len(MENU)):
            print(f"Enter a number from 0 to {len(MENU)}.")
            continue
        try:
            MENU[int(choice) - 1][1](root, settings)
        except (Error, OSError) as e:
            warn(str(e))
        except KeyboardInterrupt:
            print("\nCancelled.")
        except EOFError:
            print()
            return


if __name__ == "__main__":
    main()
