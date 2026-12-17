# GISParser Pipeline

**Многоагентная система сбора и подготовки данных для информационно-аналитической системы оценки потенциала развития территории за счёт туризма**

## Быстрый старт MVP

[Инструкция по запуску и форматам данных](docs/mvp.md) описывает локальный режим SQLite и Docker Compose с Celery, RabbitMQ и PostGIS. Для первой проверки в PowerShell достаточно Python 3.12 и учебного JSON из репозитория.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
.\.venv\Scripts\gisparser.exe run overpass examples/objects.json --territory demo --bbox 53 34 54 35
```

Команда создаст `gisparser.db`, сохранит два объекта, пропустит один повтор и поместит одну точку в карантин. Ниже описана целевая архитектура. Реализованный объём и ограничения версии 0.1 перечислены в [документации MVP](docs/mvp.md).

### Отдельный отчёт для демонстрации

```powershell
.\.venv\Scripts\gisparser.exe demo
```

Команда выполняет три задания на учебных данных и выводит путь к автономному `report.html`. В `results/` для каждого прогона создаются отдельная папка и ZIP с отчётом, Excel, CSV, GeoJSON и SQLite. [Как выгрузить свои задания](docs/mvp.md#экспорт-результатов).

## О проекте

GISParser - самостоятельная подсистема ИАС поддержки принятия решений при оценке экономического потенциала развития региона за счёт туризма. Она предназначена для автоматизированного получения, проверки, нормализации и территориальной привязки данных из разнородных источников с последующей загрузкой в PostgreSQL/PostGIS.

Основной принцип - специализация программных агентов с перекрёстным резервированием. При отказе исполнителя незавершённое задание должно быть передано другому совместимому экземпляру. Расчёт ИПРТ, многокритериальная оценка, прогнозирование и NLP-анализ относятся к отдельным подсистемам ИАС.

## Цели и задачи

- Получение статистики, описаний объектов и геоданных через API, HTML и файловые выгрузки.
- Унификация форматов, единиц измерения, территорий и периодов наблюдения.
- Проверка качества, выявление пропусков и дубликатов.
- Параллельное выполнение заданий и восстановление после отказа агента.
- Идемпотентная запись и сохранение происхождения данных для аудита.

## Источники данных

Ниже приведены кандидаты на подключение. Набор источников предполагаемый и может измениться в процессе.

| Источник | Планируемые данные | Предполагаемый доступ | Этап |
| --- | --- | --- | --- |
| [Росстат](https://rosstat.gov.ru/) | Туристические потоки, коллективные средства размещения, экономика регионов | XLSX, CSV, HTML | 1 |
| [OpenStreetMap](https://www.openstreetmap.org/) через [Overpass API](https://overpass-api.de/) | Достопримечательности, размещение, питание, дороги, остановки | HTTP API, JSON, геоданные | 1 |
| [Культура.РФ](https://www.culture.ru/) | Названия, адреса и описания культурных объектов | HTML при допустимости доступа | 1 |
| [ЕМИСС](https://fedstat.ru/) | Статистические показатели по территориям и периодам | Табличные выгрузки | 2 |
| [Открытые данные Минкультуры](https://opendata.mkrf.ru/) | Объекты культурного наследия и учреждения культуры | Доступные выгрузки | 2 |
| [Росаккредитация](https://fsa.gov.ru/) | Реестр классифицированных средств размещения | Доступные реестры и выгрузки | 2 |
| [Минэкономразвития](https://economy.gov.ru/) | Программы развития туризма, аналитические материалы | HTML, ссылки на документы | 2 |
| [Wikidata](https://www.wikidata.org/) | Идентификаторы, координаты и характеристики объектов | SPARQL, JSON | 2 |
| [Русская Википедия](https://ru.wikipedia.org/) | Описания территорий и объектов | MediaWiki API | 2 |
| [Правительство Брянской области](https://www.bryanskobl.ru/) | Региональные программы, сведения об инфраструктуре и проектах | HTML, ссылки на документы | 2 |

Первый этап предусматривает по одному файловому, геопространственному и HTML-коннектору; Проверка работоспособности механизма сбора и обработки геопространственных данных на примере получения туристических объектов из OpenStreetMap посредством Overpass API. PDF на начальном этапе сохраняются как ссылки или исходные файлы; извлечение текста из PDF и OCR не входят в обязательный объём прототипа.

| Группа критериев ИАС | Основные кандидаты |
| --- | --- |
| Туристические ресурсы | OSM, Минкультуры, Культура.РФ, Wikidata |
| Инфраструктура | Росстат, Росаккредитация, OSM |
| Транспортная доступность | OSM, ЕМИСС |
| Туристическая активность | Росстат, ЕМИСС |
| Социально-экономические показатели | Росстат, ЕМИСС, региональные органы власти |

Overpass не является независимым источником относительно OSM. Совпадающие сведения Росстата и ЕМИСС также не должны автоматически суммироваться. Отсутствие объекта в открытом источнике не означает его фактического отсутствия.

Для каждого источника задаются территориальный охват, периодичность, правила доступа, атрибуция, схема данных, тайм-ауты и ограничения нагрузки. Запрещено обходить ограничения доступа; при HTTP 429 учитывается Retry-After. До подключения проверяются условия использования и robots.txt для HTML-сбора.

## Общая архитектура

```mermaid
flowchart TB
    SR[Реестр источников] --> S[Планировщик]
    S --> DB[(PostgreSQL / PostGIS)]
    S --> R[Маршрутизатор]
    AR[Реестр агентов] --> R
    R --> Q[RabbitMQ / Celery]
    Q --> A[Специализированные агенты]
    A --> C[Коннекторы]
    C <--> EXT[Внешние источники]
    C --> P[ETL-пайплайн]
    P --> DB
    A --> AR
    M[Мониторинг и восстановление] --> DB
    M --> AR
    M --> R
    DB --> IAS[Аналитическая подсистема ИАС]
    DB --> NLP[Отдельный NLP-модуль]
