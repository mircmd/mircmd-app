# Программы-расширения на QML + WASM

> **Статус.** Подход с QML пересмотрен: программы описывают интерфейс собственным
> Remote UI DSL, а хост строит его из Qt Widgets — см. [../remote-ui/README.md](../remote-ui/README.md)
> (`protocol: v3`). Cartesian Editor переведён на v3, поддержка QML-программ (`protocol: v2`)
> из хоста удалена. Документ сохранён как история решения; WASM-рантайм, `ui-state.model-*`,
> capabilities и рассылка изменений узлов перешли в v3 без изменений.

## 0. Кратко

- **Программа** (тип расширения `program`) становится пакетом из двух частей: **QML** (представление) и **WASM Component** (состояние и логика). Python-кода в расширении больше нет.
- Хост загружает QML расширения **динамически** в отдельный, урезанный `QQmlEngine` и даёт ему ровно один мост к логике — объект `program` (тип `ProgramContext` из SDK-модуля `MirCommander.Program`), который передаётся корневому элементу как `required property`.
- WASM-компонент работает в Wasmtime в рабочем потоке, без доступа к файлам, сети и Qt. Всё, что ему нужно от приложения (данные узлов проекта, сообщения, диалоги), он получает через типизированный WIT-контракт `mircmd:program`.
- Целевая платформа — **Qt 6.12 LTS и PySide6 6.12**. Хост остаётся приложением на PySide6 (Qt Widgets); QML используется только внутри окон и панелей программ через `QQuickWidget`.
- Для расширения существуют только **QML-модули из allowlist** и **WIT-импорты**. Классы хоста, Python, `QObject` приложения, файловая система и сеть недоступны.
- Cartesian Editor переносится напрямую (таблица + форма). Molecular Visualizer переносится на **Qt Quick 3D**: геометрию и инстансы считает WASM, рисует Qt через RHI (Metal / Vulkan / D3D / OpenGL) — зависимость от OpenGL 3.3 и PyOpenGL исчезает.
- Ограничение, о котором нужно помнить: **QML — это код**, Qt не гарантирует для него песочницу. Изоляция строится многослойно (allowlist импортов, ограниченные пути импорта, запрет сети, watchdog для JS, статическая проверка), и она достаточна для доверенных/подписанных издателей. Для полностью недоверенного кода остаётся вариант Remote UI DSL ([../../../docs/qt6-wasm-remote-ui.md](../../../docs/qt6-wasm-remote-ui.md)).

![Общая архитектура](svg/01-architecture.svg)

**Статус реализации.** Хостовая часть реализована в `mir_commander/extensions/wasm_program` и `mir_commander_program_host`, первая программа — Cartesian Editor (`mircmd-chemistry-extensions/cartesian-editor`); Python-реализация редактора удалена из приложения. Molecular Visualizer пока остаётся Python-программой и получает изменения от WASM-программ через тот же механизм уведомлений.

## 1. Контекст

### 1.1. Текущее состояние

| Тип расширения | Реализация | Граница |
| --- | --- | --- |
| `icons` | файлы + `extension.json` | данные |
| `file_importer` | WASM Component (`mircmd:file-importer`) | WIT |
| `file_exporter` | WASM Component (`mircmd:file-exporter`) | WIT, PyO3-хост на Wasmtime |
| `program` | **Python-классы внутри приложения** | Python API (`BaseProgram`, `BaseControlPanel`) |

Две программы — `mircmd:chemistry:cartesian_editor` и `mircmd:chemistry:molecular_visualizer` — зарегистрированы в `ExtensionsManager` вручную и живут в `mir_commander/builtin_extensions`. Их контракт с хостом ([base_program.py](../../mir_commander/sdk/base_program.py)):

- `get_widget() -> QWidget` — окно программы в MDI;
- `BaseControlPanel.get_widget()` — общая для всех окон программы панель в доке;
- `get_state() -> bytes` / `update_event(bytes)` — синхронизация панели с активным окном;
- `action_event(action, data, instance_index)` — команды от панели, с режимом «Apply for all»;
- `node_changed_event` / `node_changed_signal` — изменения данных узлов проекта;
- `send_message_signal`, `update_window_title_signal`, `get_config` / `set_config`.

Проблемы этой схемы:

1. программа — это произвольный Python в процессе приложения: полный доступ к ФС, сети, `QApplication`, внутренностям хоста;
2. контракт неявный: программа импортирует утилиты хоста (`builtin_extensions/utils`), PySide6, PyOpenGL, numpy, Cython-модули;
3. сторонние программы нельзя распространять так же, как импортёры/экспортёры;
4. Molecular Visualizer привязан к OpenGL 3.3 Core и собственному рендереру (~4300 строк графики).

### 1.2. Цель

Программа = **QML + WASM**, хост полностью изолирован:

- расширение знает только про QML-модули из allowlist и WIT-интерфейсы хоста;
- хост не знает, что внутри программы, и работает с ней через единый механизм для всех программ;
- одинаковая модель распространения для всех типов расширений (`manifest.yaml` + артефакты в каталоге издателя).

### 1.3. Целевая платформа: Qt 6.12 LTS и PySide6 6.12

Хост — только PySide6, переезда на другой язык не планируется. Поэтому все решения ниже опираются на то, что реально доступно в PySide6 6.12 (проверено по составу wheel-пакетов 6.12.0).

