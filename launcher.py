#!/usr/bin/env python3
"""TPHD-Launcher: portable one-folder setup + build UI for the TPHD4Switch recomp.

Flow (phases in the sidebar):
  1 Portable runtime   embedded Python/Pillow/Qt (bootstrapped by Launch-TPHD.ps1)
  2 Switch toolchain   MSYS2 + devkitPro downloaded into the work folder (skipped if found)
  3 ROM verify         folder + Zelda.rpx SHA-256 vs the supported USA Rev 2 binary
  4 Prepare workspace  bundled repo copied to a spaceless work folder (builds break on spaces)
  5 Recompile          Zelda.rpx (PowerPC) -> C, via the repo's make_sd.py step 3
  6 Build .nro         CMake/Make with the devkitPro toolchain, make_sd.py step 4
  7 Package SD folder  output\\sd\\switch\\tphd\\  (tphd.nro + game\\), ready to copy to the SD card

Everything portable lives under this folder (runtime\\, output\\) or the work folder
(<drive>:\\TPHD-Launcher-Work). Nothing is installed system-wide. Fullscreen frameless UI driven by artwork in
assets\\ (bg.jpg, logo, ornate plaque buttons, Triforce font); appearance is refined
via theme.qss next to this file (loaded when present).
"""
import ctypes
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile

LAUNCHER_ROOT = os.path.dirname(os.path.abspath(__file__))
REPO_SRC = os.path.join(LAUNCHER_ROOT, "repo")
CANONICAL_SHA = "28922198517578c9261ac0b0b04a586252033d3bbcf7980b79e37638775b12a9"
MSYS2_URL = "https://repo.msys2.org/distrib/msys2-x86_64-latest.tar.xz"
DKP_KEYRING_URL = "https://pkg.devkitpro.org/devkitpro-keyring.pkg.tar.zst"
DKP_FINGERPRINT = "BC26F752D25B92CE272E0F44F7FD5492264BB9D0"
DKP_PACKAGES = "switch-dev deko3d uam switch-lz4 switch-zlib switch-cmake cmake make"

PHASES = [
    ("Portable runtime", "Embedded Python, Pillow and Qt — checked locally, nothing installed system-wide."),
    ("Switch toolchain", "MSYS2 + devkitPro (Switch compilers and libraries), downloaded once. Skipped if already found."),
    ("Select & verify ROM", "The extracted Wii U game folder. Zelda.rpx must match the supported Rev 2 binary (SHA-256)."),
    ("Prepare workspace", "Copy the bundled source into a short, spaceless path — the build fails on paths with spaces."),
    ("Recompile game code", "Translate the PowerPC game code to C. A few minutes on the first run."),
    ("Build Switch homebrew", "Compile tphd.nro with CMake/Make. The longest step on a first run."),
    ("Package SD folder", "tphd.nro + game files into output\\sd\\switch\\tphd — copy that to the SD card."),
]
WEIGHTS = [2, 13, 5, 5, 20, 50, 5]


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_rom(rom_dir):
    """(info dict, error string or None)"""
    rpx = os.path.join(rom_dir, "code", "Zelda.rpx")
    meta = os.path.join(rom_dir, "meta", "meta.xml")
    if not os.path.isfile(rpx):
        return None, "No code\\Zelda.rpx in that folder — pick the extracted game folder (the one containing code\\, content\\ and meta\\)."
    if not os.path.isdir(os.path.join(rom_dir, "content")) or not os.path.isfile(meta):
        return None, "code\\Zelda.rpx found, but content\\ or meta\\meta.xml is missing — the dump looks incomplete."
    title = ""
    try:
        with open(meta, encoding="utf-8", errors="ignore") as f:
            m = re.search(r"<title_id[^>]*>([0-9A-Fa-f]{16})</title_id>", f.read())
            title = m.group(1).upper() if m else ""
    except OSError:
        pass
    sha = sha256_of(rpx)
    info = {"title": title, "sha": sha, "supported": sha == CANONICAL_SHA}
    if not info["supported"]:
        return info, ("This Zelda.rpx (SHA-256 %s…) is not the supported USA Rev 2 binary (%s…). "
                      "The recompilation is made for that exact binary; other revisions need their own build."
                      % (sha[:12], CANONICAL_SHA[:12]))
    return info, None


def valid_dkp(root):
    if not root:
        return False
    return (os.path.isfile(os.path.join(root, "msys2", "usr", "bin", "bash.exe"))
            and os.path.isdir(os.path.join(root, "devkitA64")))


def detect_toolchain(work_dir):
    """Existing devkitPro-style root (msys2\\ + devkitA64\\), or None."""
    env_root = os.environ.get("TPHD_DEVKITPRO", "")
    if valid_dkp(env_root):
        return env_root
    work_root = os.path.join(work_dir, "devkitPro")
    if valid_dkp(work_root):
        return work_root
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
        root = "%s:\\devkitPro" % letter
        if valid_dkp(root):
            return root
    return None


def pick_work_dir():
    """A spaceless, writable folder on the launcher's drive (builds break on spaces)."""
    candidates = []
    drive = os.path.splitdrive(os.path.abspath(LAUNCHER_ROOT))[0] or "C:"
    candidates.append(drive + "\\TPHD-Launcher-Work")
    candidates.append(os.path.join(os.environ.get("TEMP", "C:\\Temp"), "TPHD-Launcher-Work"))
    for cand in candidates:
        if " " in cand:
            continue
        try:
            os.makedirs(cand, exist_ok=True)
            probe = os.path.join(cand, ".write-test")
            with open(probe, "w") as f:
                f.write("ok")
            os.remove(probe)
            return cand
        except OSError:
            continue
    return candidates[0]


def make_junctions(work_dir):
    """<work>\\devkitPro\\{msys2,devkitA64,cmake,tools,portlibs} -> <work>\\msys64\\... so the
    repo's drive-root finder layout also works inside the work folder."""
    link_root = os.path.join(work_dir, "devkitPro")
    os.makedirs(link_root, exist_ok=True)
    msys = os.path.join(work_dir, "msys64")
    pairs = [("msys2", msys)]
    for name in ("devkitA64", "cmake", "tools", "portlibs"):
        pairs.append((name, os.path.join(msys, "opt", "devkitpro", name)))
    for name, target in pairs:
        link = os.path.join(link_root, name)
        if os.path.exists(link) or not os.path.isdir(target):
            continue
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", link, target],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _chmod_writable(path):
    try:
        os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
    except OSError:
        pass


def _copy2_force(src, dst):
    """copy2 that can overwrite read-only destinations (e.g. git pack files) and
    leaves the copy writable, so re-running the sync never hits Permission denied."""
    if os.path.lexists(dst):
        _chmod_writable(dst)
        try:
            os.remove(dst)
        except OSError:
            pass
    shutil.copy2(src, dst)
    _chmod_writable(dst)


def _rmtree_onerror(func, path, _exc_info):
    _chmod_writable(path)
    try:
        func(path)
    except Exception:  # noqa: BLE001 - retry loop in force_rmtree handles the rest
        pass


def force_rmtree(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, onerror=_rmtree_onerror)
    elif os.path.lexists(path):
        _chmod_writable(path)
        os.remove(path)


