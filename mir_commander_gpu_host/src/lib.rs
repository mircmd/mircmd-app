//! GPU programs of Mir Commander (WASM protocol v1, surface "gpu").
//!
//! The program is a WebAssembly component (wasm32-wasip2) that draws through `wasi:webgpu`. This
//! module executes its GPU calls with wgpu-core and presents into the swapchain of the native view
//! of the program's Qt widget, so no pixel passes through the CPU. The node's bytes reach the GPU
//! straight from the host's shared memory (`mircmd:gpu/node`, see state.rs).
//!
//! - every call runs under an epoch deadline (a background thread advances the epoch): a hung
//!   program traps with "interrupt" instead of freezing its thread forever;
//! - a panic of the host code never unwinds into Python;
//! - the GIL is released during calls, so programs run in parallel with the interface.

mod bindings;
mod state;
mod window;

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use anyhow::{Context, Result, anyhow};
use bindings::mircmd::gpu::{canvas, node, ui};
use pyo3::create_exception;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use state::{HostState, NodeView, UiEvent};
use wasmtime::component::{Component, Linker, TypedFunc};
use wasmtime::{Config, Engine, Store, Trap};
use wasmtime_wasi::{ResourceTable, WasiCtx};
use wgpu_types::{Backends, InstanceDescriptor, InstanceFlags, TextureFormat};
use window::HostWindow;

create_exception!(mir_commander_gpu_host, GpuTrap, PyRuntimeError);

const EPOCH_TICK: Duration = Duration::from_millis(10);
const CALL_DEADLINE: u64 = 300; // ticks: 3 s
const INIT_DEADLINE: u64 = 1000;

fn engine() -> &'static Engine {
    static ENGINE: OnceLock<Engine> = OnceLock::new();
    ENGINE.get_or_init(|| {
        let mut config = Config::new();
        config.wasm_component_model(true);
        config.wasm_component_model_async(true);
        config.concurrency_support(true);
        config.epoch_interruption(true);
        config.cache(wasmtime::Cache::from_file(None).ok()); // compiled components are cached on disk
        let engine = Engine::new(&config).expect("Cannot create the WASM engine");
        let ticker = engine.clone();
        std::thread::Builder::new()
            .name("wasm-gpu-epoch".into())
            .spawn(move || {
                loop {
                    std::thread::sleep(EPOCH_TICK);
                    ticker.increment_epoch();
                }
            })
            .expect("Cannot start the WASM epoch thread");
        engine
    })
}

struct Exports {
    frame: TypedFunc<(), (u32,)>,
    resize: TypedFunc<(u32, u32), ()>,
    mouse: TypedFunc<(u32, i32, i32, u32), ()>,
    wheel: TypedFunc<(i32, i32, i32), ()>,
    /// optional: a program without them has no keyboard, control panel or context menu
    key: Option<TypedFunc<(u32, u32, u32), ()>>,
    panel_blocks: Option<TypedFunc<(), (Option<String>,)>>,
    panel_action: Option<TypedFunc<(String, String), ()>>,
    context_menu: Option<TypedFunc<(), (Option<String>,)>>,
}

struct Running {
    runtime: tokio::runtime::Runtime,
    store: Store<HostState>,
    exports: Exports,
}

/// One program window. Create it on the GUI thread (the surface is bound to the native view),
/// then call it from one thread.
#[pyclass(frozen)]
struct GpuProgram {
    running: Mutex<Option<Running>>,
}

