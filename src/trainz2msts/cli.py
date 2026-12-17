from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .cdp import CdpArchive, CdpError, build_inventory
from .terrain import TerrainError, parse_route_terrain
from .terrain_export import export_trainz_to_openrails
from .zip_input import ZipInputError, process_zip


def _print_asset(asset, index: int) -> None:
    print(f"[{index}] {asset.username or '(без имени)'}")
    print(f"    KUID: {asset.kuid or asset.container_name}")
    print(f"    Тип: {asset.kind or 'не указан'}")
    print(f"    Trainz-build (raw): {asset.trainz_build or 'не указан'}")
    print(f"    Файлов: {len(asset.files):,}; зависимостей KUID: {len(set(asset.dependencies)):,}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="trainz2msts",
        description="Бесплатный инструмент анализа CDP и экспериментального terrain-only экспорта GND 21 в MSTS/Open Rails.",
    )
    parser.add_argument("--version", action="version", version=f"Trainz2MSTS Converter {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_cmd = sub.add_parser("inspect", help="Проверить CDP и вывести инвентаризацию маршрута")
    inspect_cmd.add_argument("cdp", type=Path)
    inspect_cmd.add_argument("--json", type=Path, help="Сохранить JSON-отчёт")
    extract_cmd = sub.add_parser("extract", help="Извлечь содержимое выбранного asset")
    extract_cmd.add_argument("cdp", type=Path)
    extract_cmd.add_argument("destination", type=Path)
    extract_cmd.add_argument("--asset", type=int, default=0, help="Номер asset из списка (начиная с 0)")
    terrain_cmd = sub.add_parser("terrain", help="Проверить рельеф Trainz GND версии 21")
    terrain_cmd.add_argument("cdp", type=Path)
    terrain_cmd.add_argument("--asset", type=int, default=0, help="Номер asset из списка (начиная с 0)")
    terrain_cmd.add_argument("--json", type=Path, help="Сохранить подробный JSON-отчёт")
    convert_cmd = sub.add_parser("convert", help="Создать Open Rails маршрут с конвертированным рельефом GND 21")
    convert_cmd.add_argument("cdp", type=Path)
    convert_cmd.add_argument("destination", type=Path, help="Новая или пустая папка маршрута")
    convert_cmd.add_argument("--asset", type=int, default=0, help="Номер asset из списка (начиная с 0)")
    convert_cmd.add_argument("--name", type=str, default=None, help="Отображаемое имя маршрута")
    convert_cmd.add_argument("--gnd-overlap-offset", type=int, choices=(1, 2), default=2, help="Смещение core window в GND 76/148 сетке (1 или 2; по умолчанию 2)")
    args = parser.parse_args(argv)

    try:
        if args.cdp.suffix.lower() == '.zip':
            return process_zip(args, main)
        with CdpArchive(args.cdp) as archive:
            info = archive.info
            assert info is not None
            print(f"CDP: {info.path}")
            print(f"Версия контейнера: {info.version}")
            print(f"Размер: {Path(info.path).stat().st_size:,} байт")
            for warning in info.warnings:
                print(f"ПРЕДУПРЕЖДЕНИЕ: {warning}")
            print(f"Найдено assets: {len(info.assets)}")
            for index, asset in enumerate(info.assets):
                _print_asset(asset, index)

            if args.command == "inspect":
                reports = [build_inventory(asset) for asset in info.assets]
                print("\nИнвентаризация:")
                for report in reports:
                    print(json.dumps({k: v for k, v in report.items() if k not in ("dependencies", "notes")}, ensure_ascii=False, indent=2))
                if args.json:
                    args.json.parent.mkdir(parents=True, exist_ok=True)
                    args.json.write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(f"\nJSON-отчёт сохранён: {args.json}")
                return 0

            if args.command == "convert":
                if args.asset < 0 or args.asset >= len(info.assets):
                    print(f"Ошибка: asset с индексом {args.asset} не существует.", file=sys.stderr)
                    return 2
                asset = info.assets[args.asset]
                if not asset.is_route:
                    print("Ошибка: выбранный asset не помечен как Trainz map.", file=sys.stderr)
                    return 2

                def read_file(name: str) -> bytes:
                    return archive.read_asset_file(asset, name)

                def convert_progress(done: int, total: int, name: str) -> None:
                    if done == total or done % 4 == 0:
                        print(f"[EXPORT {done}/{total}] {name}")

                report = export_trainz_to_openrails(
                    read_file,
                    args.destination,
                    route_name=args.name or asset.username or args.destination.name,
                    progress=convert_progress,
                    gnd_overlap_offset=args.gnd_overlap_offset,
                )
                print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
                print(f"\nOpen Rails terrain route создан: {report.route_path}")
                return 0

            if args.command == "terrain":
                if args.asset < 0 or args.asset >= len(info.assets):
                    print(f"Ошибка: asset с индексом {args.asset} не существует.", file=sys.stderr)
                    return 2
                asset = info.assets[args.asset]

                def read_file(name: str) -> bytes:
                    return archive.read_asset_file(asset, name)

                def terrain_progress(done: int, total: int, name: str) -> None:
                    if done == total or done % 25 == 0:
                        print(f"[GND {done}/{total}] {name}")

                report = parse_route_terrain(read_file, progress=terrain_progress)
                summary = report.to_dict()
                summary.pop("tiles", None)
                print(json.dumps(summary, ensure_ascii=False, indent=2))
                if args.json:
                    args.json.parent.mkdir(parents=True, exist_ok=True)
                    args.json.write_text(
                        json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    print(f"\nПодробный GND-отчёт сохранён: {args.json}")
                return 1 if report.errors or report.missing_tiles else 0

            if args.asset < 0 or args.asset >= len(info.assets):
                print(f"Ошибка: asset с индексом {args.asset} не существует.", file=sys.stderr)
                return 2
            asset = info.assets[args.asset]

            def progress(done: int, total: int, name: str) -> None:
                if done == total or done % 25 == 0:
                    print(f"[{done}/{total}] {name}")

            output = archive.extract_asset(asset, args.destination, progress=progress)
            print(f"\nИзвлечение завершено: {output}")
            return 0
    except (CdpError, TerrainError, ZipInputError, OSError, InterruptedError) as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