```

| Компонент | Ответственность |
| --- | --- |
| Планировщик | Формирование заданий по источнику, территории, периоду |
| Маршрутизатор | Выбор совместимой очереди исполнителей |
| Брокер | Доставка сообщений и повторная доставка неподтверждённых сообщений |
| Агенты | Управление попыткой выполнения, загрузка, обработка, фиксация результата |
| Коннекторы | Особенности обращения к конкретному источнику и извлечения записей |
| ETL | Проверка, нормализация, привязка, устранение повторов |
| Хранилище | Исходные данные, результаты, история заданий и контрольные точки |
| Мониторинг | Heartbeat, состояние попыток, восстановление и метрики |

## Модель многоагентности и ограничения

Агент - программный исполнитель, запускаемый как отдельный процесс Celery worker с собственным идентификатором. Это централизованная модель, без LLM, самостоятельного создания агентов и прямого обмена сообщениями между ними.

| Тип агента | API | HTML | FILE | GEO |
| --- | --- | --- | --- | --- |
| ApiAgent | Основная | Резервная | - | - |
| HtmlAgent | Резервная | Основная | - | - |
| FileAgent | Резервная | - | Основная | - |
| GeoAgent | - | - | Резервная | Основная |

Матрица описывает возможные специализации, но не гарантирует совместимость конкретного задания. Агент должен поддерживать требуемый коннектор, формат, версию контракта и необходимые права доступа. API-доступ к геоданным не означает поддержку пространственной обработки обычным API-агентом.

Задание разбивается на независимые единицы: источник × территория × период, страница API, файл или пакет объектов. Для резервирования GEO требуется второй GeoAgent либо другой исполнитель с явно реализованной GEO-возможностью. Для отказоустойчивой конфигурации предлагаются два экземпляра каждого типа.

| Параметр | Проектное ограничение |
| --- | --- |
| Типы агентов | 4 |
| Экземпляры | 4 в базовом режиме; до 8 в испытаниях |
| Вычислительные узлы | 1 |
| Масштабирование | Ручное, запуск дополнительных процессов |
| Изменение специализации | Через конфигурацию и перезапуск |
| Отсутствие совместимого исполнителя | Ожидание, затем контролируемый отказ по сроку задания |

## Функциональная модель IDEF0

Функциональная модель отражает процессы формирования,
распределения и выполнения заданий, обработки и хранения
данных, а также восстановления после отказов агентов.

### Контекстная диаграмма A-0

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/IDEF0_A-0-dark.svg">
  <img alt="Контекстная диаграмма A-0" src="docs/diagrams/IDEF0_A-0.svg">
</picture>

### Декомпозиция A0

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/IDEF0_A0-dark.svg">
  <img alt="Декомпозиция A0" src="docs/diagrams/IDEF0_A0.svg">
</picture>

### Декомпозиция A3

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/IDEF0_A3-dark.svg">
  <img alt="Декомпозиция A3" src="docs/diagrams/IDEF0_A3.svg">
</picture>

[Редактируемый исходник диаграмм](docs/diagrams/GISParser_IDEF0.drawio)

## Многопоточность и управление нагрузкой

Многоагентность отвечает за распределение заданий, многопроцессность - за изоляцию исполнителей, многопоточность - за параллельные операции ввода-вывода внутри агента. Каждый экземпляр Celery worker запускается с `--pool=solo --concurrency=1`; внутри задания используется ограниченный `ThreadPoolExecutor`. Таким образом, агент выполняет одно задание одновременно, но может параллельно загружать его независимые части. CPU-нагруженные операции выполняются в отдельных процессах, а не масштабируются потоками Python.

| Параметр | Начальное значение |
| --- | ---: |
| THREADS_PER_AGENT | 4 |
| MAX_AGENT_INSTANCES | 8 |
| MAX_CONCURRENT_REQUESTS | 16 |
| MAX_REQUESTS_PER_HOST | 2 |
| REQUEST_TIMEOUT_SECONDS | 30 |
| WORKER_PREFETCH_MULTIPLIER | 1 |

При четырёх агентах доступно до 16 потоков загрузки, при восьми - до 32, но число одновременно разрешённых HTTP-запросов ограничено 16 глобально. Лимит источника может быть строже. Числа являются стартовой конфигурацией для испытаний, а не измеренной производительностью.

Глобальный RateLimiter использует общие разрешения с ограниченным сроком действия в PostgreSQL, получаемые атомарно; локальный семафор ограничивает пул одного агента. Разрешения освобождаются после запроса либо истекают после отказа. Частота запросов за интервал времени контролируется отдельно от количества одновременных запросов. При недоступности общего ограничителя новые запросы не начинаются. Для длительных операций требуется продление разрешения либо принудительный тайм-аут до истечения срока.

Сессия SQLAlchemy не передаётся между потоками. Общие изменяемые структуры защищаются блокировками; очередь результатов ограничена по размеру. Heartbeat и продление аренды задания выполняются независимо от рабочих потоков; зависание контролируется сроком выполнения задания и внешним наблюдением за процессом. Прототип не обещает безопасного принудительного завершения отдельного Python-потока.

## Отказоустойчивость

Цель - сохранить возможность завершения задания после отказа отдельного агента при наличии работающей инфраструктуры и совместимого исполнителя.

PostgreSQL хранит авторитетное состояние задания. RabbitMQ обеспечивает гарантированную доставку заданий «как минимум один раз»; повторные сообщения допустимы, повторные итоговые записи - нет. Публикация выполняется через транзакционный исходящий журнал: запись задания и события публикации в одной транзакции, отдельный диспетчер публикует событие с подтверждением брокера. Повтор публикации безопасен благодаря идентификатору задания и версии назначения.

При получении задания агент атомарно захватывает аренду (lease) с номером попытки и fencing token. Запись результата и контрольной точки допускается только владельцу актуальной аренды. Истечение аренды позволяет RecoveryManager отозвать попытку и через outbox направить задание в совместимую очередь. Повторно доставленное сообщение со старой версией назначения не запускает новую попытку. Это исключает конкурирующие записи от восстановившегося старого агента.

Для Celery предусматриваются позднее подтверждение (`task_acks_late`), устойчивые очереди, постоянные сообщения и обработка потери worker (`task_reject_on_worker_lost`); конкретное поведение при аварийном завершении solo-процесса проверяется интеграционными тестами. Подтверждение выполняется после фиксации результата либо безопасного перехода в состояние повторной попытки/ошибки. Бизнес-повторы контролируются состоянием в БД, а не одновременно независимыми механизмами Celery retry и RecoveryManager.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> QUEUED
    QUEUED --> RUNNING: Захват аренды
    RUNNING --> COMPLETED: Транзакция результата
    RUNNING --> RETRY_WAIT: Временная ошибка или истечение аренды
    RETRY_WAIT --> QUEUED: Новое назначение
    RUNNING --> FAILED: Неисправимая ошибка
    RETRY_WAIT --> FAILED: Исчерпаны попытки или срок
    COMPLETED --> [*]
    FAILED --> [*]
```