| Возможность Qt / PySide6 6.12 | Как используется |
| --- | --- |
| **LTS, 5 лет поддержки** | Набор разрешённых QML-модулей и их API фиксируется по Qt 6.12. Расширение объявляет `qt: "6.12"` в manifest; патч-релизы 6.12.x не меняют контракт. |
| Ошибка при создании компонента без `required`-свойств (новое в 6.12) | Контракт `Window.qml` и QML-файлов блоков панели выражается как `required property ProgramContext program`. Если расширение его не объявило, ошибка возникает сразу при создании, а не проявляется позже пустыми привязками. |
| `qmllint --only-explicit-categories` (новое) | Проверка QML при установке запускается с собственным профилем: включены только категории, важные для политики (неразрешённые импорты, неизвестные типы, обращения к недоступным свойствам). |
| Встроенный в QML-движок hot reload, `qmlpreview` (новое) | Только **режим разработчика** расширений. В обычном режиме QML-отладка не включается: без `QQmlDebuggingEnabler` и без `-qmljsdebugger`. |
| `QtQuick3D`: `Model.instancingLodFactor` (новое) | LOD для инстансов атомов и связей в больших системах. |
| `QtQuick3D`: OIT Weighted Blended (с 6.9) | Прозрачные изоповерхности без собственного WBOIT. |
| `QtQml.Models`: `SortFilterProxyModel` + `RangeFilter`, `RegExpFilter`, `AllOfFilter`, `AnyOfFilter` (новое) | Фильтрация и сортировка таблицы атомов прямо в QML, без вызова WASM. |
| PySide6 **QtQmlFeatures** (`@auto_properties`, `@computed`, `@watch`, technical preview, есть в `pyside6-essentials`) | Можно использовать для объектов SDK с **фиксированным** набором свойств (`busy`, `error`, `title` в `ProgramContext`), чтобы не писать `Property` + `Signal` вручную. Для динамического состояния расширения он не подходит: ключи состояния задаёт расширение. Из-за статуса preview — только внутри хоста, не в контракте. |
| Qt Labs **StyleKit** (`QtLabsStyleKit` в `pyside6-essentials`, экспериментальный) | Единый стиль для Qt Widgets хоста и Qt Quick программ из одного источника. Пока он в Labs, используется `Theme` из SDK; StyleKit стоит отслеживать. |
| `QQuickWidget`, `QQmlNetworkAccessManagerFactory`, `QJSEngine.setInterrupted`, `QQuickWindow.setGraphicsApi` | Доступны в PySide6, это основа моста и политики движка. `QQmlPropertyMap` в PySide 6.12 помечен как deprecated, а Python-реализация `QQmlAbstractUrlInterceptor` приводит к взаимной блокировке (раздел 8.2), поэтому оба не используются. |

Состав пакетов PySide6 6.12.0 важен для дистрибутива и политики:

- `pyside6-essentials` уже содержит `QtQml`, `QtQuick`, `QtQuickControls2`, `QtQuickWidgets`, `QtQmlFeatures`, а также QML-модули `Controls`, `Layouts`, `Shapes`, `Effects`, `Models`, `Dialogs`, `LocalStorage`, `WorkerScript`, `XmlListModel`, `Particles`, `VirtualKeyboard`, `labs`.
- **`QtQuick3D` есть только в `pyside6-addons`**, вместе с ним приходят Multimedia, WebSockets, WebView, Location и др. Зависимость `pyside6-addons` нужна только ради Quick3D; лишние модули можно исключить при сборке дистрибутива.
- Модули, которые физически присутствуют в установке, не становятся доступны расширению: allowlist (раздел 8) пропускает только явно перечисленные.

## 2. Отношение к решению Remote UI DSL

В [qt6-wasm-remote-ui.md](../../../docs/qt6-wasm-remote-ui.md) было зафиксировано: QML из расширения не загружается, интерфейс описывается деревом узлов, которое строит WASM. Данный документ **пересматривает это решение для программ**.

| Критерий | Remote UI DSL | QML + WASM |
| --- | --- | --- |
| Кто описывает UI | WASM строит виртуальное дерево | QML-файлы расширения |
| Выразительность UI | только контролы и свойства из схемы хоста | весь Qt Quick / Controls / Layouts / Quick3D из allowlist |
| 3D-визуализация | нужен отдельный контракт и рендерер в хосте | Qt Quick 3D + буферы от WASM |
| Объём работы в хосте | renderer, теневое дерево, diff, патчи, валидатор | SDK-модуль + мост состояния + политика движка |
| Объём работы в расширении | Rust DSL, diff | обычный QML + Rust-логика |
| Инструменты | свои | Qt Creator, qmllint, qmlls, QML Preview |
| Сила изоляции UI | сильная: из расширения приходят только данные | многослойная, но **не формальная песочница** |
| Подходит для | полностью недоверенного кода | доверенных и подписанных издателей |

Выбор QML оправдан тем, что программы — это крупные интерактивные инструменты (редактор, 3D-визуализатор), для которых DSL с фиксированным набором контролов превращается в переписывание Qt Quick. Для небольших недоверенных UI (например, форм настроек) DSL остаётся допустимым дополнительным механизмом; оба подхода используют один и тот же WASM-рантайм и capability-импорты.

## 3. Принципы

