# cordgraph — конвейер OSM + DEM → тайлы пешеходного графа (CRDG)

Этап 1 офлайн-роутера Cord: на Mac собирает из OpenStreetMap и цифровой
модели рельефа компактные бинарные тайлы 1°×1° с графом пеших путей,
высотами, набором/сбросом и пространственным индексом. Формат тайлов
полностью описан в [FORMAT.md](FORMAT.md) — по нему пишется читатель на Swift.

## Установка (macOS, Apple Silicon)

Нужен Python 3.11+. Все зависимости (`osmium` = pyosmium, `rasterio` с
вшитым GDAL, `numpy`, `pyyaml`) ставятся готовыми колёсами, Homebrew-пакеты
GDAL/osmium-tool не нужны.

С [uv](https://docs.astral.sh/uv/) (рекомендуется):

```bash
brew install uv
```

```bash
cd cord-graph
uv venv
uv pip install -e '.[test]'
source .venv/bin/activate
```

Или стандартным venv:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -e '.[test]'
```

Проверка:

```bash
pytest -q
```

## Сборка региона одной командой

```bash
cordgraph build -c config/zailiysky_alatau.yaml
```

Команда:
1. скачает недостающие OSM-выгрузки (URL указаны в конфиге) в `data/osm/`;
2. скачает недостающие DEM-тайлы Copernicus GLO-30 в `data/dem/`
   (для Заилийского Алатау — 8 файлов, ~290 МБ);
3. соберёт граф, посчитает высоты и запишет тайлы в `build/zailiysky_alatau/`:
   `E076_N43.crdg` (для mmap на устройстве), `E076_N43.crdg.deflate`
   (для скачивания), `manifest.json`, `stats.json`;
4. напечатает статистику и проверит каждый тайл эталонным ридером
   (код возврата 1, если проверка не прошла).

`--offline` — ничего не скачивать. Повторный запуск перезаписывает тайлы в
выходной папке. Измерено только на синтетической сети масштаба региона
(19 000 км путей, 1 млн точек, реальный DEM): 16 с и 0.9 ГБ ОЗУ в облачном
Linux-контейнере. На реальной Kazakhstan-выгрузке основное время займёт
чтение всего PBF с индексом координат (оценка — единицы минут, ОЗУ ~1–2 ГБ;
не измерено).

## Данные

### OSM

Выгрузки Geofabrik: <https://download.geofabrik.de/asia.html>

* <https://download.geofabrik.de/asia/kazakhstan-latest.osm.pbf>
* <https://download.geofabrik.de/asia/kyrgyzstan-latest.osm.pbf>

`cordgraph build` скачает их сам, если файла нет, а в конфиге указан `url`.
Вручную: положите файл в `data/osm/` под именем из конфига. Можно указать
несколько файлов — линии, попавшие в обе выгрузки (приграничные), берутся
один раз. Дата данных берётся из заголовка PBF.

Зеркало, если Geofabrik недоступен: <https://download.openstreetmap.fr/extracts/asia/>
(имена файлов те же).

### DEM

Автоматически: `cordgraph download-dem -c config/zailiysky_alatau.yaml`
(это же делает `build`). Источники по порядку предпочтения (`dem.sources`):

1. **Copernicus DEM GLO-30** (`copernicus30`) — публичный бакет AWS, без
   регистрации: `https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N43_00_E077_00_DEM/Copernicus_DSM_COG_10_N43_00_E077_00_DEM.tif`
   (шаблон: `N{lat:02d}_00_E{lon:03d}_00`, где lat/lon — юго-западный угол).
   Описание: <https://registry.opendata.aws/copernicus-dem/>.
2. **SRTM 1″** (`srtm1_skadi`) — фолбэк из AWS Terrain Tiles:
   `https://elevation-tiles-prod.s3.amazonaws.com/skadi/N43/N43E077.hgt.gz`
   (распаковывается в `data/dem/srtm1_skadi/N43E077.hgt`).

Для каждого градуса берётся первый источник, у которого есть тайл; при
сэмплинге точки без значения в предпочтительном источнике (дыры, нет файла)
берутся из следующего.

Вручную: скачайте GeoTIFF/HGT в EPSG:4326 и положите в
`data/dem/copernicus30/Copernicus_DSM_COG_10_N43_00_E077_00_DEM.tif` или
`data/dem/srtm1_skadi/N43E077.hgt`. Другие источники Copernicus:
OpenTopography (<https://portal.opentopography.org/>, нужна регистрация),
Copernicus Data Space (<https://dataspace.copernicus.eu/>). SRTM 1″ —
USGS EarthExplorer (<https://earthexplorer.usgs.gov/>, «SRTM 1 Arc-Second
Global», формат GeoTIFF; переименуйте/положите как HGT или конвертируйте
`gdal_translate -of SRTMHGT`).

## Конфиг региона

`config/zailiysky_alatau.yaml` — пример со всеми полями. Обязательны
`region.name`, `region.bbox` и `osm`. Остальное имеет значения по умолчанию
(`cordgraph/config.py`, `DEFAULTS`):

| ключ | по умолчанию | смысл |
|---|---|---|
| `filter.highway` | path, footway, track, steps, bridleway, pedestrian, via_ferrata, cycleway, living_street, residential, unclassified, service, tertiary, secondary, primary, `*_link`, road | какие `highway` брать |
| `filter.exclude_highway` | motorway, trunk (+link) | всегда исключать |
| `filter.exclude_access` / `foot_override` | private, no / yes, designated, permissive | `access=private/no` исключает, если нет разрешающего `foot` |
| `filter.exclude_foot` | no, use_sidepath | всегда исключать |
| `graph.max_edge_length_m` | 400 | порог разбиения длинных рёбер |
| `graph.include_osm_ids` | true | хранить OSM id узлов и линий (+8 Б/узел, +8 Б/ребро) |
| `graph.grid_size` | 128 | ячеек пространственного индекса на сторону тайла |
| `elevation.hysteresis_m` | 5 | порог фильтра набора (BRouter: 10 м для SRTM 3″, 5 м для 1″) |
| `elevation.sample_step_m` | 15 | шаг уплотнения профиля для статистики |
| `elevation.grade_window_m` | 60 | окно для максимального уклона |
| `compression.level` | 9 | уровень DEFLATE для `.deflate` |

Значение `highway`, которого нет в таблице кодов формата, вызывает ошибку
конфига (сначала добавьте код в `cordgraph/tags.py` и FORMAT.md).

**Граница Заилийского Алатау.** Исходная оценка (lon 75.5–78.6, lat
42.7–43.5) обрезала восточный край хребта (до ущелья Чилика ~78.5–78.9°E) и
дно долины Чон-Кемин на юге (~42.65°N). В конфиге bbox `[75.4, 42.6, 78.9,
43.6]`. Тайлы собираются целиком, поэтому фактическое покрытие —
8 тайлов E075–E078 × N42–N43 (lon 75–79, lat 42–44). Южная половина тайлов
N42 (Чон-Кемин, Иссык-Куль) — Кыргызстан: для неё добавьте
`kyrgyzstan-latest.osm.pbf` в `osm` (строка в конфиге закомментирована).

## Другие команды

```bash
cordgraph geojson build/zailiysky_alatau/E077_N43.crdg -o E077_N43.geojson --nodes
cordgraph stats build/zailiysky_alatau            # таблица; --json для машинного вида
cordgraph inspect build/zailiysky_alatau/E077_N43.crdg --near 77.08,43.13
cordgraph download-osm -c config/zailiysky_alatau.yaml
cordgraph download-dem -c config/zailiysky_alatau.yaml [--margin 1]
```

GeoJSON открывается в <https://geojson.io> (лучше один тайл: файлы большие)
или QGIS. Свойства линии: `highway`, `sac_scale` (T1–T6), `trail_visibility`,
`surface`, `tracktype`, `smoothness`, `foot`, `access`, `hiking_routes`,
`attr_flags` (bridge/ford/…), `length_m`, `gain_m`, `loss_m`,
`max_up_pct`, `max_down_pct`, `edge_flags`, концы `a`/`b` в виде
`E076_N43:123`, `osm_way` и ссылка на OSM. Координаты 3D (с высотой).
`--nodes` добавляет узлы (степень, флаги, барьер, высота).

`stats.json` / вывод `build`: по тайлам — узлы, рёбра, межтайловые рёбра,
точки, км, размер `.crdg` и `.deflate`, рёбра без высоты / с частичной
высотой, проблемы валидации; по региону — распределение `sac_scale`
(рёбра и км), `highway`, `surface`, `trail_visibility`, км в
туристических маршрутах, гистограмма длин рёбер, счётчики чтения OSM.

## Структура

```
cordgraph/
  config.py        конфиг и фильтр пешеходных линий
  tags.py          перечисления и упаковка тегов в 16-байтовые записи
  tileid.py        сетка 1°: tile_id, имена E076_N43
  osm_reader.py    чтение PBF (pyosmium): линии, теги узлов, маршруты
  dem.py           скачивание DEM, билинейный сэмплер на родной сетке
  elevation.py     длины, уплотнение профиля, фильтр BRouter, уклоны
  graph.py         построение графа, разбиение рёбер, высоты
  fmt.py           константы бинарного формата
  writer.py        нарезка на тайлы, сериализация, DEFLATE
  reader.py        эталонный ридер + валидация + поиск ближайшего ребра
  build.py         полный конвейер, manifest.json
  geojson_export.py, stats.py, cli.py
tests/             pytest: синтетический OSM + синтетический DEM
FORMAT.md          побайтовая спецификация (главный документ)
```

## Ключевые решения

* **Узлы графа** — перекрёстки, концы линий, узлы с барьером/бродом/
  перевалом (чтобы им можно было дать стоимость), вершины по обе стороны
  пересечения границы тайла (межтайловое ребро — один отрезок, дублирование
  минимально, индекс каждого тайла видит всю свою геометрию), точки
  разбиения. Все узлы — реальные OSM-точки.
* **Ребро хранится в тайлах обоих концов**, ссылка на узел —
  `(tile_id, index)`; тайлы загружаются независимо, сосед — лениво.
  Согласованность ссылок гарантирует `dataset_id` (одинаков в тайлах одной
  сборки и в manifest).
* **Длинные рёбра режутся** на ≤ 400 м в существующих вершинах: агрегаты
  (`gain/loss/max_grade`) становятся однородными, что важно для нелинейной
  стоимости от уклона; цена — ~1 доп. узел на 400 м.
* **Высоты**: билинейная интерполяция на родной сетке DEM (без
  пересэмплирования, с рамкой из соседних тайлов DEM), профиль уплотняется
  до 15 м, набор/сброс — фильтр BRouter (`ehb`-гистерезис, 5 м), уклон — по
  окну 60 м. Обратное направление = перестановка.
* **Сжатие**: на устройстве тайлы несжатые (mmap, нулевая распаковка);
  для доставки — сырой DEFLATE уровня 9, ровно то, что
  `Compression.framework` называет `COMPRESSION_ZLIB`. На синтетической
  сети сжатие дало 1.6× (тропы) — 2.9× (сетка улиц).
* Предложенные **дополнительные теги** для горного роутинга (уже в формате):
  принадлежность туристическому маршруту (`route=hiking`, уровень сети),
  `via_ferrata_scale`, `incline` (направление ступеней), `oneway:foot`,
  `informal`, `seasonal`/`winter_road`, `tunnel`, `ford` на линии и на узле
  (`stepping_stones` отдельно), барьеры с проходимостью для пешехода,
  перевалы/седловины на узлах.

## Известные ограничения

* Copernicus — DSM: в лесу (ельники Заилийского Алатау) высота поверхности
  выше земли на высоту деревьев; на опушках это даёт ложные перепады
  (частично гасится гистерезисом). Узкие ущелья и скалы 30-метровый DEM
  сглаживает; уклоны на крутых ступенях/скалах занижены.
* `gain/loss` считаются с обнулением буфера на каждом ребре; итог маршрута
  для показа лучше пересчитывать по склеенному профилю (FORMAT.md §11).
* Не обрабатываются: ледники (`natural=glacier` как полигон под тропой),
  канатные дороги (`aerialway`, например Медеу—Шымбулак), паромы,
  `highway=*` + `area=yes` как площадь (ходим только по контуру),
  turn restrictions (для пешехода не нужны), отношения `restriction`.
* Нет строк (названия троп/перевалов) — по требованию формата.
* Весь регион строится в памяти; для всего Тянь-Шаня (десятки тайлов,
  выгрузка Китая) понадобится заметно больше ОЗУ. Пакетная сборка по группам
  тайлов не реализована.
* Локальные индексы узлов меняются от сборки к сборке → обновление данных =
  новый `dataset_id` для всех тайлов.