```mermaid
sequenceDiagram
    participant R as TaskRouter
    participant Q as RabbitMQ
    participant A as Основной агент
    participant D as PostgreSQL
    participant M as RecoveryManager
    participant B as Резервный агент
    R->>D: Записать назначение и outbox
    R->>Q: Опубликовать через диспетчер
    Q->>A: Доставить задание
    A->>D: Захват аренды и checkpoint
    Note over A: Процесс завершился аварийно
    M->>D: Обнаружить истечение аренды и отозвать попытку
    M->>R: Запросить новое назначение
    R->>D: Новая версия назначения и outbox
    R->>Q: Опубликовать новое назначение
    Q->>B: Доставить задание
    B->>D: Захват аренды и чтение checkpoint
    B->>D: Запись результатов и COMPLETED
    B-->>Q: Подтверждение
```

Повторная доставка исходного сообщения возможна независимо от показанной последовательности. Проверка версии назначения и аренды обязательна для каждого получателя. Контрольная точка должна быть переносимой между совместимыми коннекторами; при несовместимости повторяется атомарная задача целиком.

| Событие | Реакция |
| --- | --- |
| Завершение процесса агента | Отзыв истёкшей аренды, новое назначение |
| Зависание | Ограничение срока попытки, остановка процесса наблюдателем |
| HTTP 429, временные 5xx, сетевой тайм-аут | Повтор с задержкой, учёт Retry-After |
| HTTP 401/403, изменение схемы | Диагностика конфигурации, без бесконечных повторов |
| Некорректная запись | Карантин с причиной и исходным содержимым |
| Недоступность БД или брокера | Приостановка соответствующей операции и восстановление после доступности |
| Повтор доставки | Проверка версии, аренды и идемпотентного ключа |