1. **QML — только представление.** Разметка, layout, привязки свойств, анимации, локальное взаимодействие (вращение камеры, hover, ввод текста). Без бизнес-логики и без доступа к внешнему миру.
2. **WASM — источник истины.** Прикладное состояние, валидация, вычисления (связи, изоповерхности, преобразования координат), реакция на изменения данных проекта.
3. **Один мост.** QML общается с WASM только через объект `program` (`ProgramContext`) SDK-модуля. Прямых вызовов хоста из QML нет.
4. **Никогда не ждать WASM в GUI-потоке.** Все вызовы асинхронные, результаты приходят пакетами.
5. **Высокочастотное — локально.** Перетаскивание мышью, прокрутка, анимации камеры, каретка — внутри Qt. В WASM уходят только смысловые события (`set_style`, `add_isosurface`, `commit_cell`).
6. **Capabilities, а не доступ.** Всё привилегированное (данные узлов, диалог сохранения, буфер обмена) выполняет хост по типизированному WIT-вызову.
7. **Контракт версионируется.** WIT-пакет `mircmd:program`, версия SDK-модуля QML и список разрешённых Qt-модулей (зафиксированный по Qt 6.12 LTS) — часть протокола `v2`.

## 4. Архитектура

Компоненты (см. [svg/01-architecture.svg](svg/01-architecture.svg)):

### 4.1. Хост

- **Program Manager** — загружает пакеты программ, проверяет manifest, статически проверяет QML, создаёт экземпляры.
- **Restricted QML Engine** — один `QQmlEngine` на расширение (общий для окон и панели одной программы), с ограниченными import paths, запрещённой сетью и watchdog'ом JS.
- **SDK-модуль `MirCommander.Program`** — единственная точка соприкосновения QML расширения с хостом: `ProgramContext`, модели данных, буферы для Quick3D, диалоги, тема.
- **Program Bridge** — по одному на окно программы. Хранит состояние (`QVariantMap`), модели, буферы; ставит вызовы в очередь WASM-исполнителю; применяет пакеты изменений в GUI-потоке.
- **Capability Broker** — реализация WIT-импортов: чтение узлов проекта, изменение узлов, сообщения в консоль/статус, диалоги, clipboard. Проверяет права из manifest.
- **WASM Runtime** — нативный Python-модуль на Wasmtime (PyO3, как `mir_commander_file_exporter_host`), один `Store` на экземпляр программы, лимиты памяти, epoch interruption, исполнение в рабочем потоке.

### 4.2. Расширение

```
mircmd/chemistry-molecular-visualizer/
├── manifest.yaml
├── extension.wasm               # WASM Component, world mircmd:program/program
├── qml/
│   ├── Window.qml               # окно программы в MDI
│   ├── ViewBlock.qml            # блоки панели в доке (необязательно)
│   ├── AppearanceBlock.qml
│   └── components/*.qml         # собственные компоненты
├── i18n/
│   ├── ru.qm
│   └── en.qm
└── assets/                      # изображения, шрифты (только для QML)
```

```yaml
type: program
protocol: v2
metadata:
  id: mircmd:chemistry:molecular_visualizer
  name: Molecular Visualizer
  version: 2.0.0
  publisher: mircmd
  description: Advanced 3D visualization tool for molecular structures
program:
  supported_node_types:
    - mircmd:chemistry:atomic_coordinates
    - mircmd:chemistry:atomic_coordinates_group
    - mircmd:chemistry:molecule
    - mircmd:chemistry:volume_cube
  qt: "6.12"                       # базовая версия QML API (LTS)
  sdk: "1.0"                       # версия MirCommander.Program
  window: qml/Window.qml
  control_panel:
    apply_for_all: true
    blocks:                        # по одному QML-файлу на блок
      - qml: qml/ViewBlock.qml
        expanded: true
      - qml: qml/AppearanceBlock.qml
        expanded: false
  qt_modules:                      # подмножество allowlist хоста
    - QtQuick
    - QtQuick.Controls
    - QtQuick.Layouts
    - QtQuick3D
  capabilities:
    - project.read
    - dialogs.save_file
```

`supported_node_types`, наличие панели и `apply_for_all` становятся статическими данными manifest — хосту не нужно инстанцировать программу, чтобы построить меню «Открыть в…».

## 5. WASM-контракт

Каждое окно программы — отдельный экземпляр компонента в собственном `Store`. Это проще, чем WIT-ресурсы с несколькими экземплярами в одной памяти: падение или зависание одного окна не затрагивает другие, а «Apply for all» хост реализует рассылкой одного действия всем экземплярам.

### 5.1. Модель взаимодействия

- QML вызывает `program.dispatch(action, payload)`.
- Хост ставит вызов в очередь экземпляра и вызывает экспорт `dispatch` в рабочем потоке.
- Во время вызова гость пишет изменения через импорты `ui-state` (`set`, `model-*`, `buffer-*`). Хост **копит** их и применяет одним пакетом после успешного возврата — атомарно, в GUI-потоке.
- Если вызов завершился ошибкой или trap — пакет отбрасывается, состояние в QML не меняется.

Значения состояния передаются JSON-строками: QML динамически типизирован, а `QVariant` из JSON строится напрямую. Крупные данные (таблица атомов, инстансы, вершины изоповерхностей) идут бинарными буферами без JSON.

### 5.2. WIT-контракт

Версия `mircmd:program@0.1.0` реализована в первом расширении-программе (`cartesian-editor/wit/program.wit` в репозитории расширений):

