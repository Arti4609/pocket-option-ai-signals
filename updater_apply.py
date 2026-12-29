from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path


def log(app_dir: Path, message: str) -> None:
    try:
        log_dir = app_dir / "update_logs"
        log_dir.mkdir(exist_ok=True)
        with (log_dir / "updater.log").open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass


def wait_for_parent(pid: int, timeout_ms: int = 45000) -> None:
    """Wait until the GUI process exits. Windows uses a real process handle, not os.kill(pid, 0)."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0x00000000
        WAIT_TIMEOUT = 0x00000102
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            # If the process already exited, Windows may report invalid parameter.
            if err == 87:
                return
            raise RuntimeError(f"Не вдалося дочекатися закриття програми (Windows error {err}).")
        try:
            result = kernel32.WaitForSingleObject(handle, timeout_ms)
            if result == WAIT_OBJECT_0:
                return
            if result == WAIT_TIMEOUT:
                raise RuntimeError("Основна програма не закрилася за 45 секунд. Оновлення скасовано; файли не змінено.")
            raise RuntimeError(f"Помилка очікування завершення програми (код {result}).")
        finally:
            kernel32.CloseHandle(handle)
    else:
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.2)
        raise RuntimeError("Основна програма не закрилася вчасно. Оновлення скасовано.")


def extract_safely(zip_path: Path, stage: Path) -> list[Path]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"ZIP пошкоджений: {bad}")
        files: list[Path] = []
        roots = set()
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            parts = name.split("/")
            if name.startswith("/") or ".." in parts or len(parts) < 2 or not parts[0]:
                raise RuntimeError("ZIP містить небезпечний або неправильний шлях.")
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and (mode & 0o170000) == 0o120000:
                raise RuntimeError("ZIP містить символічне посилання; оновлення відхилено.")
            roots.add(parts[0])
            rel = Path(*parts[1:])
            if not rel.parts:
                continue
            dest = (stage / rel).resolve()
            if stage.resolve() not in dest.parents:
                raise RuntimeError("ZIP містить шлях за межі папки програми.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            files.append(dest)
        if len(roots) != 1 or not files:
            raise RuntimeError("ZIP повинен містити одну кореневу папку з файлами програми.")
        required = {"main.py", "updater.py", "updater_apply.py", "VERSION.txt"}
        present = {p.name for p in files}
        if not required.issubset(present):
            raise RuntimeError("У ZIP відсутні обов'язкові файли оновлення.")
        return files


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("Usage: updater_apply.py update.zip app_dir parent_pid")
    zip_path = Path(sys.argv[1]).resolve()
    app_dir = Path(sys.argv[2]).resolve()
    parent_pid = int(sys.argv[3])
    log(app_dir, f"Старт updater; ZIP={zip_path.name}; parent_pid={parent_pid}")

    stage = Path(tempfile.mkdtemp(prefix="pocket_signals_stage_"))
    backup = app_dir / "update_backups" / datetime.now().strftime("%Y%m%d_%H%M%S")
    replaced: list[Path] = []
    created: list[Path] = []
    try:
        wait_for_parent(parent_pid)
        log(app_dir, "Основний процес завершився; перевіряю ZIP.")
        staged_files = extract_safely(zip_path, stage)
        backup.mkdir(parents=True, exist_ok=True)
        for src in staged_files:
            rel = src.relative_to(stage)
            dest = app_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                backup_dest = backup / rel
                backup_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, backup_dest)
                replaced.append(rel)
            else:
                created.append(rel)
            shutil.copy2(src, dest)
        log(app_dir, f"Замінено файлів: {len(staged_files)}. Резервна копія: {backup}")

        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen([sys.executable, str(app_dir / "main.py")], cwd=str(app_dir), creationflags=flags)
        log(app_dir, "Нову версію запущено.")
    except Exception as exc:
        log(app_dir, f"ПОМИЛКА: {exc}; виконую відкат.")
        for rel in reversed(replaced):
            src = backup / rel
            if src.exists():
                dest = app_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
        for rel in created:
            dest = app_dir / rel
            if dest.exists():
                dest.unlink()
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Keep a readable error if this helper was launched from a console.
        print(f"Update failed: {exc}", file=sys.stderr)
        if os.name == "nt":
            try:
                input("Натисніть Enter, щоб закрити це вікно...")
            except EOFError:
                pass
        raise SystemExit(1)
