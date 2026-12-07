# CordRouting

Офлайн-маршрутизатор пешеходных маршрутов в горах для Cord. Работает по тайлам CRDG v1
(`../pipeline/FORMAT.md`). Swift 6 (strict concurrency), iOS 17+ / macOS 14+, без внешних зависимостей.

- библиотека `CordRouting`: чтение тайлов, привязка точки к графу, A*, профиль стоимости (порт `hiking-mountain.brf`), результат маршрута, экспорт;
- CLI `cord-route` (macOS): построение маршрута, бенчмарк, проверка тайлов, вывод профилей.

```sh
swift build -c release
swift test                                    # тесты на реальных тайлах берут ../pipeline/build/zailiysky_alatau или $CORD_TILES
.build/release/cord-route route --tiles ../pipeline/build/zailiysky_alatau \
    --from 77.0590,43.1575 --to 77.0810,43.1280 --out route.geojson --json
```

## API

```swift
import CordRouting

let router = Router(provider: DirectoryTileProvider(directory: tilesURL))   // или BundleTileProvider(subdirectory: "tiles")
let route = try await router.route(RouteRequest(
    from: Coordinate(lon: 77.0590, lat: 43.1575),
    to:   Coordinate(lon: 77.0810, lat: 43.1280),
    via:  [],
    profile: .cordMountain,          // или .hikingMountain, или RoutingProfile.load(json:)
    snapRadius: 300))

route.coordinates          // [RoutePoint(lon, lat, ele?)]
route.stats                // lengthM, gainM, lossM, durationS, cost, …
route.segments             // отрезки для раскраски: highway, sacScale, trailVisibility, surface, уклоны, флаги
route.warnings             // sac_t4_plus, poor_trail_visibility, ford, steep, …
route.features             // перевалы, барьеры, броды на узлах
route.geoJSON() / route.gpx() / route.summaryJSON()
```

* `Router` — `Sendable`. `route(_:)` — nonisolated async-функция, выполняется на глобальном исполнителе, а не на main actor. Отмена Task прерывает поиск (проверка каждые 1024 раскрытых узла) с `RoutingError.cancelled`. `routeSync(_:)` — синхронный вариант для CLI и бенчмарков.
* `TileProvider` — протокол источника тайлов: `source(for:) -> TileSource?` (`.file(URL)` открывается через mmap, `.data(Data)` копируется в выровненный буфер); `nil` означает «тайла нет». Готовые реализации: `DirectoryTileProvider`, `BundleTileProvider`, `InMemoryTileProvider`. Сетевой провайдер добавляется отдельно: он возвращает `nil` для нескачанных тайлов.
* `TileStore` — потокобезопасный LRU-кэш тайлов с лимитом по байтам (по умолчанию 256 МБ). Проверяет `dataset_id` по manifest или по первому тайлу (FORMAT.md §10.4). `invalidate()` вызывается после скачивания новых тайлов.
* Ошибки (`RoutingError`, у каждой стабильный `code`):
  | code | когда |
  |---|---|
  | `no_route` (`leg`) | этап не связан при данном профиле |
  | `point_too_far` (`index`, `radius`, `nearestDistance`) | в радиусе привязки нет доступного ребра; `nearestDistance` — до ближайшей тропы в пределах 5 км, или nil |
  | `missing_tiles` ([TileID]) | для привязки или поиска нужны тайлы, которых нет у провайдера (если есть manifest — только тайлы из него) |
  | `unsupported_format`, `corrupt_tile`, `tile_io`, `dataset_mismatch`, `bad_manifest` | проблемы с данными |
  | `invalid_profile`, `invalid_request`, `cancelled` | — |

## Как работает поиск

