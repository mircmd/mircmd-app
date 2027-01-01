# Extension processes, protocol v1

An extension is an executable that the host runs as a separate process. The data of the project's objects
(nodes) is kept in RAM in a single copy, in the host's shared memory, and is mapped into the extension's
process read-only. An extension does not draw the interface outside its program window: it describes that
interface with a JSON config (UI DSL), and the host builds it.

| kind             | what it does                                       | how many processes                        |
|------------------|----------------------------------------------------|-------------------------------------------|
| `file_importer`  | reads a file and creates nodes                     | one per imported file                     |
| `file_exporter`  | writes a node to a file                            | one per export                            |
| `program`        | a window that shows or edits a subtree of nodes    | one per window                            |
| `icons`          | icons of node types, programs and export formats   | none, there is no code                    |

The host's code is in `mir_commander/extensions/process/`, the node data in `mir_commander/node_data.py`.
The Rust SDK for extension authors is the crate `sdk` of the `mircmd-api-extensions` repository.

macOS, Linux and Windows are supported. The messages are the same everywhere; what carries them and the shared memory
depends on the system (sections "Channel" and "Shared memory segments"), and the SDK hides the difference.

## Package and manifest

```
<publisher>/<extension>/          ~/.config/mircmd/extensions/...
  manifest.yaml
  bin/macos-arm64/<file>           executables, one per platform
  bin/linux-x86_64/<file>
  bin/windows-x86_64/<file>.exe
  ...                              any files of the extension: icons, schemas, resources
```

```yaml
type: program                 # file_importer | file_exporter | program | icons
protocol: 1                   # the version of the protocol the host speaks to the process
min_host_version: 0.3.0       # the oldest Mir Commander that has everything the package uses
metadata:
  name: Molecular Visualizer
  version: 1.0.0
  publisher: Mir Commander Team   # who made the package, free text: shown as is in the list of extensions
  description: ...
executable:                   # the key is the platform; icons have none
  macos-arm64: bin/macos-arm64/molecular-visualizer
  linux-x86_64: bin/linux-x86_64/molecular-visualizer
  windows-x86_64: bin/windows-x86_64/molecular-visualizer.exe
node_types:                   # optional, for any type of package: the node types the package brings in
  - id: mircmd:chemistry:molecule
    name: Molecule            # the name the user sees
program:                      # only for program
  supported_node_types: [mircmd:chemistry:atomic_coordinates]
  capabilities: [project.write]          # the only capability: writing to nodes
  control_panel: {apply_for_all: true}   # there is a control panel
file_importer:                # only for file_importer
  extensions: [.xyz, .cube]   # for files with these extensions the importer is tried first
file_exporter:                # only for file_exporter
  formats:
    - id: xyz
      name: XYZ
      extensions: [xyz]
      supported_node_types: [mircmd:chemistry:atomic_coordinates]
      settings_schema: schemas/xyz.schema.json   # JSON Schema of the settings, a path inside the package
icons:                        # only for icons; every section is optional: the id of an object and its icon
  node_types:
    mircmd:chemistry:molecule: node_types/molecule.svg
  programs:                   # <publisher>:<extension>
    mircmd:chemistry-cartesian-editor: programs/cartesian_editor.svg
  export_formats:             # <publisher>:<extension>:<format>
    mircmd:chemistry-files-exporter:xyz: export_formats/xyz.svg
```

- **The package id** is `<publisher>:<extension>`, from the names of the directories, for example
  `mircmd:molecular-visualizer`; it is not in the manifest. The names of these directories cannot contain `:`:
  strings made of parts joined with `:` are split at it without further checks (the actions of UI DSL,
  `"<id>:<action>"`, work the same way).
- **Minimum host version.** If Mir Commander is older than `min_host_version`, the package is not loaded, and the
  error names the version needed. There is no upper bound: incompatibility is expressed by the protocol version.
- **Versions**, `metadata.version` and `min_host_version`, are three numbers `MAJOR.MINOR.PATCH`, for example
  `1.10.0`; they are compared as numbers: `0.10.0` is newer than `0.9.0`. The semver parts after `-` and `+`
  (`1.0.0-beta.1`) are not supported yet.
- The platform is the key of `executable`: `macos-arm64`, `macos-x86_64`, `linux-arm64`, `linux-x86_64`,
  `windows-x86_64`, `windows-arm64`. Any other key is an error of the manifest.
