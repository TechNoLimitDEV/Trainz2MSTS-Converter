# Исследование форматов Trainz TRK / VTX / OBS

## Почему полный экспорт ещё не включён

GND21 теперь даёт реальный terrain-only результат, но это не означает, что весь Trainz-маршрут уже преобразуется. Путевая сеть и размещённые объекты хранятся отдельно от GND.

TrainzOnline CCG указывает для map asset отдельные обязательные файлы:
- mapfile.gnd — topology / ground;
- mapfile.obs — placed objects;
- mapfile.trk — track layout.

В публичном описании Trainz file extensions указано, что OBS хранит позиции, вращения и прочие параметры размещённых объектов, за исключением track/spline locus, а TRK содержит геометрию и вершины track/spline.

## Версионная проблема

Форматы этих файлов менялись. Обсуждение Trainz community от 2011 года предупреждает, что одинаковые расширения не означают одинаковую внутреннюю структуру в разных поколениях Trainz. Более позднее обсуждение указывает на полную ревизию хранения mapfile в TANE SP2. Поэтому нельзя применять один TRK/OBS parser ко всем CDP.

Кроме того, в некоторых новых session/profile datasets встречаются координатные пары файлов profile_x_y.trk, profile_x_y.vtx и profile_x_y.obs. Это не доказывает, что каждый map asset использует ту же схему; нельзя предполагать, что один глобальный mapfile.trk содержит все сведения.

## Следующий план реализации

1. **Format probe:** для каждого TRK/VTX/OBS файла записывать точный размер, сигнатуру, версию, координаты тайла, первые поля и повторяющиеся record boundaries. Не изменять исходные данные.
2. **Версионная классификация:** сопоставлять Trainz-build из config.txt и сигнатуры mapfile с известными layout. Не пытаться интерпретировать неизвестный layout.
3. **TRK/VTX parser:** извлечь spline control points, track geometry references, junctions, connection IDs и KUID track assets в независимую промежуточную модель.
4. **MSTS TrackDB writer:** создать TrackSections, TrackNodes, TrackItems и корректные ссылки между узлами; проверить связность графа и отсутствие оборванных концов.
5. **OBS parser:** отдельно извлечь non-track object placement, KUID, translation, rotation и scale; пока не генерировать world objects, если asset geometry или transform неизвестны.
6. **Asset conversion:** разрешать KUID через kuid-table/config.txt и зависимости CDP; переводить mesh, textures, LOD и material definitions только после проверки лицензии и поддерживаемого формата.
7. **Runtime validation:** открыть тестовые маршруты в Open Rails и проверять отсутствие ошибок TrackDB, missing shapes, missing textures и world tile load.

## Обязательные входные данные для следующего этапа

Для точного TRK/VTX/OBS parser нужен реальный CDP с исходным map asset, желательно с несколькими соединёнными путями, стрелкой, дорогой и несколькими размещёнными объектами, а также точный Trainz build, в котором маршрут был сохранён. Без этого можно написать только форматный probe, но нельзя достоверно восстановить связи и координатную семантику.

## Источники

- TrainzOnline CCG — Example Map: https://wiki.trainzsimulator.com/wiki/CCG/Example%3A_Map
- Trainz file types — OBS and TRK descriptions: https://en.wikibooks.org/wiki/Trainz/file_types_by_extensions
- Trainz community — format changes across Trainz versions: https://forums.auran.com/threads/looking-for-trainzmap.73304/
- Trainz community — TANE SP2 mapfile revision: https://forums.auran.com/threads/route-building-semi-dev-questions.151525/
- Trainz community — newer per-tile profile TRK/VTX/OBS files: https://forums.auran.com/threads/faulty-session.183013/

Эти источники используются как форматные справки; их исходный код или игровые ресурсы в проект не копируются.