```wit
package mircmd:program@0.1.0;

interface types {
    // Project node identifier, unique within the running application.
    type node-id = u64;
    // A JSON value serialized as a string.
    type json = string;

    record node {
        id: node-id,
        node-type: string,
        name: string,
        // The node's serialized content, as produced by importers (Postcard).
        data: list<u8>,
    }

    enum node-change-kind {
        data,
        name,
        removed,
    }

    record node-change {
        id: node-id,
        kind: node-change-kind,
        // A JSON object describing the change, e.g. {"action":"new_position","index":3}.
        details: option<json>,
    }

    record init-context {
        node: node,
        locale: string,
        sdk-version: string,
        // Program settings: a JSON object validated against config-schema.
        config: json,
        // Data previously returned by checkpoint, when a window is restored.
        checkpoint: option<list<u8>>,
    }

    enum message-channel {
        console,
        status,
    }

    enum log-level {
        debug,
        info,
        warning,
        error,
    }
}

// Reactive state shared with QML. The host collects all calls made during one
// export call and applies them atomically after the call returns successfully.
interface ui-state {
    use types.{json};

    // Sets program.state.<key>.
    set: func(key: string, value: json);

    // List model program.models.<id> of records. records is a JSON array of
    // JSON objects with string, number, boolean or null values. The keys of the
    // records passed to model-reset become the model roles; later records may
    // use only these keys.
    model-reset: func(id: string, records: json);
    model-set: func(id: string, first: u32, records: json);
    model-insert: func(id: string, first: u32, records: json);
    model-remove: func(id: string, first: u32, count: u32);
}

// Host capabilities, checked against the manifest on every call.
interface host {
    use types.{json, log-level, message-channel, node, node-id};

    log: func(level: log-level, message: string);
    notify: func(channel: message-channel, message: string);

    // project.read
    get-node: func(id: node-id) -> option<node>;
    // project.write: replaces the node's data and notifies other programs.
    update-node-data: func(id: node-id, data: list<u8>, details: option<json>) -> result<_, string>;
}

interface program {
    use types.{init-context, json, node-change};

    // JSON Schema of the program settings, or none. Called without init.
    config-schema: func() -> option<json>;

    init: func(context: init-context) -> result<_, string>;
    // Handles program.dispatch(action, payload) from QML. An error discards
    // the collected ui-state changes.
    dispatch: func(action: string, payload: json) -> result<_, string>;
    node-changed: func(change: node-change) -> result<_, string>;
    // Opaque state used to restore the window.
    checkpoint: func() -> list<u8>;
}

world program-extension {
    import ui-state;
    import host;
    export program;
}
```

Для Molecular Visualizer контракт расширяется в `0.2.0` обратно совместимыми добавлениями: `ui-state.buffer-set` / `buffer-remove` (бинарные буферы для Quick3D), `host.get-children` и `host.request-save-file`.

Замечания:

- `update-node-data` нужен Cartesian Editor: программа меняет координаты, хост обновляет узел и рассылает `node-changed` остальным открытым программам (`node_changed_signal` + `MdiArea`). `details` — непрозрачный для хоста JSON-объект: хост передаёт его другим программам как есть, а смысл (`new_position`, `remove_atoms`, …) знают только программы, работающие с этим типом узла.
- Сохранение картинки 3D-вида не требует доступа WASM к файлам: снимок делает QML (`grabToImage`), а запись выполняет хост после диалога (см. 7.3).
- Нет универсального `call(name, bytes)` — каждая capability типизирована и проверяется отдельно, как и в решении Remote UI.

## 6. QML SDK: модуль `MirCommander.Program`

Модуль регистрируется хостом в каждом движке расширения. Это вся поверхность API, которую видит QML программы.

| Тип | Назначение |
| --- | --- |
| `ProgramContext` — значение `required property program` корневого элемента | `state` (`QVariantMap`, один сигнал `stateChanged` на пакет изменений), `models`, `dispatch()` |
| `ProgramListModel` | `QAbstractListModel` — список записей (JSON-объектов), наполняемый `model-*` импортами; ключи записей становятся ролями модели. Хост не знает ни смысла записей, ни способа их показа |
| `RecordTable` | создаётся в QML: проекция `ProgramListModel` в таблицу для `TableView`. Колонки (`columns` — ключи записей) и редактируемость ячеек (`editable`) объявляет QML расширения. Изменённое значение `RecordTable` не хранит: редактор ячейки отправляет действие через `program.dispatch` |
| `BufferInstancing` | наследник `QQuick3DInstancing`, читает инстансы (позиция, масштаб, поворот, цвет, custom data) из буфера |
| `BufferGeometry` | наследник `QQuick3DGeometry`, вершины/индексы из буфера (изоповерхности, цилиндры связей) |
| `Theme` | цвета, отступы, шрифты приложения — UI расширения выглядит как остальной хост |
| `Dialogs` | `colorDialog()`, `saveItemImage(item, options)` — модальные диалоги хоста, результат через `Promise`-подобный callback |
| `Shortcuts` | регистрация действий в меню/горячих клавишах хоста по декларации |

Почему `required property`, а не QML-синглтон: у программы может быть несколько окон в одном движке расширения, и у каждого свой bridge, а синглтон один на движок. Хост задаёт его через `QQuickWidget.setInitialProperties({"program": bridge})` перед `setSource()`, а для вложенных объектов использует `QQmlComponent.createWithInitialProperties`. Начиная с Qt 6.12 пропущенное обязательное свойство — ошибка создания. Вложенные компоненты расширения получают `program` так же, через `required property`, поэтому зависимость видна в коде.

Панель управления состоит из **блоков** — тех же сворачиваемых блоков с заголовком и телом, что у остальных программ (`VerticalStackLayout` хоста). Расширение перечисляет блоки в `program.control_panel.blocks`, по одному QML-файлу на блок. QML-файл содержит только тело блока, а текст заголовка задаёт свойством `title` корневого объекта. Заголовок, сворачивание и анимацию рисует хост, каждый блок — отдельный `QQuickWidget`, высота которого следует за `implicitHeight` содержимого. Флаг `expanded` задаёт начальное состояние.

Пример блока:

```qml
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import MirCommander.Program

Pane {
    id: root

    required property ProgramContext program
    readonly property string title: qsTr("Atom labels")

    ColumnLayout {
        anchors.left: parent.left
        anchors.right: parent.right

        CheckBox {
            text: qsTr("Symbol")
            checked: root.program.state.labels_symbol_visible
            onToggled: root.program.dispatch("atom_labels.set_symbol_visible", { value: checked })
        }
        SpinBox {
            from: 1; to: 100
            value: root.program.state.labels_size
            onValueModified: root.program.dispatch("atom_labels.set_size", { value: value })
        }
    }
}
```

Панель одна на программу (как сейчас), а все её блоки получают один и тот же `program`, который хост при активации окна переключает на bridge **активного окна**. Это заменяет пару `get_state()` / `update_event(bytes)`: панель просто перепривязывается к состоянию другого окна.

## 7. Поток данных и выполнение

![Поток события](svg/03-event-flow.svg)

### 7.1. Потоки

- **GUI-поток**: QML, состояние, модели, буферы Quick3D. Никаких вызовов WASM.
- **Рабочий поток экземпляра** (или пул с последовательной очередью на экземпляр): Wasmtime `Store`, вызовы экспорта, исполнение импортов `ui-state` (только накопление) и `host` (чтение узлов из снимка проекта).
- Результат передаётся в GUI-поток queued-сигналом одним пакетом и применяется за один проход event loop.

### 7.2. Правила очереди

- Вызовы одного экземпляра выполняются строго последовательно.
- Частые промежуточные действия (`*.preview`, перемещение слайдера) могут объединяться — хранится последнее значение. Подтверждающие действия не отбрасываются.
- `program.busy` выставляется, если очередь не пуста дольше порога; QML может показать индикатор.
- Каждый вызов имеет deadline (epoch interruption). Долгие вычисления (marching cubes на большом кубе) разбиваются гостем на шаги или выполняются как фоновая задача с прогрессом через `ui-state.set("progress", …)`.

### 7.3. Сохранение изображения (пример capability)

1. QML: `Dialogs.saveItemImage(view3d, { width: 3000, height: 2000, transparent: true })`.
2. Хост показывает свой диалог «Сохранить», рендерит элемент в нужном разрешении (`grabToImage` / offscreen) и пишет файл.
3. Ни QML, ни WASM не получают путь к файлу и доступ к ФС.

## 8. Изоляция и безопасность

![Границы изоляции](svg/02-isolation.svg)

Qt прямо указывает, что QML — исполняемый код и не является границей безопасности для недоверенного содержимого. Поэтому изоляция строится слоями; каждый слой закрывает конкретный канал.

### 8.1. WASM

- Wasmtime Component Model, один `Store` на окно, лимиты linear memory/tables/instances (`ResourceLimiter`).
- Epoch interruption + deadline на вызов; trap → экземпляр уничтожается.
- WASI без preopened-каталогов, без сокетов, без env, без часов высокой точности (при необходимости).
- Только импорты `ui-state` и `host`; capabilities из manifest проверяются при каждом вызове `host`: без `project.write` вызов `update-node-data` возвращает ошибку, без `project.read` `get-node` возвращает `none`. Хост выдаёт только узлы, которые он сам передал экземпляру (узел окна).
- Все данные от гостя проверяются: размер JSON, глубина, длина строк, размер буферов, соответствие `layout` фактическому размеру.

### 8.2. QML

| Канал | Мера |
| --- | --- |
| Импорт произвольных модулей | `setImportPathList` — только каталог QML-модулей Qt; SDK-модуль зарегистрирован в процессе; статическая проверка пропускает только модули из allowlist manifest ∩ allowlist хоста |
| Загрузка файлов вне пакета | статическая проверка: `import "…"` только внутри пакета, символические ссылки наружу запрещены. Перехват URL во время выполнения **не используется**: загрузчик типов QML вызывает `QQmlAbstractUrlInterceptor` из своего потока, а GUI-поток в это время может держать GIL, ожидая загрузчик (например, в `QQuickWidget.setSource`). Python-реализация перехватчика поэтому приводит к взаимной блокировке, она воспроизведена на прототипе. Динамические URL (`Loader.source`, `Image.source`) на локальные файлы остаются открытыми; без сети они не дают канала утечки |
| Сеть (`XMLHttpRequest`, `Image { source: "http…" }`) | `QQmlNetworkAccessManagerFactory` с NAM, отклоняющим любые запросы |
| Чтение/запись файлов через XHR | в Qt 6 выключено по умолчанию; хост гарантирует, что `QML_XHR_ALLOW_FILE_READ/WRITE` не выставлены |
| `Qt.openUrlExternally` | `QDesktopServices::setUrlHandler` для `http`, `https`, `file` → подтверждение пользователем |
| Опасные модули | не входят в allowlist: `QtQuick.LocalStorage`, `Qt.labs.*` (folderlistmodel, settings, platform), `QtQuick.Dialogs` (файловые диалоги), `QtMultimedia`, `QtWebEngine`, `QtWebSockets`, `QtNetwork`-обёртки |
| Бесконечный цикл в JS | watchdog-поток вызывает `QJSEngine::setInterrupted(true)`, если GUI-поток не вернулся в event loop за порог; программа получает ошибку и переводится в placeholder |
| Доступ к объектам хоста | отдельный `QQmlEngine`, корневой контекст пуст; в QML нет `QObject` приложения, только объекты SDK |
| Логика в JS | статическая проверка при установке: `qmllint` + собственное правило (размер JS-функций, запрет `eval`/`Function`, `Qt.createQmlObject` с текстом) |
| Кастомные шейдеры | `ShaderEffect` / `CustomMaterial` по умолчанию запрещены (allowlist), открываются отдельной capability |
| Нативные QML-плагины | пакет не может содержать `qmldir`, `.so` / `.dylib` / `.dll`: такой пакет отклоняется при установке. Движку расширения задаётся пустой `setPluginPathList([])`; каталог расширения не добавляется ни в import path, ни в plugin path, ни в `sys.path` (в PySide6 6.12 `pyside6-qml` по той же причине предупреждает об импорте Python-файлов рядом с QML) |
| Модули из `pyside6-essentials`, которые есть в установке | кроме перечисленных выше, не входят в allowlist `WorkerScript` (JS в отдельном потоке, вне watchdog), `XmlListModel` (загрузка по URL), `VirtualKeyboard`, `Particles` |
| QML-отладка и hot reload | выключены вне режима разработчика: без `QQmlDebuggingEnabler`, порт отладчика не открывается |