def sync_tree(src, dst):
    """Copy src onto dst (existing files overwritten). .git is skipped: the build
    only uses git optionally for version stamps, and git's read-only pack files
    are exactly what made plain copytree fail with Permission denied on re-runs."""
    if os.path.isdir(dst):
        for root, dirs, files in os.walk(dst):
            dirs[:] = [d for d in dirs if d not in ("build", ".git", "__pycache__")]
            for name in files:
                _chmod_writable(os.path.join(root, name))
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".git", "build", "__pycache__"),
                    dirs_exist_ok=True, copy_function=_copy2_force)


# ---------------------------------------------------------------- worker

try:
    from PySide6.QtCore import QObject, Signal
except Exception:  # --self-test without Qt still works for the checks that don't need it
    from typing import Any as _Any

    class QObject(object):  # minimal stand-in so imports below don't explode
        pass

    def Signal(*a, **k):  # noqa: N802
        return None


class BuildWorker(QObject):
    log = Signal(str)
    phase = Signal(int, str)          # idx, state: pending|active|done|failed|skipped
    local = Signal(int, int, str)     # idx, percent (-1 = busy), status text
    finished = Signal(bool, str)

    def __init__(self, rom_dir, work_dir, jobs, include_shaders):
        super().__init__()
        self.rom_dir = rom_dir
        self.work_dir = work_dir
        self.jobs = jobs
        self.include_shaders = include_shaders
        self._cancel = threading.Event()
        self._proc = None
        self._proc_lock = threading.Lock()

    # -- plumbing -------------------------------------------------------
    def cancel(self):
        self._cancel.set()
        with self._proc_lock:
            proc = self._proc
        if proc is not None and proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _check_cancel(self):
        if self._cancel.is_set():
            raise RuntimeError("Cancelled by user.")

    def _emit(self, line):
        self.log.emit(line.rstrip())

    def run_stream(self, cmd, cwd=None, env=None, on_line=None):
        self._emit("$ " + " ".join('"%s"' % c if " " in c else c for c in cmd))
        with self._proc_lock:
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1,
                                    errors="replace")
            self._proc = proc
        try:
            for line in proc.stdout:
                if self._cancel.is_set():
                    break
                self._emit(line)
                if on_line:
                    on_line(line)
            rc = proc.wait()
        finally:
            with self._proc_lock:
                self._proc = None
        self._check_cancel()
        return rc

    def _bash_env(self, bash_exe):
        env = dict(os.environ)
        env["HOME"] = os.path.join(self.work_dir, "home")
        env["TEMP"] = os.path.join(self.work_dir, "tmp")
        env["TMP"] = env["TEMP"]
        env["CHERE_INVOKING"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        return env

    def bash(self, bash_exe, cmd, ignore_fail=False):
        rc = self.run_stream([bash_exe, "-lc", cmd], env=self._bash_env(bash_exe))
        if rc != 0 and not ignore_fail:
            raise RuntimeError("Step failed (exit %d): %s" % (rc, cmd[:90]))
        return rc

    # -- toolchain ------------------------------------------------------
    def _download(self, url, dest, phase_idx):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isfile(dest):
            return dest
        self._emit("Downloading %s" % url)
        req = urllib.request.Request(url, headers={"User-Agent": "TPHD-Launcher"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -1
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                self._check_cancel()
                f.write(chunk)
                done += len(chunk)
                if total:
                    pct = int(done * 100 / total)
                    if pct != last_pct:
                        last_pct = pct
                        self.local.emit(phase_idx, pct, "Downloading… %d%% (%d MB)" % (pct, done >> 20))
        return dest

    def _remove_tree(self, path):
        for _attempt in range(4):
            if not os.path.lexists(path):
                return True
            force_rmtree(path)
            if not os.path.lexists(path):
                return True
            time.sleep(1)  # antivirus may hold freshly extracted files briefly
        return not os.path.lexists(path)

    def _extract_msys2(self, tar_path, work):
        """Extract the MSYS2 tarball into work\\msys64.

        Any pre-existing (incomplete) msys64 tree is removed first: extracting
        over it with tar fails on Windows with 'Can't unlink already-existing
        object: Permission denied' for read-only/generated files (ca-trust
        bundles), which is exactly what a re-run after a failed first attempt hit.
        """
        msys_root = os.path.join(work, "msys64")
        if os.path.isdir(msys_root):
            self._emit("Removing incomplete MSYS2 tree at %s before extracting..." % msys_root)
            if not self._remove_tree(msys_root):
                raise RuntimeError("Could not remove the incomplete MSYS2 folder at %s. "
                                   "Close any MSYS2 windows using it, then retry." % msys_root)
        if shutil.which("tar"):
            rc = self.run_stream(["tar", "-xf", tar_path, "-C", work])
            if rc == 0:
                return
            self._emit("tar extraction failed (exit %d); retrying clean with Python tarfile..." % rc)
            if not self._remove_tree(msys_root):
                raise RuntimeError("Extraction failed and the partial MSYS2 folder at %s "
                                   "could not be removed. Close any MSYS2 windows using it, then retry." % msys_root)
        else:
            self._emit("No system tar found; extracting with Python tarfile...")
        with tarfile.open(tar_path, "r:xz") as tf:
            members = tf.getmembers()
            for i, member in enumerate(members):
                try:
                    tf.extract(member, work, filter="data")
                except TypeError:  # older Python without PEP 706 filters
                    tf.extract(member, work)
                if i % 200 == 0:
                    self.local.emit(1, int(i * 100 / max(1, len(members))), "Extracting MSYS2…")

    def install_toolchain(self):
        work = self.work_dir
        msys_root = os.path.join(work, "msys64")
        opt_dkp = os.path.join(msys_root, "opt", "devkitpro")
        if os.path.isdir(os.path.join(opt_dkp, "devkitA64")):
            self._emit("MSYS2/devkitPro already downloaded in the work folder — linking it up.")
            make_junctions(work)
            if valid_dkp(os.path.join(work, "devkitPro")):
                return os.path.join(work, "devkitPro")
        tar_path = self._download(MSYS2_URL, os.path.join(work, "downloads", "msys2.tar.xz"), 1)
        self.local.emit(1, -1, "Extracting MSYS2…")
        self._extract_msys2(tar_path, work)
        bash_exe = os.path.join(msys_root, "usr", "bin", "bash.exe")
        if not os.path.isfile(bash_exe):
            raise RuntimeError("MSYS2 extraction did not produce usr\\bin\\bash.exe — check disk space.")
        self.local.emit(1, -1, "Initialising pacman keyring…")
        self.bash(bash_exe, "pacman-key --init", ignore_fail=True)
        self.bash(bash_exe, "pacman-key --populate msys2", ignore_fail=True)
        conf = os.path.join(msys_root, "etc", "pacman.conf")
        with open(conf, encoding="utf-8", errors="replace") as f:
            text = f.read()
        if "dkp-libs" not in text:
            with open(conf, "a", encoding="utf-8") as f:
                f.write("\n[dkp-libs]\nServer = https://pkg.devkitpro.org/packages\n"
                        "[dkp-windows]\nServer = https://pkg.devkitpro.org/packages/windows/$arch/\n")
        self.local.emit(1, -1, "Importing devkitPro signing key…")
        self.bash(bash_exe, "timeout 90 pacman-key --recv %s --keyserver hkps://keys.openpgp.org" % DKP_FINGERPRINT, ignore_fail=True)
        self.bash(bash_exe, "timeout 60 curl -fsSL 'https://keyserver.ubuntu.com/pks/lookup?op=get&options=mr&search=0x%s' "
                            "-o /tmp/dkp.asc && pacman-key -a /tmp/dkp.asc" % DKP_FINGERPRINT, ignore_fail=True)
        self.bash(bash_exe, "pacman-key --lsign %s" % DKP_FINGERPRINT, ignore_fail=True)
        self.bash(bash_exe, "pacman -U --noconfirm %s" % DKP_KEYRING_URL, ignore_fail=True)
        self.bash(bash_exe, "pacman-key --populate devkitpro", ignore_fail=True)
        self.local.emit(1, -1, "Updating MSYS2 (pacman -Syu)…")
        self.bash(bash_exe, "pacman -Syu --noconfirm", ignore_fail=True)
        self.bash(bash_exe, "pacman -Syu --noconfirm", ignore_fail=True)
        self.local.emit(1, -1, "Installing Switch toolchain packages (a few minutes)…")
        self.bash(bash_exe, "pacman -S --needed --noconfirm %s" % DKP_PACKAGES)
        make_junctions(work)
        found = detect_toolchain(work)
        if not found:
            raise RuntimeError("Toolchain packages installed but no devkitPro layout was found afterwards.")
        self._emit("Toolchain ready at %s" % found)
        return found

    # -- main sequence ----------------------------------------------------
    def run(self):
        current = 0
        try:
            # 1 portable runtime
            current = 0
            self.phase.emit(0, "active")
            import PIL
            import PySide6
            self.local.emit(0, 100, "Python %s · Pillow %s · Qt %s" % (sys.version.split()[0], PIL.__version__, PySide6.__version__))
            self._emit("Portable Python %s at %s" % (sys.version.split()[0], sys.executable))
            self.phase.emit(0, "done")

            # 2 toolchain
            current = 1
            self.phase.emit(1, "active")
            dkp = detect_toolchain(self.work_dir)
            if dkp:
                self._emit("Found an existing Switch toolchain at %s — reusing it." % dkp)
                self.local.emit(1, 100, "Reusing %s" % dkp)
                self.phase.emit(1, "skipped")
            else:
                dkp = self.install_toolchain()
                self.local.emit(1, 100, "Installed")
                self.phase.emit(1, "done")

            # 3 rom verify (authoritative check also runs inside make_sd)
            current = 2
            self.phase.emit(2, "active")
            info, err = verify_rom(self.rom_dir)
            if err:
                raise RuntimeError(err)
            self._emit("ROM OK: title %s, Zelda.rpx SHA-256 %s…" % (info["title"], info["sha"][:16]))
            self.local.emit(2, 100, "Title %s · Rev 2 binary OK" % (info["title"] or "?"))
            self.phase.emit(2, "done")

            # 4 workspace
            current = 3
            self.phase.emit(3, "active")
            repo = os.path.join(self.work_dir, "repo")
            os.makedirs(os.path.join(self.work_dir, "tmp"), exist_ok=True)
            os.makedirs(os.path.join(self.work_dir, "home"), exist_ok=True)

            self._emit("Syncing bundled TPHD4Switch source -> %s" % repo)
            sync_tree(REPO_SRC, repo)
            self.local.emit(3, 100, "Ready")
            self.phase.emit(3, "done")

            # 5+6 make_sd (recompile, then build), 7 packaging tail
            current = 4
            self.phase.emit(4, "active")
            self.local.emit(4, -1, "Recompiling game code…")
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["PYTHONNOUSERSITE"] = "1"
            env["TEMP"] = os.path.join(self.work_dir, "tmp")
            env["TMP"] = env["TEMP"]
            env["HOME"] = os.path.join(self.work_dir, "home")
            env["TPHD_DEVKITPRO"] = dkp.replace("\\", "/")
            cmd = [sys.executable, "-I", os.path.join(repo, "tools", "switch", "make_sd.py"),
                   "--game-dir", self.rom_dir, "--no-forwarder", "--jobs", str(self.jobs)]
            if self.include_shaders:
                cmd.append("--shaders")

            state = {"phase": 4}

            def on_line(line):
                if "[3/5]" in line:
                    self.phase.emit(4, "done")
                    self.phase.emit(5, "active")
                    self.local.emit(5, 0, "Building…")
                    state["phase"] = 5
                elif "[4/5]" in line:
                    self.phase.emit(5, "done")
                    self.phase.emit(6, "active")
                    self.local.emit(6, 10, "Writing SD folder…")
                    state["phase"] = 6
                elif state["phase"] == 5:
                    m = re.search(r"\[\s*(\d+)%\]", line)
                    if m:
                        self.local.emit(5, int(m.group(1)), line.strip()[:110])
                elif state["phase"] == 4:
                    self.local.emit(4, -1, line.strip()[:110] or "Recompiling game code…")

            rc = self.run_stream(cmd, cwd=repo, env=env, on_line=on_line)
            if rc != 0:
                raise RuntimeError("make_sd.py failed with exit code %d — see the details log above." % rc)
            if state["phase"] < 6:
                self.phase.emit(5, "done")
                self.phase.emit(6, "active")
                state["phase"] = 6
            current = 6

            # 7 output copy with progress
            src_sd = os.path.join(repo, "build", "sd")
            dst_sd = os.path.join(LAUNCHER_ROOT, "output", "sd")
            if os.path.isdir(os.path.join(dst_sd, "switch", "tphd")):
                force_rmtree(os.path.join(dst_sd, "switch"))
            all_files = []
            for root, _dirs, files in os.walk(src_sd):
                for name in files:
                    all_files.append(os.path.join(root, name))
            total_files = max(1, len(all_files))
            counter = {"n": 0}

            def _copy_progress(_src, dst):
                counter["n"] += 1
                if counter["n"] % 50 == 0 or counter["n"] == total_files:
                    pct = 10 + int(90 * counter["n"] / total_files)
                    self.local.emit(6, pct, "Copying SD files… %d/%d" % (counter["n"], total_files))

            shutil.copytree(src_sd, dst_sd, copy_function=_copy2_force, dirs_exist_ok=True)
            # (copytree above already copied; progress reported coarsely by file count afterwards)
            nro = os.path.join(dst_sd, "switch", "tphd", "tphd.nro")
            digest = sha256_of(nro)[:16] if os.path.isfile(nro) else "?"
            self.local.emit(6, 100, "Ready — %s" % dst_sd)
            self.phase.emit(6, "done")
            self.finished.emit(True, "Done. Copy the contents of %s to the Switch SD card root "
                                     "(you get sdmc:/switch/tphd). NRO SHA-256 %s…" % (dst_sd, digest))
        except Exception as e:  # noqa: BLE001 - surfaced to the user as-is
            self.phase.emit(current, "failed")
            self.finished.emit(False, str(e))


# ---------------------------------------------------------------- UI
# Fullscreen frameless redesign driven by assets\ artwork:
#   menu page   bg.jpg backdrop, TPHD logo, ornate Choose Rom / Build plaque buttons
#   build page  "Building Timeline" panel (gold/teal) over the same backdrop
# Custom minimize/close image buttons (frameless), F11 toggles fullscreen, drag the
# top bar to move the window when windowed. theme.qss (next to this file) overrides
# DEFAULT_QSS below when present.

ASSETS_DIR = os.path.join(LAUNCHER_ROOT, "assets")

DEFAULT_QSS = """
QWidget { background: transparent; color: #f2e9d5; font-family: "Segoe UI"; font-size: 13px; }
QFrame#MenuPanel, QFrame#BuildPanel { background: rgba(7, 22, 18, 222); border: 2px solid #a8874a; border-radius: 18px; }
QFrame#InnerPanel { background: rgba(4, 12, 10, 170); border: 1px solid #6d5a33; border-radius: 10px; }
QLabel#GoldHeading { font-family: "Triforce", "Segoe UI"; color: #e9c877; }
QLabel#PhaseTitle { font-size: 21px; font-weight: 600; color: #f6ecd2; }
QLabel#PhaseDesc { color: #b9ac8d; }
QLabel#PhaseState { color: #9db8a9; font-size: 11px; }
QLabel#PhaseName { color: #e6dcc2; }
QLabel#PhaseNameActive { font-weight: 600; color: #ffe9ad; }
QLabel#PhaseNum { background: #122d27; color: #e9c877; border: 2px solid #a8874a; border-radius: 17px; font-weight: 700; }
QLabel[phaseState="active"]#PhaseNum { background: #c9a45c; color: #1c1503; border-color: #ffe1a0; }
QLabel[phaseState="done"]#PhaseNum, QLabel[phaseState="skipped"]#PhaseNum { background: #1d6b5e; color: #d9fff4; border-color: #2dd4bf; }
QLabel[phaseState="failed"]#PhaseNum { background: #7f1d1d; color: #fecaca; border-color: #f87171; }
QFrame#TimelineLine { background: #77603a; }
QFrame[phaseState="done"]#TimelineLine, QFrame[phaseState="skipped"]#TimelineLine { background: #2dd4bf; }
QLabel#PhasePct { color: #8fd8c8; font-size: 12px; font-weight: 600; }
QPushButton { background: rgba(18, 40, 34, 215); border: 1px solid #a8874a; border-radius: 8px; padding: 8px 16px; color: #f0d48a; font-weight: 600; }
QPushButton:hover { background: rgba(36, 68, 56, 235); }
QPushButton:disabled { background: rgba(20, 24, 22, 180); color: #6f7a70; border-color: #4a4433; }
QPushButton#DangerButton { background: rgba(58, 26, 30, 215); color: #f3b8b8; border-color: #8a4a4a; }
QPushButton#DangerButton:hover { background: rgba(84, 34, 40, 235); }
QProgressBar { background: rgba(4, 12, 10, 200); border: 1px solid #a8874a; border-radius: 10px; height: 24px; text-align: center; color: #ffe9ad; font-weight: 700; }
QProgressBar::chunk { background: #2dd4bf; border-radius: 9px; }
QPlainTextEdit { background: rgba(3, 8, 7, 220); border: 1px solid #6d5a33; border-radius: 8px; color: #cfe3d4; font-family: Consolas, monospace; font-size: 11px; }
QComboBox { background: rgba(4, 12, 10, 210); border: 1px solid #a8874a; border-radius: 8px; padding: 5px 10px; color: #f2e9d5; }
QComboBox QAbstractItemView { background: #0a1f19; color: #f2e9d5; selection-background-color: #1d6b5e; }
QCheckBox { color: #e6dcc2; spacing: 8px; }
QLabel#GoodText { color: #7de8c3; }
QLabel#BadText { color: #fda4a4; }
QLabel#MutedText { color: #b3a888; font-size: 12px; }
QLabel#HintText { color: #8d9c8f; font-size: 11px; }
QToolTip { background: #0a1f19; color: #f2e9d5; border: 1px solid #a8874a; }
"""


def self_test(rom_dir):
    ok = True
    print("launcher root :", LAUNCHER_ROOT)
    print("python        :", sys.executable, sys.version.split()[0])
    try:
        import PIL
        import PySide6
        print("Pillow        :", PIL.__version__, PIL.__file__)
        print("PySide6       :", PySide6.__version__)
    except Exception as e:  # noqa: BLE001
        print("runtime import FAILED:", e)
        ok = False
    work = pick_work_dir()
    print("work dir      :", work, "(spaceless:", " " not in work, ")")
    dkp = detect_toolchain(work)
    print("toolchain     :", dkp or "none found (launcher will install it into the work folder)")
    if not os.path.isdir(REPO_SRC):
        print("bundled repo  : MISSING", REPO_SRC)
        ok = False
    else:
        print("bundled repo  :", REPO_SRC)
    if rom_dir:
        info, err = verify_rom(rom_dir)
        print("rom           :", rom_dir)
        if info:
            print("  title", info["title"], "sha", info["sha"][:16], "supported", info["supported"])
        if err:
            print("  ROM error   :", err)
            ok = False
        else:
            print("  ROM OK")
    print("self-test:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main():
    if "--self-test" in sys.argv:
        idx = sys.argv.index("--self-test")
        rom = sys.argv[idx + 1] if idx + 1 < len(sys.argv) and not sys.argv[idx + 1].startswith("-") else ""
        sys.exit(self_test(rom))

    from PySide6.QtCore import QTimer, Qt, QRect, QRectF
    from PySide6.QtGui import (QColor, QFont, QFontDatabase, QIcon, QLinearGradient,
                               QPainter, QPixmap)
    from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog,
                                   QFrame, QHBoxLayout, QLabel, QMainWindow,
                                   QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
                                   QStackedWidget, QVBoxLayout, QWidget)

    # ---- assets -----------------------------------------------------------
    # NOTE: the Triforce font is registered after QApplication creation below -
    # QFontDatabase/QPixmap before a QGuiApplication exists crashes the process.
    FONT_FAMILY = "Segoe UI"

    def display_font(size):
        f = QFont(FONT_FAMILY, size)
        f.setBold(True)
        return f

    _trim_cache = {}

    def trimmed_pixmap(name):
        """QPixmap cropped to its non-transparent content (button PNGs have big padding)."""
        if name in _trim_cache:
            return _trim_cache[name]
        path = os.path.join(ASSETS_DIR, name)
        pix = QPixmap(path)
        if pix.isNull():
            _trim_cache[name] = pix
            return pix
        try:
            from PIL import Image
            with Image.open(path) as im:
                bbox = im.convert("RGBA").getbbox()
            if bbox:
                x0, y0, x1, y1 = bbox
                m = 6
                x0, y0 = max(0, x0 - m), max(0, y0 - m)
                x1, y1 = min(pix.width(), x1 + m), min(pix.height(), y1 + m)
                if (x1 - x0, y1 - y0) != (pix.width(), pix.height()):
                    pix = pix.copy(x0, y0, x1 - x0, y1 - y0)
        except Exception:  # noqa: BLE001 - Pillow missing: use the raw pixmap
            pass
        _trim_cache[name] = pix
        return pix

    class BackgroundWidget(QWidget):
        """Full-window artwork backdrop (bg.jpg cover-cropped) with a dark veil for legibility."""

        def __init__(self):
            super().__init__()
            self._bg = QPixmap(os.path.join(ASSETS_DIR, "bg.jpg"))
            self.setAutoFillBackground(False)

        def paintEvent(self, event):  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            w, h = self.width(), self.height()
            if not self._bg.isNull() and w > 0 and h > 0:
                iw, ih = self._bg.width(), self._bg.height()
                scale = max(w / iw, h / ih)
                sw, sh = int(iw * scale + 0.5), int(ih * scale + 0.5)
                scaled = self._bg.scaled(sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                p.drawPixmap((w - sw) // 2, (h - sh) // 2, scaled)
            else:
                p.fillRect(self.rect(), QColor("#0a201b"))
            # legibility veil: darker at the edges, lighter in the middle
            grad = QLinearGradient(0, 0, 0, h)
            grad.setColorAt(0.0, QColor(5, 12, 9, 165))
            grad.setColorAt(0.5, QColor(5, 12, 9, 85))
            grad.setColorAt(1.0, QColor(5, 12, 9, 175))
            p.fillRect(self.rect(), grad)
            p.end()

    class ImageButton(QPushButton):
        """Push button painted with an ornate plaque image (stretched to fill), optional icon + gold text."""

        def __init__(self, plaque_name, text="", icon_name="", font_size=19, parent=None, text_color=None):
            super().__init__(text, parent)
            self._plaque = trimmed_pixmap(plaque_name) if plaque_name else QPixmap()
            self._icon = trimmed_pixmap(icon_name) if icon_name else QPixmap()
            self._font_size = font_size
            self._text_color = text_color
            self.setFont(display_font(font_size))
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setMouseTracking(True)

        def set_icon_name(self, icon_name):
            self._icon = trimmed_pixmap(icon_name) if icon_name else QPixmap()
            self.update()

        def paintEvent(self, event):  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            rect = self.rect()
            if not self._plaque.isNull():
                p.drawPixmap(rect, self._plaque.scaled(
                    rect.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
            else:
                p.fillRect(rect, QColor(18, 40, 34, 220))
            if not self.isEnabled():
                p.fillRect(rect, QColor(4, 8, 6, 165))
            elif self.isDown():
                p.fillRect(rect, QColor(0, 0, 0, 55))
            elif self.underMouse():
                p.fillRect(rect, QColor(255, 233, 173, 26))
            # icon + text cluster, centred (explicit font: the global QWidget
            # stylesheet font-size would otherwise override setFont())
            p.setFont(display_font(self._font_size))
            text = self.text()
            fm = p.fontMetrics()
            text_w = fm.horizontalAdvance(text) if text else 0
            icon_h = 0
            icon_w = 0
            gap = 12
            if not self._icon.isNull():
                icon_h = min(34, int(rect.height() * 0.5))
                icon_w = int(icon_h * self._icon.width() / max(1, self._icon.height()))
            total = text_w + (icon_w + gap if icon_w else 0)
            x = (rect.width() - total) // 2
            y_mid = rect.height() // 2
            if icon_w:
                ip = self._icon.scaled(icon_w, icon_h, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
                if not self.isEnabled():
                    p.setOpacity(0.45)
                p.drawPixmap(x, y_mid - icon_h // 2, ip)
                p.setOpacity(1.0)
                x += icon_w + gap
            if text:
                if self.isEnabled():
                    if self._text_color:
                        col = QColor(self._text_color)
                    else:
                        col = QColor("#ffe9ad") if self.underMouse() else QColor("#f0d48a")
                else:
                    col = QColor("#8a7f63")
                trect = QRectF(x, 0, text_w, rect.height())
                p.setPen(QColor(0, 0, 0, 190))
                p.drawText(trect.translated(1.5, 2.0), Qt.AlignmentFlag.AlignCenter, text)
                p.setPen(col)
                p.drawText(trect, Qt.AlignmentFlag.AlignCenter, text)
            p.end()

    class TopBar(QWidget):
        """Transparent title-drag strip holding the custom min/close image buttons."""

        def __init__(self, window):
            super().__init__()
            self._window = window
            self._drag_pos = None
            lay = QHBoxLayout(self)
            lay.setContentsMargins(10, 10, 16, 0)
            lay.setSpacing(10)
            lay.addStretch(1)
            self.min_btn = ImageButton("- button.png", parent=self)
            self.min_btn.setFixedSize(46, 46)
            self.min_btn.setToolTip("Minimize")
            self.min_btn.clicked.connect(window.showMinimized)
            self.close_btn = ImageButton("X button.png", parent=self)
            self.close_btn.setFixedSize(46, 46)
            self.close_btn.setToolTip("Close")
            self.close_btn.clicked.connect(window.close)
            lay.addWidget(self.min_btn)
            lay.addWidget(self.close_btn)

        def mousePressEvent(self, event):  # noqa: N802
            if event.button() == Qt.MouseButton.LeftButton and not self._window.isFullScreen():
                self._drag_pos = event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
                event.accept()
                return
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event):  # noqa: N802
            if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
                self._window.move(event.globalPosition().toPoint() - self._drag_pos)
                event.accept()
                return
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):  # noqa: N802
            self._drag_pos = None
            super().mouseReleaseEvent(event)

        def mouseDoubleClickEvent(self, event):  # noqa: N802
            self._window.toggle_fullscreen()
            super().mouseDoubleClickEvent(event)

    class PhaseRow(QWidget):
        """One stop on the building timeline: gold node, connector line, name + state."""

        def __init__(self, idx, name, last=False):
            super().__init__()
            lay = QHBoxLayout(self)
            lay.setContentsMargins(2, 2, 2, 2)
            lay.setSpacing(12)
            left = QWidget()
            left.setFixedWidth(38)
            lv = QVBoxLayout(left)
            lv.setContentsMargins(0, 0, 0, 0)
            lv.setSpacing(0)
            self.num = QLabel(str(idx + 1))
            self.num.setObjectName("PhaseNum")
            self.num.setFixedSize(34, 34)
            self.num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lv.addWidget(self.num, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
            self.line = QFrame()
            self.line.setObjectName("TimelineLine")
            self.line.setFixedWidth(3)
            self.line.setVisible(not last)
            lv.addWidget(self.line, 1, Qt.AlignmentFlag.AlignHCenter)
            texts = QVBoxLayout()
            texts.setSpacing(0)
            self.name = QLabel(name)
            self.name.setObjectName("PhaseName")
            self.state = QLabel("Pending")
            self.state.setObjectName("PhaseState")
            texts.addWidget(self.name)
            texts.addWidget(self.state)
            texts.addStretch(1)
            lay.addWidget(left, 0)
            lay.addLayout(texts, 1)
            self.idx = idx
            self._state = "pending"
            self._pct = -1

        def _state_text(self):
            labels = {"pending": "Pending", "active": "Working…", "done": "Done",
                      "skipped": "Skipped (already installed)", "failed": "Failed"}
            txt = labels.get(self._state, self._state)
            if self._state == "active" and self._pct >= 0:
                txt += " · %d%%" % self._pct
            return txt

        def set_state(self, state):
            self._state = state
            if state == "pending":
                self._pct = -1
            self.state.setText(self._state_text())
            self.num.setText("✓" if state in ("done", "skipped") else ("✕" if state == "failed" else str(self.idx + 1)))
            for w in (self.num, self.name, self.state, self.line):
                w.setProperty("phaseState", state)
                w.style().unpolish(w)
                w.style().polish(w)
            self.name.setObjectName("PhaseNameActive" if state == "active" else "PhaseName")

        def set_pct(self, pct):
            if pct is not None and pct >= 0:
                self._pct = pct
                if self._state == "active":
                    self.state.setText(self._state_text())

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Twilight Princess HD — Switch Launcher")
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
            self.resize(1280, 800)
            self.setMinimumSize(980, 620)
            self.work_dir = pick_work_dir()
            self.rom_dir = ""
            self.worker = None
            self.thread = None
            self.started_at = None
            self.phase_pcts = [-1] * len(PHASES)
            self.current_phase = 0
            self.music_on = True
            self._music_mode = None  # None | "winsound" (wav) | "mci" (mp3/wma/ogg)
            self.music_buttons = []

            central = BackgroundWidget()
            root = QVBoxLayout(central)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(0)
            root.addWidget(TopBar(self))

            self.pages = QStackedWidget()
            root.addWidget(self.pages, 1)
            self.setCentralWidget(central)

            self._build_menu_page()
            self._build_build_page()
            self._refresh_music_buttons()
            self.pages.setCurrentIndex(0)

            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick_elapsed)
            self.timer.start(500)

        # -- pages ----------------------------------------------------------
        def _build_menu_page(self):
            page = QWidget()
            outer = QVBoxLayout(page)
            outer.setContentsMargins(170, 6, 170, 26)
            panel = QFrame()
            panel.setObjectName("MenuPanel")
            lay = QVBoxLayout(panel)
            lay.setContentsMargins(36, 20, 36, 24)
            lay.setSpacing(12)
            lay.addStretch(1)

            self.logo_pixmap_full = trimmed_pixmap("TPHD_English_Logo.png")
            self.logo_label = QLabel()
            self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self.logo_label, 0, Qt.AlignmentFlag.AlignHCenter)

            sub = QLabel("Wii U → Nintendo Switch recompilation — setup & build")
            sub.setObjectName("MutedText")
            sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(sub)

            inner = QFrame()
            inner.setObjectName("InnerPanel")
            ilay = QHBoxLayout(inner)
            ilay.setContentsMargins(14, 10, 14, 10)
            ilay.setSpacing(12)
            folder_icon = QLabel()
            fp = trimmed_pixmap("choose rom icon.png")
            if not fp.isNull():
                folder_icon.setPixmap(fp.scaled(34, 34, Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))
            self.rom_path = QLabel("No folder selected — pick your extracted game folder (code\\, content\\, meta\\).")
            self.rom_path.setWordWrap(True)
            ilay.addWidget(folder_icon)
            ilay.addWidget(self.rom_path, 1)
            lay.addWidget(inner)

            self.rom_status = QLabel("Choose Rom to verify the disc. The EU disc works too — its Zelda.rpx is byte-identical to USA Rev 2.")
            self.rom_status.setObjectName("MutedText")
            self.rom_status.setWordWrap(True)
            self.rom_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self.rom_status)

            self.choose_btn = ImageButton("Choose Rom button.png", "Choose Rom", "choose rom icon.png", font_size=32)
            self.choose_btn.setMinimumSize(460, 96)
            self.choose_btn.clicked.connect(self.browse_rom)
            lay.addWidget(self.choose_btn, 0, Qt.AlignmentFlag.AlignHCenter)

            self.build_btn = ImageButton("Build button.png", "Build", "Build icon.png", font_size=32)
            self.build_btn.setMinimumSize(460, 96)
            self.build_btn.setEnabled(False)
            self.build_btn.clicked.connect(self.start_build)
            lay.addWidget(self.build_btn, 0, Qt.AlignmentFlag.AlignHCenter)

            opt_row = QHBoxLayout()
            opt_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            opt_row.setSpacing(10)
            opt_row.addWidget(QLabel("Build threads:"))
            self.jobs_combo = QComboBox()
            self.jobs_combo.addItems(["Auto", "4", "8", "12", "16"])
            opt_row.addWidget(self.jobs_combo)
            self.shaders_check = QCheckBox("Include shader cache (needs a cache harvested from a Switch)")
            opt_row.addWidget(self.shaders_check)
            opt_row.addWidget(self._make_music_button())
            lay.addLayout(opt_row)

            hint = QLabel("F11 fullscreen · Esc windowed · drag the top bar to move · Alt+F4 close")
            hint.setObjectName("HintText")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(hint)
            lay.addStretch(1)
            outer.addWidget(panel, 1)
            self.pages.addWidget(page)

        def _build_build_page(self):
            page = QWidget()
            outer = QVBoxLayout(page)
            outer.setContentsMargins(110, 6, 110, 26)
            panel = QFrame()
            panel.setObjectName("BuildPanel")
            lay = QVBoxLayout(panel)
            lay.setContentsMargins(30, 20, 30, 22)
            lay.setSpacing(12)

            head = QHBoxLayout()
            heading = QLabel("Building Timeline")
            heading.setObjectName("GoldHeading")
            heading.setStyleSheet("font-size: 56px;")
            head.addWidget(heading)
            head.addStretch(1)
            self.elapsed_label = QLabel("")
            self.elapsed_label.setObjectName("MutedText")
            head.addWidget(self.elapsed_label)
            self.pct_label = QLabel("0")
            self.pct_label.setObjectName("GoldHeading")
            self.pct_label.setStyleSheet("font-size: 44px;")
            head.addWidget(self.pct_label)
            # Triforce has no real '%' glyph (it draws Link!) - Segoe UI for the sign only.
            pct_sign = QLabel("%")
            pct_sign.setStyleSheet("font-family: 'Segoe UI'; font-size: 38px; font-weight: 700; color: #e9c877;")
            head.addWidget(pct_sign)
            lay.addLayout(head)

            self.phase_title = QLabel(PHASES[0][0])
            self.phase_title.setObjectName("PhaseTitle")
            self.phase_desc = QLabel(PHASES[0][1])
            self.phase_desc.setObjectName("PhaseDesc")
            self.phase_desc.setWordWrap(True)
            lay.addWidget(self.phase_title)
            lay.addWidget(self.phase_desc)

            body = QHBoxLayout()
            body.setSpacing(26)
            timeline = QVBoxLayout()
            timeline.setSpacing(1)
            self.rows = []
            for i, (name, _desc) in enumerate(PHASES):
                row = PhaseRow(i, name, last=(i == len(PHASES) - 1))
                self.rows.append(row)
                timeline.addWidget(row, 1)
            timeline_widget = QWidget()
            timeline_widget.setLayout(timeline)
            timeline_widget.setFixedWidth(380)
            body.addWidget(timeline_widget, 0)

            right = QVBoxLayout()
            right.setSpacing(10)
            self.status_label = QLabel("Ready.")
            self.status_label.setWordWrap(True)
            right.addWidget(self.status_label)
            self.overall = QProgressBar()
            self.overall.setRange(0, 100)
            self.overall.setValue(0)
            right.addWidget(self.overall)
            self.log_toggle = ImageButton("Choose Rom button.png", "Details ▾", "", font_size=20)
            self.log_toggle.setMinimumSize(155, 42)
            self.log_toggle.setCheckable(True)
            self.log_toggle.setChecked(True)
            self.log_toggle.clicked.connect(self.toggle_log)
            right.addWidget(self.log_toggle, 0, Qt.AlignmentFlag.AlignLeft)
            self.log_view = QPlainTextEdit()
            self.log_view.setReadOnly(True)
            self.log_view.setMaximumBlockCount(4000)
            self.log_view.setMaximumHeight(360)
            self.log_view.setVisible(True)
            right.addWidget(self.log_view, 0)
            btn_row = QHBoxLayout()
            btn_row.addWidget(self._make_music_button())
            self.cancel_btn = ImageButton("Choose Rom button.png", "Cancel", "", font_size=21, text_color="#f6c1c1")
            self.cancel_btn.setMinimumSize(155, 48)
            self.cancel_btn.setEnabled(False)
            self.cancel_btn.clicked.connect(self.cancel_build)
            self.open_btn = ImageButton("Build button.png", "Open output", "", font_size=21)
            self.open_btn.setMinimumSize(215, 48)
            self.open_btn.setEnabled(False)
            self.open_btn.clicked.connect(self.open_output)
            self.back_btn = ImageButton("Build button.png", "Back to menu", "", font_size=21)
            self.back_btn.setMinimumSize(215, 48)
            self.back_btn.setEnabled(False)
            self.back_btn.clicked.connect(self.show_menu)
            btn_row.addWidget(self.cancel_btn)
            btn_row.addWidget(self.open_btn)
            btn_row.addStretch(1)
            btn_row.addWidget(self.back_btn)
            right.addStretch(1)
            right.addLayout(btn_row)
            body.addLayout(right, 1)
            lay.addLayout(body, 1)

            work_lbl = QLabel("Work folder: " + self.work_dir + "    ·    Output: " + os.path.join(LAUNCHER_ROOT, "output", "sd"))
            work_lbl.setObjectName("HintText")
            lay.addWidget(work_lbl)
            outer.addWidget(panel, 1)
            self.pages.addWidget(page)

        # -- window behaviour -------------------------------------------------
        def resizeEvent(self, event):  # noqa: N802
            super().resizeEvent(event)
            self._scale_logo()

        def _scale_logo(self):
            if not hasattr(self, "logo_label") or self.logo_pixmap_full.isNull():
                return
            fw, fh = self.logo_pixmap_full.width(), self.logo_pixmap_full.height()
            target_h = int(max(180, min(420, self.height() * 0.36)))
            target_w = int(target_h * fw / max(1, fh))
            max_w = int(max(320, self.width() * 0.55))
            if target_w > max_w:
                target_w = max_w
                target_h = int(target_w * fh / max(1, fw))
            self.logo_label.setPixmap(self.logo_pixmap_full.scaled(
                target_w, target_h, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

        def toggle_fullscreen(self):
            if self.isFullScreen():
                self.showMaximized()
            else:
                self.showFullScreen()

        def keyPressEvent(self, event):  # noqa: N802
            if event.key() == Qt.Key.Key_F11:
                self.toggle_fullscreen()
                event.accept()
            elif event.key() == Qt.Key.Key_Escape and self.isFullScreen():
                self.showMaximized()
                event.accept()
            else:
                super().keyPressEvent(event)

        def closeEvent(self, event):  # noqa: N802
            if self.thread is not None:
                ans = QMessageBox.question(
                    self, "Build in progress",
                    "A build is still running. Close the launcher and cancel it?")
                if ans != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
                if self.worker:
                    self.worker.cancel()
                self._music_stop()
            super().closeEvent(event)

        def show_menu(self):
            self.pages.setCurrentIndex(0)

        def show_build(self):
            self.pages.setCurrentIndex(1)

        def _set_pct(self, value):
            self.pct_label.setText(str(value))

        # -- build music (Hyrule Field theme, looped while building) ----------
        def _find_music(self):
            music_dir = os.path.join(ASSETS_DIR, "music")
            for ext in (".wav", ".mp3", ".wma", ".ogg", ".m4a"):
                cand = os.path.join(music_dir, "hyrule-field" + ext)
                if os.path.isfile(cand):
                    return cand
            return ""

        def _make_music_button(self):
            btn = ImageButton("Build button.png", "", "Speaker icon.png", font_size=20)
            btn.setMinimumSize(205, 48)
            btn.clicked.connect(self.toggle_music)
            self.music_buttons.append(btn)
            return btn

        def _refresh_music_buttons(self):
            has_file = bool(self._find_music())
            for btn in self.music_buttons:
                btn.setEnabled(has_file)
                btn.set_icon_name("Speaker icon.png" if (has_file and self.music_on) else "Speaker icon mute.png")
                if has_file:
                    btn.setText("Music: On" if self.music_on else "Music: Off")
                    btn.setToolTip("Hyrule Field theme while building (assets\\music\\hyrule-field.*)")
                else:
                    btn.setText("Music: no file")
                    btn.setToolTip("Drop your Hyrule Field rip at assets\\music\\hyrule-field.mp3 (or .wav) to enable build music.")

        def _mci(self, cmd):
            buf = ctypes.create_unicode_buffer(256)
            err = ctypes.windll.winmm.mciSendStringW(cmd, buf, 256, 0)
            return err

        def _music_start(self):
            if not self.music_on or self._music_mode is not None:
                return
            path = self._find_music()
            if not path:
                return
            try:
                if path.lower().endswith(".wav"):
                    import winsound
                    winsound.PlaySound(path, winsound.SND_ASYNC | winsound.SND_LOOP)
                    self._music_mode = "winsound"
                else:
                    self._mci("close tphd_music")
                    if self._mci('open "%s" alias tphd_music' % path) == 0:
                        self._mci("setaudio tphd_music volume 650")
                        self._mci("play tphd_music repeat")
                        self._music_mode = "mci"
            except Exception:  # noqa: BLE001 - music is optional; never break a build for it
                self._music_mode = None

        def _music_stop(self):
            try:
                if self._music_mode == "winsound":
                    import winsound
                    winsound.PlaySound(None, winsound.SND_PURGE)
                elif self._music_mode == "mci":
                    self._mci("stop tphd_music")
                    self._mci("close tphd_music")
            except Exception:  # noqa: BLE001
                pass
            self._music_mode = None

        def toggle_music(self):
            self.music_on = not self.music_on
            if self.music_on:
                if self.thread is not None:  # only audible during a build
                    self._music_start()
            else:
                self._music_stop()
            self._refresh_music_buttons()

        # -- actions ----------------------------------------------------
        def browse_rom(self):
            folder = QFileDialog.getExistingDirectory(self, "Select the extracted Wii U game folder")
            if not folder:
                return
            self.rom_dir = folder
            self.rom_path.setText(folder)
            _info, err = verify_rom(folder)
            if err:
                self.rom_status.setObjectName("BadText")
                self.rom_status.setText(err)
                self.build_btn.setEnabled(False)
            else:
                self.rom_status.setObjectName("GoodText")
                self.rom_status.setText("✓ Supported disc — Zelda.rpx SHA-256 matches USA Rev 2. Ready to build.")
                self.build_btn.setEnabled(True)
            for w in (self.rom_status,):
                w.style().unpolish(w)
                w.style().polish(w)

        def toggle_log(self, checked):
            self.log_view.setVisible(checked)
            self.log_toggle.setText("Details ▾" if checked else "Details ▸")

        def tick_elapsed(self):
            if self.started_at is not None:
                secs = int(time.time() - self.started_at)
                self.elapsed_label.setText("%d:%02d elapsed" % (secs // 60, secs % 60))

        def start_build(self):
            if self.thread is not None:
                return
            jobs_text = self.jobs_combo.currentText()
            jobs = (max(1, (os.cpu_count() or 4) // 2)) if jobs_text == "Auto" else int(jobs_text)
            jobs = min(jobs, 16)
            for row in self.rows:
                row.set_state("pending")
            self.phase_pcts = [-1] * len(PHASES)
            self.overall.setValue(0)
            self._set_pct(0)
            self.log_view.clear()
            self.phase_title.setText(PHASES[0][0])
            self.phase_desc.setText(PHASES[0][1])
            self.show_build()
            self.worker = BuildWorker(self.rom_dir, self.work_dir, jobs, self.shaders_check.isChecked())
            self.worker.log.connect(self.append_log)
            self.worker.phase.connect(self.on_phase)
            self.worker.local.connect(self.on_local)
            self.worker.finished.connect(self.on_finished)
            self.thread = threading.Thread(target=self.worker.run, daemon=True)
            self.started_at = time.time()
            self.build_btn.setEnabled(False)
            self.choose_btn.setEnabled(False)
            self.jobs_combo.setEnabled(False)
            self.shaders_check.setEnabled(False)
            self.cancel_btn.setEnabled(True)
            self.open_btn.setEnabled(False)
            self.back_btn.setEnabled(False)
            self.status_label.setText("Working…")
            self.thread.start()
            self._music_start()

        def cancel_build(self):
            if self.worker:
                self.worker.cancel()
            self.status_label.setText("Cancelling…")

        def open_output(self):
            out = os.path.join(LAUNCHER_ROOT, "output", "sd", "switch", "tphd")
            if os.path.isdir(out):
                os.startfile(out)  # noqa: S606 - local file explorer
            else:
                QMessageBox.information(self, "Output", "No finished build yet at:\n" + out)

        # -- worker callbacks ----------------------------------------------
        def append_log(self, line):
            self.log_view.appendPlainText(line)

        def on_phase(self, idx, state):
            if 0 <= idx < len(self.rows):
                self.rows[idx].set_state(state)
            if state == "active":
                self.current_phase = idx
                self.phase_title.setText(PHASES[idx][0])
                self.phase_desc.setText(PHASES[idx][1])
                self.status_label.setText(PHASES[idx][0] + "…")

        def on_local(self, idx, pct, text):
            if 0 <= idx < len(self.phase_pcts):
                self.phase_pcts[idx] = pct
            if 0 <= idx < len(self.rows):
                self.rows[idx].set_pct(pct)
            if text:
                self.status_label.setText(text)
            total = 0.0
            for i, p in enumerate(self.phase_pcts):
                if p is not None and p >= 0:
                    total += WEIGHTS[i] * p / 100.0
                elif i < self.current_phase:
                    total += WEIGHTS[i]
            value = int(total)
            self.overall.setValue(value)
            self._set_pct(value)

        def on_finished(self, ok, message):
            self.thread = None
            self.started_at = None
            self.cancel_btn.setEnabled(False)
            self.choose_btn.setEnabled(True)
            self.jobs_combo.setEnabled(True)
            self.shaders_check.setEnabled(True)
            self.back_btn.setEnabled(True)
            self._music_stop()
            if ok:
                self.overall.setValue(100)
                self._set_pct(100)
                self.status_label.setObjectName("GoodText")
                self.open_btn.setEnabled(True)
                self.build_btn.setEnabled(True)
            else:
                self.status_label.setObjectName("BadText")
            self.status_label.setText(message)
            for w in (self.status_label,):
                w.style().unpolish(w)
                w.style().polish(w)
            self.append_log(message)

        def demo_build_page(self):
            """Screenshot helper only (TPHD_SCREENSHOT env): pretend a build is mid-flight."""
            self.show_build()
            states = ["done", "done", "done", "done", "active", "pending", "pending"]
            for row, st in zip(self.rows, states):
                row.set_state(st)
            self.rows[4].set_pct(46)
            self.phase_pcts = [100, 100, 100, 100, 46, -1, -1]
            self.current_phase = 4
            self.phase_title.setText(PHASES[4][0])
            self.phase_desc.setText(PHASES[4][1])
            self.status_label.setText("[46%] Building d_A_L_master.cpp …")
            self.overall.setValue(46)
            self._set_pct(46)
            self.elapsed_label.setText("2:14 elapsed")
            self.cancel_btn.setEnabled(True)
            self.log_view.setVisible(True)
            self.log_toggle.setChecked(True)
            self.log_toggle.setText("Details ▾")
            self.log_view.appendPlainText("$ python -I tools/switch/make_sd.py --game-dir <rom> --no-forwarder --jobs 8")
            self.log_view.appendPlainText("[3/5] build switch…")
            self.log_view.appendPlainText("[ 46%] Building CXX object CMakeFiles/tphd.dir/gen/d_A_L_master.cpp.obj")

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 10))
    font_path = os.path.join(ASSETS_DIR, "triforce", "Triforce.ttf")
    if os.path.isfile(font_path):
        fid = QFontDatabase.addApplicationFont(font_path)
        if fid >= 0:
            fams = QFontDatabase.applicationFontFamilies(fid)
            if fams:
                FONT_FAMILY = fams[0]
    qss_path = os.path.join(LAUNCHER_ROOT, "theme.qss")
    if os.path.isfile(qss_path):
        with open(qss_path, encoding="utf-8") as f:
            app.setStyleSheet(f.read())
    else:
        app.setStyleSheet(DEFAULT_QSS)
    window = Window()
    window.showFullScreen()
    window._scale_logo()

    shot_path = os.environ.get("TPHD_SCREENSHOT", "")
    if shot_path:
        page = os.environ.get("TPHD_PAGE", "menu")

        def _prepare():
            if page == "build":
                window.demo_build_page()
            window._scale_logo()

        def _capture():
            window.grab().save(shot_path)
            app.quit()

        QTimer.singleShot(800, _prepare)
        QTimer.singleShot(1400, _capture)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