- What is checked when a package is loaded: the manifest matches the schema (extra fields are an error, also in
  `metadata`, and so are `metadata.id` and a key written twice; there is exactly the section of the package's own
  kind); the executable for the current platform exists, is inside the package after links are resolved, and has the
  execute bit, or the extension `.exe` on Windows; on macOS it has no quarantine attribute `com.apple.quarantine` (otherwise Gatekeeper would not let it
  run); the icons and the settings schemas exist and are inside the package; no link leads outside the package. A
  broken package is an error of that package only.
- **Icons** of node types, programs and export formats come only from packages of the kind `icons`. An icon is an SVG
  or PNG file of the package, its path is counted from the package directory. The host shows the icon of a node type
  in the project tree and in the title of a program window, the icon of a program where the user chooses a program for
  a node, the icon of a format in the export dialog. A node whose type has no icon gets the host's icon of an unknown
  type; a program or a format without an icon is shown by its name only. An icon for an object that no package has is
  not an error: its package may be not installed.
- **Node types.** A type is declared by the package that brings it in, usually the importer that creates its nodes.
  Extensions may use types that no package declares.
- If several packages declare the same node type or have an icon for the same object, the first one loaded wins
  (publishers, then packages, in the order of the names of their directories), and the host logs a warning about the
  others.
- The working directory of the process is the package directory. Windows does not let anyone delete or replace the files
  of a running process or its working directory: close the windows of the extension before you install its new version.
- The process the host starts serves the channel itself. On Windows a launcher that starts another program does not work:
  the host gives the memory to the process it has started.

### macOS: signing

Native code must be signed on Apple Silicon. The linker adds an ad hoc signature itself when it builds for arm64,
so an extension built locally runs. A downloaded archive gets the quarantine attribute, and Gatekeeper runs the
file only if it is signed with a Developer ID and notarized.

## Channel

The channel is two streams of bytes, one in each direction. The process finds its ends in environment variables:

| system       | the channel                                             | variables                                         |
|--------------|---------------------------------------------------------|---------------------------------------------------|
| macOS, Linux | one end of a pair of Unix sockets (`SOCK_STREAM`)       | `MIRCMD_IPC_FD`: the number of the descriptor     |
| Windows      | two anonymous pipes                                     | `MIRCMD_IPC_IN`: the handle the process reads from, `MIRCMD_IPC_OUT`: the handle it writes to, decimal numbers |

The `stdin` of the process is empty; the host writes its `stdout` and `stderr` to the log. On Windows the process
inherits only its two pipes and the standard streams, and a console program gets no console window. A process that starts
other processes first makes the ends of the channel not inheritable (`FD_CLOEXEC`, `HANDLE_FLAG_INHERIT`): otherwise the
channel stays open in them.

The environment of the process is the user's environment without the variables of the host's packaging
(`LD_LIBRARY_PATH`, `DYLD_LIBRARY_PATH`, `DYLD_FRAMEWORK_PATH`, all `QT_*` and `PYTHON*`: with them the extension
would load the libraries of the bundled application instead of the system ones) plus the variables of the channel.

- **Message frame:** the length as a little-endian `u32`, then that many bytes of a JSON object in UTF-8. The JSON
  is strict (RFC 8259): `NaN` and `Infinity` are a channel error. A message larger than 64 MiB is a channel error.
  Binary data is never put into messages: it is in the segments.
- **Integers** (ids, sizes, offsets, versions) are at most 2^53 − 1: the JSON parsers of JavaScript and of some
  other languages read numbers as `double` and lose precision beyond that.
- **Paths** (`path` of an import, `output` of an export, `path` of `save_image`) are JSON strings, that is, UTF-8.
  The host does not pass a file whose path is not UTF-8 (this happens on Linux) to an extension: such an import or
  export ends with an error.
- **Descriptors** (macOS, Linux) come with the `segment` message through `SCM_RIGHTS`: the host sends the frame of such
  a message with a single `sendmsg` that carries one descriptor. The receiver puts the descriptors from `recvmsg` into a
  queue and takes one for every `segment` message it parses, in order.
- **Handles** (Windows) are in the `segment` message itself, in the field `handle`: an integer, the value of a handle that
  the host has already duplicated into the process.
- **End of the channel.** The process ends by itself when the channel is closed (EOF). The host closes the channel
  when the extension is no longer needed: the import or the export is finished, the program window is closed, the
  application exits. So the processes do not outlive the host even if it has crashed.