| Настройка | Начальное значение |
| --- | ---: |
| Heartbeat | 10 с |
| Срок аренды без продления | 30 с |
| Проверка истёкших аренд | 5 с |
| Повторные попытки сверх первой | 3 |
| Начальная задержка повтора | 5 с |
| Максимальная обычная задержка | 120 с |
| Предельный срок задания | 15 мин (уточняется для крупных файлов) |

Retry-After может требовать более длительного ожидания; если оно превышает срок задания, фиксируется контролируемая ошибка. Параметры проверяются экспериментально.

### Границы отказоустойчивости

Одиночные RabbitMQ, PostgreSQL, управляющий процесс и физический узел остаются потенциальными точками отказа. Не предусмотрены кластеризация, автоматическая миграция между узлами и восстановление после полной потери диска. Недоступность самого источника не устраняется сменой агента. Гарантия exactly once не заявляется.

## ETL-пайплайн

```mermaid
flowchart LR
    E[Extract] --> P[Parse] --> V[Validate] --> N[Normalize] --> T[Territory mapping] --> D[Deduplicate] --> L[Load] --> A[Audit]
    V --> X[Карантин]
```

Исходный ответ и метаданные сохраняются для воспроизводимости; коннектор извлекает промежуточные записи. Далее проверяются обязательные поля, типы и диапазоны, унифицируются единицы и даты, устанавливается территориальный код, выявляются повторы. Неоднозначная территориальная привязка маркируется для проверки. Итоговые данные, происхождение и состояние задания записываются транзакционно. NLP получает текстовые документы отдельно и не выполняется внутри парсера.