### 8.3. Модель доверия

- Встроенные (`publisher: mircmd`) и подписанные расширения — полный набор allowlist.
- Неподписанные — только после явного подтверждения пользователя; allowlist уменьшен (без `QtQuick3D` custom materials, без `Shortcuts`).
- Остаточные риски: ошибки в самом QML-движке (memory safety), DoS через тяжёлые сцены/биндинги, визуальная подмена (окно расширения рисует «системный» диалог). Их нельзя закрыть без вынесения QML в отдельный процесс — это вне MVP (см. раздел 12).

Вывод для самих расширений тот же, что и в постановке: им доступны **только QML из allowlist и WIT-импорты**. Всё остальное отсутствует, а не «запрещено правилами».

## 9. Жизненный цикл и ошибки

![Жизненный цикл](svg/05-lifecycle.svg)

1. **Загрузка расширения**: manifest → проверка `protocol`, `sdk`, `qt_modules` → статическая проверка QML → компиляция WASM (`Component::new`, кеш на диске).
2. **Открытие окна**: `Store` + `instantiate` → `init(ctx)` → пакет состояния применён → `QQmlComponent` для `Window.qml` создаётся в контексте bridge. Окно показывается только после первого пакета, поэтому привязки не видят пустых значений.
3. **Работа**: `dispatch`, `node-changed`, результаты capability.
4. **Активация окна**: свойству `program` панели присваивается bridge окна.
5. **Закрытие**: `checkpoint()` (для восстановления раскладки проекта), уничтожение QML-объектов, затем `Store`.

| Сбой | Реакция |
| --- | --- |
| Ошибка `init` / ошибка QML при создании | окно не открывается, сообщение в консоль с id расширения |
| `Err` из `dispatch` | пакет отброшен, `program.error` выставлен, состояние прежнее |
| Trap / превышение deadline / лимита памяти | экземпляр уничтожен, вместо `Window.qml` — placeholder хоста с кнопкой «Перезапустить» (повторный `init` + последний `checkpoint`) |
| JS прерван watchdog | то же для QML-части; при повторе — расширение отключается до перезапуска приложения |
| Нарушение протокола (неверный буфер, неразрешённая capability) | trap-эквивалент, запись в лог с деталями |

## 10. Встраивание в текущий хост (PySide6)

Приложение сейчас построено на Qt Widgets. Переход на QML для **программ** не требует переписывать хост целиком.

- **Окно программы**: `QQuickWidget` внутри существующего `_MdiProgramWindow` вместо `program.get_widget()`. `QQuickWidget` корректно участвует в MDI (перекрытие, прозрачность), в отличие от `QWidget::createWindowContainer`. Qt Quick 3D в `QQuickWidget` работает через RHI.
- **Панель управления**: блоки `VerticalStackLayout` с `QQuickWidget` в теле внутри существующего `ProgramControlPanelDock`; чекбокс «Apply for all» остаётся на стороне хоста.
- **WASM Runtime**: новая PyO3-библиотека `mir_commander_program_host` по образцу `mir_commander_file_exporter_host`: Wasmtime, линковка `ui-state`/`host`, лимиты памяти, epoch deadline. Наружу — `ProgramInstance` (`init`, `dispatch`, `node_changed`, `checkpoint`, `set_node`) и `config_schema()`; вызовы идут без GIL, результат — пакет операций. Последовательную очередь вызовов в рабочем потоке держит Python-мост.
- **Bridge**: Python `QObject` с состоянием (`QVariantMap`), моделями и буферами; применяет пакет, полученный из PyO3-модуля. Чтобы большие буферы не проходили через Python-объекты поэлементно, модуль возвращает их как `bytes`, которые одним копированием попадают в `QByteArray` для `QQuick3DGeometry.setVertexData` / `QQuick3DInstancing`.
- **Зависимости**: `pyside6-essentials~=6.11.2` → `pyside6-essentials~=6.12.0` и добавить `pyside6-addons~=6.12.0` (ради `QtQuick3D`). PyOpenGL, Cython-модули рендерера и `QtOpenGLWidgets` после переноса можно удалить.
- **SDK-типы на Python**: `ProgramContext`, `ProgramListModel` (`QAbstractListModel`), `RecordTable` (`QAbstractTableModel`), `BufferInstancing` (`QQuick3DInstancing`), `BufferGeometry` (`QQuick3DGeometry`) — классы PySide6, регистрируемые через `@QmlElement` в модуле `MirCommander.Program` только в движках расширений.
- **Нагрузка на GIL**: Wasmtime-вызовы в PyO3-модуле выполняются с отпущенным GIL (`Python::detach` в PyO3), поэтому рабочие потоки WASM не блокируют GUI-поток. В Python остаётся только применение готового пакета.

