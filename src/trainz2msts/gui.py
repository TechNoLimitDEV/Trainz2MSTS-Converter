from __future__ import annotations

import queue
import re
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .cdp import CdpArchive, CdpError, build_inventory
from .terrain import parse_route_terrain
from .terrain_export import export_trainz_to_openrails


class ConverterWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Trainz2MSTS Converter — {__version__}")
        self.geometry("1100x720")
        self.minsize(850, 560)
        self.configure(bg="#f3f5f8")
        self.archive_path: Path | None = None
        self.assets = []
        self.selected_is_route = False
        self.cancel_event = threading.Event()
        self.events: queue.Queue = queue.Queue()
        self._build_ui()
        self.after(100, self._poll_events)

    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Segoe UI", 17, "bold"), foreground="#172033")
        style.configure("Sub.TLabel", font=("Segoe UI", 9), foreground="#667085")
        style.configure("Action.TButton", font=("Segoe UI", 10), padding=(12, 8))
        style.configure("Treeview", rowheight=28, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

        header = ttk.Frame(self, padding=(22, 18, 22, 12))
        header.pack(fill="x")
        ttk.Label(header, text="Trainz2MSTS Converter", style="Title.TLabel").pack(anchor="w")
        ttk.Label(header, text="Анализ CDP • экспорт рельефа GND 21 в MSTS / Open Rails • проверка результата", style="Sub.TLabel").pack(anchor="w", pady=(4, 0))

        toolbar = ttk.Frame(self, padding=(22, 4, 22, 10))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Открыть CDP…", style="Action.TButton", command=self.open_cdp).pack(side="left")
        self.extract_button = ttk.Button(toolbar, text="Извлечь выбранный asset…", style="Action.TButton", command=self.extract_selected)
        self.extract_button.pack(side="left", padx=(8, 0))
        self.terrain_button = ttk.Button(toolbar, text="Проверить GND 21", style="Action.TButton", command=self.analyze_terrain)
        self.terrain_button.pack(side="left", padx=(8, 0))
        self.cancel_button = ttk.Button(toolbar, text="Отменить", style="Action.TButton", command=self.cancel_extraction, state="disabled")
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.export_button = ttk.Button(toolbar, text="Экспорт Open Rails", style="Action.TButton", command=self.convert_terrain, state="disabled")
        self.export_button.pack(side="left", padx=(8, 0))
        self.file_label = ttk.Label(toolbar, text="Файл не выбран", style="Sub.TLabel")
        self.file_label.pack(side="right")

        body = ttk.Panedwindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 14))
        left = ttk.Frame(body, padding=10)
        right = ttk.Frame(body, padding=10)
        body.add(left, weight=1)
        body.add(right, weight=2)

        ttk.Label(left, text="Содержимое CDP", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 8))
        self.asset_tree = ttk.Treeview(left, columns=("kuid", "kind", "files"), show="headings", selectmode="browse")
        self.asset_tree.heading("kuid", text="KUID")
        self.asset_tree.heading("kind", text="Тип")
        self.asset_tree.heading("files", text="Файлов")
        self.asset_tree.column("kuid", width=150, anchor="w")
        self.asset_tree.column("kind", width=70, anchor="center")
        self.asset_tree.column("files", width=65, anchor="e")
        self.asset_tree.pack(fill="both", expand=True)
        self.asset_tree.bind("<<TreeviewSelect>>", self.on_asset_selected)

        ttk.Label(right, text="Сведения о маршруте", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 8))
        self.details = tk.Text(right, wrap="word", font=("Consolas", 9), bg="#ffffff", fg="#172033", relief="solid", bd=1, padx=12, pady=10)
        self.details.pack(fill="both", expand=True)
        self.details.insert("1.0", "Откройте Trainz CDP и выберите map asset. Доступен экспорт рельефа GND 21 в структуру MSTS/Open Rails: terrain tiles, высоты, маски, базовые файлы маршрута и нейтральная текстура.\n\nПути, стрелки, здания, сигналы, вода и оригинальные смешанные текстуры пока не переносятся.")
        self.details.configure(state="disabled")

        footer = ttk.Frame(self, padding=(22, 0, 22, 14))
        footer.pack(fill="x")
        self.progress = ttk.Progressbar(footer, mode="determinate")
        self.progress.pack(fill="x")
        self.status = ttk.Label(footer, text="Готово", style="Sub.TLabel")
        self.status.pack(anchor="w", pady=(5, 0))
        ttk.Label(self, text="Бесплатная программа • Авторство исходных маршрутов и сторонних ресурсов должно сохраняться.", style="Sub.TLabel").pack(anchor="center", pady=(0, 10))

    def open_cdp(self):
        selected = filedialog.askopenfilename(title="Выберите Trainz CDP", filetypes=[("Trainz CDP", "*.cdp *.chump *.cdp2"), ("Все файлы", "*.*")])
        if not selected:
            return
        path = Path(selected)
        try:
            with CdpArchive(path) as archive:
                info = archive.info
                assert info is not None
                self.assets = info.assets
                self.selected_is_route = False
                self.terrain_button.configure(state="disabled")
                self.export_button.configure(state="disabled")
                self.archive_path = path
                self.asset_tree.delete(*self.asset_tree.get_children())
                for index, asset in enumerate(self.assets):
                    self.asset_tree.insert("", "end", iid=str(index), values=(asset.kuid or asset.container_name, asset.kind or "—", f"{len(asset.files):,}"), text=asset.username)
                self.file_label.configure(text=f"{path.name} • {path.stat().st_size / (1024 * 1024):.1f} МБ")
                self.status.configure(text=f"CDP прочитан: {len(self.assets)} asset(ов).")
                if self.assets:
                    self.asset_tree.selection_set("0")
                    self.on_asset_selected()
        except (CdpError, OSError) as exc:
            messagebox.showerror("Не удалось открыть CDP", str(exc))
            self.status.configure(text="Ошибка чтения CDP.")

    def on_asset_selected(self, _event=None):
        selection = self.asset_tree.selection()
        if not selection:
            return
        index = int(selection[0])
        asset = self.assets[index]
        self.selected_is_route = asset.is_route
        self.terrain_button.configure(state="normal" if self.selected_is_route else "disabled")
        self.export_button.configure(state="normal" if self.selected_is_route else "disabled")
        report = build_inventory(asset)
        extensions = report["file_extensions"]
        lines = [
            f"Название: {asset.username or '(не указано)'}",
            f"KUID: {asset.kuid or asset.container_name}",
            f"Тип asset: {asset.kind or '(не указан)'}",
            f"Trainz-build (значение из config): {asset.trainz_build or '(не указан)'}",
            f"Регион: {asset.category_region or '(не указан)'}",
            f"Эпоха: {asset.category_era or '(не указана)'}",
            f"Сжатие файлов: {asset.compression or '(не указано)'}",
            "",
            f"Всего файлов: {report['file_count']:,}",
            f"Зависимостей KUID: {report['dependency_count']:,}",
            f"Уникальных координат тайлов: {report['unique_tile_coordinates']:,}",
            f"Диапазон тайлов: {report['tile_coordinate_bounds'] or '(не обнаружен)'}",
            "",
            "Файлы по расширениям:",
        ]
        for extension, count in extensions.items():
            lines.append(f"  {extension:<18} {count:>6,}")
        lines += ["", "Маршрутные файлы:"]
        for name, present in report["required_route_files"].items():
            lines.append(f"  {'[+] ' if present else '[-] '}{name}")
        lines += ["", "Состояние конвертации:", "  Рельеф GND 21: доступен экспорт terrain-only в MSTS/Open Rails." if asset.is_route else "  Экспорт доступен только для map asset.", "  Путевая сеть, стрелки, дороги и объекты пока не конвертируются."]
        if asset.dependencies:
            lines += ["", "Первые 30 зависимостей:"]
            lines.extend(f"  {kuid}" for kuid in sorted(set(asset.dependencies))[:30])
            if len(set(asset.dependencies)) > 30:
                lines.append(f"  … и ещё {len(set(asset.dependencies)) - 30}")
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", "\n".join(lines))
        self.details.configure(state="disabled")

    def extract_selected(self):
        if self.archive_path is None:
            messagebox.showinfo("Сначала откройте CDP", "Выберите исходный CDP-файл.")
            return
        selection = self.asset_tree.selection()
        if not selection:
            messagebox.showinfo("Asset не выбран", "Выберите маршрут или asset в списке слева.")
            return
        index = int(selection[0])
        asset = self.assets[index]
        destination = filedialog.askdirectory(title="Выберите пустую папку для извлечения")
        if not destination:
            return
        if any(Path(destination).iterdir()):
            messagebox.showwarning("Папка не пуста", "Для защиты от случайной перезаписи выберите пустую папку.")
            return
        self.cancel_event.clear()
        self.progress.configure(value=0, maximum=max(1, len(asset.files)))
        self.status.configure(text="Подготовка к извлечению…")
        self._set_buttons_state("disabled")
        thread = threading.Thread(target=self._extract_worker, args=(self.archive_path, index, Path(destination)), daemon=True)
        thread.start()

    def analyze_terrain(self):
        if self.archive_path is None:
            messagebox.showinfo("Сначала откройте CDP", "Выберите исходный CDP-файл.")
            return
        selection = self.asset_tree.selection()
        if not selection:
            messagebox.showinfo("Asset не выбран", "Выберите маршрут или asset в списке слева.")
            return
        index = int(selection[0])
        self.cancel_event.clear()
        self.progress.configure(value=0, maximum=1)
        self.status.configure(text="Анализ рельефа GND 21…")
        self._set_buttons_state("disabled")
        threading.Thread(target=self._terrain_worker, args=(self.archive_path, index), daemon=True).start()

    def _terrain_worker(self, archive_path: Path, index: int):
        try:
            with CdpArchive(archive_path) as archive:
                asset = archive.info.assets[index]  # type: ignore[union-attr]

                def progress(done, total, name):
                    self.events.put(("terrain_progress", done, total, name))

                report = parse_route_terrain(
                    lambda name: archive.read_asset_file(asset, name),
                    progress=progress,
                    cancelled=self.cancel_event.is_set,
                )
            self.events.put(("terrain_done", report.to_dict()))
        except InterruptedError as exc:
            self.events.put(("cancelled", str(exc)))
        except Exception as exc:
            self.events.put(("terrain_error", str(exc)))


    def _convert_worker(self, archive_path: Path, index: int, destination: Path, route_name: str):
        try:
            with CdpArchive(archive_path) as archive:
                asset = archive.info.assets[index]  # type: ignore[union-attr]

                def progress(done, total, name):
                    self.events.put(("convert_progress", done, total, name))

                report = export_trainz_to_openrails(
                    lambda name: archive.read_asset_file(asset, name),
                    destination,
                    route_name=route_name,
                    progress=progress,
                    cancelled=self.cancel_event.is_set,
                )
            self.events.put(("convert_done", report.to_dict()))
        except InterruptedError as exc:
            self.events.put(("convert_cancelled", str(exc)))
        except Exception as exc:
            self.events.put(("convert_error", str(exc)))

    def _extract_worker(self, archive_path: Path, index: int, destination: Path):
        try:
            with CdpArchive(archive_path) as archive:
                asset = archive.info.assets[index]  # type: ignore[union-attr]

                def progress(done, total, name):
                    self.events.put(("progress", done, total, name))

                output = archive.extract_asset(asset, destination, progress=progress, cancelled=self.cancel_event.is_set)
            self.events.put(("done", str(output)))
        except InterruptedError as exc:
            self.events.put(("cancelled", str(exc)))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def _poll_events(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "progress":
                    _, done, total, name = event
                    self.progress.configure(maximum=max(1, total), value=done)
                    self.status.configure(text=f"Извлечение {done:,}/{total:,}: {name}")
                elif event[0] == "done":
                    self._set_buttons_state("normal")
                    self.status.configure(text=f"Извлечение завершено: {event[1]}")
                    messagebox.showinfo("Готово", f"Файлы извлечены. Отчёт route-inventory.json сохранён в папке:\n{event[1]}")
                elif event[0] == "terrain_progress":
                    _, done, total, name = event
                    self.progress.configure(maximum=max(1, total), value=done)
                    self.status.configure(text=f"Анализ GND 21 {done:,}/{total:,}: {name}")
                elif event[0] == "terrain_done":
                    self._set_buttons_state("normal")
                    report = event[1]
                    lines = [
                        "ПРОВЕРКА РЕЛЬЕФА GND 21",
                        f"Секций в индексе: {report['section_count']:,}",
                        f"Успешно разобрано тайлов: {report['parsed_tiles']:,}",
                        f"Отсутствует тайлов: {len(report['missing_tiles']):,}",
                        f"Ошибок: {len(report['errors']):,}",
                        f"Типы секций: {report['section_types']}",
                        f"Высоты: {report['min_height']} — {report['max_height']} м",
                        f"Средняя высота вершин: {report['mean_height']:.3f} м" if report['mean_height'] is not None else "Средняя высота: нет данных",
                        f"Всего вершин: {report['total_vertices']:,}",
                        f"Записей воды: {report['total_water_records']:,}",
                        f"Непустых текстурных слотов: {report['total_nonzero_texture_slots']:,}",
                        f"Вершин с несколькими слоями: {report['total_vertices_with_multiple_layers']:,}",
                        f"Максимум слоёв на вершине: {report['max_layers_at_vertex']}",
                        f"Неинтерпретированный хвост глобального индекса: {report['global_index_tail_bytes']} байт",
                    ]
                    self.details.configure(state="normal")
                    self.details.delete("1.0", "end")
                    self.details.insert("1.0", "\n".join(lines))
                    self.details.configure(state="disabled")
                    self.status.configure(text="Анализ GND 21 завершён. Для создания маршрута используйте «Экспорт Open Rails».")
                    messagebox.showinfo("Анализ рельефа завершён", "\n".join(lines[:9]))
                elif event[0] == "convert_progress":
                    _, done, total, name = event
                    self.progress.configure(maximum=max(1, total), value=done)
                    self.status.configure(text=f"Экспорт Open Rails {done:,}/{total:,}: {name}")
                elif event[0] == "convert_done":
                    self._set_buttons_state("normal")
                    report = event[1]
                    lines = [
                        "ЭКСПОРТ РЕЛЬЕФА В OPEN RAILS ЗАВЕРШЁН",
                        f"Папка маршрута: {report['route_path']}",
                        f"Исходных baseboard: {report['source_boards']:,}",
                        f"MSTS terrain tiles: {report['terrain_tiles']:,}",
                        f"Точек высот: {report['valid_height_samples']:,}",
                        f"Замаскировано точек вне исходных baseboard: {report['masked_height_samples']:,}",
                        f"Диапазон высот: {report['min_height_m']:.2f} — {report['max_height_m']:.2f} м",
                        f"Погрешность квантования высот: не более {report['max_height_quantization_error_m']:.4f} м",
                        f"Смещение GND overlap core: {report['gnd_overlap_offset_samples']} sample(s)",
                        "",
                        "ОГРАНИЧЕНИЯ:",
                        *[f"• {warning}" for warning in report['warnings']],
                    ]
                    self.details.configure(state="normal")
                    self.details.delete("1.0", "end")
                    self.details.insert("1.0", "\n".join(lines))
                    self.details.configure(state="disabled")
                    self.status.configure(text=f"Создан terrain-only маршрут Open Rails: {report['route_path']}")
                    messagebox.showinfo("Экспорт завершён", "\n".join(lines[:8]))
                elif event[0] == "convert_error":
                    self._set_buttons_state("normal")
                    self.status.configure(text="Ошибка экспорта Open Rails.")
                    messagebox.showerror("Не удалось создать маршрут", event[1])
                elif event[0] == "convert_cancelled":
                    self._set_buttons_state("normal")
                    self.status.configure(text="Экспорт Open Rails отменён.")
                    messagebox.showinfo("Отменено", "Экспорт отменён. Незавершённая папка результата удалена.")
                elif event[0] == "terrain_error":
                    self._set_buttons_state("normal")
                    self.status.configure(text="Ошибка анализа рельефа.")
                    messagebox.showerror("Не удалось разобрать GND", event[1])
                elif event[0] == "cancelled":
                    self._set_buttons_state("normal")
                    self.status.configure(text="Извлечение отменено. Частичный результат не сохранён.")
                    messagebox.showinfo("Отменено", "Извлечение отменено. Неполная папка результата удалена.")
                elif event[0] == "error":
                    self._set_buttons_state("normal")
                    self.status.configure(text="Ошибка извлечения.")
                    messagebox.showerror("Ошибка извлечения", event[1])
        except queue.Empty:
            pass
        self.after(100, self._poll_events)

    def _set_buttons_state(self, state: str):
        self.extract_button.configure(state=state)
        self.terrain_button.configure(state="normal" if state == "normal" and self.selected_is_route else "disabled")
        self.export_button.configure(state="normal" if state == "normal" and self.selected_is_route else "disabled")
        self.cancel_button.configure(state="normal" if state == "disabled" else "disabled")

    def cancel_extraction(self):
        self.cancel_event.set()
        self.status.configure(text="Запрошена отмена. Текущий файл или тайл будет завершён безопасно.")

    def convert_terrain(self):
        if self.archive_path is None:
            messagebox.showinfo("Сначала откройте CDP", "Выберите исходный CDP-файл.")
            return
        selection = self.asset_tree.selection()
        if not selection:
            messagebox.showinfo("Asset не выбран", "Выберите map asset в списке слева.")
            return
        index = int(selection[0])
        asset = self.assets[index]
        if not asset.is_route:
            messagebox.showwarning("Нужен map asset", "Экспорт рельефа доступен только для Trainz map asset.")
            return

        parent_text = filedialog.askdirectory(title="Выберите папку, в которой создать каталог маршрута Open Rails")
        if not parent_text:
            return
        route_name = asset.username or self.archive_path.stem
        route_seed = asset.kuid or route_name
        route_id = re.sub(r"[^A-Za-z0-9_-]+", "_", route_seed).strip("_-")[:48] or f"TrainzRoute_{index + 1}"
        destination = Path(parent_text) / route_id
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            messagebox.showwarning(
                "Папка уже занята",
                f"Папка маршрута уже существует и не пуста:\n{destination}\nВыберите другую папку.",
            )
            return

        self.cancel_event.clear()
        self.progress.configure(value=0, maximum=max(1, len(asset.files)))
        self.status.configure(text=f"Подготовка экспорта рельефа: {route_name}…")
        self._set_buttons_state("disabled")
        threading.Thread(
            target=self._convert_worker,
            args=(self.archive_path, index, destination, route_name),
            daemon=True,
        ).start()



def main():
    app = ConverterWindow()
    app.mainloop()


if __name__ == "__main__":
    main()
