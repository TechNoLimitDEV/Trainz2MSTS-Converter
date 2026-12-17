# Экспорт Trainz GND 21 в MSTS / Open Rails

## Что делает текущий exporter

Команда trainz2msts convert создаёт самостоятельный каталог маршрута MSTS/Open Rails из Trainz map asset, содержащего mapfile.gnd версии 21.

- Читает обе поддерживаемые сетки GND21: sceS 76×76 с шагом 10 м и 5ceS 148×148 с шагом 5 м.
- Использует core-сетку 73×73 или 145×145 точек на baseboard (72 или 144 интервала на 720 м). Для 76×76 и 148×148 GND-массивов пропускаются два ведущих overlap samples; это соответствует распространённому legacy Trainz/HOG layout и пока является допущением, которое нужно дополнительно проверить на разных GND21 маршрутах.
- Сопоставляет соседние baseboard в общей локальной системе координат маршрута.
- Интерполирует высоты на MSTS terrain grid: 256×256 samples, шаг 8 м, tile 2048×2048 м.
- Квантует высоты в 16-битный _y.raw; в .t записываются floor и scale.
- Отмечает точки вне существующих Trainz baseboard в _f.raw, чтобы не создавать фальшивую ровную поверхность в пропусках.
- Генерирует структурированный SIMISA .t, пустой world .w, базовый .trk, пустую TrackDB .tdb и нейтральную TERRTEX/terrain.ace and microtex.ace.
- Записывает conversion-report.json и README-CONVERSION.txt с количеством тайлов, диапазоном высот, оценкой погрешности и ограничениями.

## Запуск

Команда:

    trainz2msts convert "D:\Routes\route.cdp" "D:\Routes\ConvertedTerrain" --asset 0 --name "Converted route"

Папка назначения должна отсутствовать или быть пустой. После создания скопируйте папку маршрута в ROUTES вашей установки MSTS/Open Rails.

Из лаунчера выберите операцию «Экспорт рельефа в Open Rails (terrain-only)». В GUI конвертера используйте кнопку «Экспорт Open Rails» после выбора map asset.

## Структура результата

    ConvertedTerrain/
      ConvertedTerrain.trk
      ConvertedTerrain.tdb
      TILES/
        -xxxxxxxx.t
        -xxxxxxxx_y.raw
        -xxxxxxxx_f.raw
      WORLD/
        w+xxxxxx+xxxxxx.w
      TERRTEX/
        terrain.ace
        microtex.ace
      conversion-report.json
      README-CONVERSION.txt

Файл _f.raw создаётся только если в tile есть незаполненные участки. Имена tile и world файлов вычисляются по координатам MSTS. .tdb намеренно пустая: это не скрывает отсутствующие пути и стрелки под вымышленными сегментами.

## Границы поддержки

Текущий exporter переносит только высоты и маску существующих участков. Он не переносит:

- геометрию путей, сплайны, стрелки и связи TRK/VTX;
- здания, растительность, дороги, мосты, сигналы и прочие OBS объекты;
- текстуры Trainz по KUID, их UV/rotation и смешивание нескольких слоёв;
- водные поверхности и эффекты;
- пользовательские глобальные зависимости, формы и материалы.

Для этого нужны отдельные парсеры TRK/OBS/VTX, геометрии mesh assets и проверяемая промежуточная модель маршрута. Не распространяйте результат как полную копию исходного маршрута.

## Проверка

Автоматические тесты проверяют парсинг GND21 высот, интерполяцию, размеры raw буферов, SIMISA framing, базовые файлы маршрута и отсутствие частичного результата при ошибке. Они не заменяют открытие маршрута в установленном Open Rails. Проверка в самом симуляторе остаётся обязательным следующим этапом перед стабильным релизом.

## Форматные источники

- https://github-wiki-see.page/m/perpetualKid/FreeTrainSimulator/wiki/MSTS-Terrain-Tiles
- https://github-wiki-see.page/m/perpetualKid/FreeTrainSimulator/wiki/MSTS-Route-Definition
- https://open-rails.readthedocs.io/en/latest/compatibility.html

Сериализаторы реализованы отдельно для проекта; сторонний исходный код этих источников не включён. Для overlap-схемы используется также наблюдение Trainz community: https://forums.auran.com/threads/baseboard-size.23698/