Хост остаётся приложением на Qt Widgets. QML используется только как содержимое окон и панелей программ. Переводить главное окно на QML не нужно: `QQuickWidget` встраивается в существующие `QMdiArea` и `QDockWidget` без изменения остального UI.

## 11. Перенос программ

### 11.1. Cartesian Editor

| Сейчас (Python) | Будет |
| --- | --- |
| `QTableView` + `QStandardItemModel`, подклассы `TagItem`, `SymbolItem`, `FloatItem` с валидацией | `TableView` в QML над `program.models.atoms`; валидация (`symbol_to_atomic_number`, диапазон тегов, парсинг чисел) — в WASM, ответ — флаг ошибки ячейки в модели |
| Чтение `bytes_to_atomic_coordinates` | гость десериализует postcard тем же Rust-кодом, что и импортёр (общий crate) |
| Изменение координат → `node_changed_signal` | `host.update-node-data` с `details` (`new_position`, `add_atom`, `remove_atoms`, `swap`) |
| `Config.decimals` | `config-schema` + форма настроек хоста (переиспользуется `schema_settings_widget` из экспортёра) |
| Кнопки добавления/удаления строк | QML `ToolBar` → `dispatch("atoms.add")`, `dispatch("atoms.remove", {rows})` |
| Поиск/фильтр по элементу или диапазону координат (новая возможность) | `SortFilterProxyModel` с `RegExpFilter` / `RangeFilter` из Qt 6.12 — локально в QML |

Перенос почти механический и подходит как **первый пилот**: проверяет таблицы, редактирование, запись в проект и рассылку изменений.

### 11.2. Molecular Visualizer

![3D-пайплайн](svg/04-visualizer-3d.svg)

Варианты рендеринга:

| Вариант | Суть | Плюсы | Минусы |
| --- | --- | --- | --- |
| **A. Qt Quick 3D + буферы от WASM** | WASM считает модель сцены (атомы, связи, изоповерхности, оси) → бинарные буферы → `BufferInstancing` / `BufferGeometry` → `View3D` | только QML и данные; RHI вместо OpenGL; материалы, освещение, picking, OIT, MSAA из коробки | нет собственных шейдеров; метки над тысячами атомов требуют отдельного решения |
| B. Хостовый `QQuickRhiItem` | хост владеет фиксированным набором шейдеров, WASM даёт буферы | полный контроль над рендером | рендерер снова в хосте, его нужно портировать на RHI и поддерживать |
| C. `wasi:webgpu` | WASM рисует сам через WebGPU (эксперимент `qt6-examples/wgpu`) | максимальная свобода расширения | wasi-gfx нестабилен, нативные surfaces плохо сочетаются с MDI/QQuickWidget, нужен свой wgpu-хост |

**Рекомендация: вариант A** для переноса, C — исследовательская ветка на будущее.

Соответствие функций варианту A:

| Функция | Реализация |
| --- | --- |
| Атомы (сферы), стили | `Model { source: "#Sphere"; instancing: BufferInstancing { buffer: program.buffers.atoms } }`; стиль = радиусы/цвета, пересчитываются в WASM |
| Связи (цилиндры) | `#Cylinder` + инстансы с поворотом/масштабом; построение связей — в WASM |
| Изоповерхности volume cube | marching cubes переносится из Cython в Rust; вершины/нормали/индексы → `BufferGeometry`; прозрачность через `SceneEnvironment.oitMethod: OITWeightedBlended` (есть с Qt 6.9, в 6.12 LTS доступно) вместо собственного WBOIT |
| Вращение/масштаб мышью | `OrbitCameraController` или собственный `DragHandler`/`WheelHandler` в QML — **без** вызовов WASM; итоговая ориентация отправляется в WASM только для `state` (сохранение/«Apply for all») |
| Выделение атома | `View3D.pick()` → индекс инстанса → `dispatch("selection.toggle", {atom})` |
| Подписи атомов | для малых молекул — `Node { Text {} }` в сцене; для больших — host-side `LabelLayer` (2D-оверлей с `mapFrom3DScene`) в SDK, открытый вопрос |
| Координатные оси | `#Cone`/`#Cylinder` + `Text` в 3D |
| Большие системы | `Model.instancingLodFactor` (Qt 6.12) для LOD инстансов; в WASM — упрощённая геометрия сфер на дальних уровнях |
| Фон, проекция | `SceneEnvironment.clearColor`, `PerspectiveCamera`/`OrthographicCamera` |
| Сохранение изображения | `Dialogs.saveItemImage(view3d, …)` |
| Переключение кадров (prev/next coordinates) | `dispatch("frames.next")` → новый буфер `atoms` |

Ожидаемый эффект: удаляются `graphics/opengl/*`, шейдеры, `font_atlas`, проверка OpenGL 3.3. После удаления последних `QOpenGLWidget` (вьюпорт MDI и Python-визуализатор) Qt Quick можно перевести с OpenGL на Metal / D3D: `QQuickWidget` обязан использовать тот же графический API, что и его окно верхнего уровня, поэтому пока хост принудительно включает OpenGL для Qt Quick.

## 12. Риски и открытые вопросы

