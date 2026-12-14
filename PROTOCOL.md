# Наблюдаемая структура JSON карты

Состояние на 13 декабря 2026: обезличенные итоги живых проверок, правила
`verification.py` и статический разбор архивного клиента. Ниже исторические
checkpoint отделены от последующих результатов. Это словарь наблюдений
одного выбранного потока и статических связей, а не полный контракт импорта.
Значения игроков, адреса подключения и сырые сообщения здесь не хранятся.

## Выбор записи города

Проверяется только цепочка `$:object → $.content:array → entry:object →
entry.content:object`. В одном entry должны одновременно совпасть точное
`content.playerName`, внешние `x`/`y` и `content.cityLevel` с эталоном.
Имя не очищается от тегов, не меняет регистр и не нормализуется. `coords`
не заменяет внешние координаты. Только полное тело с единственным таким
соответствием даёт `unique_name_xy_level` и профили типов. Неоднозначность,
неверный entry или лимит подавляют профили.

E-008 дал **11 событий** такого соответствия. Во всех совпали также
проверяемая клетка в `coords` и следующий профиль одной выбранной записи:

| Путь относительно entry | Наблюдение |
| --- | --- |
| `x`, `y` | Внешние строгие целые координаты совпали с эталоном |
| `content.playerName` | Точная строка совпала с эталоном |
| `content.cityLevel` | Строгое целое значение совпало с эталоном |
| `content.coords` | Массив объектов со строгими целыми `x`/`y`, содержит клетку эталона |
| `content.unionId`, `content.shieldEnd` | `number` |
| `content.hasShield`, `content.hadFire` | `boolean` |

Во всех 11 выбранных записях отсутствовали **все 14** проверяемых путей:
`id`, `playerId`, `userId`, `uid`, `serverId`, `regionId`, `kingdomId`
отдельно во внешнем entry и отдельно в его `content`. Это отсутствие
в этих записях данного запуска, а не доказательство отсутствия ID у города
во всех сообщениях. Профиль выдаёт только типы, без сохранения значений.

Строгая проверка дополнительно требует `content.serverId`. Здесь он
отсутствовал: регион остался `unconfirmed`, строгого `unique_match` нет.
Сессия сравнения читает только `content.playerId` выбранной записи; она
перешла в `invalidated / invalid_player_id` с нулём наблюдений. Другой слой,
`id`, имя, координаты или соседняя запись не становятся fallback.

## Агрегатная форма не связывает соседние объекты

В E-008 общий каталог путей содержит `$.content[].content.playerId:number`,
`serverId:number`, `id:number|string` и поля других массивов. Каталог
объединяет формы разных элементов и сообщений: наличие этих путей не
означает их наличие в выбранном городе или совместное присутствие в одном
entry. Три другие candidate occurrences совпали по имени и `serverId`,
но имели иные координаты и не содержали `cityLevel`; их регион и ID
нельзя переносить в запись города. Неизвестные имена ключей скрыты как
`{*}`; по такому агрегату нельзя восстановить точную связь сущностей.

В E-007 городского `root.content[]` не было: все 23 тела дали
`invalid_shape`, профили отсутствовали. Карта была неподвижна по сообщению
пользователя; это возможное объяснение, причинность не установлена.

## Проверенные границы и ограничения

- E-008 штатно остановлен внутренним deadline примерно через 60 секунд:
  `exit 0`, `duration_elapsed`, watchdog не сработал. Приняты 146 JSON,
  отклонённых JSON 0, pending 0. Два результата `incomplete` относятся
  к ограниченному verifier, это не два отклонённых JSON.
- **2079 candidate occurrences** — повторные проверки элементов;
  **11 событий соответствия** — не число уникальных городов и не
  доказательство независимых серверных снимков. Одинаковый профиль типов
  не доказывает равенство значений. Каталог ограничен 32 формами; в E-008
  было 33 вытеснения, поэтому сохранённый каталог не исчерпывает все формы.
- Кандидатная 47-байтовая оболочка и ограниченная TCP-сборка работали
  в проверенном потоке. Это не спецификация всех сообщений или версий
  игры. Непрозрачные тела не превращаются в JSON поиском вложенных скобок.
- Ни идентичность/стабильность ID, ни привязка региона не установлены.
  Единицы серверного `shieldEnd` неизвестны; одноимённое поле legacy-БД
  не подтверждает их. `hasShield` и `hadFire` отражают наблюдаемые типы,
  а не доказательство текущего состояния после этого сообщения.
- Не установлено, является сообщение полным snapshot или delta.
  Отсутствие объекта не означает удаление. Прямой импорт в `PlayerStore`,
  объединение по имени/координатам и очистка записей пока не обоснованы.

## Следующий offline шаг

Реализован отдельный диагностический `flat_correspondence`: только прямые
поля элементов непосредственных корневых массивов, кроме `content`.
Точное имя и X/Y дают слабый `unique_name_xy`; уровень проверяется отдельно.
Все совпадения по всем массивам считаются до проверки уровня; дубли дают
`ambiguous_match`, неверный уровень — `level_conflict`. Профиль при лимите,
неоднозначности или конфликте пуст; наружу не выходят имена массивов,
индексы или значения. Допустимый профиль — только типы семи известных
identity-полей выбранного flat entry. Этот результат не изменяет city
correspondence, strict matching, canonical ID session или БД.

Общие ошибки размера/глубины/JSON подавляют разбор. Собственные лимиты:
128 root fields, 64 элемента на массив, 4096 sibling elements всего.
Сканирование не зависит от порядка ключей; вложенные структуры не обходятся.
Городской `content` проверяется независимо: слабый результат не отменяет
его incomplete или неоднозначность. Диагностика прошла synthetic tests
и отдельную живую проверку E-010. Она проверяет совместность полей в flat
entry, но сама по себе не устанавливает связь flat entry с городом.

В E-010 приняты 182 JSON без ошибок; все 182 flat-результата —
`no_match`, `matching_entries=0`, уровень `unconfirmed`, профиль пуст.
В 12 событиях одновременно было полное `unique_name_xy_level` города
и flat `no_match`. Во всех выбранных городах снова отсутствовали все
14 outer/inner identity-путей; ID-сессия `invalidated / invalid_player_id`,
наблюдений 0. Это отсутствие совпадения по конкретным путям данного
запуска, а не доказательство отсутствия иной связи в протоколе.
2823 candidate occurrences не являются уникальными городами.

Завершение E-010 штатное: `duration_elapsed`, `exit 0`, 60.042 секунды,
pending 0, watchdog не сработал. Каталог 32 формы с 22 вытеснениями;
сохранённый ограниченный набор из 51 формы не полон.

В уже имеющихся локальных клиентских/протокольных материалах найти точный
message discriminator и обработчик массивов карты: отличить тип города
от сущностей с `playerId`/`serverId`, определить документированную связь
entry с ID/регионом в том же сообщении либо отдельный подтверждённый ответ
города. Агрегатных путей E-008 для такой связи недостаточно.

Для любой найденной связи сначала зафиксировать её контракт синтетическими
fixtures. Отсутствие fallback уже проверено на городе без ID рядом с flat
записью с ID/регионом. Узкий разбор discriminator потребует дополнительных
проверок его доказанной связи, без объединения по одному имени. Повторное
сравнение отсутствующих outer-полей не даст новых сведений; смена логики
импорта и новый живой захват в этот offline шаг не входят.