- **Message types.** The field `type` is the name of the message. A request carries `id` (an integer, unique for
  the sender), and the answer to it is `{"type": "reply", "re": <id>, "ok": true, ...}` or
  `{"type": "reply", "re": <id>, "ok": false, "error": <code>, "text": <explanation>}`. The codes: `denied`: no
  permission, or a message of the protocol that this kind of extension may not send; `invalid`: wrong arguments;
  `busy`: the write would have to wait while the process holds leases (section "Writing to nodes"); `failed`: an
  error during execution; `unknown`: there is no such message in the protocol. Messages without `id` are events and
  are not answered.
- **Requests go both ways** and may interleave: while the host waits for the answer to `import`, the process sends
  its own requests `staging` and `node_add`.
- **There are no timeouts.** The host does not interrupt a process because of time. If a window waits for an answer
  to a request for more than 2 s, the host shows "… is not responding" and the "Stop" button; only the user can
  stop the process. The exception is the process of a closed window (section "Program windows"): the user no longer
  has that button.

### Start

1. The host sends `{"type": "hello", "protocol": 1, "host": "0.3.0", "kind": "program", "platform": "macos-arm64",
   "locale": "ru-RU", "features": []}`. `protocol` is the version from the manifest of the package; `host` is the
   version of Mir Commander; `locale` is the language of the interface as a BCP 47 tag, with a hyphen.
2. The process answers with the event `{"type": "hello", "protocol": 1, "sdk": "rust 0.3.0", "features": []}`, its
   very first message. If the first message is a different one or the version of the protocol differs, the host
   stops the process and shows the reason where it would show a crash.

### Protocol evolution

Protocol 1 is extended without a new version. For old extensions to work with a new host, and new ones with an old
host, both sides follow these rules:

- an unknown field of a known message is skipped;
- an unknown event is skipped;
- an unknown value of a known field counts as "other": a key is `Unidentified`, a tree operation is skipped, an
  error code is treated as `failed`, a `notify` channel as `console`;
- an unknown request is answered with the error `unknown`;
- an added feature has a name and is used only if both sides have named it in the `features` of their `hello`.
  There are no features now: both lists are empty.

## Shared memory segments

A segment is a shared memory object. All segments are created by the host.

| segment              | access of the process | what is in it                                                     |
|----------------------|-----------------------|-------------------------------------------------------------------|
| node arena           | read only             | the data of many nodes; a node over 16 MiB gets an arena of its own |
| window frame         | write                 | two frames of the program                                         |
| staging buffer       | write                 | the data of an importer's new nodes, bytes to write to a node, an image |

Host → process: `{"type": "segment", "seg": <integer>, "size": <bytes>, "writable": <bool>}` plus a descriptor, on
Windows the field `handle`. The process maps the whole segment:

- macOS, Linux: `mmap(NULL, size, PROT_READ[|PROT_WRITE], MAP_SHARED, fd, 0)`;
- Windows: `MapViewOfFile(handle, FILE_MAP_READ[|FILE_MAP_WRITE], 0, 0, size)`.

The process owns the descriptor or the handle and may close it at once: the mapping does not need it, and a process that
reads thousands of large nodes would otherwise hit the limit of descriptors.

The process gets an arena read-only, and a write to it crashes the process of the extension (SIGSEGV, an access
violation):

- macOS: a separate `O_RDONLY` descriptor.
- Linux: a `memfd` reopened through `/proc/self/fd` with `O_RDONLY`. The descriptor of a `memfd` can be opened again for
  writing, so the host also seals an arena (`F_SEAL_FUTURE_WRITE`, Linux 5.1 or newer): a new writable mapping and
  `write` fail with `EPERM`.
- Windows: a handle with the right `FILE_MAP_READ` only. The access list of the object allows nobody to get more: a
  `DuplicateHandle` that asks for the right to write fails with "access denied".

The size of a segment of any kind is fixed (`F_SEAL_SHRINK`, `F_SEAL_GROW` on Linux).

Host → process: `{"type": "drop_segment", "seg": <integer>}`: the segment is no longer needed, the process unmaps it
and closes the descriptor or the handle. The host sends it only when the process does not read the segment: the process has no
leases in the arena, or the buffer is no longer in use.

The bytes of an arena that a process leases do not change while it holds the lease: a write of another process waits
("Lease", "Writing to nodes"). So they can be read in place, without a copy and without a check for torn reads.

## Nodes and the tree

A node in the tree comes without its data:

```json
{"id": 12, "name": "Set 1", "type": "mircmd:chemistry:atomic_coordinates", "size": 9616, "version": 0,
 "children": []}
```

- `id` is an integer, unique in the running application. `version` grows with every change of the data.
- `"main": true` marks a node that represents its file ("Import"); other nodes have no such field. It is a hint that a
  program may ignore: Molecular Visualizer, opened on a molecule with several geometries, starts with the main one.