1. **Песочница QML не формальная.** Решение принимается для доверенных издателей; модель для недоверенного кода — DSL или вынос UI в отдельный процесс (Qt Remote Objects / собственный компоновщик). Нужно решение по политике подписи.
2. **Блокировка GUI-потока QML-кодом.** `setInterrupted` прерывает JS, но не тяжёлые биндинги/layout большой сцены. Нужны лимиты на размер моделей и буферов.
3. **Производительность моста в Python.** Обновление 10⁵ инстансов на каждый кадр анимации через Python недопустимо; анимации должны идти внутри Quick3D, а WASM отдаёт буфер только при изменении данных. Проверить прототипом.
4. **Подписи атомов** для больших систем в Qt Quick 3D.
5. **Переводы.** `QTranslator` глобален для приложения. Варианты: контекст-префикс по id расширения при загрузке `.qm`, либо переводы через WASM (`ui-state.set` локализованных строк). Предпочтительно первое.
6. **Стабильность QML API между версиями Qt.** Снижается выбором Qt 6.12 LTS: контракт фиксируется на всю ветку 6.12.x. Переход на следующую LTS — отдельная версия протокола с прогоном QML расширений через `qmllint` новой версии.
7. **Отладка расширений.** Режим разработчика: загрузка QML из рабочего каталога, встроенный в Qt 6.12 hot reload через `qmlpreview`, вывод `console.log` в консоль приложения с id расширения. Режим явно включается пользователем и снимает часть ограничений (QML-отладчик), поэтому в обычной сборке он выключен.
8. **QtQmlFeatures и StyleKit в статусе preview/Labs.** Использовать их можно только внутри хоста, без зависимости контракта расширений от них.
9. **`checkpoint` и сохранение проекта.** Формат и место хранения состояния окон в проекте пока не определены (сейчас состояние окон не сохраняется).

## 13. План работ

![План](svg/06-roadmap.svg)

1. **Прототип моста.** PyO3-хост `mir_commander_program_host`, WIT `mircmd:program@0.1.0`, Python bridge, первая программа Cartesian Editor в `QQuickWidget` внутри MDI. **Сделано.**
2. **Ограниченный движок.** Import allowlist, ограниченные пути импорта, NAM-заглушка, watchdog `setInterrupted`, статическая проверка QML. Набор негативных тестов (сеть, файлы, чужие модули, бесконечный цикл, trap).
3. **Пилот: Cartesian Editor.** `ProgramListModel` + `RecordTable`, `update-node-data`, рассылка `node-changed`, config schema. Удаление Python-реализации. **Сделано**, кроме формы настроек из config schema.
4. **Прототип 3D.** `BufferInstancing`/`BufferGeometry`, 10⁴–10⁵ атомов, изоповерхность среднего куба; замер FPS и времени обновления буферов. Решение по подписям.
5. **Перенос Molecular Visualizer.** Порт алгоритмов (связи, marching cubes) в Rust, QML-сцена и панель, сохранение изображения.
6. **Очистка.** Удаление `builtin_extensions`, PyOpenGL, Cython-модулей рендерера, `BaseProgram`/`BaseControlPanel`; `ExtensionsManager` загружает программы из каталога, как остальные типы.

### Критерии готовности MVP

- обе программы распространяются как каталоги `manifest.yaml + extension.wasm + qml/` и не содержат Python;
- QML расширения не может импортировать модуль вне allowlist, загрузить файл вне пакета, выполнить сетевой запрос;
- бесконечный цикл в WASM прерывается по deadline, в JS — watchdog'ом, приложение остаётся работоспособным;
- trap в одном окне программы не затрагивает другие окна и панель;
- изменение координат в Cartesian Editor отображается в открытом Molecular Visualizer;
- панель управления корректно переключается между окнами, «Apply for all» работает;
- Molecular Visualizer работает без OpenGL 3.3 (Metal на macOS после удаления `QOpenGLWidget` из хоста);
- GUI не блокируется во время вычисления изоповерхности.

## 14. Ссылки

- [Qt: Shared Security Model](https://doc.qt.io/qt-6/shared-security-model.html)
- [Qt: Handling Untrusted Data](https://doc.qt.io/qt-6/untrusteddata.html)
- [QQmlEngine](https://doc.qt.io/qt-6/qqmlengine.html) — `setImportPathList`, `setNetworkAccessManagerFactory`, `addUrlInterceptor`
- [QJSEngine::setInterrupted](https://doc.qt.io/qt-6/qjsengine.html)
- [QQuickWidget](https://doc.qt.io/qt-6/qquickwidget.html)
- [Qt Quick 3D: QQuick3DInstancing](https://doc.qt.io/qt-6/qquick3dinstancing.html), [QQuick3DGeometry](https://doc.qt.io/qt-6/qquick3dgeometry.html)
- [Qt Quick 3D: Order Independent Transparency example](https://doc.qt.io/qt-6.10/qtquick3d-orderindependenttransparency-example.html), [Qt 6.9 released](https://www.qt.io/blog/qt-6.9-released)
- [WebAssembly Component Model: WIT](https://component-model.bytecodealliance.org/design/wit.html)
- [Wasmtime: epoch interruption, ResourceLimiter](https://docs.wasmtime.dev/api/wasmtime/struct.Config.html)
- [What's New in Qt 6.12](https://doc.qt.io/qt-6/whatsnew612.html), [Qt 6.12 LTS Released](https://www.qt.io/blog/qt-6.12-released)
- [Qt for Python Release: 6.12](https://www.qt.io/blog/qt-for-python-release-6.12-is-here), [Reactive Properties (QtQmlFeatures)](https://doc.qt.io/qtforpython-6/tutorials/reactiveproperties/reactiveproperties.html)
- Внутренние: [qt6-wasm-remote-ui.md](../../../docs/qt6-wasm-remote-ui.md), `experiments/qt6-examples/wgpu/HOW-IT-WORKS.md`