E-011: в выполненном точечном поиске существующих читаемых артефактов
обработчик карты и такая связь не найдены. Индекс Unity содержит пути
worldmap-ресурсов, metadata — названия WorldMapController, WorldMapData
и WorldMapUpdateManager; их наличие не определяет структуру сетевого
сообщения. Найденный читаемый playerName-обработчик относится к дуэли
карт. Поиск ограничен прежними текстовыми выгрузками, индексами и
metadata-строками; APK/CAB не извлекались, базы и трафик не читались.
Это ограничение поиска, а не доказательство отсутствия обработчика.

На историческом checkpoint E-012 проверка метаданных обнаружила
шесть length-prefixed записей: CommandCenter, CityData, MapCommand,
WorldMapController, WorldmapCommand и PlayerData. Длины, выравнивание
и границы проверены, суммарно 77 891 байт. Содержимое не декодировано,
message discriminator и связь города с ID/регионом пока неизвестны.

На следующем историческом checkpoint был подготовлен data-only reader
`client_text`: закреплённый SHA CLI, ограниченное чтение, уникальность
каждой записи, XOR-0x5d/strict UTF-8 и полная проверка до записи в новый
каталог. 30 synthetic tests вошли в набор из 258: 257 выполнены успешно,
один symlink test пропущен из-за прав Windows, exit 0. Reader не запускался
на реальном CAB; нужен отдельный согласованный offline scope.

E-014 — последующий согласованный static decode завершён: guard exit 0,
точный SHA совпал, извлечены все шесть записей (77 891 байт), decoder exit 0.
По CommandCenter dispatch определяется парой instruction.moduleId/cmd.
MapCommand регистрирует Destination.MAP enter1/move2; WorldmapCommand —
Destination.WORLDMAP assigned enter4/move5. Числовые Destination и wire
decoder не входили в эти шесть текстов; последующее routing-чтение приведено
ниже. Нельзя объявлять конкретный JSON ответом одной команды только
по content или одному opcode.

Оба enter-обработчика внутри проверки FlyErrorCode и ожидаемого mapType
задают контекст MapData через корневые mapType/mapId/sid. Это объясняет
путь контекста карты в клиенте; не доказывает регион владельца города,
тип/диапазон sid или его наличие в каждом move. Общий fallback root.sid
в verifier из этого не следует. Enter очищает MapData и передаёт root
content в UpdateTileInfoList; move обновляет его без явной очистки.
Семантика tile keys, merge/delete и неполных полей находится в MapData.
Отсутствие объекта в ответе не является подтверждённым удалением из БД.

Соседние armys/teams/npcArmys обрабатываются отдельно. CityData — заглушка;
PlayerData описывает self playerDto и не связывает его ID с city entry.
Единицы щита и связь города с ID по этим текстам неизвестны. Исходники,
точные строки, хеши и диаграмма сохранены только в локальном ignored case.
Прямой импорт и существующие строгие проверки не менялись.

На следующем checkpoint fixed map-data profile прошёл 267 тестов: 266
успешных, один symlink skip из-за прав Windows, exit 0. После отдельного
согласия выполнено чтение MapData, описанное далее.

## MapData: тип объекта, ID и кэш — 13 декабря 2026

E-015 / offline E-003: guard exit 0, SHA совпал, decoder exit 0, один
MapData TextAsset, 23 287 байт. Текст прочитан как данные; не исполнялся.
Для этой архивной версии клиента подтверждены следующие отношения:

- Для типа `MapConfig.WorldMapElemType[CASTLE]` внешний `elemId` сравнивается
  с `playerId`; перемещение собственного города также сравнивает его с
  self playerDto.playerId. Это явный мост для установленного типа замка.
- На этапе чтения MapData числовой CASTLE ещё не был установлен; последующий
  MapConfig подтвердил WorldMapElemType.CASTLE=2. Другие типы, включая
  UNION_FORT, тоже используют elemId, поэтому универсального преобразования
  elemId в playerId нет.
- UpdateTileInfoList обновляет только переданные DTO. Ключ кэша считается
  из X/Y, а не из ID. Непустой content.coords задаёт клетки footprint
  одного DTO; без него используется внешний anchor X/Y. Присваивается
  целый DTO, не выполняется слияние отдельных полей. Изменение footprint
  само по себе не доказывает очистку прежних клеток.
- Явное удаление сверяет elemId и elemType с кэшированным DTO по anchor,
  затем очищает его footprint. Обычный update вне области игнорируется.
  Выгрузка области и отсутствие объекта в массиве не удаляют игрока из БД.
- overTime присваивается из локального возрастающего MapEleDtoSn. Это
  порядковый номер обновления, не серверная дата и не TTL. Манипуляция
  sysProtects не определяет единицы shieldEnd.

Существующие типовые агрегаты скрывали неизвестные имена ключей: из них
нельзя восстановить наличие или значения elemId задним числом. Wire
module+cmd, соответствие текущей игре и регион ещё требуют проверки.
Строгий verifier, canonical ID session и PlayerStore не изменены.

Для следующей обоснованной проверки добавлены только типовые профили:
outer_element_profile содержит outer.elemId/outer.elemType выбранного
entry, map_context_profile — root.mapType/root.mapId/root.sid этого тела.
Они формируются только для полного уникального name/XY/level
correspondence, отдельно от неизменённых 14 identity-путей. Отсутствие,
неоднозначность, неполные данные и ошибка JSON оставляют профили пустыми.
Неизвестные ключи и значения не выводятся; root.sid не заменяет регион,
elemId не заменяет playerId. Общий каталог теперь сохраняет эти пять
названий как проверенные метки путей, также без значений.

На checkpoint подготовки диагностики и MapConfig profile весь набор
составлял 288 тестов: 287 успешных, один Windows symlink skip, exit 0.
На тот момент MapConfig ещё не читался; завершённый результат ниже.
Новая живая проверка профилей не выполнялась.

## MapConfig и routing — 13 декабря 2026

Завершено чтение MapConfig как данных: 1 TextAsset, 21 787 байт, exit 0.
WorldMapElemType.CASTLE=2. Отдельный TileBuildingType.CASTLE=1 принадлежит
другому enum и не определяет тип map entry. Вместе с MapData это даёт
статическую связь elemType=2 → CASTLE → внешний elemId как playerId
для этой архивной версии клиента. Применимость к текущему трафику
ещё не проверена; verifier и импорт эту связь пока не используют.

Отдельное routing-чтение завершено: 2 TextAsset, 14 204 байта, exit 0.
Установлены Destination.MAP=801, Destination.WORLDMAP=19 и
MapType.WORLD_MAP=0. Вместе с обработчиками это определяет статические
пары module/cmd: MAP enter=(801,1), move=(801,2); WORLDMAP assigned
enter=(19,4), move=(19,5). На этом статическом checkpoint пары ещё
не были сопоставлены с wire заголовком; move-only E-041 описан ниже.

В scanner candidate47 decoder теперь извлекает unsigned big-endian
`module_id` из `[16:20]` и `command_id` из `[20:24]`, связывая маршрут
со своим полным телом одним проходом. Header целиком не сохраняется.
Stream сохраняет эту связь в событиях, монитор явно выводит профиль
`candidate_47_byte` и статус `unconfirmed`. Это кандидатная диагностика,
описанная в E-040 ниже. В последующем E-041 numeric 19/5 и совместимые
DTO paths наблюдались в полных кадрах; success policy и контекст не установлены.
Offsets destination/command в клиентской 29-байтовой оболочке относятся
к другому направлению и не переносятся на server47. По одному cmd или
форме content маршрут не получает подтверждённую семантику. Регион
города и единицы серверного щита неизвестны.

