from __future__ import annotations

import json
import re
import tempfile
import urllib.request
import urllib.error
from pathlib import Path

APP_VERSION = "2.3.0"
CONFIG_PATH = Path(__file__).resolve().parent / "update_config.json"
API_ROOT = "https://api.github.com/repos/{repo}/releases/latest"


class UpdateError(RuntimeError):
    pass


def _version_tuple(value: str):
    nums = re.findall(r"\d+", str(value))
    if not nums:
        raise UpdateError(f"Невірний номер версії: {value}")
    return tuple(int(x) for x in nums[:4])


def _read_config():
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise UpdateError(f"Не вдалося прочитати update_config.json: {exc}")
    repo = str(config.get("github_repo", "")).strip()
    return repo


def check_for_update(app_dir: Path) -> dict:
    repo = _read_config()
    if not repo or repo == "OWNER/REPOSITORY" or "/" not in repo:
        return {"configured": False, "current": APP_VERSION, "available": False}

    url = API_ROOT.format(repo=repo)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Pocket-Option-AI-Signals-Updater"
        }
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            release = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("Реліз не знайдено. Перевірте адресу репозиторію та наявність опублікованого релізу.")
        raise UpdateError(f"GitHub повернув HTTP {exc.code}.")
    except Exception as exc:
        raise UpdateError(f"Не вдалося перевірити оновлення: {exc}")

    tag = str(release.get("tag_name", "")).lstrip("vV")
    assets = release.get("assets", [])
    zip_asset = next(
        (a for a in assets if str(a.get("name", "")).lower().endswith(".zip")),
        None
    )
    if not tag or not zip_asset:
        raise UpdateError("У релізі немає номера версії або ZIP-файлу.")
    available = _version_tuple(tag) > _version_tuple(APP_VERSION)
    return {
        "configured": True,
        "current": APP_VERSION,
        "latest": tag,
        "available": available,
        "download_url": zip_asset.get("browser_download_url"),
        "asset_name": zip_asset.get("name"),
    }


def download_and_install_update(app_dir: Path, info: dict) -> Path:
    url = info.get("download_url")
    if not url or not str(url).startswith("https://"):
        raise UpdateError("Посилання на ZIP оновлення відсутнє або небезпечне.")
    target = Path(tempfile.gettempdir()) / f"pocket_option_ai_signals_{info['latest']}.zip"
    request = urllib.request.Request(url, headers={"User-Agent": "Pocket-Option-AI-Signals-Updater"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as f:
            f.write(response.read())
    except Exception as exc:
        raise UpdateError(f"Не вдалося завантажити оновлення: {exc}")
    if not target.exists() or target.stat().st_size < 1000:
        raise UpdateError("Завантажений ZIP-файл порожній або пошкоджений.")
    import zipfile
    try:
        with zipfile.ZipFile(target, "r") as archive:
            bad = archive.testzip()
            if bad:
                raise UpdateError(f"ZIP пошкоджений: {bad}")
            names = [n for n in archive.namelist() if not n.endswith("/")]
            if not names or any(n.startswith("/") or ".." in Path(n.replace("\\", "/")).parts for n in names):
                raise UpdateError("ZIP має некоректну структуру або небезпечні шляхи.")
    except zipfile.BadZipFile as exc:
        raise UpdateError("Завантажений файл не є коректним ZIP-архівом.") from exc
    return target