- A program gets a subtree: the node it was asked to show, which is the root, and all its descendants. An exporter
  gets the subtree of the exported node. The data is available only by an `id` from the extension's own subtree.

**Node data.** The request `{"type": "node_data", "id": 7, "node": 12}` → the answer
`{"seg": 3, "offset": 4096, "size": 9616, "version": 0}`. Before the answer the host sends the `segment` of this
arena if the process has not received it yet. For empty data `seg` is `null`. A node outside the subtree is `denied`.

**Lease.** The answer to `node_data` is a lease: the host keeps these bytes until the process sends
`{"type": "release", "node": 12, "version": 0}` or ends. While the lease is alive:

- the block is not given to another node;
- the bytes do not change: a `node_write` of another process to this node waits until the lease is released;
- after the data of the node is replaced (`node_replace`), the previous version lives as long as leases hold it.

A lease is a shared lock, a write is an exclusive one. Hold a lease only while you read: writes of other processes
wait for it. If the node is being written or a write is waiting, `node_data` of this node waits for the end of the
write, and the answer comes later. The exception is a process that already holds leases: the host answers it at once.

**Changes of the subtree.** Host → program:
`{"type": "tree_changed", "window": 1, "ops": [...]}`, the operations in order:

| `op`     | fields                                 | when                                                          |
|----------|----------------------------------------|---------------------------------------------------------------|
| `insert` | `parent`, `index`, `node` (a subtree)  | a file was imported into a node of the subtree                |
| `data`   | `id`, `size`, `version`, `details`     | another window changed the data of the node; `details` is its JSON or `null` |

The window that changed the node itself does not get this notification.

## Import

1. The host chooses the importers: first those that have the extension of the file in `file_importer.extensions`,
   then the others. Every attempt is a new process.
2. Host → importer, the request `{"type": "import", "id": 1, "path": "/abs/path/file.xyz"}`. The importer opens the
   file itself.
3. The importer asks for buffers for the data of the nodes: the request `{"type": "staging", "id": 5, "size": <bytes>}`
   → a `segment` with `writable: true`, then the answer `{"seg": 4}`. The importer writes the data into the buffer.
4. A node: the request `{"type": "node_add", "id": 6, "parent": null, "name": "water",
   "node_type": "mircmd:chemistry:molecule", "seg": 4, "offset": 0, "size": 9616}` → the answer `{"node": 1}`.
   `node` is a number within this import, `parent` is the number of the parent, `null` is the root, and there is only
   one. A parent is added before its children, the children in order. The blocks of the nodes are inside the buffer,
   `offset` is a multiple of 16, and the blocks do not overlap even if the size of each is rounded up to a multiple of
   16 (the host frees blocks in units of 16 bytes); otherwise the answer is `invalid`. Empty data is `seg: null`,
   `size: 0`. The field with the type of the node is `node_type` here, because `type` is taken by the type of the
   message.

   Pack the nodes into the buffers tightly, not one buffer per node: a trajectory has thousands of nodes, and the
   limit of descriptors of a process on macOS may be 256. A buffer is `max(64 MiB, the size of the node)`: pages that
   nobody has touched take no RAM (on Windows the whole buffer counts against the memory limit of the system, RAM and
   the page files). A node over 16 MiB may get a buffer of its own, of exactly its size.
5. Messages to the user: `{"type": "notify", "channel": "console", "text": "Format: XYZ"}`.
   Progress: `{"type": "progress", "fraction": 0.5, "text": "…"}` (`fraction` is from 0 to 1 or `null`).
6. The answer to `import`: `{"result": "done", "main": [2]}`, `{"result": "not_mine"}` or an error with `text`.
   The optional `main` lists the main nodes by their numbers: those that represent the file, for example the final
   geometry of an optimization, or of each molecule when the file has several. It is a fact about the file and not a
   command to open a window. Without `main` the main node is the root; numbers of unknown nodes are skipped with a
   warning.
7. The host closes the channel, waits for the process to end, and only then turns the buffers into arenas and builds
   the nodes: while the process is alive, it can write to the buffers. The data is not copied after parsing.
8. Depending on the settings the host opens the main nodes, without asking anything: in the default program for the type
   of the node, or in the only program that supports the type. By default it does so for the files given on the command
   line and not for those imported later (`import_file_rules` in `config.yaml`, "File import" in the settings), and it
   opens at most 10 nodes of the files imported at once. When all files of the command line are imported, the windows
   are tiled.