## Классовая архитектура

Диаграммы описывают проектируемые интерфейсы Python. Наследование обозначает специализацию, композиция - владение компонентом, стрелка зависимости - вызов или использование. Методы показаны без деталей реализации.

### Модели заданий и конфигурации

```mermaid
classDiagram
    class SourceConfig {
        +str source_id
        +str name
        +str base_url
        +str connector_id
        +str connector_version
        +set required_capabilities
        +int timeout_seconds
        +float requests_per_second
        +int max_concurrent_requests
        +int update_interval_seconds
        +str auth_config_ref
        +bool enabled
    }
    class ParsingTask {
        +UUID task_id
        +str source_id
        +str territory_code
        +str period
        +dict parameters
        +set required_capabilities
        +str connector_id
        +str connector_version
        +TaskStatus status
        +int assignment_version
        +int max_retries
        +datetime deadline
    }
    class AgentInfo {
        +UUID agent_id
        +AgentType agent_type
        +set capabilities
        +set supported_connectors
        +str queue_name
        +AgentStatus status
        +datetime last_heartbeat
        +int max_workers
    }
    class JobAttempt {
        +UUID attempt_id
        +UUID task_id
        +UUID agent_id
        +int attempt_number
        +int fencing_token
        +datetime lease_until
        +datetime started_at
        +datetime finished_at
        +str error_code
    }
    class Checkpoint {
        +UUID task_id
        +str connector_version
        +dict cursor
        +str raw_payload_ref
        +datetime saved_at
    }
    SourceConfig "1" --> "0..*" ParsingTask
    ParsingTask "1" *-- "0..*" JobAttempt
    ParsingTask "1" *-- "0..1" Checkpoint
    AgentInfo "1" --> "0..*" JobAttempt
```

`TaskStatus`: PENDING, QUEUED, RUNNING, RETRY_WAIT, COMPLETED, FAILED. `AgentStatus`: ONLINE, BUSY, OFFLINE. Идентификаторы источников, коннекторов и территорий устойчивы между запусками.

### Управление заданиями

```mermaid
classDiagram
    class Scheduler {
        +SourceRegistry sources
        +TaskRepository tasks
        +TaskRouter router
        +create_tasks(now) List
        +schedule_updates(now)
    }
    class SourceRegistry {
        +dict configs
        +get(source_id) SourceConfig
        +get_active() List
    }
    class AgentRegistry {
        +DatabaseManager db
        +register(info)
        +heartbeat(agent_id)
        +get_compatible(task) List
    }
    class TaskRouter {
        +AgentRegistry agents
        +TaskRepository tasks
        +route(task, excluded_agent)
        +resolve_queue(task) str
    }
    class OutboxDispatcher {
        +TaskRepository tasks
        +MessageBroker broker
        +publish_pending()
    }
    class MessageBroker {
        +str broker_url
        +publish(message, queue)
    }
    class RecoveryManager {
        +TaskRepository tasks
        +TaskRouter router
        +int lease_timeout
        +detect_expired() List
        +recover(task_id)
        +schedule_retry(task_id)
    }
    class TaskMonitor {
        +AgentRegistry agents
        +RecoveryManager recovery
        +collect_metrics()
        +check_health()
    }
    class TaskRepository {
        +DatabaseManager db
        +create(task)
        +assign_and_enqueue(task, queue)
        +claim(task_id, version, agent_id) JobAttempt
        +renew_lease(attempt_id, token)
        +revoke_expired(task_id)
        +save_checkpoint(checkpoint, token)
        +complete(task_id, token, records)
        +record_failure(task_id, token, error)
        +get_pending_outbox() List
        +mark_published(event_id)
    }
    Scheduler --> SourceRegistry
    Scheduler --> TaskRepository
    Scheduler --> TaskRouter
    TaskRouter --> AgentRegistry
    TaskRouter --> TaskRepository
    OutboxDispatcher --> TaskRepository
    OutboxDispatcher --> MessageBroker
    RecoveryManager --> TaskRepository
    RecoveryManager --> TaskRouter
    TaskMonitor --> AgentRegistry
    TaskMonitor --> RecoveryManager
```

