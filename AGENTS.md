# PNS Map Scanner

- Общение с пользователем — по-русски.
- Это отдельное приложение и независимая ветка `map-scanner` без родителей
  из истории мини-игр. Восемь решателей остаются в `master`.
- Читайте `README_RU.md` и `PLAN.md` перед продолжением.
- Пользователь 13 декабря 2026 дал постоянное разрешение продолжать работу
  над сканером. Для уже разрешённых действий повторное согласие не требуется;
  перед конкретным ACT по-прежнему обязателен актуальный scope с точными
  командами и раскрытыми эффектами. Исторические single-run allowance не
  заменяют scope; все семь прежних capture-разрешений использованы.
- Исходные базы бота открываются только через SQLite `mode=ro` и
  `query_only=ON`. Не изменяйте их схему, данные или режим журналирования.
- База сканера имеет собственные application_id и schema marker.
- Настоящие строки игроков, базы, трафик и локальные пути не включаются
  в Git; тестовые данные только синтетические.
- CLI монитор структуры JSON проверен тремя отдельными 60-секундными
  живыми захватами: 38, 67 и 53 принятых JSON, без ошибок. В третьем
  найдена одна запись с совпавшими X/Y, уровнем и footprint, но вложенный
  serverId отсутствует. Регион и личность игрока ещё не подтверждены.
  Четвёртый захват остановлен внешним watchdog без штатного summary:
  получено 165 JSON-событий и 10 exact-name/XY/level соответствий; вложенные
  serverId/playerId/id отсутствуют. Не объединяйте их с другими записями.
  Строгий unique_match не ослаблен. Добавлена отдельная
  bounded RAM-сессия сравнения playerId: наружу только статусы и счётчики,
  одинаковые тела не считаются повторно; equality не подтверждает регион
  или контракт импорта. Закрытие потока terminal; смена flow/reference
  требует нового объекта. На том checkpoint весь набор — 228 тестов, exit 0.
  До первого ID-наблюдения неполное тело даёт waiting_for_complete_body
  без изменения baseline; после него неполная структура terminal.
  identity_profile показывает только типы семи полей отдельно во внешнем
  entry и его content, без подстановки ID/региона.
  Пятый захват штатно завершился по внутреннему deadline: 23 JSON,
  exit 0, duration_elapsed, pending 0; watchdog не сработал. Городских
  content[] не было, identity_profile в этом запуске не получен. Пользователь
  подтвердил, что карта была неподвижна; это вероятное объяснение, не факт причины.
  Шестой запуск штатно принял 146 JSON и дал 11 полных соответствий города.
  Во всех 11 отсутствовали все 14 проверяемых outer/inner identity-путей;
  ID-сессия invalidated / invalid_player_id с нулём наблюдений. Это live
  проверка профиля типов, а не подтверждение ID/региона. См. PROTOCOL.md.
  Добавлена отдельная flat_correspondence прямых корневых массивов кроме
  content: точное имя/X/Y, отдельная проверка уровня, только типы семи
  identity-полей. Это слабая диагностика; она не меняет city/session/БД.
  Седьмой живой запуск штатно принял 182 JSON: flat_correspondence во всех
  событиях no_match, matching_entries 0, профили пусты. В 12 полных
  соответствиях города все 14 outer/inner identity-путей снова отсутствовали;
  ID-сессия invalidated / invalid_player_id, наблюдений 0. Это не исключает
  другую форму или связь через обработчик клиента. Следующий шаг — поиск
  discriminator и явного контракта в уже имеющихся локальных материалах.
  Все семь разрешений на capture использованы; новый
  живой запуск требует отдельного scope.
  Listener запускается отдельным `python -m pns_map_scanner.monitor`, не
  вызовом `main()` из GUI: Windows Job принадлежит только процессу monitor.
  У monitor собственный monotonic deadline и bounded reader queue;
  stdout закрывает только reader. Summary содержит stop_reason:
  eof / duration_elapsed / failed / interrupted. Зависшее чтение проверено
  fake process; deadline с нормальным summary подтверждён пятым живым запуском.
