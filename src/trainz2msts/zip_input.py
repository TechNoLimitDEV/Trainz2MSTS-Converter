"""Bounded local ZIP64 ingestion, no archive-controlled destination paths."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .cdp import CdpArchive

MAX_ZIP = 5_000_000_000
MAX_EXPANDED = 20_000_000_000
MAX_MEMBERS = 100_000
BLOCK = 1024 * 1024


class ZipInputError(ValueError):
    pass


def cdp_members(z):
    infos = z.infolist()
    if len(infos) > MAX_MEMBERS:
        raise ZipInputError("Слишком много файлов в ZIP.")
    result = []
    total = 0
    for item in infos:
        if item.is_dir() or PurePosixPath(item.filename.replace("\\", "/")).suffix.lower() != ".cdp":
            continue
        if stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
            raise ZipInputError("Символические ссылки и зашифрованные CDP не поддерживаются.")
        total += item.file_size
        if total > MAX_EXPANDED:
            raise ZipInputError("Общий размер распакованных CDP превышает 20 ГБ.")
        result.append(item)
    if not result:
        raise ZipInputError("В ZIP нет файлов CDP.")
    return result


def copy_member(z, member, destination):
    if shutil.disk_usage(destination.parent).free < member.file_size + 64 * BLOCK:
        raise ZipInputError("Недостаточно места для временного CDP.")
    count = 0
    with z.open(member) as source, destination.open("xb") as target:
        while block := source.read(BLOCK):
            count += len(block)
            if count > member.file_size or count > MAX_EXPANDED:
                raise ZipInputError("Размер CDP превышает заявленный.")
            target.write(block)
    if count != member.file_size:
        raise ZipInputError("Неполный CDP в ZIP.")


def process_zip(args, run_one):
    source = args.cdp.resolve()
    if source.stat().st_size > MAX_ZIP:
        raise ZipInputError("Максимальный размер ZIP — 5 ГБ (5 000 000 000 байт).")
    # Batch conversion/extraction is atomic. Other operations aggregate JSON.
    command = args.command
    if getattr(args, "json", None) and args.json.resolve() == source:
        raise ZipInputError("Нельзя перезаписывать исходный ZIP.")
    directory_mode = command in ("convert", "extract")
    destination = args.destination.resolve() if directory_mode else None
    if destination:
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ZipInputError("Папка назначения должна быть новой или пустой.")
        destination.parent.mkdir(parents=True, exist_ok=True)
    records = []
    converted = 0
    try:
        with zipfile.ZipFile(source, allowZip64=True) as z, tempfile.TemporaryDirectory(prefix="trainz-zip-") as scratch:
            members = cdp_members(z)
            root = Path(scratch)
            with tempfile.TemporaryDirectory(prefix=".trainz-batch-", dir=destination.parent if destination else root) as staging:
                stage = Path(staging)
                for number, member in enumerate(members, 1):
                    local = root / f"{number:06d}.cdp"
                    print(f"[ZIP {number}/{len(members)}] {member.filename}", flush=True)
                    copy_member(z, member, local)
                    try:
                        with CdpArchive(local) as archive:
                            assets = [(i, a.username, a.kuid, a.is_route, list(a.dependencies)) for i, a in enumerate(archive.info.assets)]
                        for i, name, kuid, is_route, dependencies in assets:
                            record = {"cdp": member.filename, "asset": i, "name": name, "kuid": kuid, "dependencies": dependencies, "is_route": is_route}
                            records.append(record)
                            if command in ("convert", "terrain") and not is_route:
                                record["status"] = "dependency_not_converted"
                                continue
                            if command == "inspect":
                                record["status"] = "inventoried"
                                continue
                            label = f"cdp{number:06d}_asset{i:06d}"
                            if directory_mode:
                                out = stage / label
                                argv = [command, str(local), str(out), "--asset", str(i)]
                                if command == "convert":
                                    argv += ["--name", args.name or name or label, "--gnd-overlap-offset", str(args.gnd_overlap_offset)]
                                record["output"] = label
                            else:
                                out = root / (label + ".json")
                                argv = [command, str(local), "--asset", str(i), "--json", str(out)]
                            if run_one(argv):
                                raise ZipInputError(f"Ошибка обработки {member.filename}, asset {i}. Пакет не опубликован.")
                            if not directory_mode:
                                record["terrain"] = json.loads(out.read_text(encoding="utf-8"))
                                out.unlink()
                            if command == "convert":
                                report_file = out / "conversion-report.json"
                                if report_file.is_file():
                                    details = json.loads(report_file.read_text(encoding="utf-8"))
                                    details["route_path"] = str(destination / label)
                                    report_file.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
                            record["status"] = "processed"
                            converted += 1
                    finally:
                        local.unlink(missing_ok=True)
                if command in ("convert", "terrain") and converted == 0:
                    raise ZipInputError("В ZIP не найден ни один маршрут для обработки.")
                report = {"source": source.name, "command": command, "processed": converted, "assets": records,
                          "limitations": ["Конвертация переносит только GND21; пути, сигналы, пульты и зависимости пока не конвертируются."]}
                if destination:
                    (stage / "batch-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    if destination.exists():
                        destination.rmdir()
                    # Move contents atomically via a sibling directory; TemporaryDirectory tolerates missing root.
                    os.replace(stage, destination)
                elif args.json:
                    args.json.parent.mkdir(parents=True, exist_ok=True)
                    args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                print(json.dumps(report if command == "inspect" else {"processed": converted, "assets": len(records)}, ensure_ascii=False, indent=2))
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ZipInputError(f"Не удалось прочитать ZIP: {exc}") from exc
    return 0
