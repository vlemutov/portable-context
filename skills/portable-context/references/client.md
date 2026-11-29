# Импорт с компьютера пользователя

Перед новой выгрузкой прочитай [controls.md](controls.md): правила отбора, категории файлов,
группы, журнал и обработка перенесённых сессий. Для первого запуска используй [onboarding.md](onboarding.md),
для уже созданной памяти — [connection.md](connection.md). Проверяй возможности сервера через
memory_status; используй согласованные версии сервера, клиента и скилла. Для отправки готового пакета по HTTPS проверь `capture_protocol.versions` (включает 2),
`capture_protocol.upload_enabled` и `capture_policy_v1`. Этот путь проверен на сервере 0.9.0.

`prepare` и `send` принимают `--policy PATH`, `--include-path PATH` (повторяемый) и `--agent NAME`.
Без `--policy` используется `PC_CAPTURE_POLICY` либо существующий `~/.portable-context/capture-policy.json`.
Неизвестный или некорректный файл правил не игнорируется. `--include-path` разрешает конкретный
служебный файл, но не отменяет правила проекта и не добавляет разрешённый корень файловой системы.
`discover` показывает все native-сессии внутри файла; `--session` выбирает только указанную сессию.
Новые события продолжающегося диалога при следующей сборке ожидаемы; старые записи не должны меняться
из-за времени выгрузки или переименования диалога. Для сохранения исполнителя укажи известное имя
агента, например `--agent Claude-Code`; это заявленная метка, не проверка личности.

Только для старых пакетов: если пакет собран в 0.5.0, сначала выполни одной строкой
`python -m portable_context.client upgrade-capture --package OLD --destination NEW`, затем отправь NEW.
Это исправляет объединение паспортов инструментальных результатов разных сообщений, сохраняя
исходные ID сообщений и уже захваченные байты. Старый пакет и исторические версии остаются доступны.

Пользователь выбирает диалоги обычными словами. Агент находит их локально, уточняет неоднозначный
выбор и выполняет команды. MCP сам по себе не получает доступ к истории клиента.

## Установка и подключение

Нужны Python 3.11+ и клиент на компьютере, где лежат файлы. Из проверенного checkout
установи его в приватную папку и подключи к уже созданной памяти:

~~~text
python deploy/client_setup.py --directory PRIVATE_CLIENT --config PRIVATE_STATE/client-https.json
~~~

**Выбор Python в Windows.** В PowerShell проверь `py -3 --version`. Если это Python 3.11 или новее,
запусти установщик из корня checkout:

~~~powershell
py -3 deploy/client_setup.py --directory PRIVATE_CLIENT --config PRIVATE_STATE/client-https.json
~~~

Если команда `py` недоступна, проверь `python --version`. Если вместо версии открывается Microsoft Store
или выводится версия ниже 3.11, укажи полный путь к установленному Python 3.11+.
В PowerShell путь с пробелами запускается через `&`:

~~~powershell
$python = 'C:\Path To Python\python.exe'
& $python --version
& $python deploy/client_setup.py --directory PRIVATE_CLIENT --config PRIVATE_STATE/client-https.json
~~~

Если подходящего интерпретатора ещё нет, установи Python 3.11+ для Windows с python.org и проверь версию в новом PowerShell.
Замени пример пути реальным. Для `connect` и `send` используй полный путь из поля `python`
в выводе установщика. Он указывает на окружение с установленными зависимостями клиента.

В браузере подтверди своим passkey права `openid offline_access memory:read memory:write`.
Клиент использует публичный `portable-context-desktop`, PKCE и зарегистрированный адрес возврата
`http://127.0.0.1:14881/callback`.
Если есть только адрес и паспорт памяти, запусти установку клиента без `--config`, затем:

~~~text
PYTHON -m portable_context.client connect --url https://EXAMPLE/mcp --workspace-id WORKSPACE_ID --profile PRIVATE_CLIENT/profile.json
PYTHON -m portable_context.client send --transport https --profile PRIVATE_CLIENT/profile.json --package PACKAGE
~~~

**Отправка в существующий проект.** Найди проект через `list_projects` в подключённой памяти,
сверь его название и подставь возвращённый `id` вместо `PROJECT_ID`. В PowerShell пример выглядит так:

~~~powershell
& 'PRIVATE_CLIENT\venv\Scripts\python.exe' -m portable_context.client send --transport https --profile 'PRIVATE_CLIENT\profile.json' --package 'PACKAGE' --project-id 'PROJECT_ID'
~~~

Этот выбор назначает проект всем диалогам пакета. Привязка хранится в каталоге на уровне диалога.
Поле `memory_project` внутри архивной записи отражает сведения на момент подготовки пакета.
Без `--project-id` явная привязка существующего диалога сохраняется. Для нового диалога
используются сведения о проекте из пакета. Если их нет, диалог попадает в категорию нераспределённых.
При докачке или проверке повторного импорта сохрани тот же `--project-id`.

`PACKAGE` — каталог с готовым manifest.json. Для диалога его готовит `prepare`, для выбранных
файлов проекта — `project-prepare`. Байты читает локальная программа. Достаточно передать агенту
путь, идентификатор памяти и итоговую квитанцию. Токены хранятся отдельно от профиля у текущего
пользователя. Для сервера нужны capture-v2 и возможность загрузки; клиент проверяет их до отправки.

После обрыва повтори ту же команду с тем же пакетом, проектом и профилем. Клиент продолжит
с подтверждённых сервером смещений. Проверь `complete`, ноль `remaining_transfers` и статусы
S3 в квитанции. При отзыве доступа повтори `connect` и ту же отправку. При сетевом тайм-ауте
проверь доступ к HTTPS-адресу из текущей сети и выход VPN.

Для локального процесса или старого SSH-подключения подходит прежний `client-config.json`.
Оба подключения можно проверить через `connect` для одного профиля; workspace_id должен совпасть.
При наличии обоих по умолчанию используется HTTPS. Для явного выбора stdio укажи `--transport ssh`.

## Доставка через нативные HTTPS MCP tools

Если хост умеет передавать локальные байты прямо в инструмент, доступен и следующий путь.
Для большого пакета из терминального агента используй CLI выше.

Подготовь **capture-v2** штатной командой `portable_context.client prepare` (или
`project-prepare` для выбранного проекта), с локальным отбором/проверкой секретов и паспортами.
Для собственных нормализованных записей доступен `portable_context.capture create`: агент
сам отвечает за отбор и проверку секретов до сборки. Manifest берётся из manifest.json
готового пакета, не конструируется вручную.
Проверь фактическую схему tools и `memory_status.capture_protocol` (версия 2):

1. `begin_capture_upload(manifest, project_id?, executor?, run_id?)`: manifest из пакета,
   стабильный run_id для текущей попытки. Сохрани возвращённые upload_id/run_id приватно.
2. `capture_upload_status(upload_id, offset, limit)`: пройди **все** страницы через next_offset.
   Для verified файлов не шли байты повторно; остальные продолжай с возвращённого offset.
3. `upload_capture_chunks(upload_id, chunks)`: каждый chunk содержит path из manifest,
   offset и content_base64. Не более 100 chunks и примерно 1 MiB байтов на запрос;
   используй запас, как CLI: куски 256 KiB, пакет до 512 KiB и 90 chunks.
4. `finish_capture_upload(upload_id, project_id?, run_id?)`: сохраняй те же IDs/выбор проекта;
   повторяй до complete=true, проверяя remaining_transfers, S3 и per-file причины.
   Если прогресс остановился, сохрани receipt, выясни причину и продолжи после исправления.

Не меняй файлы уже начатого пакета. При возобновлении проверь workspace ID и прежний run,
а не начинай заново с новыми идентификаторами. После завершения новая отправка того же пакета
может быть новым run наблюдения, но неизменные сообщения не должны создавать дубли.
Ни наличие URL, ни успешный OAuth-вход сами по себе не проверяют эту передачу файлов.

## Выбор и подготовка

```text
python -m portable_context.client discover --instance my-claude-computer
```

По умолчанию ищет `$CLAUDE_CONFIG_DIR/projects` либо `~/.claude/projects`. `--root` позволяет
задать иной каталог или конкретный JSONL. Показывай человеку названия и число записей, а не UUID.
Выбранные ID подставь в команду; повторяй `--session` для нескольких диалогов:

```text
python -m portable_context.client prepare --instance my-claude-computer --session SESSION_ID --destination /private/capture-001 --source-root /private/chosen-project
```

`--all` используется только при выборе всех найденных сессий пользователем. Субагенты показываются
отдельно и включаются явно. Имя instance сохраняй между выгрузками. Для перенесённых копий адаптер
объединяет совпадающие native UUID; при противоречии требует выбрать конкретный файл через `--root`.
Не выбирай копию только по дате изменения. Незавершённая последняя JSONL-строка откладывается.
Неизвестные типы сохраняются как служебные данные и перечисляются в отчёте, без угадывания смысла.

Для официального архива claude.ai добавь `--format claude-web --root /private/export.zip` к discover
и prepare. Выбор производится на компьютере; полный архив не отправляется. Вложения, для которых
экспорт не дал доступного локального пути, останутся явно недоступными.

По умолчанию проверка секретов блокирует сборку при совпадении. Можно выбрать `--secrets redact`:
известные совпадения в структурированном тексте заменяются пометками, подозрительные файлы и
бинарные payload не отправляются. Оригинальные сессии не изменяются. Персональные данные не
обезличиваются автоматически: помоги пользователю исключить ненужные диалоги/файлы до сборки.
Это эвристическая проверка, не гарантия отсутствия всех секретов. Нечитаемые/бинарные файлы имеют
явное состояние opaque/partial; объясни это при необходимости до передачи.

Доступные thinking-блоки по умолчанию исключены с подсчётом объёма; `--thinking archive` сохраняет
их отдельными объектами без включения в обычный поиск. Никакие скрытые данные не восстанавливаются.
Инструментальные вызовы/результаты сохраняются как отдельные payload, включая ID вызова.
Файлы Read/Write/Edit — ссылки на доступные сейчас байты; историческая версия файла из этого не следует.
Упоминание пути не даёт разрешение копировать диск. Выбирай узкие корни или точные разрешённые файлы.

## Доставка и проверка

```text
python -m portable_context.client send --profile /private/portable-context-client/profile.json --package /private/capture-001
```

Для назначения существующему проекту добавь `--project-id CATALOG_PROJECT_ID`. Новый пустой проект
можно создать через MCP `create_project`; временный диалог для этого не нужен.

Клиент проверяет версию протокола и workspace_id, передаёт только отсутствующие части, сверяет
контрольные суммы и импортирует файлы ограниченными порциями. При обрыве повтори ту же команду
с тем же пакетом. Следующую выгрузку создай в новой папке: неизменённые записи не получают новые
версии из-за времени сборки. В этой версии нет автоматически запущенного фонового наблюдения.

Результат и `last-delivery.json` различают доставку, доступность файлов, S3 и ограничения полноты.
Проверяй `complete`, `missing_at_capture`, `completeness`, `s3`. Даже `complete=true` подтверждает
импорт выбранного пакета, а не полноту исходного аккаунта. `list_capture_receipts` возвращает
отчёты с другого клиента. `check_memory` — сводка, фильтр issue_type и страницы offset/limit.
Сначала показывай человеку итог и причины пропусков, затем переходи к выбранному обогащению.

Старые capture-v1 принимаются сервером напрямую через `import_file_capture`; новая MCP-доставка
использует capture-v2. Обновление сервера делается после резервной копии тем же deploy/setup.py install,
без новых облачных ресурсов. Переподключи MCP в уже открытых клиентах после обновления.
# Client additions in 0.7

Project folders are independent evidence, selected by an explicit root→project binding. Follow
[recovery-and-folders.md](recovery-and-folders.md) for `project-preferences`, `project-preview`,
`project-bind`, `project-bindings`, `project-prepare`, and normal resumable `send`.
The assistant includes approved bindings in subsequent user-requested exports; `prepare` for
conversations alone does not implicitly scan folders. Discovery exposes Claude project `memory_roots`.
Referenced temporary outputs/scripts may now be captured; privacy policy and source-root checks win.
Update the server before using folder capture; reconnect MCP after upgrading client/server/skill.