/// (message, interrupted) of a failed call; the instance is dropped after a trap.
fn call<T: Send>(program: &GpuProgram, py: Python<'_>, f: impl FnOnce(&mut Running) -> wasmtime::Result<T> + Send) -> PyResult<T> {
    let result = py.detach(|| {
        let mut guard = program.running.lock().unwrap_or_else(|e| e.into_inner());
        let Some(running) = guard.as_mut() else { return Err(("The program is not running".to_string(), false)) };
        running.store.set_epoch_deadline(CALL_DEADLINE);
        let outcome = match catch_unwind(AssertUnwindSafe(|| f(running))) {
            Ok(Ok(value)) => Ok(value),
            Ok(Err(error)) => Err((trap_text(&error), error.downcast_ref::<Trap>() == Some(&Trap::Interrupt))),
            Err(panic) => Err((format!("host panic: {}", panic_text(&panic)), false)),
        };
        if outcome.is_err() {
            *guard = None;
        }
        outcome
    });
    result.map_err(|(message, interrupted)| GpuTrap::new_err((message, interrupted)))
}

#[pymethods]
impl GpuProgram {
    /// window: (platform, native window, display, width, height), see window.rs.
    #[new]
    fn new(py: Python<'_>, wasm_path: String, window: (u32, u64, u64, u32, u32), node_type: String, data: usize,
           size: usize, full_name: String) -> PyResult<Self> {
        let window = HostWindow { platform: window.0, window: window.1, display: window.2, width: window.3, height: window.4 };
        let node = NodeView { node_type, ptr: data, size, version: 1, full_name, changes: Vec::new() };
        let running = py
            .detach(|| {
                catch_unwind(AssertUnwindSafe(|| create(window, &wasm_path, node)))
                    .unwrap_or_else(|panic| Err(anyhow!("host panic: {}", panic_text(&panic))))
                    .map_err(|error| format!("{error:#}"))
            })
            .map_err(|message| GpuTrap::new_err((message, false)))?;
        Ok(GpuProgram { running: Mutex::new(Some(running)) })
    }

    /// Returns in how many milliseconds the program wants the next frame (0: only after input).
    fn frame(&self, py: Python<'_>) -> PyResult<u32> {
        call(self, py, |r| {
            let frame = r.exports.frame;
            let (again,) = r.runtime.block_on(r.store.run_concurrent(async move |accessor| {
                frame.call_concurrent(accessor, ()).await
            }))??;
            Ok(again)
        })
    }

    fn resize(&self, py: Python<'_>, width: u32, height: u32) -> PyResult<()> {
        call(self, py, |r| r.runtime.block_on(r.exports.resize.call_async(&mut r.store, (width, height))))
    }

    /// An async export: the program may read back from the GPU (e.g. which atom is under the cursor).
    fn mouse(&self, py: Python<'_>, kind: u32, x: i32, y: i32, buttons: u32) -> PyResult<()> {
        call(self, py, |r| {
            let mouse = r.exports.mouse;
            r.runtime.block_on(r.store.run_concurrent(async move |accessor| {
                mouse.call_concurrent(accessor, (kind, x, y, buttons)).await
            }))?
        })
    }

    fn wheel(&self, py: Python<'_>, x: i32, y: i32, delta: i32) -> PyResult<()> {
        call(self, py, |r| r.runtime.block_on(r.exports.wheel.call_async(&mut r.store, (x, y, delta))))
    }

    fn key(&self, py: Python<'_>, kind: u32, key: u32, modifiers: u32) -> PyResult<()> {
        call(self, py, |r| {
            let Some(export) = r.exports.key else { return Ok(()) };
            r.runtime.block_on(export.call_async(&mut r.store, (kind, key, modifiers)))
        })
    }

    /// The context menu (JSON), or None: no menu.
    fn context_menu(&self, py: Python<'_>) -> PyResult<Option<String>> {
        call(self, py, |r| {
            let Some(menu) = r.exports.context_menu else { return Ok(None) };
            let (menu,) = r.runtime.block_on(r.store.run_concurrent(async move |accessor| {
                menu.call_concurrent(accessor, ()).await
            }))??;
            Ok(menu)
        })
    }

    /// The blocks of the control panel (JSON), or None: no panel.
    fn panel_blocks(&self, py: Python<'_>) -> PyResult<Option<String>> {
        call(self, py, |r| {
            let Some(blocks) = r.exports.panel_blocks else { return Ok(None) };
            let (blocks,) = r.runtime.block_on(r.store.run_concurrent(async move |accessor| {
                blocks.call_concurrent(accessor, ()).await
            }))??;
            Ok(blocks)
        })
    }