### Агенты и коннекторы

```mermaid
classDiagram
    class BaseAgent {
        <<abstract>>
        +AgentInfo info
        +ConnectorRegistry connectors
        +ProcessingPipeline pipeline
        +TaskRepository tasks
        +RateLimiter limiter
        +ThreadPoolExecutor executor
        +supports(task) bool
        +execute(task_id, version)
        +send_heartbeat()
    }
    class ApiAgent
    class HtmlAgent
    class FileAgent
    class GeoAgent
    class ConnectorRegistry {
        +dict factories
        +register(connector_id, factory)
        +resolve(connector_id, version) BaseConnector
    }
    class BaseConnector {
        <<abstract>>
        +SourceConfig config
        +RateLimiter limiter
        +fetch(task, checkpoint) RawPayload
        +parse(payload) List
        +validate_response(payload) bool
    }
    class ApiConnector {
        +request(url, params)
    }
    class HtmlConnector {
        +extract_html(payload)
    }
    class FileConnector {
        +read_file(payload)
    }
    class GeoConnector {
        +parse_geometry(payload)
    }
    class OverpassConnector
    class RosstatFileConnector
    class CultureHtmlConnector
    class RateLimiter {
        +DatabaseManager db
        +int global_limit
        +acquire(host, deadline)
        +release(permit_id)
    }
    BaseAgent <|-- ApiAgent
    BaseAgent <|-- HtmlAgent
    BaseAgent <|-- FileAgent
    BaseAgent <|-- GeoAgent
    BaseAgent --> ConnectorRegistry
    BaseAgent --> RateLimiter
    BaseAgent --> TaskRepository
    BaseAgent --> ProcessingPipeline
    ConnectorRegistry --> BaseConnector
    BaseConnector --> RateLimiter
    BaseConnector <|-- ApiConnector
    BaseConnector <|-- HtmlConnector
    BaseConnector <|-- FileConnector
    BaseConnector <|-- GeoConnector
    GeoConnector <|-- OverpassConnector
    FileConnector <|-- RosstatFileConnector
    HtmlConnector <|-- CultureHtmlConnector
```

Специализированный агент не реализует повторно сетевой протокол или формат данных: он использует зарегистрированный коннектор. Общий жизненный цикл находится в BaseAgent. Дополнительная специализация задаётся доступными коннекторами; новый источник обычно требует нового адаптера, но не нового типа агента. Очередь назначения выбирается из зарегистрированных совместимых экземпляров; резервная возможность не означает автоматической подписки на все очереди.

### Обработка и хранение

```mermaid
classDiagram
    class RawPayload {
        +UUID payload_id
        +str source_id
        +str content_ref
        +str content_hash
        +str media_type
        +datetime retrieved_at
        +dict metadata
    }
    class ProcessingPipeline {
        +DataValidator validator
        +DataNormalizer normalizer
        +TerritoryMapper mapper
        +Deduplicator deduplicator
        +process(records) List
    }
    class DataValidator {
        +dict schemas
        +validate(record) ValidationResult
    }
    class DataNormalizer {
        +dict unit_mapping
        +normalize(record)
    }
    class TerritoryMapper {
        +DatabaseManager db
        +resolve(record)
    }
    class Deduplicator {
        +generate_key(record) str
        +remove_duplicates(records) List
    }
    class RecordRepository {
        +DatabaseManager db
        +save_raw(payload)
        +upsert_batch(records, transaction)
        +save_quarantine(record, reason)
    }
    class DatabaseManager {
        +Engine engine
        +session_factory
        +create_session()
        +transaction()
    }
    ProcessingPipeline *-- DataValidator
    ProcessingPipeline *-- DataNormalizer
    ProcessingPipeline *-- TerritoryMapper
    ProcessingPipeline *-- Deduplicator
    TerritoryMapper --> DatabaseManager
    RecordRepository --> DatabaseManager
    RecordRepository --> RawPayload
    TaskRepository --> RecordRepository
    TaskRepository --> DatabaseManager
```