* **Чтение тайлов** строго по FORMAT.md: проверки §17 при открытии, поиск секций по тегу, пропуск неизвестных тегов, отказ при `version_major ≠ 1`. Поля EDGE читаются по смещениям §7, массивы — прямо из mmap. `CRDGTile.validate()` выполняет полную проверку (`cord-route info --validate`).
* **Привязка** — ближайшее ребро по алгоритму §12 (кольца ячеек сетки). Если точка ближе радиуса к границе тайла, ищется и в соседних тайлах. Учитываются только рёбра, проходимые хотя бы в одну сторону при данном профиле. Ребро делится виртуально в точке проекции: длина частей считается по геометрии, `gain/loss` — пропорционально длине.
* **A\*** с бинарной кучей (lazy deletion). Состояние хранится в плотных массивах на каждый тайл, сброс между этапами — через generation stamps. Стоимость атрибутов предвычисляется в таблицу по `attr_index`, поэтому в горячем цикле нет словарей и аллокаций. Соседние тайлы подгружаются лениво; если тайла нет, ребро считается тупиком, а id тайла попадает в `missing_tiles`.
* **Эвристика**: `h = haversine(узел, цель) × 1.0 × (1 − 1e-6)`.
  Обоснование: (1) все costfactor в .brf проходят через `max 1.0` (в `shortest_way` это `1 + accesspenalty ≥ 1`), остальные слагаемые стоимости ≥ 0 — `validate()` отклоняет отрицательные штрафы. Значит, ребро стоит не меньше своей длины при любых параметрах JSON. (2) `length_m` — сумма haversine по геометрии, она не меньше great-circle-хорды между концами. (3) Great-circle-расстояние — метрика, поэтому `h` допустима и монотонна, и закрытые узлы не переоткрываются. Множитель `1 − 1e-6` покрывает округление `length_m` до f32 (на реальных тайлах `length_m/хорда ≥ 1 − 6e-8`). Тест `astarMatchesDijkstra` сравнивает A* с Дейкстрой на случайных графах.
* **Промежуточные точки**: этапы считаются последовательно и склеиваются.

## Профиль

`RoutingProfile` — Codable. JSON содержит только изменяемые ключи, остальные берутся из `hiking-mountain`. Ключи BRouter пишутся как переменные в .brf, расширения Cord лежат в объекте `"cord"`. Булевы значения можно писать как `0/1`.

```sh
cord-route profile --dump cord-mountain > my.json      # полный JSON с текущими значениями
cord-route route ... --profile my.json --set SAC_scale_preferred=2 --set cord.ford_way_cost=500
```

Встроенные профили:
* **`hiking-mountain`** — точный перенос `hiking-mountain.brf` с его дефолтами, для сравнения с BRouter. Обратите внимание: в .brf `consider_elevation = false`, то есть BRouter по умолчанию **не берёт плату за набор высоты**.
* **`cord-mountain`** — дефолт приложения: та же логика плюс `consider_elevation`, `SAC_scale_limit 4`, `SAC_scale_preferred 2`, жёсткий запрет выше T4, штрафы за trail_visibility, броды, informal/seasonal и крутизну, запрет via_ferrata, учёт `oneway:foot`, fence/wall закрыты.

### Соответствие .brf

| .brf | здесь |
|---|---|
| `SAC`, `SAC_scale_access`, `SAC_scale_penalty` (K1/K2 в степени) | `CostModel.brouter`, один к одному (`mtb:scale` в тайлах нет → SAC 0 без sac_scale) |
| `ispaved/isunpaved/ismuddy/istrack/ismainroad`, `tracktype/surface/wet_penalty`, `Offroad_factor_for_road`, `nonpath_penalty`, `rawcostfactor` по highway, `nonhiking_route_penalty`, `costfactor/uphill/downhillcostfactor` с `max 1.0` | то же |
| `accesspenalty` (`defaultaccess/bikeaccess/footaccess`) | то же; `bicycle/vehicle/motorroad/sidewalk` в тайлах нет → считаются отсутствующими |
| запрет | costfactor ≥ 10000 (в .brf: «9999 — самая плохая, но разрешённая, 100000 — запрет») |
| `---context:node`: `initialcost 1000000` для закрытого барьера, снимается `nodeaccessgranted` на туристском маршруте | `cord.blocked_barrier_cost` при `BARRIER_BLOCKS_FOOT`, кроме рёбер туристских маршрутов; fence/wall без тегов BRouter пропускает → `cord.block_fence_wall` |
| `consider_noise/river/forest/town`, `route=ferry`, `turncost`, `initialcost_value`, `iswet`-логика для `sidewalk` | данных нет; при дефолтах .brf эти слагаемые равны 0 |