Следующим обоснованным static candidate стал GameLuaCommand: MapCommand
и WorldmapCommand явно наследуются от него. После guard exit 0 точный
fixed TextAsset lookup завершился missing_asset, без расширения или
повтора. Это не доказывает отсутствие C#/native типа с таким именем.
Просмотренные тексты уже получают готовый Instruction и не показывают
его создание или сетевое декодирование.

Последующая bounded rb-only структурная проверка существующих metadata
завершилась guard 0 / script 0. Подтверждены magic и версия 31; прочитаны
ровно три выбранных типа, без исполнения клиентского кода:

- GameLuaCommand существует как тип без namespace; содержит четыре метода
  и не содержит полей. Найдены методы проверки результата и регистрации
  обработчиков, согласующиеся с Lua-вызовами.
- GameFrameWork.LuaManager содержит SimpleInstrSend с шестью параметрами.
- GameFrameWork.Instruction содержит 12 полей и 27 методов, включая
  конструктор с девятью параметрами и getters/setters. Структурно подтверждены
  поля moduleId/cmd, serverData, socket context и длины сообщения.

Это подтверждает типы и объявления членов; metadata method names не дают
bytecode, native адреса, порядок runtime-вызовов или wire offsets. Отсутствие
GameLuaCommand TextAsset не означало отсутствия этого типа.

Завершено отдельное точное callsite-чтение: guard 0 / script 0, три типа,
четыре метода, 20 параметров. Все три выбранных типа относятся к image 0
Assembly-CSharp.dll. Это метка image в metadata, а не обнаруженный
отдельный managed DLL на диске. У SimpleInstrSend подтверждены имена
moduleId, cmd, data, clientData, showLoading, duration; у конструктора
Instruction — mId, key, serverData, type, sysTime, clientData, isShowLoading,
duration, sName. Имена mId/key и порядок параметров сигнатуры не доказывают
назначение wire полей, их порядок или смещения.

Подготовлен один fixed native entry как данные: guard 0 / script 0,
один entry и один manifest. Проверены структурные признаки ELF64
little-endian ET_DYN AArch64, размер 50 649 184 байта, 10 program headers
и 29 section headers. Код не исполнялся, нового захвата не было.

Первый bounded layout reader остановился на section predicate. Отдельный
header diagnostic завершился guard 0 / script 0 и выявил только две array
stride annotations, которые противоречили предположению reader. Этот отказ
не доказывает повреждение исходного ELF. После review спецификации v2
завершился guard 0 / script 0: 10 program headers, 25 разрешённых section
labels, 29 dynamic records и один выбранный module marker. Структура
содержит обычные RELA и PLT RELA; packed relocation decoder на этом
основании не требуется. v1 и его отказ сохранены отдельно от результата v2.

Последующий bounded data-only RELA mapping дал один поддержанный candidate
module в статически разрешённом pointer view: 16 577 method slots,
16 221 непустой pointer, два выбранных target mapping для Instruction.ctor
и LuaManager.SimpleInstrSend. Это ещё не подтверждение полной runtime
регистрации: дополнительный массив из 66 modules не найден по проверенным
predicates, а 2356 relocation places остаются unresolved. Они отдельно
посчитаны и не заменяются raw pointer fallback. Уникальность candidate
относится только к этому ограниченному resolved view.

Отдельная диагностика неизменённых predicates массива modules завершена
guard 0 / script 0: три module-pointer refs, 198 стартов, ни одного
принятого. Первые отказы: 86 unmapped range, 57 name predicate, 55 unaligned
slot. Это первые препятствия каждого старта, не полный перечень его ошибок.
66 взято как гипотеза из metadata images; runtime или replacement count
не установлен. Отказы не доказывают повреждение ELF или отсутствие
регистрации, candidate mapping остаётся ограниченным статическим результатом.

Bounded dynsym/entrypoint prerequisite завершён guard 0 / script 0: четыре
load segments, 2663 dynamic-symbol entries, включая один null. Import-class
содержит 291 named GLOBAL/WEAK undefined entry, export-class — 2371 named
GLOBAL/WEAK regular-or-ABS entry с DEFAULT/PROTECTED visibility. Coverage
только dynamic-symbol-table-only; это не полный обзор возможностей бинарника.
Имена символов и native instructions этим reader не выдавались.

Basic IDA RPC завершён guard 0 / client 0. Два запроса с лимитом 128
инструкций каждый вернули <no function> и по одной однобайтовой DCB data
directive. Это не декодированные ARM64 инструкции или семантика методов.
Autoanalysis, decompile и определения code/functions не выполнялись.
Target close verified_absent, pending false, worker отсутствует; supervisor
остановлен Ctrl-C через captured terminal, exit 1, listeners 0.

Последующий local IDALib decode_insn завершён guard 0 / python 0 без
определения code/functions. Два фиксированных окна по 512 байт полностью
декодированы: 128 четырёхбайтовых инструкций в каждом, всего 256; статус
closed_without_save true. Helper прошёл независимый review и 78 synthetic
checks. Это fixed linear windows: control flow не прослеживался, границы
функций и полная семантика не установлены.

Review существующего отчёта выявил object stores/calls у candidate ctor.
Send slice не устанавливает receive-parser или wire layout. Прямой BL scan
затем нашёл четыре site и три candidate method. Точный metadata lookup
завершён guard 0 / python 0: три метода, 11 параметров. Для входящей цепочки
выбран GameFrameWork.JuFeng.SocketConnection.ParseResponse с параметрами
srcBytes/dataAvailable/outDest/outCmd; остальные — Lua constructor и
AppFrame.SimpleInstrSend. Metadata ownership подтверждён; native attribution
по pointer brackets остаётся кандидатным, без доказательства function extent
или runtime registration. Названия параметров сами по себе не задают wire.

Первое фиксированное окно ParseResponse на 489 инструкций остановилось
на combined instruction size/address gate. Wrapper exit 1; database opened
и closed_without_save true, report_written и success false. Отчёт
не создан. Отдельная диагностика установила первый отказ на индексе 89:
decode length и insn.size — builtin int8, insn.ea — точный builtin int
с запрошенным адресом; is_macro — builtin booltrue, canonical mnemonic MOV.
Сбой вызван 8-байтовым macro result IDA: length_is_four и size_is_four
false, остальные type/address predicates true. Строгий gate сохранён.
Диагностический failure path ожидаем; decode_success false,
closed_without_save true, listing или завершённого decode-отчёта нет.
Индекс даёт вывод о 90 decode-вызовах и 89 предыдущих 4-byte gate passes,
но отдельный call counter не записывался. Последующий v2 с macros disabled
в текущей временной database остановился на report_byte_limit: report false,
closed_without_save true; без completed report нет основания заявлять
полный decode этого запуска.