TaskRepository.complete координирует единую транзакцию проверки fencing token, записи результатов через RecordRepository и изменения состояния задания. При больших объёмах допустима пакетная фиксация с атомарным обновлением checkpoint и устойчивыми ключами.

### Выходные модели

```mermaid
classDiagram
    class Observation {
        +UUID record_id
        +str source_id
        +str territory_code
        +str indicator_code
        +str period
        +Decimal value
        +str unit
        +datetime retrieved_at
        +UUID payload_id
    }
    class TourismObject {
        +UUID object_id
        +str source_id
        +str external_id
        +str name
        +str category
        +str territory_code
        +Geometry geometry
        +dict attributes
        +UUID payload_id
    }
    class TextDocument {
        +UUID document_id
        +str source_id
        +str source_url
        +str title
        +str text
        +str territory_code
        +datetime retrieved_at
        +str content_hash
        +UUID payload_id
    }
    RawPayload --> Observation
    RawPayload --> TourismObject
    RawPayload --> TextDocument
    RecordRepository --> Observation
    RecordRepository --> TourismObject
    RecordRepository --> TextDocument
```

## Модель данных

| Таблица | Назначение / ключевые поля |
| --- | --- |
| sources | Конфигурация источников, условия использования |
| territories | Код, название, иерархия, геометрия |
| indicators | Код показателя, единица, определение |
| observations | Источник, территория, показатель, период, значение, измерения |
| tourism_objects | Источник, внешний ID, категория, геометрия |
| text_documents | URL, текст, хеш, территория, происхождение |
| raw_payloads | Исходный ответ или ссылка на него, хеш, время получения |
| ingestion_jobs | Параметры, статус, версия назначения, срок |
| job_attempts | Агент, номер попытки, аренда, fencing token, ошибка |
| checkpoints | Курсор и версия коннектора |
| ingestion_runs | Пакет загрузки, статистика, версия преобразований |
| agents | Возможности, очередь, heartbeat |
| outbox | Событие публикации, версия назначения, статус отправки |
| request_permits | Разрешения запросов и сроки действия |
| quarantine | Отклонённые записи и причины |

Ключ наблюдения включает источник, территорию, показатель, период и дополнительные измерения (например тип средства размещения). Ключ объекта - источник и внешний идентификатор; текстовая версия определяется источником, URL и хешем содержимого. Межисточниковое объединение объектов требует дополнительных правил сопоставления и не заменяет исходные записи. Даты публикации, наблюдения и получения различаются.

Пример условного нормализованного наблюдения:

```json
{
  "source_id": "example-statistics",
  "territory_code": "example-region",
  "indicator_code": "accommodation_capacity",
  "period": "2025",
  "value": 1250,
  "unit": "places",
  "retrieved_at": "2026-10-22T09:00:00Z"
}
```

## Предлагаемая структура репозитория

```text
GISParser/
├── README.md
├── .gitignore
├── .env.example
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── config/
│   ├── agents.yaml
│   ├── sources.yaml
│   └── limits.yaml
├── src/tourism_pipeline/
│   ├── main.py
│   ├── core/
│   │   ├── settings.py
│   │   ├── models.py
│   │   ├── enums.py
│   │   └── exceptions.py
│   ├── orchestration/
│   │   ├── celery_app.py
│   │   ├── scheduler.py
│   │   ├── source_registry.py
│   │   ├── agent_registry.py
│   │   ├── task_router.py
│   │   ├── message_broker.py
│   │   ├── outbox.py
│   │   └── recovery.py
│   ├── agents/
│   │   ├── base.py
│   │   ├── api_agent.py
│   │   ├── html_agent.py
│   │   ├── file_agent.py
│   │   └── geo_agent.py
│   ├── connectors/
│   │   ├── base.py
│   │   ├── registry.py
│   │   ├── api/
│   │   ├── html/
│   │   ├── files/
│   │   └── geo/
│   ├── processing/
│   │   ├── pipeline.py
│   │   ├── validation.py
│   │   ├── normalization.py
│   │   ├── territorial_mapping.py
│   │   └── deduplication.py
│   ├── storage/
│   │   ├── database.py
│   │   ├── repositories/
│   │   │   ├── tasks.py
│   │   │   └── records.py
│   │   └── migrations/
│   └── monitoring/
│       ├── task_monitor.py
│       ├── rate_limiter.py
│       └── metrics.py
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── concurrency/
│   └── failover/
└── docs/
    ├── architecture.md
    ├── data-model.md
    └── sources.md
```