- Пассивный монитор карты подключён к GUI и собственной БД (`players.db` в папке запуска); автоматические свайпы отложены для следующих этапов разработки по решению пользователя.
  `client_text` декодировал шесть согласованных TextAsset из hash-pinned
  CAB, exit 0, 77891 байт; тексты не исполнялись и хранятся только в work.
  Подтверждены client moduleId+cmd dispatch и root sid как enter-time
  контекст карты; enter очищает MapData перед update, move явно не очищает.
  CityData — заглушка; PlayerData относится к self DTO. Не ослаблять verifier.
  Отдельно разрешённый MapData декодирован: 1 TextAsset, 23287 байт, exit0.
  Для CASTLE клиент сравнивает внешний elemId с playerId. MapConfig прочитан:
  1 TextAsset, 21787 байт, exit 0; WorldMapElemType.CASTLE=2. Отдельный
  TileBuildingType.CASTLE=1 относится к другому enum. ElemId других типов
  не является общим ID игрока.
  MapData обновляет только переданные DTO; ключи — координатные, content.coords
  задаёт footprint одного DTO. Explicit delete сверяет elemId и elemType;
  eviction/omission не удаляют игроков из БД. overTime — локальный счётчик.
  Routing-чтение завершено: 2 TextAsset, 14204 байта, exit 0;
  Destination.MAP=801, Destination.WORLDMAP=19, MapType.WORLD_MAP=0.
  Это значения архивного клиента, не доказательство wire layout. Route
  в серверной 47-байтовой оболочке неизвестен; client29 offsets нельзя
  переносить на server47. Live-совместимость, регион города и единицы
  щита не подтверждены. Точный fixed lookup GameLuaCommand завершился
  missing_asset; расширения поиска или повтора не было. Затем bounded
  rb-only проверка metadata v31 завершилась guard 0 / script 0 и установила
  три выбранных типа: GameLuaCommand, GameFrameWork.LuaManager и
  GameFrameWork.Instruction. Подтверждены регистрация обработчиков,
  SimpleInstrSend с шестью параметрами и поля route/serverData у Instruction.
  Следующее точное чтение callsite metadata завершено: три типа, четыре
  метода, 20 параметров; guard 0 / script 0. Все три типа относятся к image 0
  с metadata label Assembly-CSharp.dll; это не найденный отдельный DLL.
  Порядок параметров сигнатуры не определяет порядок полей в wire.
  Это структурные metadata, без тел методов, native адресов или wire offsets.
  Один fixed native entry подготовлен как данные: guard 0 / script 0,
  50 649 184 байта, ELF64 little-endian ET_DYN AArch64, 10 program headers
  и 29 section headers. Нативный код не исполнялся, захвата не было.
  Первый bounded layout reader остановился на проверке section headers.
  Отдельная диагностика показала только две несовместимые с предположением
  reader аннотации stride у array sections; повреждение ELF не установлено.
  После review формата v2 завершился guard 0 / script 0: 10 program headers,
  25 разрешённых section labels, 29 dynamic records и один выбранный module
  marker. Найдены обычные RELA и PLT RELA; это ещё не сопоставление методов.
  Bounded data-only RELA mapping дал один поддержанный candidate module:
  16 577 method slots, 16 221 непустой pointer, два выбранных target mapping.
  Это уникальность только в разрешённом статически вычисленном pointer view;
  2356 relocation places остаются unresolved, raw fallback запрещён.
  Дополнительное подтверждение через массив из 66 modules не получено.
  Отдельная диагностика неизменённых array predicates завершена guard 0 /
  script 0: три module-pointer refs, 198 стартов, ни одного принятого.
  66 — проверенная гипотеза по metadata images, не установленное runtime
  количество и не основание угадывать другое. Bounded dynsym/entrypoint
  prerequisite завершён guard 0 / script 0: четыре load segments, 2663 symbols
  с null entry, 291 import-class и 2371 export-class; coverage только dynsym.
  Basic IDA RPC завершён guard 0 / client 0: два запроса с лимитом 128 дали
  по одной DCB data line и <no function>, не декодированные инструкции.
  Target close verified_absent, pending false, worker отсутствует; captured
  supervisor остановлен Ctrl-C, terminal exit 1, listeners 0. Затем local
  IDALib decode_insn завершён guard 0 / python 0: два фиксированных окна
  по 512 байт / 128 инструкций, всего 256; closed_without_save true. Helper
  прошёл 78 synthetic checks. Линейные окна не задают границы функций
  или полную семантику, control flow не прослеживался. Review этих окон
  выявил object stores/calls у candidate ctor; send slice не устанавливает
  receive-parser или wire layout. Прямой BL scan затем нашёл четыре site
  и три candidate method. Точный metadata lookup завершён guard 0 / python 0:
  три метода, 11 параметров. Для входящей цепочки выбран
  GameFrameWork.JuFeng.SocketConnection.ParseResponse с параметрами
  srcBytes/dataAvailable/outDest/outCmd; другие кандидаты — Lua constructor
  и AppFrame.SimpleInstrSend. Pointer brackets не доказывают границы функций
  или runtime registration. Первое окно ParseResponse на 489 инструкций
  остановилось на combined instruction size/address gate: wrapper exit 1,
  report_written false, closed_without_save true. Отдельная диагностика
  установила первый отказ на индексе 89: builtin int length/size равны 8,
  адрес совпадает, is_macro true, canonical mnemonic MOV. Это 8-байтовый
  macro result IDA, который строгий 4-байтовый gate правильно отклонил.
  Диагностика завершилась ожидаемым failure path и closed_without_save true;
  успешного decode/listing в диагностике нет. Затем v2 того же окна
  с macros disabled остановился на report_byte_limit, отчёт не создан,
  closed_without_save true; полного decode по этому запуску не заявлять.
  V3 после source/synthetic review завершился guard 0 / exit 0: 489 из 489
  инструкций, 1956 байт, window_fully_decoded true, failure_offset null.
  Отчёт содержит 252877 байт; macro before/setter/after true/true/false,
  closed_without_save true. Изменялось только состояние текущей временной
  IDA database; строгие 4-byte/address gates сохранены. Review существующего
  inbound отчёта выделил сохранённые входы, обнуление двух выходов, helper
  calls, записи двух результатов и их передачу candidate constructor.
  Это согласуется с metadata names, но ABI binding и wire offsets ещё
  не доказаны. Точный pointer/metadata lookup затем завершён guard 0 /
  script 0: пять targets, пять single-exact SocketByte methods — ReadInt,
  ReadByte, ReadDouble, ReadBoolean, CopyIn; всего четыре параметра.
  Return types остаются unresolved numeric runtime indices. Отдельный
  decode пяти grounded helper windows завершён guard 0 / exit 0: все пять
  fully true, failure null, 237 инструкций / 948 байт, отчёт 133779 байт.
  Macro after false, closed_without_save true; strict gates сохранены.
  Следующий шаг — semantic review существующих helper/caller отчётов;
  read widths/endian/cursor/wire offsets пока не заявлять. Brackets
  не границы функций.
  Native identity остаётся
  candidate-only; decoder и server47 route неизвестны. Код приложения
  и последний результат 297 тестов не менялись.
  Нового захвата после семи исторических запусков не было.
  Новые outer_element_profile и map_context_profile показывают только типы
  outer.elemId/elemType и root.mapType/mapId/sid для полного unique city
  correspondence. Старый identity14 сохранён; ID/регион не подставляются.
  Пока проверено синтетически; новый живой запуск не выполнялся.
  Последний набор — 368 тестов, OK, exit 0: 367 выполнены, один symlink
  test пропущен из-за прав Windows. В E-044—E-047 подтверждены предикат
  `GameLuaCommand.FlyErrorCode` (`int32(result) == 0` -> успех, иначе ошибка)
  и распаковка `zlib.ZOutputStream` (`header[42] & 1 == 1` -> RFC 1950 `zlib`)
  в `SocketConnection.ParseResponse`. В живом запуске E-048 впервые распакованы
  два кадра `19/4` (`worldmap_enter`) с `result_check=zero_success`,
  `map_type_check=world_map_candidate` и `root_sid_check=match`, а также 104
  полных `19/5` (`0` incomplete, 10 `unique_name_xy`). В E-049 офлайн по 39
  Lua-модулям клиента подтверждены миллисекундные единицы `content.shieldEnd`,
  а в `shield.py` и `window.py` добавлен офлайн-расчёт окончания щита с
  автоматическим переходом ячейки «Щит до» в «Нет» по истечении времени.
  В E-050 офлайн по `WorldMapNameLabelItem` подтверждено поле тега альянса
  `content.codeName` (при `unionId > 0`). Сессионный парсер карты
  `map_session.py` (`19/4 -> 19/5 -> 19/6`, `elemType == 2`,
  `outer.elemId -> player_id`, `codeName -> union_tag`, fail-closed сброс
  контекста) подключён к `stream.py`, `monitor.py --db` и панели живого захвата
  в `window.py` (с автоопределением `tshark.exe`, адаптеров Npcap через
  `GetAdaptersAddresses` и активного подключения игры). В E-051 пассивная
  60-секундная проверка на временной удаляемой БД подтвердила запись 620
  уникальных замков (`skipped=0`, `608/608` тегов альянса, корректное
  отображение щитов в `ScannerWindow`). Настроены запуск в один клик
  (`run-map-scanner.cmd` + локальный `.venv` через `pythonw.exe`), автоматическое
  создание и выбор `players.db` в папке сканера (с поддержкой смены рабочей БД
  и read-only импорта как из старой `PlayersDB.db`, так и из другой `players.db`),
  мгновенное применение фильтров и скрытие столбца «Наблюдение» по умолчанию.
  Этап автоматического обхода карты отложен для дальнейших разработок.
  Все одиннадцать прежних разрешений на live capture использованы; следующий live
  capture требует свежего scope. Не представляйте наблюдение за внешней БД
  как захват игрового трафика.
- Не запускайте repository scripts вне разрешённого scope с точной командой
  и раскрытыми побочными эффектами; ранее данное разрешение сохраняется.
  Используйте существующее окружение
  Python/PySide6, не устанавливайте зависимости без необходимости.
- Тесты: `python -B -X utf8 -m unittest discover -s tests -v`.
  Qt-тесты запускаются offscreen и создают только временные базы.
- `work/` игнорируется Git; локальные команды, scope и материалы текущего
  подключения остаются там. Сырые пакеты и значения JSON на диск не писать.