V3 после source/synthetic review завершён guard 0 / exit 0. Существующий
отчёт проверен Python JSON exact integers: 489 из 489 инструкций, 1956
decoded bytes, window_fully_decoded true, failure_offset null. Report bytes
252877 совпали со status. Macro before/setter/after true/true/false;
getter readback установил disabled, return setter не трактуется как успех
или прежнее состояние. Изменена только текущая временная database,
closed_without_save true; строгие 4-byte/address gates сохранены.
Это completed fixed linear decode, без доказательства function extent
или control flow. Review существующего inbound отчёта наблюдает
retained inputs, zeroed output destinations, helper-result stores и
передачу двух значений candidate Instruction constructor на alternatives.
Metadata names согласуются с обычным instance-method ABI чтением, но
этот отчёт отдельно ABI/IL2CPP binding не доказывает. Memory phrases,
branch conditions, helper read widths/endian/cursor/wire offsets не угаданы.

Точный pointer/metadata lookup завершён guard 0 / script 0: пять targets
имеют по одному exact static slot. Это GameFrameWork.JuFeng.SocketByte
ReadInt, ReadByte, ReadDouble, ReadBoolean и CopyIn. Только CopyIn
имеет параметры: dataBytes/startIndex/bytesLength/dataPos, четыре суммарно.
Return types — явно unresolved numeric runtimeTypeIndex, не type-definition
indices или разрешённые названия типов. Отдельный decode пяти grounded
helper windows завершён guard 0 / exit 0. Существующие JSON проверены
Python exact integers: пять fully true/failure null, 44/37/44/35/77
инструкций, суммарно 237 / 948 байт, report133779bytes совпал со status.
Macro after false, closed_without_save true; strict4byte/EA gates
и selected-byte readback сохранены. Semantic review existing helper/caller
reports pending; этот decode checkpoint не заявляет read widths/endian/
cursor/wire offsets. Candidate brackets — read bounds, не function extent,
runtime registration или wire proof. Native identity
остаётся candidate; decoder и связь серверного 47-байтового заголовка
с moduleId/cmd остаются неподтверждёнными. Приложение не менялось.

На этом историческом checkpoint полный набор составлял 297 тестов:
296 успешных, один Windows symlink skip, OK, exit 0; reader покрыт
54 synthetic tests. Следующий исторический итог приведён в E-040 ниже. Пользовательское
постоянное разрешение от 13 декабря 2026 сохраняется, но конкретный ACT
требует актуального scope с точной командой и эффектами. Все семь
исторических capture-разрешений использованы; нового захвата не было.

## Grounded `SocketByte` callee identities — 13 декабря 2026

После завершённого пятиоконного decode подготовлен и независимо проверен
bounded exact-pointer lookup. Helper сначала закрепил decode-отчёт по размеру
и SHA-256 и сверил все 237 инструкций и десять фиксированных BL/B site tuple;
затем прочитал только закреплённые ELF и metadata. Guard завершился exit 0,
lookup — exit 0; создан локальный ignored JSON размером 5645 байт. Сырые
пакеты и пользовательские базы не читались.

В пределах выбранной статической module candidate таблицы `27968888` имеет
один pointer candidate для `GameFrameWork.JuFeng.SocketByte.GetData`
(metadata token `100679558` / `0x06003F86`, три параметра `pos/len/isString`);
`27968340` — один candidate для `SocketByte.ArrayReverse`
(token `100679554` / `0x06003F82`, один параметр `bytes`). Обе
идентичности — static candidates: optional module-array corroboration
остаётся false, значит runtime registration не установлена. Metadata return
types остаются unresolved runtimeTypeIndex, а не resolved CLR type names.

Три tail-branch цели `40403688`, `40404104`, `40404912` и copy helper
`41058468` не получили exact pointer в этом выбранном модуле. Это строго
ограниченный no-match, а не отсутствие методов во всём ELF: другие модули,
ближайшие указатели и raw relocation fallback не проверялись. Pointer brackets
для двух найденных кандидатов равны 124 и 244 байтам и служат только
exclusive read limits, не границами функций. Следующий предложенный шаг —
fixed-window IDALib decode только этих двух кандидатов. Этот decode выполнен и
описан ниже; имена по-прежнему не доказывают поведение, endian, ABI или wire layout.

## Bounded `SocketByte` candidate windows — 13 декабря 2026

После отдельного helper review и scope guard выполнен decode только двух
ранее точно сопоставленных read brackets. Закреплённый `decode.json` имеет
размер 53 773 байта и SHA-256
`5618d976c93654926541bd169093bb9dbc530848d6a94c92bc94ead76f5cf96c`;
`status.json` — 267 байт, SHA-256
`53f50cf7f2bedcdfe68f931f99f2851d0f004a7d771b9bbe578a9c03ec2d5ed4`.
`SocketByte.ArrayReverse` (VA 27968340, file offset 27951956, 124 bytes)
декодирован как 31/31, `SocketByte.GetData` (VA 27968888, file offset
27952504, 244 bytes) — 61/61. Макросы database: before/setter/after
true/true/false; база закрыта без сохранения. Состав выходов и границы
действия приведены в [E-029](work/map-client-text-20261213/evidence/E-029.md).

В фиксированном окне `GetData` зафиксировано 10 прямых `BL` site и 8
уникальных target VA: `20407204`, `20407224`, `20407368`, `20407496`,
`20407788`, `27968068`, `41058468`, `41100592`. Отдельный bounded lookup
для точного pointer equality только в выбранной статической module candidate
таблице завершён и описан ниже; тела целей не читались. Декодирование линейное: flow не
прослеживался, bracket — не граница функции. Эти данные не устанавливают
runtime registration, ABI, endian, parser, серверный header или wire offsets.

## Exact identities for `GetData` calls — 13 декабря 2026

Независимо проверенный helper сначала сверил закреплённый decode-отчёт
и все десять BL site tuple, затем выполнил поиск только восьми точных
адресов в выбранной таблице. Guard и helper завершились с exit 0.
Результат: один локальный JSON, 5123 байта, SHA-256
`51736ead5441ff2b1aa360b2aef5f93e56c498267173c6b1a37fb0e5edb95813`.
Независимый review подтвердил счётчики и хеш.

VA `27968068`, file offset `27951684`, slot `16250` соответствует одному
точному static candidate `GameFrameWork.JuFeng.SocketByte.get_tempByte`: token
`100679547` / `0x06003F7B`, ноль явных параметров. Return runtimeTypeIndex
`7536` остаётся unresolved. Остальные семь адресов не имеют exact pointer
только в этой выбранной таблице; другие модули или тела не проверялись.
`registered_module_array_confirmed=false`; это не runtime proof. Предел
следующего указателя в 104 байта не является границей функции. Подробности и
точные команды — [E-030](work/map-client-text-20261213/evidence/E-030.md).

При сверке исправлены прежние ошибки записи hex tokens и количества
параметров `GetData`/`ArrayReverse`; исходные JSON не менялись. Review
сохранённых ParseResponse/reader/GetData/ArrayReverse инструкций выполнен
и описан ниже. Формат server47, порядок байтов и контракт импорта городов
остаются открытыми.

## Review сохранённых инструкций — 13 декабря 2026

Сверены только существующие JSON caller, пяти reader/helper окон, двух
окон `GetData`/`ArrayReverse` и exact identities `GetData`. Хеши и размеры
закреплены в [E-031](work/map-client-text-20261213/evidence/E-031.md).
Два независимых review согласуются с отдельной локальной проверкой:
guard 0 / verifier 0; четыре отчёта, пять byte accesses, 12 conditional
branches, четыре cursor updates и 10 caller calls. ELF, metadata, игра,
трафик и базы не читались; новых инструкций не декодировали.