## Предполагаемый технологический стек

| Технология | Назначение |
| --- | --- |
| Python 3.11+ | Агенты и коннекторы |
| Celery, RabbitMQ | Исполнение и доставка заданий |
| concurrent.futures | Ограниченные пулы потоков |
| PostgreSQL, PostGIS | Данные, геометрия, состояние заданий |
| SQLAlchemy, Alembic | Транзакции и миграции |
| HTTPX, Beautiful Soup | HTTP и HTML |
| pandas, openpyxl | Табличные файлы |
| GeoPandas, Shapely | Пространственные данные |
| Docker Compose | Локальное развёртывание |
| pytest | Проверки реализации |

## Подключение нового источника

1. Проверить условия доступа и определить набор данных.
2. Создать SourceConfig и коннектор с версией контракта.
3. Зарегистрировать коннектор и совместимые возможности агентов.
4. Подготовить тестовые ответы, правила преобразования и ключи записей.
5. Проверить обработку ошибок, ограничения запросов и повторную загрузку.
6. Активировать источник в конфигурации.

Секреты не хранятся в Git: конфигурация содержит ссылки на переменные окружения. Команды развёртывания приведены в [инструкции](docs/mvp.md).

## Тестирование и критерии приёмки

| Проверка | Критерий |
| --- | --- |
| Многоагентность | Четыре независимых процесса исполняют задания |
| Многопоточность | Не менее двух независимых запросов одного задания перекрываются по времени на тестовом сервере |
| Глобальные лимиты | Ни один замер на тестовом сервере не превышает настроенные лимиты |
| Отказ процесса | После принудительного завершения основного агента задание завершает совместимый резервный |
| GEO-резервирование | Задание после отказа принимает второй GeoAgent |
| Повторная доставка | Нет дубликатов итоговых ключей |
| Потеря аренды | Старый исполнитель не может зафиксировать результат |
| Outbox | Сбой между транзакцией и публикацией не приводит к потере задания |
| Checkpoint | Возобновление с сохранённого курсора либо безопасный полный повтор |
| Несовместимость | Неподходящий агент не начинает обработку |
| Исчерпание повторов | FAILED с сохранённой причиной |
| Качество | Некорректные записи маркируются, территориальная привязка проверяется |
| Расширяемость | Новый источник подключается через коннектор без изменения общего жизненного цикла агента |

Эксперименты проводятся на одинаковых тестовых данных с 1, 4 и 8 агентами и 1/4 потоками. Измеряются длительность загрузки, пропускная способность, доля завершённых заданий, время восстановления, число повторов и дубликатов. Принудительные отказы и нагрузочные испытания проводятся на локальных тестовых источниках, а не на публичных сервисах. Численные результаты будут добавлены после реализации.

## План разработки

- [x] Создать каркас проекта и конфигурацию окружения.
- [x] Развернуть PostgreSQL/PostGIS и RabbitMQ.
- [x] Реализовать модели состояния, outbox, аренды и маршрутизацию.
- [x] Настроить Celery и независимые экземпляры агентов.
- [ ] Реализовать API-коннектор и перекрёстное резервирование API/HTML на тестовом источнике.
- [x] Добавить глобальные ограничения запросов и пул потоков.
- [ ] Подключить файловую статистику, Overpass и HTML-источник после проверки доступа.
- [x] Реализовать ETL, хранение исходных данных и идемпотентную запись.
- [ ] Провести интеграционные испытания отказов, повторов и параллельной нагрузки.
- [ ] Добавить плановые обновления, метрики и интеграционные контракты ИАС.