**Особенность BRouter, которая перенесена как есть:** sac_scale выше `SAC_scale_limit` даёт `1 + 9000`. На пути, не входящем в туристский маршрут, это умножается на `1 + hiking_routes_preference` = 1.2 и получается ≥ 10000, то есть путь **запрещён**. На пути из туристского маршрута получается 9001, путь разрешён, но очень дорог. Тест `sacLimit` это проверяет.

**Высоты (эквивалент буферов BRouter).** В BRouter `StdPath` копит `ehbu/ehbd += ±Δh − dist·cutoff`, сливает их выше `elevationpenaltybuffer`/`elevationmaxbuffer` и берёт плату `up/downhillcost` за каждый слитый метр. Доля слива определяет вес `up/downhillcostfactor`. Состояние буфера зависит от пройденного пути, поэтому A* в BRouter не точен. Здесь та же логика применяется к каждому ребру отдельно:

```
upEx = max(0, gain − upCutoff·L)        downEx = max(0, loss − downCutoff·L)
upW  = clamp(upEx/(reduce·L), 0, 1)     downW = …,  при upW+downW > 1 нормируются
cost = L·(cfUp·upW + cf·(1−upW−downW) + cfDown·downW) + uphillcost·upEx + downhillcost·downEx (+ штрафы)
```

На длинном подъёме буфер BRouter насыщен, и результаты совпадают точно. Не моделируется «долг» буфера в 5–10 м, переходящий между рёбрами. Его роль (не учитывать мелкие неровности DEM) выполняет гистерезис 5 м, который конвейер уже применил к `gain_m/loss_m` (это порт фильтра BRouter). Значения `elevationpenaltybuffer` и `elevationmaxbuffer` читаются, но на стоимость не влияют. `elevationbufferreduce` задаёт, как быстро включается `uphillcostfactor`.

**Время — функция Тоблера**, как в BRouter в пешем режиме (`validForFoot=1`): `v = 6·exp(−3.5·|s+0.05|)` км/ч по отрезкам линии. Уклон `s` берётся не как сырой `Δh/Δd` отрезка, а из буфера высот BRouter (`StdPath.calcIncline`, v1.7.10): `buf += Δh`; если `|buf| > 3 м`, он сдвигается на ∓3 м; `buf' = (buf + shift)·exp(−d/100) − shift`; `s = (buf − buf')/d`. Перепады в пределах ±3 м уклоном не становятся, бо́льшие размазываются примерно на 100 м. Тоблер выпуклый, поэтому шум DEM на коротких отрезках с сырым уклоном систематически удлинял время (на 300 маршрутах медиана +5.5% к BRouter, после перехода +0.2%). Буфер обнуляется на каждой промежуточной точке, потому что BRouter строит каждый участок отдельно. Где у точки нет высоты, `Δh = 0`. Скорость `vmax` задаётся параметром `cord.walking_speed_kmh`.

**Набор и сброс в сводке** считаются через `filteredAscent` по склеенным высотам точек всего маршрута. Порог задаёт `cord.ascent_hysteresis_m`, по умолчанию 10 м: так BRouter 1.7.10 считает `filtered ascend` трека (FORMAT.md §11). Этот порог действует только на сводку. `gain_m`/`loss_m` рёбер в тайлах, которые идут в стоимость, посчитаны конвейером с 5 м и не меняются. Для сравнения есть и суммы по рёбрам (`gain_edge_sum_m`).