    /// An event of a widget of the control panel or a dialog, or a menu item.
    fn panel_action(&self, py: Python<'_>, action: String, payload: String) -> PyResult<()> {
        call(self, py, |r| {
            let Some(panel_action) = r.exports.panel_action else { return Ok(()) };
            r.runtime.block_on(r.store.run_concurrent(async move |accessor| {
                panel_action.call_concurrent(accessor, (action, payload)).await
            }))?
        })
    }

    /// What the program asked the interface to do since the last time: (kind, payload).
    fn take_ui_events<'py>(&self, py: Python<'py>) -> PyResult<Vec<(String, Bound<'py, PyAny>)>> {
        let events = self
            .running
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .as_mut()
            .map_or_else(Vec::new, |r| std::mem::take(&mut r.store.data_mut().ui_events));
        events
            .into_iter()
            .map(|event| {
                Ok(match event {
                    UiEvent::Text(kind, text) => (kind.to_string(), text.into_pyobject(py)?.into_any()),
                    UiEvent::Notify(channel, text) => {
                        ("notify".to_string(), (channel, text).into_pyobject(py)?.into_any())
                    }
                    UiEvent::SaveImage { path, width, height, rgba } => {
                        let rgba = PyBytes::new(py, &rgba);
                        ("save_image".to_string(), (path, width, height, rgba).into_pyobject(py)?.into_any())
                    }
                })
            })
            .collect()
    }

    fn set_device_pixel_ratio(&self, ratio: f32) {
        if let Some(running) = self.running.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
            running.store.data_mut().device_pixel_ratio = ratio;
        }
    }

    /// The node's data changed (in place, or replaced: a new address and size); the program sees a
    /// new version and uploads again. details: what changed, JSON, if it is known.
    #[pyo3(signature = (data, size, details=None))]
    fn set_node(&self, data: usize, size: usize, details: Option<String>) {
        if let Some(running) = self.running.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
            let node = &mut running.store.data_mut().node;
            node.ptr = data;
            node.size = size;
            node.version += 1;
            node.changes.push(details.unwrap_or_default());
        }
    }

    /// Frames shown on screen (a fully covered window renders without presenting).
    #[getter]
    fn presented(&self) -> u64 {
        self.running.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map_or(0, |r| r.store.data().presented)
    }

    fn close(&self) {
        let running = self.running.lock().unwrap_or_else(|e| e.into_inner()).take();
        let _ = catch_unwind(AssertUnwindSafe(|| drop(running)));
    }
}

/// Must run on the main thread before a program is created for the view (AppKit: a layer for Metal).
#[pyfunction]
fn prepare_view(window: u64) {
    #[cfg(target_os = "macos")]
    unsafe {
        let view = window as *mut objc2::runtime::AnyObject;
        if !view.is_null() {
            let _: () = objc2::msg_send![view, setWantsLayer: true];
        }
    }
    #[cfg(not(target_os = "macos"))]
    let _ = window;
}

fn create(window: HostWindow, wasm_path: &str, node: NodeView) -> Result<Running> {
    let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build()?;
    let (store, exports) = runtime.block_on(instantiate(window, wasm_path, node))?;
    Ok(Running { runtime, store, exports })
}

fn component(path: &str) -> Result<Component> {
    static CACHE: OnceLock<Mutex<std::collections::HashMap<String, Component>>> = OnceLock::new();
    let cache = CACHE.get_or_init(Default::default);
    if let Some(component) = cache.lock().unwrap().get(path) {
        return Ok(component.clone());
    }
    let component = Component::from_file(engine(), path).map_err(wt).context("load the program component")?;
    cache.lock().unwrap().insert(path.to_string(), component.clone());
    Ok(component)
}

