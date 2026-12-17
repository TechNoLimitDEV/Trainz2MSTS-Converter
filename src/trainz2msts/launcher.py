from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__

OWNER = "TechNoLimitDEV"
REPOSITORY = "Trainz2MSTS-Converter"
API_RELEASES = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/releases?per_page=100"
USER_AGENT = "Trainz2MSTS-Launcher"
MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024
REQUIRED_CONVERTER_ASSETS = (
    "Trainz2MSTS-Converter.exe",
    "Trainz2MSTS-Worker.exe",
)
LAUNCHER_ASSET = "Trainz2MSTS-Launcher.exe"


@dataclass(frozen=True)
class Release:
    tag: str
    name: str
    prerelease: bool
    published_at: str
    body: str
    assets: dict[str, dict]

    @classmethod
    def from_api(cls, row: dict) -> "Release":
        tag = str(row.get("tag_name", ""))
        if not re.fullmatch(r"v?[0-9A-Za-z._-]{1,64}", tag):
            raise ValueError("GitHub вернул некорректный тег версии.")
        assets = {
            str(asset.get("name")): asset
            for asset in row.get("assets", [])
            if isinstance(asset, dict) and asset.get("name")
        }
        return cls(
            tag=tag,
            name=str(row.get("name") or tag),
            prerelease=bool(row.get("prerelease")),
            published_at=str(row.get("published_at") or ""),
            body=str(row.get("body") or ""),
            assets=assets,
        )


def _version_key(value: str) -> tuple:
    text = value.strip().lstrip("vV")
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-.]?([0-9A-Za-z.-]+))?", text)
    if not match:
        return (0, 0, 0, 0, text.lower())
    major, minor, patch = (int(match.group(i)) for i in (1, 2, 3))
    suffix = match.group(4)
    return (major, minor, patch, 1 if suffix is None else 0, suffix or "")


def _is_newer(candidate: str, current: str) -> bool:
    return _version_key(candidate) > _version_key(current)


def _safe_tag(tag: str) -> str:
    if not re.fullmatch(r"v?[0-9A-Za-z._-]{1,64}", tag):
        raise ValueError("Недопустимое имя версии.")
    return tag


def _request_json(url: str):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        payload = response.read(MAX_DOWNLOAD_BYTES + 1)
    if len(payload) > MAX_DOWNLOAD_BYTES:
        raise RuntimeError("Ответ GitHub превышает допустимый размер.")
    return json.loads(payload.decode("utf-8"))