### Параметры (дефолты hiking-mountain / cord-mountain)

| ключ | дефолт | смысл |
|---|---|---|
| `consider_elevation` | false / true | плата за высоту выше cutoff; без него cutoff 1.5 % и плата 0 |
| `uphillcostvalue`, `downhillcostvalue` | 7 | метров стоимости за метр высоты выше cutoff |
| `uphillcutoffvalue`, `downhillcutoffvalue` | 3 (%) | уклон, ниже которого высота бесплатна |
| `elevationbufferreduce` | 1.0 (%) | при каком превышении cutoff полностью включается up/downhill costfactor |
| `elevationpenaltybuffer`, `elevationmaxbuffer` | 5, 10 | см. выше (не используются) |
| `SAC_scale_limit` | 3 / 4 | выше — штраф `SAC_access_penalty` (см. особенность BRouter) |
| `SAC_scale_preferred` | 1 / 2 | предпочитаемая сложность |
| `SAC_K1`, `SAC_K2` | 0.05, 0.6 | основания штрафа ниже/выше предпочитаемой сложности: (1+K)^Δ − 1 |
| `SAC_access_penalty` | 9000 | — |
| `hiking_routes_preference` | 0.2 | множитель 1+x для путей вне туристских маршрутов |
| `Offroad_factor`, `path_preference` | 0 | см. комментарии .brf |
| `shortest_way`, `iswet`, `allow_steps`, `cost_of_unknown` | 0, 0, true, 2 | — |
| `cord.max_sac_scale` | 6 / 4 | жёсткий запрет (работает и в `shortest_way`) |
| `cord.trail_visibility_penalty` | 0… / [0,0,0.1,0.5,1,2] | добавка к costfactor: excellent…no |
| `cord.ford_way_cost`, `cord.ford_node_cost`, `cord.stepping_stones_node_cost` | 0 / 300, 300, 50 | разовая стоимость, м |
| `cord.allow_via_ferrata` | true / false | — |
| `cord.respect_oneway_foot` | false / true | — |
| `cord.informal_penalty`, `cord.seasonal_penalty` | 0 / 0.1, 0.2 | добавка к costfactor |
| `cord.steep_penalty`, `cord.steep_threshold_permille` | 0 / 0.5, 500 | добавка при max-уклоне ребра выше порога (окно 60 м) |
| `cord.blocked_barrier_cost` | 1 000 000 | BRouter `initialcost` |
| `cord.block_fence_wall` | false / true | — |
| `cord.walking_speed_kmh` | 6 | Тоблер |
| `cord.steep_warning_permille` | 400 | порог предупреждения `steep` |
| `cord.ascent_hysteresis_m` | 10 | порог фильтра набора/сброса в сводке (только сводка, на маршрут не влияет) |

Расширения Cord не действуют в режиме `shortest_way`, кроме запретов.

## CLI

```
cord-route route   --tiles DIR --from LON,LAT --to LON,LAT [--via LON,LAT]...
                   [--profile NAME|FILE.json] [--set KEY=VALUE]... [--snap-radius M]
                   [--format geojson|gpx] [--out FILE] [--json [--segments]] [--pretty]
cord-route bench   --tiles DIR (--pairs FILE.csv | --random N [--seed S] [--min-km 15] [--max-km 30] [--bbox …]) [--runs 3] [--verbose]
cord-route info    --tiles DIR [--validate]
cord-route profile --dump NAME | --check FILE.json
```