async fn instantiate(window: HostWindow, wasm_path: &str, node: NodeView) -> Result<(Store<HostState>, Exports)> {
    let engine = engine();
    let mut linker = Linker::new(engine);
    wasmtime_wasi::p2::add_to_linker_async(&mut linker).map_err(wt)?;
    wasi_webgpu_wasmtime::add_to_linker(&mut linker).map_err(wt)?;
    canvas::add_to_linker::<_, HostState>(&mut linker, |state| state).map_err(wt)?;
    node::add_to_linker::<_, HostState>(&mut linker, |state| state).map_err(wt)?;
    ui::add_to_linker::<_, HostState>(&mut linker, |state| state).map_err(wt)?;

    let mut store = Store::new(engine, host_state(window, node)?);
    store.set_epoch_deadline(INIT_DEADLINE);
    let component = component(wasm_path)?;
    let instance = linker.instantiate_async(&mut store, &component).await.map_err(wt)?;

    let init = instance.get_typed_func::<(), (Result<(), String>,)>(&mut store, "init").map_err(wt).context("export init")?;
    let (result,) = store
        .run_concurrent(async |accessor| init.call_concurrent(accessor, ()).await)
        .await
        .map_err(wt)?
        .map_err(wt)?;
    result.map_err(|e| anyhow!("{e}"))?;

    macro_rules! export {
        ($name:literal) => {
            instance.get_typed_func(&mut store, $name).map_err(wt).context(concat!("export ", $name))?
        };
    }
    let exports = Exports {
        frame: export!("frame"),
        resize: export!("resize"),
        mouse: export!("mouse"),
        wheel: export!("wheel"),
        key: instance.get_typed_func(&mut store, "key").ok(),
        panel_blocks: instance.get_typed_func(&mut store, "panel-blocks").ok(),
        panel_action: instance.get_typed_func(&mut store, "panel-action").ok(),
        context_menu: instance.get_typed_func(&mut store, "context-menu").ok(),
    };
    Ok((store, exports))
}

fn host_state(window: HostWindow, node: NodeView) -> Result<HostState> {
    let instance = Arc::new(wgpu_core::global::Global::new(
        "mircmd-gpu",
        InstanceDescriptor {
            backends: Backends::PRIMARY,
            flags: InstanceFlags::from_build_config(),
            backend_options: Default::default(),
            memory_budget_thresholds: Default::default(),
            display: None,
        },
        None,
    ));
    let window_handle = window.raw_window_handle().map_err(|error| anyhow!("{error:?}"))?;
    let display_handle = window.raw_display_handle().map_err(|error| anyhow!("{error:?}"))?;
    let surface_id = unsafe { instance.instance_create_surface(Some(display_handle), window_handle, None) }
        .context("create a wgpu surface from the Qt widget")?;
    Ok(HostState {
        table: ResourceTable::new(),
        wasi: WasiCtx::builder().build(), // no files, no environment, no network: only the imports above
        instance,
        surface_id,
        device: None,
        width: window.width.max(1),
        height: window.height.max(1),
        format: TextureFormat::Bgra8Unorm,
        node,
        skip_present: false,
        presented: 0,
        device_pixel_ratio: 1.0,
        ui_events: Vec::new(),
    })
}

fn wt(error: wasmtime::Error) -> anyhow::Error {
    anyhow!("{error:#}")
}

fn trap_text(error: &wasmtime::Error) -> String {
    match error.downcast_ref::<Trap>() {
        Some(trap) => trap.to_string(),
        None => format!("{error:#}").lines().last().unwrap_or("error").to_string(),
    }
}

fn panic_text(panic: &Box<dyn std::any::Any + Send>) -> String {
    panic.downcast_ref::<&str>().map(|s| s.to_string()).or_else(|| panic.downcast_ref::<String>().cloned()).unwrap_or_default()
}

#[pymodule]
fn mir_commander_gpu_host(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<GpuProgram>()?;
    module.add_function(wrap_pyfunction!(prepare_view, module)?)?;
    module.add("GpuTrap", module.py().get_type::<GpuTrap>())?;
    Ok(())
}