Согласованная цепочка обращений поддерживает обозначения object `+32`
как candidate cursor и `+40` как candidate bound. По raw words установлено:

| Candidate reader | Шаг / запись cursor | Bounds branch VA / raw word | Условие / target VA |
| --- | --- | --- | --- |
| ReadInt | +4 / 27969544 | 27969508 / `5400026C` | signed `B.GT` / 27969584 |
| ReadDouble | +8 / 27969896 | 27969860 / `5400026C` | signed `B.GT` / 27969936 |
| ReadByte | +1 / 27970068 | 27970036 / `5400018C` | signed `B.GT` / 27970084 |
| ReadBoolean | +1 / 27970220 | 27970184 / `5400018C` | signed `B.GT` / 27970232 |

Сравнивается 32-битная сумма cursor+step с `+40`; signed GT не доказывает
проверку отрицательных значений или переполнения. `ReadByte` дополнительно
имеет unsigned `B.HS` в 27970056 (`54000342`) после сравнения индекса
с длиной массива. В 27970020 слово `B9802008` задаёт `LDRSW`: чтение
четырёх байт с расширением знака в X8. В 27970064 `39408108` — `LDRB`,
один байт. Ширина X/W регистра сама по себе не определяет memory width.

В `ArrayReverse` слова `39407D8D`, `3940816E`, `3900816D`, `39007D8E`
при VA 27968416/420/436/440 задают соответственно `LDRB W13,[X12,#31]`,
`LDRB W14,[X11,#32]`, `STRB W13,[X11,#32]`, `STRB W14,[X12,#31]`.
Это побайтовый обмен противоположных элементов; loop использует длину
возвращённого массива. В `GetData` signed `B.GT` после `len` против 9
(27968968 / `540000AC`) и проверка младшего бита saved W3 отделяют
путь к `get_tempByte` от другой, unresolved цели. Длина scratch buffer
этим не установлена. `ReadInt`/`ReadDouble` передают conversion tails
`returnedArray.length−4/−8`, а не доказанный нулевой offset. Поэтому
reversal не устанавливает endian или разворот ровно requestedLen байт.

После сброса candidate cursor в 27978628 внутри `ParseResponse` подряд
идут ReadInt×4, ReadByte×2, ReadDouble×2, ReadBoolean и ReadInt: BL sites
27978656/664/676/696, 27978716/728, 27978740/752, 27978764 и 27978776.
Между ними нет caller jump. Если все helpers вернутся по наблюдаемому
успешному пути без скрытого изменения состояния, сумма шагов равна
`4×4 + 2×1 + 2×8 + 1 + 4 = 39`. Это условный прогресс внутреннего
буфера. Третий и четвёртый ReadInt записываются по сохранённым output
указателям в 27978688/708; их привязка к metadata outDest/outCmd по-прежнему
требует принятого instance ABI. Это ещё не offsets исходного TCP frame.

До этой цепочки есть CopyIn (27978616), отдельный source object из
`this+72` и destination object из `this+80`; cursor источника отдельно
продвигается в 27978652. Null checks 27978624/636 и canonical `B`
27978580 образуют предшествующие барьеры. **Caller JSON не содержит
raw_instruction_u32**; helper JSON содержит. Поэтому raw-word проверка
не уточняет условия canonical `B` у caller. Число 39 не является
доказательством 47-байтового заголовка; body boundary, framing success
path и endian пока не подтверждены.

В pre-copy участке source cursor сбрасывается в 27978460, затем
ReadInt вызывается в 27978488 и 27978548. Второй результат сохраняется
в W20 и передаётся CopyIn как W3; W4 получает source cursor. Это
поддерживает гипотезу двух 4-байтовых framing полей перед внутренними
39 байтами. Однако путь 27978508–540 уменьшает cursor на 3 перед
повтором первого чтения: выбранное начало кадра может быть позже
начала накопленного буфера. Проверка `8+39=47` остаётся гипотезой.
На этом checkpoint условия canonical `B`
27978468/27978504/27978532/27978580 ещё не были установлены; их
последующая точная проверка описана ниже. Copy contract остаётся открытым.

После report-only review выполнено описанное ниже восполнение четырёх
raw words из известного pre-copy участка caller. На этом историческом
checkpoint следующим шагом были copy contract, scratch length и numeric
conversion; код не менялся, полный набор оставался 297 тестов. Последующие
проверки и candidate route диагностика описаны ниже. Они не подключают
GUI/PlayerStore и не заменяют проверку текущего wire-контракта.

## Четыре pre-copy framing conditions — 13 декабря 2026

Отдельный scope ограничил анализ четырьмя словами из уже известного
окна caller. Helper прошёл независимый review и 80 synthetic decoder
checks; перед запуском проверены его хеш и scope guard. Старый caller
хранит `jump=false` даже у canonical `B`, поэтому этот flag не
использован для квалификации ветвей. Guard 0 / helper 0; создан один
JSON, 1303 байта, SHA-256
`6208dc93c16dcb2c475998a2bccfcec3c1fae54fdb4e8d61bcca244ca6d453e4`.
Независимая сверка результата пройдена.

| Site VA | Raw word | Condition | Target VA |
| --- | --- | --- | --- |
| 27978468 | `54002A0B` | signed LT | 27979812 |
| 27978504 | `54000140` | EQ | 27978544 |
| 27978532 | `54002B4B` | signed LT | 27979916 |
| 27978580 | `5400278B` | signed LT | 27979844 |

Перед двумя ReadInt проверяется минимум 8 единиц. Совпадение первого
результата с W21 ведёт ко второму чтению; иначе cursor после +4
уменьшается на 3, давая сдвиг candidate start на один. При остатке
меньше 8 поиск прекращается. Второй ReadInt даёт W20; если
`bound−cursor < W20` signed, путь в 27979844 возвращает cursor
на 8 и сохраняет остаток через CopyIn в объект `this+64`. Иначе
данные от текущего source cursor передаются CopyIn во внутренний
объект `this+80`, где начинается фиксированная цепочка.

Для выбранного начала `q` это поддерживает гипотезу: marker `q..q+4`,
length `q+4..q+8`, внутренний буфер с `q+8`, затем 39 единиц
фиксированного продвижения — условно `q+47`. Signed comparisons
сами по себе не исключают отрицательную длину. Copy-like target
41058468, scratch size, numeric conversion/endian и последующие
caller conditions ещё не доказаны; текущая server47 совместимость
проверяется отдельно. Полное восстановление parser не заявляется.

Исходный ELF проверен полным последовательным SHA-256 чтением;
отдельные анализируемые чтения составили ровно 16 байт. Новый decode,
metadata, runtime, игра, сеть, трафик и базы не использовались. Точные
команды и ограничения — [E-032](work/map-client-text-20261213/evidence/E-032.md).

## Getter scratch: cache и аргумент 10 — E-033

Fixed decode candidate getter VA27968068/off27951684 ограничен 104 байтами.
Guard 0 / helper 0; 19 synthetic tests, независимый result review, 26/26
инструкций. Database closed_without_save=true, macro after=false.
Вместе с прежними отчётами это подтверждает следующую локальную цепочку:

- X19 сначала сохраняет incoming X0; F8410E60 по VA27968112 — pre-index
  LDR X0,[X19,#16]!, после которого X19 указывает на this+16.
- Ненулевой cache возвращается напрямую. На пустом пути W1=10, а
  BL27968136 вызывает 20407368; результат сохраняется в this+16.
- Helper 20407120 получает адрес поля и результат; затем поле перечитывается.

Названия allocation-like и slot helper описывают только наблюдаемые роли.
Контракт 20407368, роль 20407120, referenced type и ширина элемента
не подтверждены. Даже возможное выделение длины 10 на пустом пути
не установило бы инвариант длины уже заполненного cache. Поэтому
scratch length=10 остаётся гипотезой; offset числового чтения, endian,
границы заголовка и совместимость с нынешним потоком из getter не следуют.

Следующий на том checkpoint fixed prefix 20407368/off20390984 имел
искусственный cap 32 байта, без заявления function extent и без
автоматического следования переходам. Его результат и отдельные проверки
конверсии/copy приведены ниже. Позднейшая candidate route диагностика
не подключает трафик к GUI/PlayerStore.

В E-034 отдельно декодирован 32-байтовый prefix 20407368: 8/8 позиций,
guard 0 / helper 0 после 24 synthetic tests. Raw 2A0103E1 в entry
сохраняет low32 аргумента W1 и zero-extends X1; raw 1400078B по
20407372 — unconditional B к 20415096/off20398712. Это tail forwarding,
без записи link. Следующие шесть линейных позиций не являются
fall-through entry и не доказывают принадлежность той же функции.
Результат: argument10 идёт дальше; actual length/type всё ещё неизвестны.
Отчёт 6067 байт, SHA-256
`326e763d7d75b01e83a1a361578e74ada3e7b275a12657556a7a97f38b979534`;
macro after=false, closed_without_save=true. Следующая цель 20415096
и conversion/copy prefixes требуют отдельного scope; автоматического
чтения перехода при этом запуске не было.

В E-035 завершён сгруппированный разбор пяти искусственных prefixes:
736 байт / 184 позиции после 10 synthetic tests, guard 0 / helper 0.
Все окна fully=true/failure=null; macros after=false, закрытие без сохранения.
Отчёт 107891 байт, SHA-256
`096569d1651f2a5d3110ef5cc480fb9353a8712522d8d52e39144a52b71f983f`.

На допустимом пути ReadInt conversion выполняет 32-битный LDR по
`R+32+SXTW(index)`. Boolean conversion читает один байт по такому же
адресу и формирует результат по условию nonzero; RET за пределом её окна.
Double entry вызывает 40403940, затем FMOV D0,X0 и RET; следующие
линейные позиции не являются fall-through entry. Allocation prefix
использует forwarded count в арифметике размера, но join/length-store
и return ещё не видны. Copy entry передаёт исходные аргументы в
19963340; видимые проверки и return не доказывают byte-preserving copy.

Эти результаты на checkpoint E-035 уточняли операции на успешных путях,
но не устанавливали полную длину/тип cached buffer, конечный double load,
copy contract или соответствие текущему wire. Новые зависимости
автоматически не читались. Последующие результаты и диагностическая
интеграция route приведены ниже; GUI/PlayerStore остаются неподключёнными.

## Reader tail: длина, double и аргументы copy — E-036

Три искусственных окна 256/164/512 байт разобраны одним запуском:
932 байта, 233/233 позиции, guard 0 / helper 0 после 14 synthetic tests.
Два независимых review сохранённых JSON подтвердили raw words, grounding
и пределы. Macros after=false, closed_without_save=true; в выходном
каталоге только инертный ELF и два JSON. Отчёт 131268 байт, SHA-256
`ee549588619d6f51b2c8ca1820978af613a5f1ae4d334f990a803f8423abcd5e`.

Allocation normal join 20415344 пишет исходный второй аргумент X20
в `[X21+24]` (STR по 20415352), затем возвращает X21 через X0
с RET 20415392. Это подтверждает count10 при пустом cache getter;
тип элемента и инвариант уже заполненного cache проверяются отдельно.

Double helper на видимом нормальном пути читает 64 бита по адресу
`R+32+SXTW(index)` без scale (40404032/36), затем RET 40404048.
Wrapper передаёт эти биты в D0. Поздние линейные позиции после RET
не входят в fall-through этого пути.

Copy helper готовит `X0=B+32+SXTW(j)`, `X1=A+32+SXTW(i)`,
`X2=SXTW(n)`; при A!=B вызывает 47115488, при A==B — 47115584.
Это устанавливает адреса и размер аргументов; последующий отдельный
lookup двух copy PLT-целей и двух allocation-целей описан ниже. Порядок
PLT entries не используется. Типы, полный copy contract, endian и
current-wire compatibility не подменяются предположением. В E-036
route/GUI/PlayerStore и код приложения не менялись.

## Exact symbol mapping и names — E-037—E-039

Первый bounded lookup четырёх PLT-целей прошёл guard, но остановился
с `symbol_not_supported_import` без отчёта. Повтора или расширения
не было. Отдельная диагностика E-038 сохранила строгую цепочку rawstub
→ aligned GOT address → unique exact JUMP_SLOT relocation → indexed
dynsym record. Она завершилась guard 0 / helper 0 и прошла независимый
result review. Содержимое GOT не интерпретировалось.

Причина первого отказа — третья выбранная запись: symbol383 определён
в section15, value20390168, size4. Остальные три записи имеют undefined
section и нулевые value/size. Это отказ предположения undefined-only,
а не отказ mapping или доказательство повреждения образца.

E-039 закрепил сохранённую числовую цепочку и тот же source hash, затем
прочитал только четыре exact dynstr name slices по 128 байт, всего 512.
Guard/helper завершились с exit 0 после семи synthetic tests; независимый
result review PASS. Новых stub/relocation/symbol-record или code reads
не было; defined value не прослеживалось.

| Выбранная PLT-цель | Статическое имя | Объявление |
| --- | --- | --- |
| 47115488 | `memcpy` | undefined |
| 47115584 | `memmove` | undefined |
| 47116928 | `il2cpp_array_element_size` | defined |
| 47115520 | `memset` | undefined |

Имена уточняют declared symbol identities, но не доказывают runtime
resolution, выполнение всех предшествующих tag/bounds gates или полный
native copy/cache contract. `il2cpp_array_element_size` не декодировался.
Статическое исследование на этом остановлено.

## Candidate47 route diagnostics — E-040

Под условием успешной сохраняющей copy/read цепочки сохранённые операции
поддерживают candidate module@16 и command@20 в 47-байтовой оболочке.
Числовые поля читаются как unsigned big-endian; это не безусловное
доказательство архивного runtime или текущего wire. Exact element type,
инварианты заполненного cache и все исключительные пути не установлены.

В приложении `CandidateRoute` с фиксированными profile/status и transient
`RoutedBody` связывают route и полное тело одним проходом. Stream events
сохраняют соответствие route/schema/verification; body-only adapters
остались совместимыми. Header целиком не сохраняется. Monitor выводит
только выбранные `profile=candidate_47_byte`, `status=unconfirmed`,
`module_id`/`command_id`; raw body/header не сериализуются.

Строгий verifier и глобальный сессионный body-digest baseline не менялись:
candidate route не устанавливает map context, playerId или регион и
не разделяет прежнюю ID-сессию на подтверждённые маршруты. GUI/PlayerStore
не подключены; на checkpoint E-040 новый live capture не выполнялся. Source review PASS,
69 focused tests и полный набор 310 тестов завершены успешно за 2.020
секунды: 309 выполнены, один Windows symlink skip, OK, exit 0.

Следующим этапом тогда была отдельно scoped пассивная сверка candidate
route и DTO; её результат E-041 приведён ниже. Совпадение с архивными
MAP/WORLDMAP числами не заменяет проверку результата и контекста.

## Move-only current-wire observation — E-041

Один отдельно scoped пассивный capture завершился штатно за 60.032
секунды: exit 0, duration_elapsed, watchdog не сработал. Принят 91 полный
candidate frame без framing/parser failure, pending 0; cleanup
подтверждён. Независимый result review сверил сохранённый aggregate, PASS.
Пользователь подтвердил только перемещения карты, без выхода и входа.
Поэтому этот run не проверяет enter и не устанавливает новый map context.

Candidate route 19/5 наблюдался 58 раз, в 33 группах форм; error=null,
truncated=false для всех этих событий. В 55 событиях сохранены пути
outer X/Y и nested playerName/cityLevel, а также hasShield:boolean и
shieldEnd:number. Это объединения путей внутри сообщения, не доказательство
полей в одном элементе массива или совпадения с одним городом. Новый
эталон в этом run не использовался; из type-only aggregate нельзя
восстановить сравнение значений.

Все 58 событий 19/5 содержат result:number, но значение успеха неизвестно.
Root sid/mapType/mapId paths для 19/5 не сохранены. Candidate 19/4 и 801
routes не наблюдались; факт движения согласуется только с архивным
WORLDMAP move candidate. Наличие nested playerId/serverId paths
в некоторых сообщениях не подтверждает их принадлежность городу:
elemType==2 и same-entry equality не проверялись. Identity, регион
и единицы щита остаются неизвестными; записи в GUI/БД не было.

## Same-entry diagnostics — E-042

Отдельный pure модуль map_diagnostics и интеграция stream/monitor
добавляют проверку связанных полей в одной записи. Route kinds 19/4, 19/5,
801/1, 801/2 классифицируются только как кандидаты. Архивный FlyErrorCode
делегирует GameLuaCommand, числовая success policy не установлена; поэтому
handler_success и context_authority всегда unconfirmed. Диагностика
не устанавливает map context, не меняет строгий verifier и не импортирует
данные в GUI/PlayerStore.

Выбор записи выполняется только в непосредственном root.content: точное
имя и внешние X/Y сначала определяют все совпадения. Уровень и elemType
не исключают дубли из этого подсчёта. Для одного совпадения отдельно
сравниваются cityLevel, elemType==2, положительный elemId, nested playerId
с elemId той же записи и nested serverId с эталоном. Root sid проверяется
отдельно и не заменяет отсутствующий serverId. Значения остаются в памяти;
результат содержит только статические метки и счётчик совпадений.

Статусы: no_reference, invalid_json, invalid_shape, incomplete, no_match,
ambiguous_match и unique_name_xy; последний сам по себе не подтверждает
уровень, тип города, регион или ID. Неполный обход, неверная запись либо
превышение лимитов запрещают однозначный результат. Вложенные массивы
и JSON-строки не используются как альтернативные источники записей.
Для move context_status всегда missing_context; result/mapId имеют только
типовую метку integer_unclassified, включая ноль и отрицательные числа.
Никакое значение result не объявляется успешным.

Финальная версия прошла независимый source review PASS. Focused suite:
78 тестов — 29 comparator, 27 stream и 22 monitor. Текущий полный набор
завершился за 2.097 секунды: 342 теста, 341 выполнен, один Windows symlink
skip, OK, exit 0. На checkpoint E-042 нового live capture после E-041 не было.

Диагностическая live сверка полей одной записи выполняется независимо от
success policy и не подтверждает полномочия контекста. Следующий статический
этап — predicate GameLuaCommand.FlyErrorCode. До импорта остаются identity,
регион, единицы серверного щита и условия обновления БД.

## Same-entry current-wire observation — E-043


14 декабря 2026, 00:01:46–00:02:46 МСК, завершён один пассивный run:
60.051 секунды, exit 0 / duration_elapsed, watchdog не сработал. 966 записей
дали 125 полных candidate47 кадров, 125 принятых / 0 отклонённых, pending 0,
synchronized=true; при начальной синхронизации пропущены 63 prefix bytes.
Все 125 событий сохранены в 119 группах отдельного aggregate без потерь.
Cleanup подтверждён; независимый result review PASS.


Candidate 19/5 наблюдался 64 раза: 59 no_match, два incomplete / array_limit,
три unique_name_xy. Во всех трёх совпадениях точные имя и outer X/Y
относятся к одной записи; уровень совпадает, elemType — integer 2, elemId
положительный. Это три сообщения, не доказательство различных тел или
стабильности ID. Все 14 проверяемых identity-путей выбранной записи
отсутствуют; nested playerId/serverId, root sid/mapType/mapId отсутствуют.
Прежняя ID-сессия: invalidated / invalid_player_id, observations=0.
Наличие playerId/serverId в другом элементе сообщения не даёт связи.


Пользователь сообщил выход/вход и перемещения, однако candidate 19/4 и 801
не наблюдались. Enter context не установлен. Result integer_unclassified;
handler_success/context_authority=unconfirmed, move missing_context.
GUI/БД импорт не выполнялся; private reference передан только stdin.
Следующий шаг — отдельно scoped статическая проверка FlyErrorCode;
потом enter context, identity/region/shield и правила допуска в хранилище.

## FlyErrorCode predicate и zlib-сжатие кадров — E-044—E-047

14 декабря 2026 выполнены четыре отдельно ограниченных offline-шага (`case-guard` exit 0):

- **E-044:** двухслотовое RELA-разрешение в закреплённом заголовке `Assembly-CSharp.dll`
  дало `GameLuaCommand.FlyErrorCode` (`slot 3631` -> `VA 22103840`) и
  `GameLuaCommand.FlyErrorCodeByCustomMid` (`slot 3632` -> `VA 22103852`).
- **E-045—E-046:** ограниченное линейное декодирование в IDALib (`closed_without_save: true`)
  показало, что обе обёртки переходят в `VA 22102228`, где:
  - проверка показа текста ошибки: `TST W22, W19, LSR #31` (`flyTxt != 0 && result < 0`);
  - итоговый предикат возврата: `CMP W19, #0` + `CSET W0, EQ` (`int32(result) == 0` -> `true`,
    любое ненулевое значение -> `false`).
  Вместе с Lua-переопределениями (`-10003` в `MapCommand`; `-27`, `-55`, `-10002` в
  `WorldmapCommand`) это задаёт числовую классификацию `result_check`: `zero_success`,
  `negative_error`, `positive_nonzero`, `out_of_range`.
- **E-046—E-047:** в `SocketConnection.ParseResponse` байт заголовка `header[42]`
  читается через `SocketByte.ReadBoolean` и проверяется `TBZ W28, #0`; при `bit 0 == 1`
  вызывается конструктор `zlib.ZOutputStream(MemoryStream)` (`VA 47111144`, `bufsize = 4096`,
  `compress = false`, `ZStream.inflateInit()`), подтверждённый типами `zlib.ZOutputStream`,
  `zlib.ZStream`, `zlib.Inflate` в метаданных. Это соответствует стандартному потоку
  RFC 1950 `zlib` (`wbits = 15`).
- **Обновление декодера и монитора:** `framing.py` поддерживает безопасную ограниченную
  распаковку RFC 1950 `zlib` при `header[42] & 1 == 1`; `stream.py` синхронизируется и на
  сжатых начальных кадрах; `monitor.py` выводит `opaque_frames`, `compressed_frames`,
  `decompressed_frames` в `summary` и использует расширенные ограниченные лимиты
  (`512 KiB`, `512` элементов массива, `32768` узлов) для крупных ответов карты.
  `handler_success` и `context_authority` остаются `unconfirmed` до живого наблюдения `19/4`.

## Живое подтверждение `19/4` (`ENTER_ASSIGN_MAP`) и `root.sid` — E-048

14 декабря 2026 выполнен один пассивный 60-секундный захват (`exit 0`, `duration_elapsed`,
`watchdog: false`, cleanup `tshark`/`dumpcap`/`TEMP` подтверждён):

- Принято `126` JSON-кадров (`0` отклонённых, `pending_bytes = 0`), из них `4` сжатых кадра
  (`header[42] & 1 == 1`) и все `4` штатно распакованы через RFC 1950 `zlib` (`decompressed_frames = 4`);
  `opaque_frames = 5` (несжатые не-JSON кадры).
- **`19/4` (`worldmap_enter`) наблюдался 2 раза** (в паре с двумя `19/6` `LEFT_ASSIGN_MAP`).
  Оба ответа имели распакованный размер свыше `64 KiB`, прошли полный обход без усечения
  (`truncated = false`) и подтвердили на живом проводе:
  - `result_check = zero_success` (`result == 0`);
  - `map_type_check = world_map_candidate` (`mapType == 0`);
  - `root_sid_check = match` (`root.sid` в `19/4` точно равен номеру региона карты!).
- **`19/5` (`worldmap_move`) наблюдался 104 раза** (`0` `incomplete`, `94` `no_match`,
  `10` `unique_name_xy`): во всех `104` кадрах `result_check = zero_success` и `root.sid`
  отсутствует (`root_sid_check = absent`), а во всех `10` совпадениях подтверждены
  `city_level_check = match`, `elem_type_check = castle_candidate` (`elemType == 2`),
  `elem_id_check = positive_integer` и `footprint_reference = contains`.
- Остающиеся проверки перед записью живого потока в `PlayerStore`: стабильность
  `outer.elemId` для `elemType == 2` и строгий автомат жизненного цикла контекста
  `19/4 -> 19/5 -> 19/6`.

## Единицы поля `shieldEnd` и офлайн-расчёт окончания щита — E-049

14 декабря 2026 выполнена ограниченная data-only проверка закреплённого CAB-архива
(`case-guard` exit 0, `inspect-client-shield-units-v2.py` exit 0, без исполнения
клиентского кода):

- Во всех `39` найденных Lua `TextAsset` клиента (`WorldMapWarManager`, `WorldMapNameLabelItem`,
  `WorldMapTileItem`, `WMCastleTile`, `CityBuffData`, `WMWonderNameLabel`,
  `WMSeasonBuildingNameLabel`, `WMWildWarFortTile`, `WMOverlordTile`, `WMRongWarFortTile` и др.)
  поле `content.shieldEnd` вычитается и сравнивается напрямую с `ServerTimeManager.instance.curTime`
  и `LuaTimeManager.systemTime` (Unix-время в **миллисекундах**), а разность `(shieldEnd - curTime)`
  делится на `1000` перед передачей в `TimeUtils.TimeToHHMMSS*`.
- Предикат активности щита в клиенте: `shieldEnd > curTime`; при `curTime >= shieldEnd`
  (а также `shieldEnd == 0`) щит считается неактивным / истёкшим.
- Таким образом, серверный `content.shieldEnd` и поле `shieldEnd` в legacy `PlayersDB.db`
  используют единую шкалу Unix-времени в миллисекундах (`shield_end_ms`).
- В `pns_map_scanner/shield.py` и `pns_map_scanner/window.py` реализован офлайн-расчёт
  состояния ячейки «Щит до»: при `shield_end_ms > now_ms` отображается местное время
  окончания (`ДД.ММ.ГГГГ ЧЧ:ММ:СС`), а при `now_ms >= shield_end_ms` секундомер окна
  автоматически переводит текст ячейки в «Нет» (с сохранением времени истечения в tooltip)
  и останавливает таймер, когда на странице не остаётся активных щитов.

## Сессионный парсер карты (`19/4 -> 19/5 -> 19/6`) и пассивная запись в `PlayerStore`

На основе подтверждённых контрактов (`E-014`, `E-015`, `E-046`, `E-048`, `E-049`) добавлен
модуль `pns_map_scanner/map_session.py` (`MapSession`, `MapSessionContext`, `MapSessionEvent`):

- **`19/4` (`ENTER_ASSIGN_MAP`):** принимает кадр только при `result == 0`, `mapType == 0`
  и положительном целом `root.sid`. Открывает активный контекст региона (`server_id = sid`)
  и извлекает из `root.content[]` только замки `elemType == 2` с положительным `outer.elemId`
  (`player_id = str(elemId)`), валидными `x`/`y`, непустым `content.playerName`, опциональными
  `cityLevel`, `unionId` (`> 0`), тегом альянса `content.codeName` (подтверждено офлайн в
  `E-050` по `WorldMapNameLabelItem`: `"[" .. content.codeName .. "]" .. content.playerName`
  при `unionId > 0`, с резервным `unionTag`), `unionName`, `shieldEnd` (Unix мс через
  `parse_wire_shield_end_ms`), `hasShield`, `hadFire`. Ошибка валидации или ненулевой `result`
  сбрасывают активный контекст (fail-closed).
- **`19/5` (`MOVE_ASSIGN`):** при активном контексте и `result == 0` извлекает замки
  `elemType == 2` с привязкой к текущему `server_id` контекста. Без активного `19/4` кадр
  игнорируется (`move_ignored_no_context`) и не подставляет регион. При `result == -10002`
  (переход клиента в город) контекст сбрасывается.
- **`19/6` (`LEFT_ASSIGN_MAP`) и `reset()`:** при `result == 0` или закрытии/ошибке потока
  `DiscoveryStream.close()` активный контекст очищается.
- **Интеграция без утечки значений:** `monitor.py --listen --db <scanner.db>` сохраняет
  извлечённые замки через `PlayerStore.upsert_players()` (`source = "live:worldmap"`),
  выводя в stdout только обезличенные счётчики (`status: "map_ingest"` и `summary.map_ingest`).
  `ScannerWindow` запускает монитор как отдельный дочерний процесс `QProcess` (изолированный
  Windows Job остаётся в процессе `monitor`) и автоматически обновляет таблицу при появлении
  новых или обновлённых записей.
- **Живая сквозная проверка (`E-051`):** 60-секундный пассивный прогон во временную БД
  (`exit 0`, `duration_elapsed`, `watchdog = false`, `temp_db_deleted = true`) принял `127`
  JSON-кадров (`2/2` `zlib` распакованы, `0` ошибок): `move_ignored_no_context = 4`,
  `enter_opened = 2`, `move_ingested = 114`, `left_closed = 2`. В `PlayerStore` сохранено
  `620` уникальных замков одного региона (`skipped = 0`, `620/620` с `player_id`, именем,
  уровнем и координатами; `608/608` замков с `unionId > 0` получили тег альянса из
  `content.codeName`; `39` активных, `296` истёкших и `285` нулевых щитов корректно
  отобразились в `ScannerWindow` с активным `shield_timer`).