## Export

1. The formats are declared in the manifest. The host checks the settings against `settings_schema`, a JSON Schema of
   any version known to the `jsonschema` package (chosen by `$schema`, the latest one without it), and creates a
   temporary file in the target directory.
2. Host → exporter, the request `{"type": "export", "id": 1, "format": "xyz", "settings": {...},
   "tree": <subtree of the node>, "output": "/abs/path/.file.xyz.tmp"}`.
3. The exporter reads the data with `node_data`, writes to `output` and answers `{"result": "done"}` or an error with
   `text`.
4. The host replaces the target file with the temporary one (`os.replace`); on an error it deletes the temporary file.

**The settings form.** The check understands the whole of JSON Schema, the form in the export dialog only a subset:

- the schema is an object with a `properties` dictionary, without `$ref`, `allOf`, `anyOf`, `oneOf`, `if` at the top
  level; otherwise, instead of the form, there is a field for the JSON of all the settings, filled with the `default`
  values;
- of a property: `title` is the label (the name without it), `description` is the tooltip, `default` is the initial
  value; a property that is not in `required` gets a "Use" checkbox, checked if there is a `default`; an unchecked
  property is left out of the settings;
- of a `string` property: `x-default`, a keyword of Mir Commander, takes the initial value from the exported node instead
  of `default`: `node.name` is its name, `node.full_name` its path in the project, "file/molecule/coordinates". An unknown
  value is skipped, so keep a `default` next to it;
- `enum` is a drop-down list; `boolean` is a checkbox; `string` is a line of text; `integer` with `minimum`,
  `maximum`, `exclusiveMinimum`, `exclusiveMaximum` within a 32-bit integer is a spin box; any other `integer` and
  `number` are a field with a JSON number; everything else (arrays, objects) is a field with the JSON of the property.

## Programs

### Program windows

- **Every window has its own process.** The host starts it when the window opens and opens only this window in it; the
  number `window` in the messages does not change while the process is alive. A crash, a hang or a long computation
  concerns one window. The windows of one program share no memory: they get the data of the nodes from the host, and
  each other's edits as the `tree_changed` message, just like the windows of different programs.
- Host → program, the request `{"type": "open_window", "id": 2, "window": 1, "tree": <subtree>,
  "writable": true, "frame": {"seg": 2, "size": <bytes>, "format": "xrgb8888"}}`. Before it the host sends the
  `segment` of the frame. The answer is `ok` or an error with `text`, which the window then shows. A program that
  cannot draw a frame of the format `format` answers with an error.
- Host → program, the request `{"type": "close_window", "id": 3, "window": 1}`. Until the program has answered, it may
  finish drawing a frame of this window and read its nodes: the host still serves them. After the answer the host
  closes the channel, and the process ends. The host sends nothing more about a closed window. If the program does not
  answer for 2 s, the host itself stops the process of the closed window: without the window the user could not do it.
- Program → host: `{"type": "show_node", "window": 1, "node": 14}`: which node of the subtree the window shows now; the
  host sets the title of the window to the full path of this node.

### Frame

- Host → program, the request `{"type": "render", "id": 9, "window": 1, "width": 800, "height": 600,
  "dpr": 2.0, "offset": 0}`. The program draws `width × height` (physical) pixels into the frame segment, starting at
  the byte `offset`: rows from top to bottom without gaps. In the format `xrgb8888` a pixel is a `u32` `0xFFRRGGBB` in
  the byte order of the machine (on little-endian this is B, G, R, A: `QImage::Format_RGB32`, and `Bgra8Unorm` in
  wgpu). The colours are sRGB; the host does not read the high byte, the frame is opaque. Other formats (a frame
  without a copy) will come through `features`; a program that has not named them gets `xrgb8888` from the host.
- The answer `{"again_ms": 0}`: in how many milliseconds the next frame is needed; 0 means only after input or a change
  of the data.
- The answer `{"again_ms": 0, "unchanged": true}`: the program has drawn nothing, because everything the window shows,
  and the size with the `dpr`, are the same as in the last frame drawn (for example, the pointer has moved but there is
  nothing new to highlight). The host keeps the previous frame on the screen, and the next `render` comes with the same
  `offset`. The host logs an `unchanged` for a frame of another size as an error of the program and keeps the previous
  frame too.
- The frame segment holds two frames; the host alternates the `offset` between 0 and half the size: it shows one while
  the program draws the other. There is at most one `render` in flight per window.
- Half of the segment is sized for a window as large as the largest screen in physical pixels. For a larger window the
  host asks for a smaller frame and stretches it itself.