* Координаты задаются как **lon,lat**, как `lonlats` в BRouter. Профиль по умолчанию — `cord-mountain`.
* `--out f.geojson|f.gpx` записывает трек; формат определяется по расширению или `--format`. С `--format` без `--out` трек идёт в stdout, а сводка — в stderr.
* `--json` выводит сводку одной строкой JSON в stdout. При ошибке тоже печатается JSON (`status: "error"`).
* Коды выхода: `0` ok, `1` прочие ошибки, `2` no_route, `3` point_too_far, `4` missing_tiles, `64` ошибка аргументов.
* Пары для `bench --pairs`: CSV `lon1,lat1,lon2,lat2`, строки с `#` пропускаются. `cold` — новый Router (тайлы и таблицы стоимости создаются внутри замера), `warm` — лучший из `--runs` повторов.

### Схема `--json` (schema_version 1)

Ключи отсортированы, числа округлены: координаты до 7 знаков, метры до 0.1, `duration_s` и `cost` до целых. Отсутствующее значение — `null`.

```jsonc
{
  "schema_version": 1, "status": "ok", "profile": "cord-mountain",
  "length_m": 17821.3, "gain_m": 1610.2, "loss_m": 1864.9,          // filteredAscent по всему треку
  "gain_edge_sum_m": 1671.0, "loss_edge_sum_m": 1917.0,             // суммы по рёбрам
  "duration_s": 28080, "cost": 50304, "min_ele_m": 2150, "max_ele_m": 3359,
  "point_count": 1784, "segment_count": 77,
  "waypoints": [{"input": [lon, lat], "snapped": [lon, lat], "distance_m": 293.0, "tile": "E076_N43"}],
  "legs": [{"start_index": 0, "end_index": 1783, "length_m": …, "cost": …, "settled_nodes": …}],
  "warnings": [{"kind": "steep", "start_index": 228, "end_index": 445, "length_m": 777.0, "detail": "up"}],
  "features": [{"kind": "mountain_pass|barrier|ford|stepping_stones", "index": 712, "detail": null}],
  "missing_tiles": [],
  "search": {"settled_nodes": 1938, "elapsed_ms": 10.9, "tiles_used": ["E076_N42", …]},
  "segments": [ … ]                                                  // только с --segments; поля как в GeoJSON
}
// ошибка:
{"schema_version": 1, "status": "error",
 "error": {"code": "point_too_far", "message": "…", "waypoint_index": 0, "snap_radius_m": 300, "nearest_distance_m": 537.1}}
// другие поля error: "leg" (no_route), "missing_tiles": ["E077_N43"] (missing_tiles)
```

`warnings[].kind`: `sac_t4_plus` (detail `T4`…), `sac_above_limit`, `poor_trail_visibility` (bad/horrible/no), `ford` (detail `way`/`node`), `stepping_stones`, `steep` (`up`/`down`), `via_ferrata`, `blocked_barrier` (тип барьера), `no_elevation`, `missing_tiles` (список тайлов). Индексы указывают на точки трека.

**GeoJSON**: FeatureCollection. Первый Feature — LineString всего маршрута (`[lon, lat, ele]`), в `properties` сводка и warnings. Затем по одному LineString на сегмент (`kind: "segment"`, поля `highway`, `sac_scale` 0–6/255, `trail_visibility`, `surface`, `tracktype`, `hiking_route`, `flags`, `gain_m`, `loss_m`, `avg_grade_percent`, `max_up/down_permille`, `grade_class` 0–4 = <5/5–10/10–15/15–25/≥25 %). В конце — Point для каждой путевой точки.

## Известные ограничения

* Высоты моделируются на каждом ребре отдельно (см. выше). На коротких волнистых участках возможны небольшие расхождения с BRouter.
* `gain/loss` частей ребра у точек привязки делятся пропорционально длине; `max_*` берутся от целого ребра.
* Нет данных для `consider_noise/river/forest/town`, ferry, `mtb:scale`, `sidewalk`, `bicycle/vehicle`.
* Подъём по Тоблеру считается по высотам OSM-точек (PELE): на очень коротких отрезках шум DEM может слегка увеличить время. BRouter поступает так же.