def _download(url: str, destination: Path) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise RuntimeError("Разрешены только официальные HTTPS-ссылки GitHub Releases.")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    total = 0
    with urllib.request.urlopen(request, timeout=90) as response:
        final = urllib.parse.urlparse(response.geturl())
        if final.scheme != "https" or final.hostname not in {
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"
        }:
            raise RuntimeError("GitHub перенаправил загрузку на неизвестный сервер.")
        declared = response.headers.get("Content-Length")
        if declared and int(declared) > MAX_DOWNLOAD_BYTES:
            raise RuntimeError("Файл релиза превышает допустимый размер.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("wb") as output:
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if total > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("Файл релиза превышает допустимый размер.")
                output.write(block)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_checksums(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            result[parts[-1].lstrip("*")] = parts[0].lower()
    return result


def _asset_url(release: Release, name: str) -> str:
    asset = release.assets.get(name)
    if not asset:
        raise RuntimeError(f"В версии {release.tag} отсутствует файл {name}.")
    url = str(asset.get("browser_download_url") or "")
    expected_prefix = f"https://github.com/{OWNER}/{REPOSITORY}/releases/download/"
    if not url.startswith(expected_prefix):
        raise RuntimeError(f"Недоверенная ссылка на файл {name}.")
    return url


def _load_releases() -> list[Release]:
    rows = _request_json(API_RELEASES)
    if not isinstance(rows, list):
        raise RuntimeError("GitHub вернул неожиданный список релизов.")
    releases = []
    for row in rows:
        if not isinstance(row, dict) or row.get("draft"):
            continue
        try:
            releases.append(Release.from_api(row))
        except (TypeError, ValueError):
            continue
    return releases


def _data_directory() -> Path:
    root = os.environ.get("LOCALAPPDATA")
    if root:
        return Path(root) / "Trainz2MSTS"
    return Path.home() / ".local" / "share" / "trainz2msts"


def _install_release(release: Release) -> Path:
    tag = _safe_tag(release.tag)
    root = _data_directory() / "versions"
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".install-", dir=root))
    try:
        checksum_path = staging / "SHA256SUMS.txt"
        _download(_asset_url(release, "SHA256SUMS.txt"), checksum_path)
        checksums = _parse_checksums(checksum_path)
        if not checksums:
            raise RuntimeError("В релизе отсутствует корректный SHA256SUMS.txt.")
        for name in REQUIRED_CONVERTER_ASSETS:
            file_path = staging / name
            _download(_asset_url(release, name), file_path)
            expected = checksums.get(name)
            if not expected or _sha256(file_path) != expected:
                raise RuntimeError(f"Проверка SHA-256 не пройдена для {name}.")
        (staging / "version.json").write_text(
            json.dumps({"tag": tag, "installed": True}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        destination = root / tag
        if destination.exists():
            shutil.rmtree(destination)
        os.replace(staging, destination)
        return destination
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Trainz2MSTS Launcher — {__version__}")
        self.geometry("1000x780")
        self.minsize(860, 660)
        self.configure(bg="#f3f5f8")
        self.events: queue.Queue = queue.Queue()
        self.releases: list[Release] = []
        self.release_by_tag: dict[str, Release] = {}
        self.selected_release: Release | None = None
        self.update_release: Release | None = None
        self.busy = False
        self._prompt_update = False
        self.settings_path = _data_directory() / "launcher.json"
        self.settings = self._load_settings()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll_events)
        self.refresh_releases(prompt_update=bool(self.settings.get("auto_check_updates", True)))

    def _load_settings(self) -> dict:
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings["last_version"] = self.version_var.get() if hasattr(self, "version_var") else ""
        self.settings["auto_check_updates"] = bool(self.auto_check_var.get()) if hasattr(self, "auto_check_var") else True
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.settings_path)

    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Segoe UI", 19, "bold"), foreground="#172033")
        style.configure("Sub.TLabel", font=("Segoe UI", 9), foreground="#667085")
        style.configure("Action.TButton", font=("Segoe UI", 9, "bold"), padding=(10, 7))
        style.configure("TLabelframe.Label", font=("Segoe UI", 10, "bold"))
        style.configure("TLabel", font=("Segoe UI", 9))
        style.configure("TButton", font=("Segoe UI", 9))

        header = ttk.Frame(self, padding=(22, 18, 22, 10))
        header.pack(fill="x")
        ttk.Label(header, text="Trainz2MSTS Converter", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Лаунчер версий • обновления • экспорт рельефа GND 21 в Open Rails",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(3, 0))

        versions = ttk.LabelFrame(self, text="Версия конвертера", padding=12)
        versions.pack(fill="x", padx=22, pady=(5, 10))
        self.version_var = tk.StringVar()
        self.version_combo = ttk.Combobox(versions, textvariable=self.version_var, state="readonly", width=24)
        self.version_combo.grid(row=0, column=0, sticky="ew")
        self.version_combo.bind("<<ComboboxSelected>>", self._on_release_selected)
        self.refresh_button = ttk.Button(versions, text="Обновить список", command=self.refresh_releases)
        self.refresh_button.grid(row=0, column=1, padx=(8, 0))
        self.install_button = ttk.Button(versions, text="Установить версию", style="Action.TButton", command=self.install_selected)
        self.install_button.grid(row=0, column=2, padx=(8, 0))
        self.open_button = ttk.Button(versions, text="Открыть конвертер", command=self.open_converter)
        self.open_button.grid(row=0, column=3, padx=(8, 0))
        self.update_button = ttk.Button(versions, text="Обновить лаунчер", command=self.update_launcher, state="disabled")
        self.update_button.grid(row=0, column=4, padx=(8, 0))
        versions.columnconfigure(0, weight=1)

        self.release_notes = tk.Text(versions, height=4, wrap="word", font=("Segoe UI", 9), relief="flat", bg="#ffffff", fg="#344054")
        self.release_notes.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(10, 0))
        self.release_notes.insert("1.0", "Подключение к GitHub Releases…")
        self.release_notes.configure(state="disabled")

        settings = ttk.LabelFrame(self, text="Параметры обработки маршрута", padding=12)
        settings.pack(fill="x", padx=22, pady=(0, 10))
        self.source_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.asset_var = tk.StringVar(value="0")
        self.task_var = tk.StringVar(value="Инвентаризация CDP")

        ttk.Label(settings, text="Исходный Trainz CDP").grid(row=0, column=0, sticky="w")
        ttk.Entry(settings, textvariable=self.source_var).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(3, 8))
        ttk.Button(settings, text="Обзор…", command=self.browse_source).grid(row=1, column=3, padx=(8, 0), pady=(3, 8))

        ttk.Label(settings, text="Операция").grid(row=2, column=0, sticky="w")
        self.task_combo = ttk.Combobox(
            settings,
            textvariable=self.task_var,
            state="readonly",
            values=("Инвентаризация CDP", "Извлечь asset", "Проверить рельеф GND 21", "Экспорт рельефа в Open Rails (terrain-only)"),
        )
        self.task_combo.grid(row=3, column=0, sticky="ew", pady=(3, 8))
        self.task_combo.bind("<<ComboboxSelected>>", self._on_task_changed)

        ttk.Label(settings, text="Индекс asset").grid(row=2, column=1, sticky="w", padx=(12, 0))
        self.asset_spin = ttk.Spinbox(settings, from_=0, to=999999, textvariable=self.asset_var, width=10)
        self.asset_spin.grid(row=3, column=1, sticky="w", padx=(12, 0), pady=(3, 8))

        self.output_label = ttk.Label(settings, text="JSON-отчёт")
        self.output_label.grid(row=2, column=2, sticky="w", padx=(12, 0))
        ttk.Entry(settings, textvariable=self.output_var).grid(row=3, column=2, sticky="ew", padx=(12, 0), pady=(3, 8))
        ttk.Button(settings, text="Обзор…", command=self.browse_output).grid(row=3, column=3, padx=(8, 0), pady=(3, 8))

        settings.columnconfigure(0, weight=2)
        settings.columnconfigure(2, weight=3)

        actions = ttk.Frame(settings)
        actions.grid(row=4, column=0, columnspan=4, sticky="ew", pady=(3, 0))
        self.run_button = ttk.Button(actions, text="Выполнить выбранную операцию", style="Action.TButton", command=self.start_task)
        self.run_button.pack(side="left")
        self.auto_check_var = tk.BooleanVar(value=bool(self.settings.get("auto_check_updates", True)))
        ttk.Checkbutton(actions, text="Проверять обновления при запуске", variable=self.auto_check_var).pack(side="left", padx=(14, 0))
        ttk.Label(
            settings,
            text="Экспорт GND 21 в Open Rails создаёт настоящий terrain-only маршрут. Путевая сеть, стрелки, здания, сигналы, вода и исходные смешанные текстуры пока не переносятся.",
            style="Sub.TLabel",
            wraplength=900,
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(9, 0))

        output = ttk.LabelFrame(self, text="Журнал", padding=10)
        output.pack(fill="both", expand=True, padx=22, pady=(0, 10))
        self.log_text = tk.Text(output, height=10, wrap="word", font=("Consolas", 9), bg="#ffffff", fg="#172033", relief="solid", bd=1)
        scrollbar = ttk.Scrollbar(output, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        footer = ttk.Frame(self, padding=(22, 0, 22, 14))
        footer.pack(fill="x")
        self.status_var = tk.StringVar(value=f"Лаунчер {__version__} • Бесплатно • TechNoLimitDEV")
        ttk.Label(footer, textvariable=self.status_var, style="Sub.TLabel").pack(side="left")
        ttk.Label(
            footer,
            text="Сохраняйте авторство маршрутов и соблюдайте лицензии ресурсов.",
            style="Sub.TLabel",
        ).pack(side="right")

    def _log(self, text: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="normal")

    def _set_busy(self, value: bool, status: str | None = None):
        self.busy = value
        state = "disabled" if value else "normal"
        self.refresh_button.configure(state=state)
        self.install_button.configure(state=state)
        self.open_button.configure(state=state)
        self.run_button.configure(state=state)
        self.update_button.configure(state="disabled" if value or self.update_release is None else "normal")
        if status:
            self.status_var.set(status)

    def refresh_releases(self, prompt_update: bool = False):
        if self.busy:
            return
        self._prompt_update = prompt_update
        self._set_busy(True, "Получение списка версий из GitHub Releases…")
        threading.Thread(target=self._fetch_releases_worker, daemon=True).start()

    def _fetch_releases_worker(self):
        try:
            releases = _load_releases()
            latest = next((row for row in releases if not row.prerelease), None)
            self.events.put(("releases", releases, latest))
        except Exception as exc:
            self.events.put(("error", f"Не удалось получить версии: {exc}"))

    def _on_release_selected(self, _event=None):
        tag = self.version_var.get()
        self.selected_release = self.release_by_tag.get(tag)
        if not self.selected_release:
            return
        release = self.selected_release
        installed = (_data_directory() / "versions" / _safe_tag(release.tag) / REQUIRED_CONVERTER_ASSETS[0]).is_file()
        state = "Установлена" if installed else "Не установлена"
        prerelease = " • предварительная версия" if release.prerelease else ""
        text = f"{release.name} • {state}{prerelease}\n\n{release.body or 'Для этой версии нет описания изменений.'}"
        self.release_notes.configure(state="normal")
        self.release_notes.delete("1.0", "end")
        self.release_notes.insert("1.0", text[:12000])
        self.release_notes.configure(state="disabled")
        self.settings["last_version"] = release.tag

    def install_selected(self):
        release = self.selected_release
        if release is None:
            messagebox.showinfo("Версия не выбрана", "Сначала выберите версию конвертера из списка.")
            return
        self._set_busy(True, f"Загрузка и проверка {release.tag}…")
        self._log(f"Установка версии {release.tag}. Проверяются SHA-256 контрольные суммы.")
        threading.Thread(target=self._install_worker, args=(release,), daemon=True).start()

    def _install_worker(self, release: Release):
        try:
            path = _install_release(release)
            self.events.put(("installed", release.tag, str(path)))
        except Exception as exc:
            self.events.put(("error", f"Не удалось установить {release.tag}: {exc}"))

    def _selected_version_directory(self) -> Path | None:
        if not self.selected_release:
            return None
        return _data_directory() / "versions" / _safe_tag(self.selected_release.tag)

    def open_converter(self):
        directory = self._selected_version_directory()
        if directory is None:
            messagebox.showinfo("Версия не выбрана", "Сначала выберите версию конвертера.")
            return
        executable = directory / "Trainz2MSTS-Converter.exe"
        if not executable.is_file():
            messagebox.showinfo("Версия не установлена", "Сначала нажмите «Установить версию».")
            return
        try:
            subprocess.Popen([str(executable)], cwd=str(directory))
            self.status_var.set(f"Запущен конвертер {self.selected_release.tag}.")
        except OSError as exc:
            messagebox.showerror("Не удалось запустить конвертер", str(exc))

    def browse_source(self):
        selected = filedialog.askopenfilename(
            title="Выберите Trainz CDP или ZIP до 5 ГБ",
            filetypes=(("Trainz CDP / ZIP", "*.cdp *.chump *.cdp2 *.zip"), ("Все файлы", "*.*")),
        )
        if selected:
            self.source_var.set(selected)
            if not self.output_var.get().strip():
                self._suggest_output()

    def _suggest_output(self):
        source = Path(self.source_var.get())
        if self.task_var.get() == "Извлечь asset":
            self.output_var.set(str(source.parent / f"{source.stem}-extracted"))
        else:
            if self.task_var.get() == "Проверить рельеф GND 21":
                suffix = "-terrain.json"
            elif self.task_var.get() == "Экспорт рельефа в Open Rails (terrain-only)":
                suffix = "-OpenRails"
            else:
                suffix = "-inventory.json"
            self.output_var.set(str(source.with_name(source.stem + suffix)))

    def _on_task_changed(self, _event=None):
        if self.task_var.get() == "Извлечь asset":
            self.output_label.configure(text="Папка извлечения")
        elif self.task_var.get() == "Проверить рельеф GND 21":
            self.output_label.configure(text="JSON-отчёт рельефа")
        elif self.task_var.get() == "Экспорт рельефа в Open Rails (terrain-only)":
            self.output_label.configure(text="Папка Open Rails маршрута")
        else:
            self.output_label.configure(text="JSON-отчёт")
        if self.source_var.get().strip():
            self._suggest_output()

    def browse_output(self):
        if self.task_var.get() == "Извлечь asset":
            selected = filedialog.askdirectory(title="Выберите папку извлечения")
        elif self.task_var.get() == "Экспорт рельефа в Open Rails (terrain-only)":
            parent = filedialog.askdirectory(title="Выберите папку, где создать маршрут Open Rails")
            selected = str(Path(parent) / f"{Path(self.source_var.get()).stem}-OpenRails") if parent else ""
        else:
            selected = filedialog.asksaveasfilename(
                title="Сохранить JSON-отчёт",
                defaultextension=".json",
                filetypes=(("JSON", "*.json"), ("Все файлы", "*.*")),
            )
        if selected:
            self.output_var.set(selected)

    def start_task(self):
        directory = self._selected_version_directory()
        if directory is None:
            messagebox.showinfo("Версия не выбрана", "Выберите и установите версию конвертера.")
            return
        worker = directory / "Trainz2MSTS-Worker.exe"
        if not worker.is_file():
            messagebox.showinfo("Версия не установлена", "Сначала установите выбранную версию.")
            return
        source_text = self.source_var.get().strip().strip('"')
        if not source_text or not Path(source_text).is_file():
            messagebox.showwarning("CDP не выбран", "Укажите существующий исходный файл Trainz CDP.")
            return
        source = Path(source_text)
        if source.suffix.lower() == ".zip":
            if source.stat().st_size > 5_000_000_000:
                messagebox.showwarning("ZIP", "Максимальный размер ZIP — 5 ГБ.")
                return
            self._log("ZIP: будут обработаны все подходящие assets. Требуется версия worker с поддержкой ZIP.")
        output_text = self.output_var.get().strip().strip('"')
        if not output_text:
            self._suggest_output()
            output_text = self.output_var.get().strip()
        try:
            asset = int(self.asset_var.get())
            if asset < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Неверный индекс", "Индекс asset должен быть целым неотрицательным числом.")
            return

        task = self.task_var.get()
        if task == "Инвентаризация CDP":
            output = Path(output_text)
            output.parent.mkdir(parents=True, exist_ok=True)
            command = [str(worker), "inspect", str(source), "--json", str(output)]
        elif task == "Извлечь asset":
            output = Path(output_text)
            if output.exists() and (not output.is_dir() or any(output.iterdir())):
                messagebox.showwarning("Папка занята", "Для извлечения выберите пустую папку или новый путь.")
                return
            output.mkdir(parents=True, exist_ok=True)
            command = [str(worker), "extract", str(source), str(output), "--asset", str(asset)]
        elif task == "Проверить рельеф GND 21":
            output = Path(output_text)
            output.parent.mkdir(parents=True, exist_ok=True)
            command = [str(worker), "terrain", str(source), "--asset", str(asset), "--json", str(output)]
        elif task == "Экспорт рельефа в Open Rails (terrain-only)":
            output = Path(output_text)
            if output.exists() and (not output.is_dir() or any(output.iterdir())):
                messagebox.showwarning("Папка занята", "Папка маршрута уже существует и не пуста. Выберите другой путь.")
                return
            output.parent.mkdir(parents=True, exist_ok=True)
            command = [str(worker), "convert", str(source), str(output), "--asset", str(asset)] + ([] if source.suffix.lower() == ".zip" else ["--name", source.stem])
        else:
            messagebox.showwarning("Операция не поддерживается", "Выберите одну из доступных операций.")
            return

        self._set_busy(True, f"Выполняется: {task}…")
        self._log(f"> {' '.join(command)}")
        threading.Thread(target=self._run_worker, args=(command, directory), daemon=True).start()

    def _run_worker(self, command: list[str], working_directory: Path):
        try:
            environment = os.environ.copy()
            environment["PYTHONIOENCODING"] = "utf-8"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            process = subprocess.Popen(
                command,
                cwd=str(working_directory),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                creationflags=flags,
            )
            assert process.stdout is not None
            for line in process.stdout:
                self.events.put(("log", line.rstrip()))
            code = process.wait()
            self.events.put(("task_done", code))
        except Exception as exc:
            self.events.put(("error", f"Ошибка запуска задачи: {exc}"))

    def check_launcher_updates(self):
        self.refresh_releases(prompt_update=True)

    def update_launcher(self):
        release = self.update_release
        if release is None:
            messagebox.showinfo("Обновлений нет", "Установлена последняя доступная версия лаунчера.")
            return
        if not getattr(sys, "frozen", False):
            messagebox.showinfo(
                "Обновление недоступно из исходников",
                "Самообновление работает в собранном Trainz2MSTS-Launcher.exe.",
            )
            return
        if not messagebox.askyesno(
            "Обновление лаунчера",
            f"Загрузить и установить Trainz2MSTS Launcher {release.tag}?\nЛаунчер перезапустится автоматически.",
        ):
            return
        self._set_busy(True, f"Загрузка обновления лаунчера {release.tag}…")
        threading.Thread(target=self._download_launcher_update, args=(release,), daemon=True).start()

    def _download_launcher_update(self, release: Release):
        try:
            temporary = Path(tempfile.gettempdir()) / f"Trainz2MSTS-Launcher-{_safe_tag(release.tag)}.exe"
            checksum = Path(tempfile.gettempdir()) / f"Trainz2MSTS-Launcher-{_safe_tag(release.tag)}-SHA256SUMS.txt"
            _download(_asset_url(release, "SHA256SUMS.txt"), checksum)
            _download(_asset_url(release, LAUNCHER_ASSET), temporary)
            expected = _parse_checksums(checksum).get(LAUNCHER_ASSET)
            if not expected or _sha256(temporary) != expected:
                raise RuntimeError("SHA-256 нового лаунчера не совпадает с опубликованной суммой.")
            self.events.put(("launcher_update_ready", str(temporary), release.tag))
        except Exception as exc:
            self.events.put(("error", f"Не удалось обновить лаунчер: {exc}"))

    def _start_self_update(self, downloaded: Path):
        target = Path(sys.executable).resolve()
        script = Path(tempfile.gettempdir()) / f"trainz2msts-update-{os.getpid()}.ps1"
        script.write_text(
            r"""param([int]$WaitPid, [string]$Downloaded, [string]$Target)
$ErrorActionPreference = 'Stop'
try { Wait-Process -Id $WaitPid -Timeout 120 -ErrorAction SilentlyContinue } catch {}
$Backup = "$Target.previous"
try {
    if (Test-Path -LiteralPath $Target) { Copy-Item -LiteralPath $Target -Destination $Backup -Force }
    Move-Item -LiteralPath $Downloaded -Destination $Target -Force
    Start-Process -FilePath $Target
    if (Test-Path -LiteralPath $Backup) { Remove-Item -LiteralPath $Backup -Force }
} catch {
    if (Test-Path -LiteralPath $Backup) { Copy-Item -LiteralPath $Backup -Destination $Target -Force }
    throw
}
""",
            encoding="utf-8",
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", str(script),
                str(os.getpid()), str(downloaded), str(target),
            ],
            creationflags=flags,
            close_fds=True,
        )
        self._save_settings()
        self.destroy()

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "releases":
                    _, releases, latest = event
                    self.releases = releases
                    self.release_by_tag = {row.tag: row for row in releases}
                    values = [row.tag for row in releases]
                    self.version_combo.configure(values=values)
                    preferred = self.settings.get("last_version")
                    selected = preferred if preferred in self.release_by_tag else (values[0] if values else "")
                    self.version_var.set(selected)
                    self.selected_release = self.release_by_tag.get(selected)
                    if self.selected_release:
                        self._on_release_selected()
                    else:
                        self.release_notes.configure(state="normal")
                        self.release_notes.delete("1.0", "end")
                        self.release_notes.insert("1.0", "Пока нет опубликованных версий. После выхода первого релиза список появится здесь.")
                        self.release_notes.configure(state="disabled")
                    self.update_release = latest if getattr(sys, "frozen", False) and latest and _is_newer(latest.tag, __version__) and LAUNCHER_ASSET in latest.assets else None
                    self.update_button.configure(state="normal" if self.update_release else "disabled")
                    self._set_busy(False, f"Найдено версий: {len(releases)} • Лаунчер {__version__}")
                    if self.update_release:
                        self.status_var.set(f"Доступен лаунчер {self.update_release.tag}.")
                        if self._prompt_update:
                            self._prompt_update = False
                            if messagebox.askyesno(
                                "Доступно обновление",
                                f"Доступна новая версия лаунчера {self.update_release.tag}. Установить сейчас?",
                            ):
                                self.update_launcher()
                    self._log(f"Список GitHub Releases обновлён: {len(releases)} версий.")
                elif kind == "installed":
                    _, tag, path = event
                    self._set_busy(False, f"Версия {tag} установлена и проверена.")
                    self._log(f"Версия {tag} установлена: {path}")
                    self._on_release_selected()
                elif kind == "log":
                    self._log(event[1])
                elif kind == "task_done":
                    code = event[1]
                    self._set_busy(False, "Операция завершена." if code == 0 else f"Операция завершилась с кодом {code}.")
                    self._log(f"Код завершения: {code}")
                elif kind == "launcher_update_ready":
                    _, path, tag = event
                    self._log(f"Обновление {tag} загружено и проверено. Перезапуск лаунчера…")
                    self._start_self_update(Path(path))
                elif kind == "error":
                    self._set_busy(False, "Ошибка.")
                    self._log(event[1])
                    messagebox.showerror("Trainz2MSTS Launcher", event[1])
        except queue.Empty:
            pass
        self.after(120, self._poll_events)

    def _close(self):
        self._save_settings()
        self.destroy()


def main():
    Launcher().mainloop()


if __name__ == "__main__":
    main()