- After a crash of the process the host shows the last frame.

### Input

The coordinates are physical pixels of the frame. The modifiers are a list of physical keys: `shift`, `ctrl`, `alt`,
`meta` (Cmd on macOS, Win on Windows). The mouse buttons are a list of `left`, `right`, `middle`.

| message   | fields |
|-----------|--------|
| `pointer` | `window`, `kind`: `press`, `move`, `release`, `double_click`, `leave`; `x`, `y`; `button`: the button of the event (`null` for `move` and `leave`); `buttons`: those pressed now; `modifiers` |
| `wheel`   | `window`, `x`, `y`; `dx`, `dy`: notches of the wheel, fractional, `dy > 0` is away from the user; `px`, `py`: touchpad scrolling in physical pixels of the frame, like the coordinates, 0 if the device does not report it; `modifiers`. The signs are as the system gives them: with "natural scrolling" on macOS they are reversed, `dy > 0` is towards the user, the way the content moves |
| `key`     | `window`, `kind`: `press`, `release`; `key`: as `KeyboardEvent.key` of W3C (`"a"`, `"A"`, `"ArrowLeft"`, `"Enter"`, `" "`); `code`: the physical key, as `KeyboardEvent.code` (`"KeyA"`, `"ShiftRight"`): the place on the keyboard, the same for any layout, `"Unidentified"` for a key without a code; `text`: the text entered; `repeat`; `modifiers` |
| `focus`   | `window`, `focused`: the window got or lost the keyboard; when it is lost, all keys count as released |

A double click comes as `press`, `release`, `double_click`, `release`: `double_click` instead of the second `press`.

The names of the keys without a character: `Escape`, `Tab`, `Backspace`, `Enter`, `Insert`, `Delete`, `Home`, `End`,
`PageUp`, `PageDown`, `ArrowLeft`, `ArrowUp`, `ArrowRight`, `ArrowDown`, `F1` … `F12`, `Shift`,
`Control`, `Alt`, `Meta`, `CapsLock`. An unknown key is `Unidentified`.

### Control panel, menus, dialogs: UI DSL

The format of the description is the models in `mir_commander/sdk/ui_dsl/`: elements, layouts, action events, patches,
`bind` bindings. The examples and the rules are in the sections below. The general rules of a description:

- **Strictness.** An unknown element or an unknown property is an error of the whole description: a typo is visible at
  once, and a description for a newer host does not work on an old one (the package of such an extension sets
  `min_host_version`).
- **Ids and names of actions** have no `:`: an event comes to the program as the string `"<id>:<action>"` and is split
  at `:`.
- **`label`**: `format` is `plain` (the default, the text as is, `<` too) or `rich`: markup made only of the tags `b`,
  `i`, `u`, `sub`, `sup`, `br` and `a` with the attribute `href` (a link has the action `on_link`). Any other tag or
  attribute is an error of the description.
- **`combo_box`**: `items` are pairs `{"value", "text"}`, `current` and the value in an event are a `value`; `text` is
  what the user sees, and it can be translated.
- **`slider`**: `decimals` is the number of digits after the decimal point of the value, the handle stops at every such
  step; `while_dragging`: send `on_change` during dragging, not only on release.
- Sizes (`space.size`, `tree.fixed_height`, `tree.column_widths`) are in logical pixels.
- **`checkbox.state`**: `checked`, `unchecked` or `partially_checked`, for example when some atoms of a group are
  visible. `partially_checked` is set by the program; from then on the checkbox has three states, and a click of the
  user goes through `checked` → `unchecked` → `partially_checked` → `checked`. Without it a click only toggles `checked`
  and `unchecked`.
- **`message_box`** is checked just as strictly: `icon` is `information`, `warning`, `critical` or absent, `title` is
  optional, `text` is required. On macOS the system does not show the title of a message box.

| message   | direction   | fields | answer |
|-----------|-------------|--------|--------|
| `panel` | host → program, request | `window` | `{"blocks": [...]}` or `{"blocks": null}`: there is no panel |
| `context_menu` | host → program, request | `window` | `{"items": [...]}` or `{"items": null}` |
| `action` | host → program | `window`, `action` (`"<id>:<name>"`), `payload` | — |
| `panel_patch` | program → host | `window`, `ops` | — |
| `dialog` | program → host | `window`, `description` | — |
| `dialog_patch` | program → host | `window`, `ops` | — |
| `message_box` | program → host | `window`, `description`: `{"icon": "information" \| "warning" \| "critical", "title", "text"}` | — |

- The host asks for the blocks of the panel every time a window is activated, and for the menu once, after the window
  has opened.
- The host adds `instance_index` to the payload of an action: the place of the window among the windows of this program
  with "Apply for all", the active one is 0; otherwise 0.
- `button.icon` is a path inside the package or an icon of the host `host:<name>`: `host:eye`, `host:square`,
  `host:delete`, `host:cross`, `host:settings`, `host:more`, `host:arrow-down`, `host:arrow-right`. The list is frozen
  in protocol 1, new names are added; any other `host:` name is an error of the description.
- The shortcut of a menu item (`shortcut`) is `Mod+ArrowRight`, `Mod+Shift+S`, `Delete`: the modifiers `Mod` (Cmd on
  macOS, Ctrl on other systems), `Ctrl` (the Control key), `Alt`, `Shift`, `Meta`, then the name of the key as in `key`
  (letters are capital).

### Writing to nodes

Only for programs with the capability `project.write`, only to nodes of their own subtree. The program puts the bytes
to write into its staging buffer (`staging`).

| request | fields | answer |
|---------|--------|--------|
| `node_write` | `window`, `node`, `offset` (in the data of the node), `seg`, `src` (in the buffer), `len` | `{"version": v}` once written: after the leases of other processes |
| `node_replace` | `window`, `node`, `seg`, `src`, `len`, `details` | `{"version": v}`: the data is replaced as a whole and must be requested again. Empty data is `seg: null`, `len: 0` |
| `node_commit` (an event) | `window`, `node`, `details` | — |

- The host copies the bytes from the buffer into the data of the node: a program cannot be given an arena for writing,
  because there are other nodes in it.
- `node_commit` sends `data` with the program's `details` to the other windows. If `node_write` is followed by any
  message other than `node_write`, `node_commit`, `staging`, `release_staging`, `node_data`, `release` and `log`, or by
  an answer to a request of the host, and there was no `node_commit` for the node, the host itself sends `data` with
  `details: null`.
- `node_write` waits while other processes lease the node and is carried out after their `release` or exit. The
  process's own leases do not delay the write: reading them during the write is an error of the process. The write ends
  with `node_commit` or when the host sends `data` (the previous item). Until its end `node_data` of this node from
  other processes waits: they see an edit made of several `node_write` as a whole.
- If a `node_write` would have to wait while the process itself holds leases, the answer is `busy` and nothing is
  written. Release the leases and repeat the write. This way the waits of processes never form a circle.
- The host does not limit the wait by time. A process that does not release a lease delays the write until the user
  stops it.
- `node_replace` sends `data` at once and does not wait for leases: the new data goes into a new block, and the leases
  hold the previous one.

### Other host services

| message   | direction   | fields | answer |
|-----------|-------------|--------|--------|
| `notify` | process → host | `window` (from a program), `channel`: `console` or `status`, `text` | — |
| `log` | process → host | `level`: `debug`, `info`, `warning`, `error`; `text` | — |
| `save_image` | program → host, request | `window`, `path`, `width`, `height`, `seg`, `src`: RGBA, rows from top to bottom | `{"saved": true}` or `{"saved": false}` (the user refused to overwrite) |
| `release_staging` | process → host | `seg` | — the host frees the buffer and sends `drop_segment` |

`save_image`: a picture without pixels comes with `seg: null`. The format follows from the extension of the file, and the
host writes it (`QImageWriter`); if the file exists, the host asks the user whether to overwrite it. If it could not be
written, the answer is `failed` with the text of the error: the host prints it to the console, and telling the user is up
to the program. While the host waits for the user's answer, the program waits for the host, and the window does not count
as "not responding".

`release_staging` is accepted only from a program: the buffers of an importer become the arenas of its nodes after it
exits.

### Crash, stop, restart

- The process has ended (an exit code, a signal, an error code of Windows, EOF) or the user has pressed "Stop": its window shows the last frame,
  "<program> crashed: <reason>" and the buttons "Restart" and "Close". The other windows of the program go on.
- "Restart" starts a new process and opens the window in it again on the same node.
- "Reload Extensions" in the File menu reads the extensions directory again; the processes of changed packages are
  stopped, and their windows open again.

## Message table

Host → process:

| `type` | to whom | request | fields |
|--------|---------|---------|--------|
| `hello` | all | no | `protocol`, `host`, `kind`, `platform`, `locale`, `features` |
| `segment` | all | no | `seg`, `size`, `writable` + a descriptor; on Windows `handle` |
| `drop_segment` | all | no | `seg` |
| `import` | importer | yes | `path` |
| `export` | exporter | yes | `format`, `settings`, `tree`, `output` |
| `open_window` | program | yes | `window`, `tree`, `writable`, `frame` |
| `close_window` | program | yes | `window` |
| `render` | program | yes | `window`, `width`, `height`, `dpr`, `offset` |
| `pointer`, `wheel`, `key`, `focus` | program | no | section "Input" |
| `tree_changed` | program | no | `window`, `ops` |
| `panel`, `context_menu` | program | yes | `window` |
| `action` | program | no | `window`, `action`, `payload` |

Process → host:

| `type` | from whom | request | fields |
|--------|-----------|---------|--------|
| `hello` | all | no | `protocol`, `sdk`, `features` |
| `log`, `notify` | all | no | section "Other host services" |
| `progress` | importer, exporter | no | `fraction`, `text` |
| `staging` | importer, program | yes | `size` → `{"seg"}` |
| `release_staging` | program | no | `seg` |
| `node_data` | program, exporter | yes | `node` → `{"seg", "offset", "size", "version"}` |
| `release` | program, exporter | no | `node`, `version` |
| `node_add` | importer | yes | `parent`, `name`, `node_type`, `seg`, `offset`, `size` → `{"node"}` |
| `node_write`, `node_replace` | program | yes | section "Writing to nodes" |
| `node_commit` | program | no | `window`, `node`, `details` |
| `show_node` | program | no | `window`, `node` |
| `panel_patch`, `dialog`, `dialog_patch`, `message_box` | program | no | section "Control panel, menus, dialogs: UI DSL" |
| `save_image` | program | yes | section "Other host services" |
| `reply` | all | — | `re`, `ok`, the data of the answer or `error`, `text` |

## Control panel

The host shows the panel with Qt (`mir_commander/extensions/process/control_panel.py`), and the program only describes
it: it sends a list of blocks. A block is a UI DSL view (`{"item": ...}`, as `Root` in `schema.py`) with the fields
`title`, `expanded`, `enabled`, `content` (patch operations carried out right after the block is built: table rows, tree
nodes).

- Ids are unique across all blocks, so one patch can change widgets of different blocks.
- The blocks come with the current values of the window. One panel serves all windows of the program and shows the active
  one. Collapsed and expanded blocks stay so after a rebuild.
- The events of the widgets come to the program as actions `"<id>:<action>"` with a payload: the value of the widget and
  the values of the widgets in `collect`. The events of values also have `previous`.
- While the window is active, the program changes the widgets with patches: `set` for properties, and operations on table
  rows and tree nodes (`builder.py`). A patch is checked as a whole and applied only if all its operations are valid. The
  values the program sets itself cause no events.
- The panel shows errors of a description as a label and writes errors of patches to the log.
- Bindings (`bind`, `sdk/ui_dsl/bindings.py`) change properties of widgets on the host without asking the program:
  `{"from": id}` is the value of another widget; a template string with `{id}` is for text properties;
  `{"when": id, "equals": ...}` or `not_equals` is for boolean properties.

An example of a block:

```json
{"title": "View", "expanded": true, "item": {"type": "grid_layout", "id": "view", "items": [
  {"item": {"type": "label", "id": "perspective_label", "text": "Perspective"}, "row": 0, "column": 0},
  {"item": {"type": "checkbox", "id": "perspective", "state": "checked", "on_change": "set"},
   "row": 0, "column": 1}]}}
```

A click on the checkbox sends the action `perspective:set` with the payload `{"perspective": "unchecked",
"previous": "checked", "instance_index": 0}`.

## Context menu and dialogs

- **The context menu** (`sdk/ui_dsl/menu.py`) opens on a right click. Its items:
  `{"type": "action", "id", "text", "shortcut", "status_tip", "enabled", "on_trigger"}`,
  `{"type": "separator"}`, `{"type": "menu", "text", "items"}`. An item sends `"<id>:<on_trigger>"`
  (`trigger` by default) to its window. A shortcut works while the program window has the focus.
- **A dialog** (`sdk/ui_dsl/dialog.py`) is a UI DSL view with the fields `id`, `title`, `buttons` (`ok`,
  `cancel`, `save`, `close`, `yes`, `no`) and `collect`. The application is blocked meanwhile, the program works: the
  events of the widgets come, `dialog_patch` changes the widgets. A button closes the dialog and sends
  `"<dialog id>:<button>"` with the values of `collect`. Closing the window is `cancel`. A program has one dialog open at
  a time.
